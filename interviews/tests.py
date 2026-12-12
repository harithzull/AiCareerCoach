import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse

from careercoach.test_utils import UserDataTestCase
from interviews.models import MockInterviewSession


class MockInterviewTests(UserDataTestCase):
    def test_full_offline_interview_lifecycle_and_isolation(self):
        resp = self.client.post(
            reverse("interviews:create"),
            {
                "role_title": "Data Analyst",
                "interview_type": "mixed",
                "difficulty": "transition",
                "question_count": 3,
                "career": self.career.pk,
            },
        )
        self.assertEqual(resp.status_code, 302)
        session = MockInterviewSession.objects.get(user=self.user)
        self.assertEqual(session.questions.count(), 3)
        self.assertEqual(session.status, MockInterviewSession.Status.IN_PROGRESS)

        # Two-user isolation
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("interviews:session", args=[session.pk])).status_code, 404)
        self.assertEqual(
            self.client.post(
                reverse("interviews:submit_answer", args=[session.pk, 0]),
                {"answer_text": "This is a detailed answer that should be blocked for another user."},
            ).status_code,
            404,
        )

        # Owner answers all 3 questions -> completes session and computes summary
        self.client.force_login(self.user)
        sample_answer = (
            "During my operations role, I built a Python and SQL reporting script to clean weekly CSV exports. "
            "I isolated duplicate records and automated validation checks, which reduced manual reporting time by 40 percent."
        )
        for pos in range(3):
            r = self.client.post(
                reverse("interviews:submit_answer", args=[session.pk, pos]),
                {"answer_text": sample_answer},
            )
            self.assertEqual(r.status_code, 302)

        session.refresh_from_db()
        self.assertEqual(session.status, MockInterviewSession.Status.COMPLETED)
        self.assertIn("overall", session.summary)
        self.assertEqual(session.summary["answered_count"], 3)

        page = self.client.get(reverse("interviews:session", args=[session.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Mock Interview Summary")

    @override_settings(GROQ_API_KEY="test-placeholder")
    @patch("groq.Groq")
    def test_ai_question_and_rubric_evaluation(self, groq):
        q_payload = {
            "questions": [
                {"category": "behavioral", "skill_focus": "Ownership", "prompt": "Tell me about a tough bug.", "hint": "Use STAR"},
                {"category": "technical", "skill_focus": "SQL", "prompt": "Explain GROUP BY vs window functions.", "hint": "Give an example"},
                {"category": "situational", "skill_focus": "Teamwork", "prompt": "How do you handle shifting priorities?", "hint": "Be structured"},
            ]
        }
        rubric_payload = {
            "clarity": 4, "relevance": 5, "depth": 4, "impact": 4,
            "strengths": ["Clear STAR progression"],
            "improvements": ["Mention one trade-off you considered"],
            "suggested_outline": "Context -> Action -> Trade-off -> Impact",
        }
        client = groq.return_value.__enter__.return_value
        client.chat.completions.create.side_effect = [
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(q_payload)))]),
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(rubric_payload)))]),
        ]

        self.client.post(
            reverse("interviews:create"),
            {"role_title": "Backend Engineer", "interview_type": "mixed", "difficulty": "entry", "question_count": 3},
        )
        session = MockInterviewSession.objects.get(user=self.user)
        self.assertEqual(session.generation_source, MockInterviewSession.Source.LLM)

        self.client.post(
            reverse("interviews:submit_answer", args=[session.pk, 0]),
            {"answer_text": "When our checkout API timed out, I profiled slow queries and added an index, cutting latency by 60%."},
        )
        q0 = session.questions.get(position=0)
        self.assertEqual(q0.evaluation_source, "llm")
        self.assertEqual(q0.rubric["relevance"], 5)
        self.assertEqual(q0.rubric["average"], 4.2)
