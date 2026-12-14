"""Standards-compliant Google OAuth 2.0 + PKCE (S256) flow using httpx."""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import SocialAccount, UserProfile

logger = logging.getLogger(__name__)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

_STATE_KEY = "google_oauth_state"
_VERIFIER_KEY = "google_oauth_verifier"


class OAuthError(Exception):
    pass


def google_oauth_enabled() -> bool:
    return bool(
        getattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "").strip()
        and getattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
    )


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def build_google_authorize_url(request) -> str:
    if not google_oauth_enabled():
        raise OAuthError("Google Sign-In is not configured.")
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    request.session[_STATE_KEY] = state
    request.session[_VERIFIER_KEY] = verifier
    redirect_uri = request.build_absolute_uri(reverse("accounts:google_callback"))
    params = {
        "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "code_challenge": _pkce_challenge(verifier),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def exchange_google_code(request, code: str, returned_state: str) -> dict:
    if not google_oauth_enabled():
        raise OAuthError("Google Sign-In is not configured.")
    expected_state = request.session.pop(_STATE_KEY, "")
    verifier = request.session.pop(_VERIFIER_KEY, "")
    if not expected_state or not returned_state or not hmac.compare_digest(expected_state, returned_state):
        raise OAuthError("Invalid OAuth state. Please try signing in again.")
    if not code or not verifier:
        raise OAuthError("Missing authorization code.")

    redirect_uri = request.build_absolute_uri(reverse("accounts:google_callback"))
    import httpx

    try:
        with httpx.Client(timeout=15.0) as client:
            token_resp = client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
                    "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
                    "code": code,
                    "code_verifier": verifier,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                },
            )
            token_resp.raise_for_status()
            access_token = token_resp.json().get("access_token", "")
            if not access_token:
                raise OAuthError("Missing access token from Google.")
            info_resp = client.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            info_resp.raise_for_status()
            info = info_resp.json()
    except OAuthError:
        raise
    except Exception as exc:
        logger.warning("Google OAuth exchange failed (%s)", type(exc).__name__)
        raise OAuthError("Could not verify your Google sign-in. Please try again.") from exc

    sub = str(info.get("sub") or "").strip()
    email = str(info.get("email") or "").strip().lower()
    if not sub or not email or info.get("email_verified") is not True:
        raise OAuthError("Google account must have a verified email address.")

    return {
        "sub": sub,
        "email": email,
        "first_name": str(info.get("given_name") or "")[:150],
        "last_name": str(info.get("family_name") or "")[:150],
    }


def _unique_username_from_email(email: str) -> str:
    local = re.sub(r"[^a-zA-Z0-9._-]", "", email.split("@", 1)[0])[:24] or "user"
    candidate = local
    suffix = 1
    while User.objects.filter(username__iexact=candidate).exists():
        candidate = f"{local[:20]}_{suffix}"
        suffix += 1
    return candidate


@transaction.atomic
def get_or_create_google_user(info: dict) -> User:
    sub = info["sub"]
    email = info["email"]

    existing_social = (
        SocialAccount.objects
        .select_related("user")
        .filter(provider=SocialAccount.Provider.GOOGLE, provider_sub=sub)
        .first()
    )
    if existing_social:
        user = existing_social.user
        if existing_social.email != email:
            existing_social.email = email
            existing_social.save(update_fields=["email"])
        profile, _ = UserProfile.objects.get_or_create(user=user)
        if not profile.email_verified:
            profile.email_verified = True
            profile.email_verified_at = timezone.now()
            profile.save(update_fields=["email_verified", "email_verified_at"])
        return user

    # Link only if an existing user already has this verified email.
    matched_user = User.objects.filter(email__iexact=email).first()
    if matched_user:
        profile, _ = UserProfile.objects.get_or_create(user=matched_user)
        if not profile.email_verified:
            raise OAuthError(
                "An unverified account with this email already exists. Sign in with your password and verify your email first."
            )
        SocialAccount.objects.create(
            user=matched_user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_sub=sub,
            email=email,
        )
        return matched_user

    user = User(
        username=_unique_username_from_email(email),
        email=email,
        first_name=info.get("first_name", ""),
        last_name=info.get("last_name", ""),
    )
    user.set_unusable_password()
    user.save()
    UserProfile.objects.create(
        user=user,
        email_verified=True,
        email_verified_at=timezone.now(),
    )
    SocialAccount.objects.create(
        user=user,
        provider=SocialAccount.Provider.GOOGLE,
        provider_sub=sub,
        email=email,
    )
    return user
