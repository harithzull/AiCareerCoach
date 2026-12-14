"""Optional Cloudflare Turnstile verification hook (inactive when unconfigured)."""
from __future__ import annotations

import logging
from django.conf import settings

logger = logging.getLogger(__name__)
VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def turnstile_enabled() -> bool:
    return bool(
        getattr(settings, "TURNSTILE_SITE_KEY", "").strip()
        and getattr(settings, "TURNSTILE_SECRET_KEY", "").strip()
    )


def verify_turnstile(request) -> bool:
    if not turnstile_enabled():
        return True
    token = request.POST.get("cf-turnstile-response", "").strip()
    if not token:
        return False
    import httpx
    try:
        with httpx.Client(timeout=8.0) as client:
            resp = client.post(
                VERIFY_URL,
                data={
                    "secret": settings.TURNSTILE_SECRET_KEY,
                    "response": token,
                    "remoteip": request.META.get("REMOTE_ADDR", ""),
                },
            )
            resp.raise_for_status()
            return bool(resp.json().get("success"))
    except Exception as exc:
        logger.warning("Turnstile verification error (%s)", type(exc).__name__)
        return False
