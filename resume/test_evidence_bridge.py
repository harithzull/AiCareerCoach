import hashlib

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from accounts.models import UserProfile
from recommender.models import CachedRecommendation, Skill
from resume.models import ResumeAnalysis, ResumeDocument, ResumeSuggestion
from resume.services.evidence import active_resume_evidence, resume_status_summary
from resume.services.intelligence import analyze, review


class ResumeEvidenceBridgeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="StrongPassword123!")
        self.other = User.objects.create_user(username="bob", password="StrongPassword123!")
        self.profile = UserProfile.objects.create(
            user=self.user,
            field_of_study="Business",
            experience_level="3+ years",
            career_stage="career_changer",
            current_role="Operations Lead",
        )
        self.py_skill = Skill.objects.create(name="Python")
        self.sql_skill = Skill.objects.create(name="SQL")
        self.text = (
            "Skills\n"
            "Python, SQL\n"
            "No experience with PostgreSQL\n\n"
            "Education\n"
            "BSc in Business Administration, Universiti Malaya, 2021\n\n"
            "Work Experience\n"
            "Operations Lead - Acme Corp (2022 - Present)\n"
            "Built dashboards using Python and SQL.\n"
        )
        self.doc = ResumeDocument.objects.create(
            owner=self.user,
            original_filename="alice_cv.pdf",
            file_type="pdf",
            file_size=2048,
            checksum=hashlib.sha256(b"fake-pdf-bytes").hexdigest(),
            status=ResumeDocument.Status.COMPLETED,
            extracted_text=self.text,
        )

    def test_evidence_only_returns_confirmed_or_corrected_when_active(self):
        self.assertIsNone(active_resume_evidence(self.user))

        analysis = analyze(self.user, self.doc.pk)
        self.profile.active_resume = self.doc
        self.profile.save(update_fields=["active_resume"])

        # All suggestions start pending -> snapshot exists but has no confirmed evidence.
        snap = active_resume_evidence(self.user)
        self.assertIsNotNone(snap)
        self.assertEqual(snap.skills, ())
        self.assertFalse(snap.has_confirmed_evidence)

        py_sugg = analysis.suggestions.filter(category=ResumeSuggestion.Category.SKILL, canonical_skill=self.py_skill).first()
        sql_sugg = analysis.suggestions.filter(category=ResumeSuggestion.Category.SKILL, canonical_skill=self.sql_skill).first()
        self.assertIsNotNone(py_sugg)
        self.assertIsNotNone(sql_sugg)

        # Confirm Python, reject SQL
        review(self.user, self.doc.pk, analysis.pk, py_sugg.pk, decision="confirmed", expected_version=py_sugg.review_version)
        review(self.user, self.doc.pk, analysis.pk, sql_sugg.pk, decision="rejected", expected_version=sql_sugg.review_version)

        snap = active_resume_evidence(self.user)
        self.assertEqual([s.name for s in snap.skills], ["Python"])
        self.assertEqual(snap.skills[0].skill_id, self.py_skill.pk)
        # Ensure raw text / PII is not part of AI summary lines
        summary_text = "\n".join(snap.ai_summary_lines())
        self.assertIn("Python", summary_text)
        self.assertNotIn("SQL", summary_text)

    def test_activate_view_enforces_ownership_and_invalidates_cache(self):
        analyze(self.user, self.doc.pk)
        CachedRecommendation.objects.create(user=self.user, results_json="[]", input_signature="old")

        # Bob cannot activate Alice's resume
        self.client.force_login(self.other)
        resp = self.client.post(reverse("resume:activate", args=[self.doc.pk]), {"action": "activate"})
        self.assertEqual(resp.status_code, 404)

        # Alice activates her resume -> cache invalidated
        self.client.force_login(self.user)
        resp = self.client.post(reverse("resume:activate", args=[self.doc.pk]), {"action": "activate"})
        self.assertEqual(resp.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.active_resume_id, self.doc.pk)
        self.assertFalse(CachedRecommendation.objects.filter(user=self.user).exists())

        # Deactivate clears active_resume
        resp = self.client.post(reverse("resume:activate", args=[self.doc.pk]), {"action": "deactivate"})
        self.assertEqual(resp.status_code, 302)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.active_resume_id)

    def test_ai_consent_toggle_and_safe_redirect(self):
        self.client.force_login(self.user)
        resp = self.client.post(
            reverse("resume:ai_consent"),
            {"ai_resume_consent": "1", "next": "https://evil.example/steal"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], reverse("resume:index"))
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.ai_resume_consent)

        resp = self.client.post(reverse("resume:ai_consent"), {"next": "/accounts/profile/"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/accounts/profile/")
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.ai_resume_consent)

    def test_profile_form_backward_compatible_and_supports_new_fields(self):
        self.client.force_login(self.user)
        # Legacy minimal payload still succeeds
        resp = self.client.post(
            reverse("accounts:profile"),
            {"field_of_study": "Computing/IT", "experience_level": "1-2 years"},
        )
        self.assertEqual(resp.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.field_of_study, "Computing/IT")
        self.assertEqual(self.profile.preferred_work_mode, "any")

        # Full career-changer payload
        resp = self.client.post(
            reverse("accounts:profile"),
            {
                "career_stage": "career_changer",
                "field_of_study": "Business",
                "experience_level": "3+ years",
                "current_role": "Ops Manager",
                "preferred_work_mode": "remote",
                "weekly_learning_hours": "10",
                "ignore_past_degree_in_matching": "on",
                "ai_resume_consent": "on",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.career_stage, "career_changer")
        self.assertEqual(self.profile.weekly_learning_hours, 10)
        self.assertTrue(self.profile.ignore_past_degree_in_matching)
        self.assertTrue(self.profile.ai_resume_consent)

    def test_resume_status_summary_counts_pending_and_confirmed(self):
        analysis = analyze(self.user, self.doc.pk)
        self.profile.active_resume = self.doc
        self.profile.save(update_fields=["active_resume"])
        summary = resume_status_summary(self.user)
        self.assertTrue(summary["has_active_resume"])
        self.assertEqual(summary["confirmed_skill_count"], 0)
        self.assertGreaterEqual(summary["pending_review_count"], 2)
