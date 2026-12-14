"""Role- & resume-specific Mock Interview generator and structured rubric evaluator."""
from __future__ import annotations

import json
import logging
import re

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.models import UserProfile
from interviews.models import InterviewQuestion, MockInterviewSession
from recommender.models import CareerSkill
from resume.services.evidence import active_resume_evidence

logger = logging.getLogger(__name__)

MAX_SESSIONS_PER_USER = 50
MAX_ANSWER_CHARS = 3000

_STAR_CUES = {
    "situation": re.compile(r"\b(?:when|during|at my|in my|project|team|course|company|role|situation|context)\b", re.IGNORECASE),
    "action": re.compile(r"\b(?:i\s+(?:built|created|led|designed|analyzed|analysed|implemented|organized|solved|debugged|automated|coordinated|proposed|developed|wrote|tested))\b", re.IGNORECASE),
    "result": re.compile(r"\b(?:result|outcome|reduced|increased|improved|saved|achieved|delivered|launched|learned|%|percent|\d+)\b", re.IGNORECASE),
}


class InterviewLimitError(Exception):
    pass


def _role_skills(career, job_match) -> list[str]:
    skills: list[str] = []
    if job_match:
        for item in (job_match.extracted_skills or [])[:10]:
            if isinstance(item, dict) and item.get("name"):
                skills.append(item["name"])
    if not skills and career:
        skills = list(
            CareerSkill.objects.filter(career=career)
            .select_related("skill")
            .order_by("-importance", "skill__name")
            .values_list("skill__name", flat=True)[:8]
        )
    return skills


def _fallback_questions(role_title: str, interview_type: str, difficulty: str, count: int, skills: list[str]) -> list[dict]:
    s1 = skills[0] if len(skills) > 0 else "core domain tools"
    s2 = skills[1] if len(skills) > 1 else "problem solving"
    s3 = skills[2] if len(skills) > 2 else "team collaboration"

    behavioral_pool = [
        {
            "category": "behavioral",
            "skill_focus": "Transferable motivation" if difficulty == "transition" else "Ownership & motivation",
            "prompt": (
                f"Walk me through why you are targeting a {role_title} role right now, and give a specific example of a past project or responsibility that prepared you for it."
                if difficulty == "transition"
                else f"Tell me about a challenging project or assignment relevant to {role_title}. What was your exact role, what obstacles came up, and what was the outcome?"
            ),
            "hint": "Use STAR: Situation, Task, your specific Actions (say 'I', not just 'we'), and measurable Result.",
        },
        {
            "category": "behavioral",
            "skill_focus": s3,
            "prompt": f"Describe a time you had to learn an unfamiliar tool or process quickly under a deadline. How did you break it down and verify your work?",
            "hint": "Highlight your learning strategy, concrete steps taken, and how you checked quality.",
        },
        {
            "category": "situational",
            "skill_focus": "Stakeholder communication",
            "prompt": f"Imagine you are working as a {role_title} and a teammate or stakeholder disagrees with your approach. How would you handle the conversation and move forward?",
            "hint": "Show structured listening, evidence-based reasoning, and focus on the shared goal.",
        },
    ]

    technical_pool = [
        {
            "category": "technical",
            "skill_focus": s1,
            "prompt": f"In a {role_title} role, how have you applied (or how would you apply) {s1} to solve a practical problem? Walk through your steps and one trade-off you would watch for.",
            "hint": "Explain the problem clearly, outline your step-by-step method, and mention edge cases or trade-offs.",
        },
        {
            "category": "technical",
            "skill_focus": s2,
            "prompt": f"Suppose something breaks or produces unexpected output while working with {s2} on a {role_title} task. How do you systematically diagnose and fix it?",
            "hint": "Describe how you reproduce the issue, isolate variables, test a fix, and prevent regressions.",
        },
        {
            "category": "technical",
            "skill_focus": s3,
            "prompt": f"How would you design or structure a small end-to-end deliverable for {role_title} using {s1} and {s2} so another team member could easily review and maintain it?",
            "hint": "Cover clarity, documentation, testing/validation, and realistic scope.",
        },
    ]

    if interview_type == MockInterviewSession.InterviewType.BEHAVIORAL:
        pool = behavioral_pool + technical_pool
    elif interview_type == MockInterviewSession.InterviewType.TECHNICAL:
        pool = technical_pool + behavioral_pool
    else:
        pool = [
            behavioral_pool[0],
            technical_pool[0],
            behavioral_pool[1],
            technical_pool[1],
            behavioral_pool[2],
        ]
    return pool[:count]


