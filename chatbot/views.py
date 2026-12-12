import json
import logging

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from careercoach.security import WorkInProgress, rate_limited, serialized_user_work, user_work_lock
from chatbot.models import ChatMessage, ChatThread
from chatbot.services.context import build_system_prompt
from chatbot.services.llm import LLMUnavailable, complete_chat, is_configured, stream_chat
from recommender.models import Career

logger = logging.getLogger(__name__)

_SESSION_KEY = "chatbot_history"
_MAX_HISTORY = 20   # 10 exchanges (user + assistant pairs)
_MAX_MSG_LEN = 1000
_MAX_THREADS = 50


def _build_system_prompt(user, *, career=None) -> str:
    return build_system_prompt(user, career=career)


def _parse_message_body(request):
    if request.content_type != "application/json":
        return None, JsonResponse({"error": "Expected application/json."}, status=415)
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict) or not isinstance(body.get("message"), str):
            raise ValueError
        user_message = body["message"].strip()
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, JsonResponse({"error": "Invalid request body."}, status=400)

    if not user_message:
        return None, JsonResponse({"error": "Message cannot be empty."}, status=400)
    if len(user_message) > _MAX_MSG_LEN:
        return None, JsonResponse({"error": f"Message too long (max {_MAX_MSG_LEN} characters)."}, status=400)
    return user_message, None


def _auto_title(text: str) -> str:
    cleaned = " ".join(text.split())
    return (cleaned[:57] + "…") if len(cleaned) > 60 else (cleaned or "New conversation")


def _get_or_create_default_thread(user) -> ChatThread:
    thread = ChatThread.objects.filter(user=user, is_archived=False).first()
    if thread:
        return thread
    return ChatThread.objects.create(user=user, title="Career coaching")


def _thread_history(thread: ChatThread) -> list[dict]:
    recent = list(thread.messages.order_by("-created_at", "-pk")[:_MAX_HISTORY])
    recent.reverse()
    return [{"role": m.role, "content": m.content} for m in recent]


@login_required
@require_GET
def chat_page(request, thread_id=None):
    threads = list(
        ChatThread.objects.filter(user=request.user, is_archived=False)
        .select_related("career")[:30]
    )
    active_thread = None
    focused_career = None
    prefill_prompt = request.GET.get("prompt", "").strip()[:300]

    if thread_id is not None:
        active_thread = get_object_or_404(
            ChatThread.objects.select_related("career"),
            pk=thread_id,
            user=request.user,
            is_archived=False,
        )
    else:
        career_param = request.GET.get("career", "").strip()
        if career_param.isdigit():
            focused_career = Career.objects.filter(pk=int(career_param)).first()
            if focused_career:
                existing = ChatThread.objects.filter(
                    user=request.user, career=focused_career, is_archived=False
                ).first()
                if existing:
                    active_thread = existing
        if active_thread is None and focused_career is None and threads:
            active_thread = threads[0]

    if active_thread is not None:
        history = [
            {"role": m.role, "content": m.content}
            for m in active_thread.messages.all()
        ]
    else:
        # Preserve legacy session history display when no DB thread exists yet.
        history = request.session.get(_SESSION_KEY, [])

    return render(request, "chatbot/chat.html", {
        "threads": threads,
        "active_thread": active_thread,
        "focused_career": focused_career or (active_thread.career if active_thread else None),
        "history": history,
        "prefill_prompt": prefill_prompt,
    })


@login_required
@require_POST
@serialized_user_work
def create_thread(request):
    if ChatThread.objects.filter(user=request.user, is_archived=False).count() >= _MAX_THREADS:
        return JsonResponse({"error": "Maximum active conversations reached. Delete an older chat first."}, status=409)
    career = None
    raw_career = request.POST.get("career_id", "").strip()
    if raw_career.isdigit():
        career = Career.objects.filter(pk=int(raw_career)).first()
    title = f"{career.title} coaching"[:120] if career else "New conversation"
    thread = ChatThread.objects.create(user=request.user, title=title, career=career)
    if request.headers.get("Accept") == "application/json":
        return JsonResponse({"id": str(thread.pk), "title": thread.title})
    return redirect("chatbot:thread", thread_id=thread.pk)


@login_required
@require_POST
@serialized_user_work
def delete_thread(request, thread_id):
    thread = get_object_or_404(ChatThread, pk=thread_id, user=request.user)
    thread.delete()
    if request.headers.get("Accept") == "application/json":
        return JsonResponse({"ok": True})
    return redirect("chatbot:chat")


