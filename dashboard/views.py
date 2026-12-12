import json

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET

from accounts.models import UserProfile
from assessment.state import is_complete
from chatbot.models import ChatThread
from recommender.models import SavedCareer
from resume.services.evidence import resume_status_summary
from roadmap.models import RoadmapProgress, SavedRoadmap


def _active_roadmap_cards(user) -> list[dict]:
    plans = list(
        SavedRoadmap.objects.filter(user=user, is_active=True)
        .select_related("career")
        .order_by("-created_at")[:2]
    )
    cards = []
    for plan in plans:
        try:
            steps = json.loads(plan.steps_json)
        except (ValueError, TypeError):
            steps = []
        valid_indices = {s.get("index") for s in steps if isinstance(s, dict) and isinstance(s.get("index"), int)}
        done_indices = set(
            RoadmapProgress.objects.filter(user=user, career=plan.career)
            .values_list("step_index", flat=True)
        ) & valid_indices
        total = len(valid_indices)
        done = len(done_indices)
        next_step = next(
            (s.get("title", "") for s in steps if isinstance(s, dict) and s.get("index") not in done_indices),
            "",
        )
        cards.append({
            "plan": plan,
            "total": total,
            "done": done,
            "progress_pct": round(done / total * 100) if total else 0,
            "next_step": next_step,
        })
    return cards


def _next_action(*, profile_complete, has_assessment, resume_summary, top_rec, active_roadmaps):
    if not profile_complete:
        return {
            "title": "Complete your career profile",
            "description": "Tell us your career stage, background, and learning pace to unlock personalised matches.",
            "url": reverse("accounts:profile"),
            "cta": "Set up profile",
        }
    if not has_assessment:
        return {
            "title": "Take the RIASEC career assessment",
            "description": "Choose a quick 18-item or detailed 36-item session to map your interests and skills.",
            "url": reverse("assessment:start"),
            "cta": "Start assessment",
        }
    if resume_summary["has_active_resume"] and resume_summary["pending_review_count"] > 0:
        doc_id = resume_summary["active_document"].pk
        return {
            "title": f"Review {resume_summary['pending_review_count']} pending resume suggestion(s)",
            "description": "Confirming extracted skills syncs them straight into your Career Matches and Roadmaps.",
            "url": reverse("resume:analysis_index", args=[doc_id]),
            "cta": "Review resume",
        }
    if active_roadmaps:
        first = active_roadmaps[0]
        if first["progress_pct"] < 100:
            return {
                "title": f"Continue your {first['plan'].career.title} roadmap",
                "description": (
                    f"{first['done']}/{first['total']} steps complete"
                    + (f" — next up: {first['next_step']}" if first["next_step"] else ".")
                ),
                "url": reverse("roadmap:roadmap", args=[first["plan"].career.pk]),
                "cta": "Open roadmap",
            }
    if top_rec:
        return {
            "title": f"Build a learning roadmap for {top_rec['career'].title}",
            "description": "Turn your top career match into a paced step-by-step action plan with deliverables.",
            "url": reverse("roadmap:roadmap", args=[top_rec["career"].pk]),
            "cta": "Build roadmap",
        }
    return {
        "title": "Explore your career matches",
        "description": "Review your ranked roles, skill gaps, and compare options side by side.",
        "url": reverse("recommender:results"),
        "cta": "View matches",
    }


@login_required
@require_GET
def index(request):
    has_assessment = is_complete(request.user)
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    profile_complete = profile.is_complete()

    top_rec = None
    if has_assessment and profile_complete:
        from recommender.cache import get_cached_or_compute
        recs = get_cached_or_compute(request.user, top_n=5)
        if recs:
            top_rec = recs[0]

    resume_summary = resume_status_summary(request.user)
    active_roadmaps = _active_roadmap_cards(request.user)
    saved_careers = list(
        SavedCareer.objects.filter(user=request.user).select_related("career")[:4]
    )
    recent_threads = list(
        ChatThread.objects.filter(user=request.user, is_archived=False)
        .select_related("career")[:3]
    )

    onboarding_steps = [
        {"label": "Profile & stage", "done": profile_complete, "url": reverse("accounts:profile")},
        {"label": "Interest assessment", "done": has_assessment, "url": reverse("assessment:start")},
        {"label": "Resume review (optional)", "done": resume_summary["has_active_resume"], "url": reverse("resume:index")},
        {"label": "Career matches", "done": bool(top_rec), "url": reverse("recommender:results")},
        {"label": "Learning roadmap", "done": bool(active_roadmaps), "url": reverse("roadmap:index")},
    ]
    onboarding_done = sum(1 for s in onboarding_steps if s["done"])
    next_action = _next_action(
        profile_complete=profile_complete,
        has_assessment=has_assessment,
        resume_summary=resume_summary,
        top_rec=top_rec,
        active_roadmaps=active_roadmaps,
    )

    return render(request, "dashboard/dashboard.html", {
        "has_assessment": has_assessment,
        "profile_complete": profile_complete,
        "profile": profile,
        "top_rec": top_rec,
        "resume_summary": resume_summary,
        "active_roadmaps": active_roadmaps,
        "saved_careers": saved_careers,
        "recent_threads": recent_threads,
        "onboarding_steps": onboarding_steps,
        "onboarding_done": onboarding_done,
        "next_action": next_action,
    })
