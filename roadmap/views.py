import json
from urllib.parse import urlparse

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from assessment.state import is_complete
from careercoach.security import consume, serialized_user_work
from recommender.cache import RecommendationUnavailable
from recommender.models import Career
from roadmap.generator import _steps_from_json, get_or_create_roadmap
from roadmap.models import RoadmapProgress, SavedRoadmap


def _parse_valid_steps(saved):
    if not saved:
        return None
    try:
        steps = _steps_from_json(saved.steps_json)
        if steps and [s.index for s in steps] == list(range(len(steps))):
            return steps
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    return None


def _clean_evidence_url(raw: str) -> str:
    url = (raw or "").strip()
    if not url:
        return ""
    if len(url) > 500:
        raise ValueError("URL is too long (maximum 500 characters).")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Enter a valid http:// or https:// link.")
    return url


@login_required
@require_GET
def index(request):
    """Hub listing all active learning roadmaps for the signed-in user."""
    active_plans = list(
        SavedRoadmap.objects.filter(user=request.user, is_active=True)
        .select_related("career")
        .order_by("-created_at")
    )
    cards = []
    for plan in active_plans:
        steps = _parse_valid_steps(plan) or []
        valid_indices = {s.index for s in steps}
        completed = set(
            RoadmapProgress.objects.filter(user=request.user, career=plan.career)
            .values_list("step_index", flat=True)
        ) & valid_indices
        total = len(steps)
        done = len(completed)
        next_step = next((s for s in steps if s.index not in completed), None)
        archived_count = SavedRoadmap.objects.filter(
            user=request.user, career=plan.career, is_active=False
        ).count()
        cards.append({
            "plan": plan,
            "total": total,
            "done": done,
            "progress_pct": round(done / total * 100) if total else 0,
            "next_step": next_step,
            "archived_count": archived_count,
        })
    return render(request, "roadmap/index.html", {"cards": cards})


@login_required
@require_http_methods(["GET", "POST"])
@serialized_user_work
def roadmap(request, career_id):
    career = get_object_or_404(Career, pk=career_id)
    if not is_complete(request.user):
        return redirect("assessment:interests")

    saved = SavedRoadmap.objects.filter(user=request.user, career=career, is_active=True).first()
    steps = _parse_valid_steps(saved)

    if request.method == "POST" and request.POST.get("action") == "generate":
        if steps is None:
            if not consume("roadmap-day", request.user.pk, settings.ROADMAP_REQUESTS_PER_DAY, 86400):
                response = JsonResponse({"error": "Daily roadmap limit reached. Please try again later."}, status=429)
                response["Retry-After"] = "86400"
                return response
            with transaction.atomic():
                SavedRoadmap.objects.filter(user=request.user, career=career, is_active=True).delete()
                RoadmapProgress.objects.filter(user=request.user, career=career).delete()
            try:
                get_or_create_roadmap(request.user, career)
            except (OSError, RuntimeError, ImportError, ValueError) as exc:
                raise RecommendationUnavailable from exc
        return redirect("roadmap:roadmap", career_id=career.pk)

    if steps is None:
        if request.method == "POST":
            return JsonResponse({"error": "Generate a roadmap before updating progress."}, status=400)
        return render(request, "roadmap/start.html", {"career": career})

    valid_indices = {s.index for s in steps}
    if request.method == "POST":
        submitted = set()
        for key in request.POST:
            if key.startswith("step_"):
                try:
                    index = int(key.removeprefix("step_"))
                except ValueError:
                    return JsonResponse({"error": "Invalid roadmap step."}, status=400)
                if index not in valid_indices:
                    return JsonResponse({"error": "Invalid roadmap step."}, status=400)
                submitted.add(index)
        existing_meta = {
            p.step_index: (p.completed_at, p.evidence_url, p.notes)
            for p in RoadmapProgress.objects.filter(user=request.user, career=career)
        }
        now = timezone.now()
        with transaction.atomic():
            RoadmapProgress.objects.filter(user=request.user, career=career).delete()
            RoadmapProgress.objects.bulk_create([
                RoadmapProgress(
                    user=request.user,
                    career=career,
                    step_index=i,
                    completed_at=(existing_meta[i][0] if i in existing_meta else now),
                    evidence_url=(existing_meta[i][1] if i in existing_meta else ""),
                    notes=(existing_meta[i][2] if i in existing_meta else ""),
                )
                for i in submitted
            ])
        return redirect("roadmap:roadmap", career_id=career.pk)

    progress_by_index = {
        p.step_index: p
        for p in RoadmapProgress.objects.filter(user=request.user, career=career)
        if p.step_index in valid_indices
    }
    total, done = len(steps), len(progress_by_index)
    archived = list(
        SavedRoadmap.objects.filter(user=request.user, career=career, is_active=False)
        .order_by("-revision")[:10]
    )
    return render(request, "roadmap/roadmap.html", {
        "career": career,
        "saved": saved,
        "archived_revisions": archived,
        "roadmap_title": saved.title,
        "overview": saved.overview,
        "steps_ctx": [
            {
                "step": s,
                "done": s.index in progress_by_index,
                "progress": progress_by_index.get(s.index),
            }
            for s in steps
        ],
        "total": total,
        "done": done,
        "progress_pct": round(done / total * 100) if total else 0,
        "older_assessment": bool(
            getattr(request.user, "assessment_response", None)
            and request.user.assessment_response.active_session_id
            and saved.created_at < request.user.assessment_response.active_session.completed_at
        ),
    })


