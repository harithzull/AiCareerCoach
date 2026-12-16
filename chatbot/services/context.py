"""Grounded, privacy-respecting system prompt builder for CareerCoach AI."""
from __future__ import annotations

import json

from assessment.models import UserResponse
from recommender.cache import get_cached_or_compute
from recommender.scoring import riasec_profile


def build_system_prompt(user, *, career=None) -> str:
    lines = [
        "You are CareerCoach AI, a friendly, practical, and honest career guidance assistant embedded in CareerCoach.",
        "Help the user understand their career recommendations, skill gaps, resume positioning, and learning roadmap.",
        "Reference their specific profile, assessment, roadmap, and (when consented) confirmed resume evidence.",
        "Never invent qualifications, employers, or guaranteed job outcomes. Keep answers clear, structured, and concise.",
        "If asked something unrelated to careers or this app, gently redirect.",
        "",
        "== USER PROFILE ==",
    ]

    from accounts.models import UserProfile
    profile = UserProfile.objects.filter(user=user).first()
    if profile:
        if profile.career_stage:
            lines.append(f"Career stage: {profile.get_career_stage_display()}")
        if profile.current_role:
            lines.append(f"Current / recent role: {profile.current_role}")
        lines.append(f"Field of study: {profile.field_of_study or 'Not set'}")
        lines.append(f"Experience level: {profile.experience_level or 'Not set'}")
        if profile.preferred_work_mode and profile.preferred_work_mode != "any":
            lines.append(f"Preferred work mode: {profile.get_preferred_work_mode_display()}")
        if profile.weekly_learning_hours:
            lines.append(f"Weekly learning budget: {profile.weekly_learning_hours} hours/week")
        if profile.ignore_past_degree_in_matching:
            lines.append("Matching preference: user chose not to weight past field of study (focus on interests & transferable skills).")
    else:
        lines.append("Profile: not completed yet")

    try:
        response = UserResponse.objects.prefetch_related(
            "riasec_answers__question", "skill_ratings"
        ).get(user=user, completed_at__isnull=False)

        scores = riasec_profile(response)
        sorted_scores = sorted(scores.items(), key=lambda x: -x[1])
        if response.active_session_id:
            display = response.active_session.result["scores"]
            riasec_str = ", ".join(f"{t}={display[t]}" for t, _ in sorted_scores)
            lines.append(f"RIASEC descriptive points out of 100 (not success probabilities): {riasec_str}")
        else:
            riasec_str = ", ".join(f"{t}={v * 100:.0f}" for t, v in sorted_scores)
            lines.append(f"Legacy RIASEC scores (mean/5 on a 0–100 scale, not success probabilities): {riasec_str}")

        top_skills = sorted(response.skill_ratings.all(), key=lambda s: -s.rating)[:10]
        if top_skills:
            skill_str = ", ".join(f"{s.skill_name} ({s.rating}/5)" for s in top_skills)
            lines.append(f"Self-rated skills: {skill_str}")
        else:
            lines.append("Self-rated skills: none rated yet")

        recs = get_cached_or_compute(user, top_n=5, compute=False)
        if recs:
            lines.append("")
            lines.append("== TOP CAREER RECOMMENDATIONS ==")
            for i, rec in enumerate(recs[:3], 1):
                lines.append(
                    f"{i}. {rec['career'].title} — {rec['final_score']} ranking points, not a success probability "
                    f"(Interest {rec['interest_pct']}, Skill {rec['skill_pct']}, Background {rec['background_pct']}, each /100)"
                )
                if rec.get("explanation"):
                    lines.append("   " + rec["explanation"]["summary"])
                    lines.append("   Unavailable: " + "; ".join(rec["explanation"]["unavailable_evidence"]))
                if rec["missing_skills"]:
                    missing = ", ".join(rec["missing_skills"][:6])
                    label = "Related skills to confirm or explore" if rec.get("explanation") else "Legacy estimated core skills to explore"
                    lines.append(f"   {label}: {missing}")
                else:
                    lines.append("   No unreported skills listed; this does not verify proficiency")
        else:
            lines.append("Recommendations: not yet generated (assessment may be incomplete)")
    except UserResponse.DoesNotExist:
        lines.append("Assessment: not completed yet")

    # Confirmed resume summary ONLY when user explicitly opted into AI sharing
    if profile and profile.ai_resume_consent:
        from resume.services.evidence import active_resume_evidence

        evidence = active_resume_evidence(user)
        if evidence and evidence.has_confirmed_evidence:
            lines.append("")
            lines.append("== USER-CONFIRMED RESUME SUMMARY (OPT-IN) ==")
            lines.extend(evidence.ai_summary_lines())

    # Active saved roadmaps & completion progress
    from roadmap.models import RoadmapProgress, SavedRoadmap

    roadmaps = list(
        SavedRoadmap.objects.filter(user=user).select_related("career").order_by("-created_at")[:3]
    )
    if roadmaps:
        lines.append("")
        lines.append("== ACTIVE LEARNING ROADMAPS ==")
        for rm in roadmaps:
            try:
                steps = json.loads(rm.steps_json)
            except (ValueError, TypeError):
                steps = []
            done_indices = set(
                RoadmapProgress.objects.filter(user=user, career_id=rm.career_id).values_list("step_index", flat=True)
            )
            total = len(steps)
            done = len(done_indices & set(range(total)))
            next_step = next((s.get("title", "") for s in steps if s.get("index") not in done_indices), "")
            detail = f"- {rm.career.title}: {done}/{total} steps completed"
            if next_step:
                detail += f"; next step: {next_step}"
            lines.append(detail)

    if career is not None:
        lines.append("")
        lines.append("== FOCUSED CAREER FOR THIS CONVERSATION ==")
        lines.append(f"Title: {career.title} ({career.industry})")
        if career.summary:
            lines.append(f"Summary: {career.summary[:400]}")

    return "\n".join(lines)
