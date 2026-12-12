from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from careercoach.security import rate_limited, serialized_user_work
from jobmatch.forms import JobMatchForm
from jobmatch.models import JobMatchAnalysis
from jobmatch.services.matcher import JobMatchLimitError, analyze_job_description


@login_required
@require_GET
def index(request):
    page = Paginator(
        JobMatchAnalysis.objects.filter(user=request.user).select_related("resume_document"),
        12,
    ).get_page(request.GET.get("page"))
    return render(request, "jobmatch/list.html", {"page": page})


@login_required
@require_http_methods(["GET", "POST"])
@rate_limited("job-match", "JOB_MATCHES_PER_DAY", 86400, by_user=True)
@serialized_user_work
def create(request):
    if request.method == "POST":
        form = JobMatchForm(request.user, request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                match = analyze_job_description(
                    request.user,
                    job_title=cd["job_title"],
                    company_name=cd.get("company_name", ""),
                    jd_text=cd["job_description"],
                    resume_document=cd.get("resume_document"),
                    use_ai=cd.get("use_ai_tailoring", False),
                )
            except JobMatchLimitError as exc:
                form.add_error(None, str(exc))
            except TimeoutError:
                form.add_error(None, "Analysis took too long. Try pasting a shorter job description.")
            else:
                messages.success(request, f"Analyzed job posting: {match.job_title}.")
                return redirect("jobmatch:detail", pk=match.pk)
    else:
        initial = {}
        if request.GET.get("title"):
            initial["job_title"] = request.GET.get("title", "").strip()[:160]
        form = JobMatchForm(request.user, initial=initial)

    return render(request, "jobmatch/create.html", {"form": form})


@login_required
@require_GET
def detail(request, pk):
    match = get_object_or_404(
        JobMatchAnalysis.objects.select_related("resume_document", "career"),
        pk=pk,
        user=request.user,
    )
    required_missing = [m for m in match.missing_skills if m.get("requirement_kind") == "required"]
    other_missing = [m for m in match.missing_skills if m.get("requirement_kind") != "required"]
    return render(request, "jobmatch/detail.html", {
        "match": match,
        "required_missing": required_missing,
        "other_missing": other_missing,
    })


@login_required
@require_POST
@serialized_user_work
def delete(request, pk):
    match = get_object_or_404(JobMatchAnalysis, pk=pk, user=request.user)
    title = match.job_title
    match.delete()
    messages.info(request, f"Deleted job match '{title}'.")
    return redirect("jobmatch:index")