@login_required
@require_POST
@serialized_user_work
def regenerate(request, career_id):
    """Archive the current roadmap revision and generate revision N+1."""
    career = get_object_or_404(Career, pk=career_id)
    if not is_complete(request.user):
        return redirect("assessment:interests")
    if not consume("roadmap-day", request.user.pk, settings.ROADMAP_REQUESTS_PER_DAY, 86400):
        response = JsonResponse({"error": "Daily roadmap limit reached. Please try again later."}, status=429)
        response["Retry-After"] = "86400"
        return response
    try:
        get_or_create_roadmap(request.user, career, regenerate=True)
    except (OSError, RuntimeError, ImportError, ValueError) as exc:
        raise RecommendationUnavailable from exc
    messages.success(request, f"Generated a refreshed roadmap for {career.title}. Your earlier plan is archived in revision history.")
    return redirect("roadmap:roadmap", career_id=career.pk)


@login_required
@require_POST
@serialized_user_work
def update_step(request, career_id, step_index):
    """Update completion state, proof-of-work URL, and notes for a single step."""
    career = get_object_or_404(Career, pk=career_id)
    saved = SavedRoadmap.objects.filter(user=request.user, career=career, is_active=True).first()
    steps = _parse_valid_steps(saved)
    if not steps or step_index not in {s.index for s in steps}:
        return JsonResponse({"error": "Invalid roadmap step."}, status=400)

    if request.content_type == "application/json":
        try:
            data = json.loads(request.body)
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({"error": "Invalid request body."}, status=400)
        done = bool(data.get("done", True))
        raw_url = str(data.get("evidence_url", ""))
        notes = str(data.get("notes", "")).strip()[:1000]
    else:
        done = request.POST.get("done") in ("1", "true", "on", "yes")
        raw_url = request.POST.get("evidence_url", "")
        notes = request.POST.get("notes", "").strip()[:1000]

    try:
        evidence_url = _clean_evidence_url(raw_url)
    except ValueError as exc:
        if request.content_type == "application/json":
            return JsonResponse({"error": str(exc)}, status=400)
        messages.error(request, str(exc))
        return redirect("roadmap:roadmap", career_id=career.pk)

    if done:
        RoadmapProgress.objects.update_or_create(
            user=request.user,
            career=career,
            step_index=step_index,
            defaults={
                "completed_at": timezone.now(),
                "evidence_url": evidence_url,
                "notes": notes,
            },
        )
    else:
        RoadmapProgress.objects.filter(user=request.user, career=career, step_index=step_index).delete()

    total = len(steps)
    done_count = RoadmapProgress.objects.filter(
        user=request.user, career=career, step_index__in={s.index for s in steps}
    ).count()
    pct = round(done_count / total * 100) if total else 0

    if request.content_type == "application/json":
        return JsonResponse({
            "ok": True,
            "done": done,
            "done_count": done_count,
            "total": total,
            "progress_pct": pct,
            "evidence_url": evidence_url,
            "notes": notes,
        })
    messages.success(request, "Step progress saved.")
    return redirect("roadmap:roadmap", career_id=career.pk)