@login_required
@require_POST
@rate_limited("chat-minute", "CHAT_REQUESTS_PER_MINUTE", 60, by_user=True)
@rate_limited("chat-day", "CHAT_REQUESTS_PER_DAY", 86400, by_user=True)
def stream_message(request, thread_id):
    thread = get_object_or_404(
        ChatThread.objects.select_related("career"),
        pk=thread_id,
        user=request.user,
        is_archived=False,
    )
    user_message, err_resp = _parse_message_body(request)
    if err_resp is not None:
        return err_resp

    if not is_configured():
        return JsonResponse({
            "error": "The AI assistant is temporarily unavailable. Please try again later."
        }, status=503)

    lock_cm = user_work_lock(request.user)
    try:
        lock_cm.__enter__()
    except WorkInProgress:
        return JsonResponse({"error": "Another request is being processed. Please try again."}, status=409)

    try:
        system_prompt = _build_system_prompt(request.user, career=thread.career)
        history = _thread_history(thread)
        messages_payload = (
            [{"role": "system", "content": system_prompt}]
            + history
            + [{"role": "user", "content": user_message}]
        )
    except Exception as exc:
        lock_cm.__exit__(None, None, None)
        logger.warning("Chat context build failed (%s)", type(exc).__name__)
        return JsonResponse({"error": "The AI service could not respond. Please try again later."}, status=502)

    def event_stream():
        chunks: list[str] = []
        try:
            for delta in stream_chat(messages_payload):
                chunks.append(delta)
                yield f"data: {json.dumps({'delta': delta})}\n\n"
            reply = "".join(chunks).strip()
            if not reply or len(reply) > 12000:
                raise ValueError("Invalid AI reply")
            new_title = thread.title
            with transaction.atomic():
                is_first = not thread.messages.exists()
                ChatMessage.objects.create(thread=thread, role=ChatMessage.Role.USER, content=user_message)
                ChatMessage.objects.create(
                    thread=thread,
                    role=ChatMessage.Role.ASSISTANT,
                    content=reply,
                    model_name=settings.GROQ_MODEL,
                )
                if is_first and thread.title in ("New conversation", "Career coaching"):
                    new_title = _auto_title(user_message)
                ChatThread.objects.filter(pk=thread.pk).update(title=new_title, updated_at=timezone.now())
            yield f"data: {json.dumps({'done': True, 'title': new_title})}\n\n"
        except (LLMUnavailable, Exception) as exc:
            logger.warning("Chat stream failed (%s)", type(exc).__name__)
            yield f"data: {json.dumps({'error': 'The AI service could not respond. Please try again later.'})}\n\n"
        finally:
            lock_cm.__exit__(None, None, None)

    response = StreamingHttpResponse(event_stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache, private"
    response["X-Accel-Buffering"] = "no"
    return response


@login_required
@require_POST
@rate_limited("chat-minute", "CHAT_REQUESTS_PER_MINUTE", 60, by_user=True)
@rate_limited("chat-day", "CHAT_REQUESTS_PER_DAY", 86400, by_user=True)
@serialized_user_work
def send_message(request):
    user_message, err_resp = _parse_message_body(request)
    if err_resp is not None:
        return err_resp

    if not is_configured():
        return JsonResponse({
            "error": "The AI assistant is temporarily unavailable. Please try again later."
        }, status=503)

    history = request.session.get(_SESSION_KEY, [])
    try:
        system_prompt = _build_system_prompt(request.user)
        messages_payload = (
            [{"role": "system", "content": system_prompt}]
            + history
            + [{"role": "user", "content": user_message}]
        )
        reply, usage = complete_chat(messages_payload)
    except Exception as e:
        logger.warning("Chat service request failed (%s)", type(e).__name__)
        return JsonResponse({"error": "The AI service could not respond. Please try again later."}, status=502)

    # Persist to DB thread and mirror session history for backward compatibility.
    with transaction.atomic():
        thread = _get_or_create_default_thread(request.user)
        is_first = not thread.messages.exists()
        ChatMessage.objects.create(thread=thread, role=ChatMessage.Role.USER, content=user_message)
        ChatMessage.objects.create(
            thread=thread,
            role=ChatMessage.Role.ASSISTANT,
            content=reply,
            model_name=usage.get("model", ""),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
        )
        new_title = _auto_title(user_message) if (is_first and thread.title == "Career coaching") else thread.title
        ChatThread.objects.filter(pk=thread.pk).update(title=new_title, updated_at=timezone.now())

    history.append({"role": "user", "content": user_message})
    history.append({"role": "assistant", "content": reply})
    if len(history) > _MAX_HISTORY:
        history = history[-_MAX_HISTORY:]
    request.session[_SESSION_KEY] = history

    return JsonResponse({"reply": reply})


@login_required
@require_POST
@serialized_user_work
def clear_chat(request):
    request.session.pop(_SESSION_KEY, None)
    return JsonResponse({"ok": True})
