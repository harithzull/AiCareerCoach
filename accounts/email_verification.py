"""Signed email verification tokens & delivery helper."""
from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import send_mail
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.urls import reverse
from django.utils import timezone

from accounts.models import UserProfile

logger = logging.getLogger(__name__)

_SALT = "careercoach.email-verify.v1"
_MAX_AGE_SECONDS = 48 * 3600


def make_verification_token(user) -> str:
    signer = TimestampSigner(salt=_SALT)
    return signer.sign(f"{user.pk}:{user.email.strip().lower()}")


def verify_token(token: str) -> tuple[int, str] | None:
    signer = TimestampSigner(salt=_SALT)
    try:
        raw = signer.unsign(token, max_age=_MAX_AGE_SECONDS)
        uid_str, email = raw.split(":", 1)
        return int(uid_str), email
    except (BadSignature, SignatureExpired, ValueError):
        return None


def send_verification_email(request, user) -> bool:
    if not user.email:
        return False
    token = make_verification_token(user)
    verify_url = request.build_absolute_uri(reverse("accounts:verify_email", args=[token]))
    subject = "Verify your CareerCoach email address"
    body = (
        f"Hi {user.first_name or user.username},\n\n"
        f"Please verify your email address for CareerCoach by opening the link below (valid for 48 hours):\n\n"
        f"{verify_url}\n\n"
        "If you did not create this account, you can safely ignore this email.\n"
    )
    try:
        send_mail(
            subject,
            body,
            getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@careercoach.local"),
            [user.email],
            fail_silently=False,
        )
        return True
    except Exception as exc:
        logger.warning("Failed to send verification email (%s)", type(exc).__name__)
        return False


def mark_email_verified(user) -> None:
    profile, _ = UserProfile.objects.get_or_create(user=user)
    if not profile.email_verified:
        profile.email_verified = True
        profile.email_verified_at = timezone.now()
        profile.save(update_fields=["email_verified", "email_verified_at"])
