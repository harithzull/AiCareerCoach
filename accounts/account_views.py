"""Google OAuth, email verification, account settings, JSON data export, and permanent deletion."""
from __future__ import annotations

import json

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from accounts.email_verification import mark_email_verified, send_verification_email, verify_token
from accounts.models import SocialAccount, UserProfile
from accounts.oauth import OAuthError, build_google_authorize_url, exchange_google_code, get_or_create_google_user
from assessment.models import AssessmentSession, UserResponse
from careercoach.security import rate_limited, serialized_user_work
from chatbot.models import ChatThread
from interviews.models import MockInterviewSession
from jobmatch.models import JobMatchAnalysis
from recommender.models import SavedCareer
from resume.models import ResumeDocument
from resume.services.documents import delete_document
from roadmap.models import RoadmapProgress, SavedRoadmap


@require_GET
def google_login(request):
    if request.user.is_authenticated:
        return redirect("dashboard:index")
    try:
        url = build_google_authorize_url(request)
    except OAuthError as exc:
        messages.error(request, str(exc))
        return redirect("accounts:login")
    return redirect(url)


@require_GET
@never_cache
def google_callback(request):
    if request.GET.get("error"):
        messages.info(request, "Google sign-in was cancelled.")
        return redirect("accounts:login")
    code = request.GET.get("code", "")
    state = request.GET.get("state", "")
    try:
        info = exchange_google_code(request, code, state)
        user = get_or_create_google_user(info)
    except OAuthError as exc:
        messages.error(request, str(exc))
        return redirect("accounts:login")
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    messages.success(request, f"Signed in with Google as {user.first_name or user.username}.")
    return redirect("dashboard:index")


@require_GET
@never_cache
def verify_email(request, token):
    parsed = verify_token(token)
    if not parsed:
        messages.error(request, "This email verification link is invalid or has expired.")
        return redirect("accounts:settings" if request.user.is_authenticated else "accounts:login")
    uid, email = parsed
    user = User.objects.filter(pk=uid).first()
    if not user or user.email.strip().lower() != email:
        messages.error(request, "This verification link no longer matches the account email.")
        return redirect("accounts:settings" if request.user.is_authenticated else "accounts:login")
    mark_email_verified(user)
    messages.success(request, "Email address verified!")
    return redirect("dashboard:index" if request.user.is_authenticated else "accounts:login")


@login_required
@require_POST
@rate_limited("email-verify", "EMAIL_VERIFY_PER_HOUR", 3600, by_user=True)
@serialized_user_work
def resend_verification(request):
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    if profile.email_verified:
        messages.info(request, "Your email address is already verified.")
        return redirect("accounts:settings")
    if not request.user.email:
        messages.error(request, "No email address is configured on your account.")
        return redirect("accounts:settings")
    if send_verification_email(request, request.user):
        messages.success(request, f"Verification email sent to {request.user.email}.")
    else:
        messages.error(request, "Could not send verification email right now. Please try again later.")
    return redirect("accounts:settings")


@login_required
@require_GET
@never_cache
def account_settings(request):
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    social_accounts = list(SocialAccount.objects.filter(user=request.user))
    return render(request, "accounts/settings.html", {
        "profile": profile,
        "social_accounts": social_accounts,
        "has_usable_password": request.user.has_usable_password(),
    })


