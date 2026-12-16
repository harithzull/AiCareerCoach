from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from accounts.models import UserProfile
from assessment.state import is_complete
from careercoach.security import serialized_user_work
from recommender.cache import _from_json, get_cached_or_compute
from recommender.engine.pipeline import score_careers
from recommender.models import Career, CareerFamily, CareerSkill, RecommendationRun, SavedCareer
from resume.services.evidence import active_resume_evidence


@login_required
@require_GET
def results(request):
    # Require assessment
    if not is_complete(request.user):
        return redirect("assessment:quiz")

    # Require profile — redirect with ?next= so they come back after saving
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    if not profile.is_complete():
        return redirect("/accounts/profile/?next=/recommendations/")

    recommendations = get_cached_or_compute(request.user)
    saved_ids = set(
        SavedCareer.objects.filter(user=request.user).values_list("career_id", flat=True)
    )
    resume_evidence = active_resume_evidence(request.user)
    return render(request, "recommender/results.html", {
        "recommendations": recommendations,
        "saved_ids": saved_ids,
        "resume_evidence": resume_evidence,
    })


@login_required
@require_GET
def history(request):
    page = Paginator(RecommendationRun.objects.filter(user=request.user), 10).get_page(request.GET.get('page'))
    for run in page:
        try:
            run.results = _from_json(run.results_json)
        except (ValueError, TypeError, KeyError, AttributeError):
            run.results = []
    return render(request, 'recommender/history.html', {'page': page})


@login_required
@require_GET
def explore(request):
    query = request.GET.get("q", "").strip()[:100]
    industry = request.GET.get("industry", "").strip()[:100]
    family_slug = request.GET.get("family", "").strip()[:80]
    saved_only = request.GET.get("saved") == "1"

    qs = Career.objects.select_related("enrichment__family").order_by("title")
    if query:
        qs = qs.filter(
            Q(title__icontains=query)
            | Q(summary__icontains=query)
            | Q(industry__icontains=query)
            | Q(career_skills__skill__name__icontains=query)
        ).distinct()
    if industry:
        qs = qs.filter(industry=industry)
    if family_slug:
        qs = qs.filter(enrichment__family__slug=family_slug)
    if saved_only:
        qs = qs.filter(saved_by__user=request.user)

    saved_ids = set(
        SavedCareer.objects.filter(user=request.user).values_list("career_id", flat=True)
    )
    industries = list(
        Career.objects.exclude(industry="").values_list("industry", flat=True).distinct().order_by("industry")
    )
    families = list(CareerFamily.objects.order_by("name"))
    page = Paginator(qs, 18).get_page(request.GET.get("page"))

    return render(request, "recommender/explore.html", {
        "page": page,
        "query": query,
        "industry": industry,
        "family_slug": family_slug,
        "saved_only": saved_only,
        "industries": industries,
        "families": families,
        "saved_ids": saved_ids,
    })


@login_required
@require_GET
def career_detail(request, career_id):
    career = get_object_or_404(
        Career.objects.select_related("enrichment__family").prefetch_related(
            Prefetch("career_skills", queryset=CareerSkill.objects.select_related("skill").order_by("-importance", "skill__name"))
        ),
        pk=career_id,
    )
    is_saved = SavedCareer.objects.filter(user=request.user, career=career).exists()
    scored = None
    if is_complete(request.user):
        rows = score_careers(request.user, [career])
        scored = rows[0] if rows else None

    return render(request, "recommender/detail.html", {
        "career": career,
        "is_saved": is_saved,
        "scored": scored,
        "skills": list(career.career_skills.all()),
    })


@login_required
@require_GET
def compare(request):
    raw_ids = request.GET.getlist("ids")
    parsed_ids: list[int] = []
    for chunk in raw_ids:
        for token in str(chunk).split(","):
            token = token.strip()
            if token.isdigit():
                val = int(token)
                if val not in parsed_ids:
                    parsed_ids.append(val)
    parsed_ids = parsed_ids[:3]

    careers_qs = Career.objects.filter(pk__in=parsed_ids).select_related("enrichment__family").prefetch_related(
        Prefetch("career_skills", queryset=CareerSkill.objects.select_related("skill").order_by("skill__name"))
    )
    by_id = {c.pk: c for c in careers_qs}
    careers = [by_id[cid] for cid in parsed_ids if cid in by_id]

    scored_map = {}
    if careers and is_complete(request.user):
        for row in score_careers(request.user, careers):
            scored_map[row["career_id"]] = row

    columns = []
    skill_sets = []
    for career in careers:
        skill_names = {cs.skill.name for cs in career.career_skills.all()}
        skill_sets.append(skill_names)
        columns.append({
            "career": career,
            "scored": scored_map.get(career.pk),
            "skill_names": sorted(skill_names),
        })

    shared_skills = sorted(set.intersection(*skill_sets)) if len(skill_sets) >= 2 else []
    saved_careers = list(
        SavedCareer.objects.filter(user=request.user).select_related("career")[:12]
    )

    return render(request, "recommender/compare.html", {
        "columns": columns,
        "shared_skills": shared_skills,
        "saved_careers": saved_careers,
    })


@login_required
@require_POST
@serialized_user_work
def toggle_bookmark(request, career_id):
    career = get_object_or_404(Career, pk=career_id)
    existing = SavedCareer.objects.filter(user=request.user, career=career)
    if existing.exists():
        existing.delete()
        messages.info(request, f"Removed {career.title} from saved careers.")
    else:
        SavedCareer.objects.create(user=request.user, career=career)
        messages.success(request, f"Saved {career.title} to your bookmarks.")

    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(
        url=next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect("recommender:career_detail", career_id=career.pk)
