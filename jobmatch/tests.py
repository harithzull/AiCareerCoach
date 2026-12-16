import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse

from accounts.models import UserProfile
from careercoach.test_utils import UserDataTestCase
from jobmatch.models import JobMatchAnalysis
from jobmatch.services.matcher import extract_jd_skills
from recommender.models import Skill
from resume.models import ResumeDocument, ResumeSuggestion
from resume.services.intelligence import analyze, review


class JobMatchTests(UserDataTestCase):
    def setUp(self):
        super().setUp()
        self.py = Skill.objects.create(name="Python")
        self.sql = Skill.objects.create(name="SQL")
        self.docker = Skill.objects.create(name="Docker")

        self.doc = ResumeDocument.objects.create(
            owner=self.user,
            original_filename="cv.pdf",
            file_type="pdf",
            file_size=1024,
            checksum=hashlib.sha256(b"cv-bytes").hexdigest(),
            status=ResumeDocument.Status.COMPLETED,
            extracted_text=(
                "Skills\nPython, SQL\n\n"
                "Work Experience\n"
                "Operations Analyst - Acme Sdn Bhd (2023 - Present)\n"
                "Automated reporting using Python and SQL.\n"
            ),
        )
        analysis = analyze(self.user, self.doc.pk)
        for sugg in analysis.suggestions.filter(category=ResumeSuggestion.Category.SKILL):
            review(self.user, self.doc.pk, analysis.pk, sugg.pk, decision="confirmed", expected_version=sugg.review_version)
        profile = UserProfile.objects.get(user=self.user)
        profile.active_resume = self.doc
        profile.save(update_fields=["active_resume"])

    def test_extract_jd_skills_classifies_required_and_preferred(self):
        jd = (
            "Requirements:\n"
            "- Strong proficiency in Python and SQL\n"
            "Nice to have:\n"
            "- Experience with Docker containers\n"
        )
        extracted = {s["name"]: s for s in extract_jd_skills(jd)}
        self.assertEqual(set(extracted.keys()), {"Python", "SQL", "Docker"})
        self.assertEqual(extracted["Python"]["requirement_kind"], "required")
        self.assertEqual(extracted["Docker"]["requirement_kind"], "preferred")

    def test_create_detail_delete_and_two_user_isolation(self):
        jd = (
            "Requirements:\n"
            "Must have hands-on experience with Python, SQL, and Docker for data pipelines.\n"
        )
        resp = self.client.post(
            reverse("jobmatch:create"),
            {
                "job_title": "Junior Data Engineer",
                "company_name": "Acme Tech",
                "job_description": jd,
            },
        )
        self.assertEqual(resp.status_code, 302)
        jm = JobMatchAnalysis.objects.get(user=self.user)
        self.assertAlmostEqual(jm.match_score, 66.7, places=1)
        self.assertEqual({s["name"] for s in jm.matched_skills}, {"Python", "SQL"})
        self.assertEqual([s["name"] for s in jm.missing_skills], ["Docker"])
        self.assertEqual(jm.tailoring_source, JobMatchAnalysis.TailoringSource.FALLBACK)

        detail_resp = self.client.get(reverse("jobmatch:detail", args=[jm.pk]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "Junior Data Engineer")
        self.assertContains(detail_resp, "Docker")

        # Two-user isolation
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("jobmatch:detail", args=[jm.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("jobmatch:delete", args=[jm.pk])).status_code, 404)

        # Owner deletes
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(reverse("jobmatch:delete", args=[jm.pk])).status_code, 302)
        self.assertFalse(JobMatchAnalysis.objects.filter(pk=jm.pk).exists())

    @override_settings(GROQ_API_KEY="test-placeholder")
    @patch("groq.Groq")
    def test_ai_tailoring_respects_consent_and_parses_json(self, groq):
        payload = {
            "summary": "Strong Python/SQL foundation for this role.",
            "priority_keywords": ["Docker"],
            "bullet_suggestions": [
                {"anchor": "Operations Analyst", "suggestion": "Quantify reporting hours saved with Python and SQL."}
            ],
            "gap_actions": ["Containerize one Python ETL script with Docker."],
        }
        groq.return_value.__enter__.return_value.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))]
        )

        # Without ai_resume_consent: resume experience MUST NOT be sent to Groq prompt
        self.client.post(
            reverse("jobmatch:create"),
            {
                "job_title": "Data Engineer",
                "job_description": "Requirements: Python, SQL, and Docker experience required.",
                "use_ai_tailoring": "on",
            },
        )
        sent_prompt = groq.return_value.__enter__.return_value.chat.completions.create.call_args.kwargs["messages"][0]["content"]
        self.assertNotIn("Acme Sdn Bhd", sent_prompt)
        jm = JobMatchAnalysis.objects.get(user=self.user)
        self.assertEqual(jm.tailoring_source, JobMatchAnalysis.TailoringSource.LLM)
        self.assertEqual(jm.tailoring_advice["bullet_suggestions"][0]["anchor"], "Operations Analyst")
