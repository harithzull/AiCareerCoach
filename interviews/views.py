from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from accounts.models import UserProfile
from careercoach.security import rate_limited, serialized_user_work
from interviews.forms import StartInterviewForm
from interviews.models import InterviewQuestion, MockInterviewSession
from interviews.services.coach import InterviewLimitError, create_interview_session, evaluate_answer
from jobmatch.models import JobMatchAnalysis
from recommender.models import Career


@login_required
@require_GET
def index(request):
    page = Paginator(
        MockInterviewSession.objects.filter(user=request.user).select_related("career", "job_match"),
        12,
    ).get_page(request.GET.get("page"))
    return render(request, "interviews/list.html", {"page": page})


@login_required
@require_http_methods(["GET", "POST"])
@rate_limited("interview-start", "INTERVIEW_SESSIONS_PER_DAY", 86400, by_user=True)
@serialized_user_work
def create(request):
    if request.method == "POST":
        form = StartInterviewForm(request.user, request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                session = create_interview_session(
                    request.user,
                    role_title=cd["role_title"],
                    interview_type=cd["interview_type"],
                    difficulty=cd["difficulty"],
                    question_count=cd["question_count"],
                    career=cd.get("career"),
                    job_match=cd.get("job_match"),
                )
            except InterviewLimitError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, f"Mock interview ready for {session.role_title}.")
                return redirect("interviews:session", pk=session.pk)
    else:
        initial = {}
        profile = UserProfile.objects.filter(user=request.user).first()
        if profile:
            if profile.career_stage == "career_changer":
                initial["difficulty"] = MockInterviewSession.Difficulty.TRANSITION
            elif profile.career_stage == "mid_career":
                initial["difficulty"] = MockInterviewSession.Difficulty.MID

        jm_id = request.GET.get("job_match", "").strip()
        if jm_id:
            jm = JobMatchAnalysis.objects.filter(pk=jm_id, user=request.user).first()
            if jm:
                initial["job_match"] = jm.pk
                initial["role_title"] = jm.job_title

        career_id = request.GET.get("career", "").strip()
        if career_id.isdigit():
            career = Career.objects.filter(pk=int(career_id)).first()
            if career:
                initial["career"] = career.pk
                initial.setdefault("role_title", career.title)

        form = StartInterviewForm(request.user, initial=initial)

    return render(request, "interviews/create.html", {"form": form})


@login_required
@require_GET
def session_detail(request, pk):
    session = get_object_or_404(
        MockInterviewSession.objects.select_related("career", "job_match").prefetch_related("questions"),
        pk=pk,
        user=request.user,
    )
    questions = list(session.questions.all())
    answered_count = sum(1 for q in questions if q.is_answered)
    next_question = next((q for q in questions if not q.is_answered), None)
    return render(request, "interviews/session.html", {
        "session": session,
        "questions": questions,
        "answered_count": answered_count,
        "next_question": next_question,
    })


@login_required
@require_POST
@rate_limited("interview-eval", "INTERVIEW_EVALS_PER_MINUTE", 60, by_user=True)
@serialized_user_work
def submit_answer(request, pk, position):
    session = get_object_or_404(MockInterviewSession, pk=pk, user=request.user)
    if session.status == MockInterviewSession.Status.COMPLETED:
        messages.info(request, "This interview session is already completed.")
        return redirect("interviews:session", pk=session.pk)

    question = get_object_or_404(InterviewQuestion, session=session, position=position)
    if question.is_answered:
        messages.info(request, "That question has already been evaluated.")
        return redirect("interviews:session", pk=session.pk)

    answer_text = request.POST.get("answer_text", "")
    try:
        evaluate_answer(session, question, answer_text)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Question {position + 1} evaluated!")
    return redirect("interviews:session", pk=session.pk)


@login_required
@require_POST
@serialized_user_work
def delete(request, pk):
    session = get_object_or_404(MockInterviewSession, pk=pk, user=request.user)
    session.delete()
    messages.info(request, "Deleted mock interview session.")
    return redirect("interviews:index")
