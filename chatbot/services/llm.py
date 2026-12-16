"""Thin LLM provider abstraction (currently Groq) for chat and streaming."""
from __future__ import annotations

from django.conf import settings


class LLMUnavailable(Exception):
    pass


def _api_key() -> str:
    return getattr(settings, "GROQ_API_KEY", "").strip()


def is_configured() -> bool:
    return bool(_api_key())


def complete_chat(messages: list[dict], *, max_tokens: int = 600, temperature: float = 0.7) -> tuple[str, dict]:
    from careercoach.security import consume_global_ai_budget

    api_key = _api_key()
    if not api_key:
        raise LLMUnavailable("Provider not configured")
    if not consume_global_ai_budget():
        raise LLMUnavailable("Global daily AI budget reached")
    from groq import Groq

    with Groq(api_key=api_key, timeout=settings.GROQ_TIMEOUT_SECONDS, max_retries=0) as client:
        completion = client.chat.completions.create(
            model=settings.GROQ_MODEL,
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
        )
    content = completion.choices[0].message.content
    if not isinstance(content, str):
        raise ValueError("Invalid AI reply")
    reply = content.strip()
    if not reply or len(reply) > 12000:
        raise ValueError("Invalid AI reply")
    usage_obj = getattr(completion, "usage", None)
    usage = {
        "model": settings.GROQ_MODEL,
        "prompt_tokens": getattr(usage_obj, "prompt_tokens", None),
        "completion_tokens": getattr(usage_obj, "completion_tokens", None),
    }
    return reply, usage


def stream_chat(messages: list[dict], *, max_tokens: int = 750, temperature: float = 0.7):
    """Yield text deltas as strings from Groq streaming completion."""
    from careercoach.security import consume_global_ai_budget

    api_key = _api_key()
    if not api_key:
        raise LLMUnavailable("Provider not configured")
    if not consume_global_ai_budget():
        raise LLMUnavailable("Global daily AI budget reached")
    from groq import Groq

    total_chars = 0
    with Groq(api_key=api_key, timeout=settings.GROQ_TIMEOUT_SECONDS, max_retries=0) as client:
        stream = client.chat.completions.create(
            model=settings.GROQ_MODEL,
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
            stream=True,
        )
        for chunk in stream:
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            text = getattr(delta, "content", None)
            if isinstance(text, str) and text:
                total_chars += len(text)
                if total_chars > 12000:
                    raise ValueError("AI reply exceeded maximum length")
                yield text