def _call_groq_questions(user, *, role_title, interview_type, difficulty, count, skills, resume_lines) -> list[dict] | None:
    from careercoach.security import consume_global_ai_budget

    api_key = getattr(settings, "GROQ_API_KEY", "").strip()
    if not api_key or not consume_global_ai_budget():
        return None
    prompt = "\n".join([
        f"You are an experienced hiring manager conducting a realistic mock interview for: {role_title}.",
        f"Interview type: {interview_type}. Candidate level: {difficulty}.",
        f"Key role skills to probe: {', '.join(skills) or 'General role fundamentals'}.",
        *(["Candidate confirmed background (use to personalize questions without inventing facts):", *resume_lines] if resume_lines else []),
        f"Generate EXACTLY {count} interview questions.",
        "Return ONLY valid JSON: {\"questions\": [{\"category\": \"behavioral|technical|situational\", \"skill_focus\": \"...\", \"prompt\": \"...\", \"hint\": \"...\"}]}",
    ])
    try:
        from groq import Groq
        with Groq(api_key=api_key, timeout=settings.GROQ_TIMEOUT_SECONDS, max_retries=0) as client:
            completion = client.chat.completions.create(
                model=settings.GROQ_MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=1100,
                temperature=0.6,
            )
        raw = completion.choices[0].message.content.strip()
        if raw.startswith("```"):
            raw = raw.split("```", 2)[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.rsplit("```", 1)[0].strip()
        data = json.loads(raw)
        items = data.get("questions") if isinstance(data, dict) else None
        if not isinstance(items, list) or len(items) != count:
            raise ValueError("Invalid question count")
        valid_cats = {"behavioral", "technical", "situational"}
        parsed = []
        for q in items:
            if not isinstance(q, dict) or not isinstance(q.get("prompt"), str) or not q["prompt"].strip():
                raise ValueError("Invalid question item")
            cat = q.get("category", "behavioral")
            if cat not in valid_cats:
                cat = "behavioral"
            parsed.append({
                "category": cat,
                "skill_focus": str(q.get("skill_focus", ""))[:120],
                "prompt": q["prompt"].strip()[:1000],
                "hint": str(q.get("hint", ""))[:300],
            })
        return parsed
    except Exception as exc:
        logger.warning("Groq interview question generation failed (%s)", type(exc).__name__)
        return None


def create_interview_session(
    user,
    *,
    role_title: str,
    interview_type: str,
    difficulty: str,
    question_count: int = 3,
    career=None,
    job_match=None,
) -> MockInterviewSession:
    if MockInterviewSession.objects.filter(user=user).count() >= MAX_SESSIONS_PER_USER:
        raise InterviewLimitError(f"Delete an older mock interview session before starting another (maximum {MAX_SESSIONS_PER_USER}).")

    count = 5 if question_count == 5 else 3
    skills = _role_skills(career, job_match)
    profile = UserProfile.objects.filter(user=user).first()
    resume_lines: list[str] = []
    if profile and profile.ai_resume_consent:
        ev = active_resume_evidence(user)
        if ev and ev.has_confirmed_evidence:
            resume_lines = ev.ai_summary_lines()

    ai_qs = _call_groq_questions(
        user,
        role_title=role_title,
        interview_type=interview_type,
        difficulty=difficulty,
        count=count,
        skills=skills,
        resume_lines=resume_lines,
    )
    if ai_qs:
        source = MockInterviewSession.Source.LLM
        questions = ai_qs
    else:
        source = MockInterviewSession.Source.FALLBACK
        questions = _fallback_questions(role_title, interview_type, difficulty, count, skills)

    with transaction.atomic():
        session = MockInterviewSession.objects.create(
            user=user,
            career=career,
            job_match=job_match,
            role_title=role_title[:160],
            interview_type=interview_type,
            difficulty=difficulty,
            question_count=count,
            generation_source=source,
        )
        InterviewQuestion.objects.bulk_create([
            InterviewQuestion(
                session=session,
                position=idx,
                category=q["category"],
                skill_focus=q["skill_focus"],
                prompt=q["prompt"],
                hint=q["hint"],
            )
            for idx, q in enumerate(questions)
        ])
    return session


def _fallback_rubric(question: InterviewQuestion, answer: str) -> dict:
    words = answer.split()
    word_count = len(words)
    has_sit = bool(_STAR_CUES["situation"].search(answer))
    has_act = bool(_STAR_CUES["action"].search(answer))
    has_res = bool(_STAR_CUES["result"].search(answer))
    mentions_focus = bool(question.skill_focus and question.skill_focus.lower() in answer.lower())

    clarity = 2 + (1 if word_count >= 35 else 0) + (1 if has_sit else 0) + (1 if word_count >= 75 and has_act else 0)
    relevance = 2 + (1 if word_count >= 25 else 0) + (1 if mentions_focus else 0) + (1 if has_act else 0)
    depth = 1 + (1 if word_count >= 40 else 0) + (1 if word_count >= 90 else 0) + (1 if has_act else 0) + (1 if mentions_focus else 0)
    impact = 1 + (2 if has_res else 0) + (1 if has_act and word_count >= 60 else 0)

    clarity = max(1, min(5, clarity))
    relevance = max(1, min(5, relevance))
    depth = max(1, min(5, depth))
    impact = max(1, min(5, impact))
    avg = round((clarity + relevance + depth + impact) / 4, 1)

    strengths = []
    improvements = []
    if has_act:
        strengths.append("Uses concrete first-person action language showing personal ownership.")
    else:
        improvements.append("Clarify what *you* specifically did using concrete action verbs ('I built / analyzed / led').")
    if has_res:
        strengths.append("Includes an outcome or measurable impact cue.")
    else:
        improvements.append("End with the concrete result or lesson learned (time saved, bug fixed, metric improved, or deliverable shipped).")
    if word_count < 45:
        improvements.append("Answer is quite brief — aim for ~80–150 words (roughly 60–90 seconds spoken) with specific context.")
    else:
        strengths.append("Good response length with room for context and detail.")
    if question.skill_focus and not mentions_focus:
        improvements.append(f"Tie your explanation more directly to '{question.skill_focus}'.")

    return {
        "clarity": clarity,
        "relevance": relevance,
        "depth": depth,
        "impact": impact,
        "average": avg,
        "strengths": strengths or ["Directly attempted the prompt."],
        "improvements": improvements or ["Practice delivering this answer aloud in under 90 seconds."],
        "suggested_outline": (
            "1) Context (1–2 sentences) → 2) Your exact approach & tools used → 3) Key trade-off or challenge → 4) Concrete outcome."
        ),
        "note": "Rule-based rubric evaluation (heuristic structure & specificity check).",
    }


def _call_groq_rubric(session: MockInterviewSession, question: InterviewQuestion, answer: str) -> dict | None:
    from careercoach.security import consume_global_ai_budget

    api_key = getattr(settings, "GROQ_API_KEY", "").strip()
    if not api_key or not consume_global_ai_budget():
        return None
    prompt = "\n".join([
        f"You are an honest, constructive interview coach evaluating a mock interview answer for {session.role_title} ({session.difficulty}).",
        f"Question ({question.category}, focus: {question.skill_focus}): {question.prompt}",
        f"Candidate answer: {answer}",
        "Score each rubric dimension from 1 to 5 (integers): clarity, relevance, depth, impact.",
        "Do NOT invent fake achievements for the candidate. Keep feedback concise, specific, and practical.",
        'Return ONLY valid JSON: {"clarity": 1-5, "relevance": 1-5, "depth": 1-5, "impact": 1-5, "strengths": ["..."], "improvements": ["..."], "suggested_outline": "..."}',
    ])
    try:
        from groq import Groq
        with Groq(api_key=api_key, timeout=settings.GROQ_TIMEOUT_SECONDS, max_retries=0) as client:
            completion = client.chat.completions.create(
                model=settings.GROQ_MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=700,
                temperature=0.3,
            )
        raw = completion.choices[0].message.content.strip()
        if raw.startswith("```"):
            raw = raw.split("```", 2)[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.rsplit("```", 1)[0].strip()
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Invalid rubric")
        scores = {}
        for dim in ("clarity", "relevance", "depth", "impact"):
            val = data.get(dim)
            if isinstance(val, bool) or not isinstance(val, int) or not (1 <= val <= 5):
                raise ValueError("Invalid rubric score")
            scores[dim] = val
        avg = round(sum(scores.values()) / 4, 1)
        return {
            **scores,
            "average": avg,
            "strengths": [str(s)[:240] for s in (data.get("strengths") or [])[:4] if isinstance(s, str)],
            "improvements": [str(s)[:240] for s in (data.get("improvements") or [])[:4] if isinstance(s, str)],
            "suggested_outline": str(data.get("suggested_outline", ""))[:600],
            "note": "AI rubric evaluation — practice aloud and verify all details match your real experience.",
        }
    except Exception as exc:
        logger.warning("Groq interview evaluation failed (%s)", type(exc).__name__)
        return None


def evaluate_answer(session: MockInterviewSession, question: InterviewQuestion, answer_text: str) -> InterviewQuestion:
    cleaned = (answer_text or "").strip()[:MAX_ANSWER_CHARS]
    if len(cleaned) < 20:
        raise ValueError("Write at least 20 characters so we can evaluate your response.")

    ai_rubric = _call_groq_rubric(session, question, cleaned)
    if ai_rubric:
        source = "llm"
        rubric = ai_rubric
    else:
        source = "fallback"
        rubric = _fallback_rubric(question, cleaned)

    with transaction.atomic():
        question.answer_text = cleaned
        question.answered_at = timezone.now()
        question.evaluation_source = source
        question.rubric = rubric
        question.save(update_fields=["answer_text", "answered_at", "evaluation_source", "rubric"])

        all_qs = list(session.questions.all())
        if all(q.answered_at is not None for q in all_qs):
            dims = ("clarity", "relevance", "depth", "impact")
            avg_dims = {
                dim: round(sum(q.rubric.get(dim, 0) for q in all_qs) / len(all_qs), 1)
                for dim in dims
            }
            overall = round(sum(avg_dims.values()) / 4, 1)
            session.status = MockInterviewSession.Status.COMPLETED
            session.completed_at = timezone.now()
            session.summary = {
                "overall": overall,
                "dimensions": avg_dims,
                "answered_count": len(all_qs),
            }
            session.save(update_fields=["status", "completed_at", "summary"])

    return question