@login_required
@require_GET
@never_cache
def export_data(request):
    """Owner-scoped JSON export of all personal CareerCoach data (PDPA/GDPR)."""
    user = request.user
    profile, _ = UserProfile.objects.get_or_create(user=user)
    response_obj = UserResponse.objects.prefetch_related("skill_ratings").filter(user=user).first()

    payload = {
        "exported_at": timezone.now().isoformat(),
        "account": {
            "username": user.username,
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "date_joined": user.date_joined.isoformat(),
            "email_verified": profile.email_verified,
            "social_providers": list(SocialAccount.objects.filter(user=user).values_list("provider", flat=True)),
        },
        "profile": {
            "career_stage": profile.career_stage,
            "field_of_study": profile.field_of_study,
            "experience_level": profile.experience_level,
            "current_role": profile.current_role,
            "preferred_work_mode": profile.preferred_work_mode,
            "weekly_learning_hours": profile.weekly_learning_hours,
            "ignore_past_degree_in_matching": profile.ignore_past_degree_in_matching,
            "ai_resume_consent": profile.ai_resume_consent,
        },
        "assessments": [
            {
                "id": str(s.pk),
                "mode": s.mode,
                "status": s.status,
                "scoring_version": s.scoring_version,
                "completed_at": s.completed_at.isoformat() if s.completed_at else None,
                "result": s.result,
            }
            for s in AssessmentSession.objects.filter(user=user)
        ],
        "self_rated_skills": [
            {"skill_name": sr.skill_name, "rating": sr.rating}
            for sr in (response_obj.skill_ratings.all() if response_obj else [])
        ],
        "resumes": [
            {
                "id": str(doc.pk),
                "filename": doc.original_filename,
                "file_type": doc.file_type,
                "status": doc.status,
                "uploaded_at": doc.uploaded_at.isoformat(),
            }
            for doc in ResumeDocument.objects.filter(owner=user).defer("extracted_text")
        ],
        "saved_careers": [
            {"career": sc.career.title, "industry": sc.career.industry, "saved_at": sc.created_at.isoformat()}
            for sc in SavedCareer.objects.filter(user=user).select_related("career")
        ],
        "roadmaps": [
            {
                "career": rm.career.title,
                "revision": rm.revision,
                "is_active": rm.is_active,
                "title": rm.title,
                "created_at": rm.created_at.isoformat(),
                "progress": list(
                    RoadmapProgress.objects.filter(user=user, career=rm.career)
                    .values("step_index", "evidence_url", "notes")
                ),
            }
            for rm in SavedRoadmap.objects.filter(user=user).select_related("career")
        ],
        "job_matches": [
            {
                "id": str(jm.pk),
                "job_title": jm.job_title,
                "company_name": jm.company_name,
                "match_score": jm.match_score,
                "matched_skills": [s.get("name") for s in jm.matched_skills],
                "missing_skills": [s.get("name") for s in jm.missing_skills],
                "created_at": jm.created_at.isoformat(),
            }
            for jm in JobMatchAnalysis.objects.filter(user=user)
        ],
        "mock_interviews": [
            {
                "id": str(iv.pk),
                "role_title": iv.role_title,
                "interview_type": iv.interview_type,
                "status": iv.status,
                "summary": iv.summary,
                "created_at": iv.created_at.isoformat(),
            }
            for iv in MockInterviewSession.objects.filter(user=user)
        ],
        "chat_threads": [
            {
                "id": str(th.pk),
                "title": th.title,
                "messages": list(th.messages.values("role", "content", "created_at")),
            }
            for th in ChatThread.objects.filter(user=user).prefetch_related("messages")
        ],
    }

    body = json.dumps(payload, indent=2, default=str)
    response = HttpResponse(body, content_type="application/json")
    response["Content-Disposition"] = 'attachment; filename="CareerCoach-data-export.json"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_POST
@sensitive_post_parameters("password")
@serialized_user_work
def delete_account(request):
    """Permanently delete user account, all DB records, and stored private resume files."""
    user = request.user
    confirmation = request.POST.get("confirm_delete", "").strip()
    if confirmation != "DELETE":
        messages.error(request, 'Type "DELETE" exactly to confirm permanent account deletion.')
        return redirect("accounts:settings")

    if user.has_usable_password():
        password = request.POST.get("password", "")
        if not user.check_password(password):
            messages.error(request, "Current password is incorrect. Account was not deleted.")
            return redirect("accounts:settings")

    # Purge private resume files first using the existing safe delete helper.
    for doc in list(ResumeDocument.objects.filter(owner=user).defer("extracted_text")):
        delete_document(doc)

    with transaction.atomic():
        user_pk = user.pk
        logout(request)
        User.objects.filter(pk=user_pk).delete()

    messages.info(request, "Your account and all associated data have been permanently deleted.")
    return redirect("landing")
