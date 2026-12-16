import hashlib

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import UserProfile
from assessment.models import RIASECAnswer, RIASECQuestion, SkillRating, UserResponse
from recommender.cache import _signature
from recommender.engine.pipeline import recommend
from recommender.models import Career, CareerSkill, SavedCareer, Skill
from resume.models import ResumeDocument, ResumeSuggestion
from resume.services.intelligence import analyze, review
from django.utils import timezone


@override_settings(RECOMMENDATION_ENGINE="v2", RECOMMENDATION_SEMANTIC_ENABLED=False)
class Phase3CRecommenderAndExplorerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="switcher", password="StrongPassword123!")
        self.other = User.objects.create_user(username="other", password="StrongPassword123!")
        self.profile = UserProfile.objects.create(
            user=self.user,
            field_of_study="Arts & Design",
            experience_level="3+ years",
            career_stage="career_changer",
            current_role="Graphic Designer",
            ignore_past_degree_in_matching=False,
        )
        self.py = Skill.objects.create(name="Python")
        self.sql = Skill.objects.create(name="SQL")
        self.figma = Skill.objects.create(name="Figma")

        self.data_career = Career.objects.create(
            title="Data Analyst",
            industry="Technology",
            summary="Analyze datasets and build dashboards.",
        )
        self.design_career = Career.objects.create(
            title="UI Designer",
            industry="Creative & Design",
            summary="Design interfaces and prototypes.",
        )
        CareerSkill.objects.create(career=self.data_career, skill=self.py, importance=5, is_core=True)
        CareerSkill.objects.create(career=self.data_career, skill=self.sql, importance=5, is_core=True)
        CareerSkill.objects.create(career=self.design_career, skill=self.figma, importance=5, is_core=True)

        q_i = RIASECQuestion.objects.create(text="Analyze systems", riasec_type="I", order=1)
        q_a = RIASECQuestion.objects.create(text="Sketch interfaces", riasec_type="A", order=2)
        self.response = UserResponse.objects.create(user=self.user, completed_at=timezone.now())
        RIASECAnswer.objects.create(response=self.response, question=q_i, rating=5)
        RIASECAnswer.objects.create(response=self.response, question=q_a, rating=2)
        SkillRating.objects.create(response=self.response, skill_name="Python", rating=4)

        self.doc = ResumeDocument.objects.create(
            owner=self.user,
            original_filename="cv.pdf",
            file_type="pdf",
            file_size=1024,
            checksum=hashlib.sha256(b"resume-bytes").hexdigest(),
            status=ResumeDocument.Status.COMPLETED,
            extracted_text="Skills\nPython, SQL\n",
        )

    def test_confirmed_resume_skill_merges_with_provenance_and_updates_signature(self):
        before_sig = _signature(self.user)
        before_rows = {r["career"].title: r for r in recommend(self.user, top_n=5)}
        self.assertEqual(before_rows["Data Analyst"]["skill_pct"], 50.0)

        analysis = analyze(self.user, self.doc.pk)
        self.profile.active_resume = self.doc
        self.profile.save(update_fields=["active_resume"])

        # Pending resume skills must NOT affect score
        pending_rows = {r["career"].title: r for r in recommend(self.user, top_n=5)}
        self.assertEqual(pending_rows["Data Analyst"]["skill_pct"], 50.0)

        # Confirm SQL (new) and Python (already self-reported -> no double counting)
        for sugg in analysis.suggestions.filter(category=ResumeSuggestion.Category.SKILL):
            review(self.user, self.doc.pk, analysis.pk, sugg.pk, decision="confirmed", expected_version=sugg.review_version)

        after_sig = _signature(self.user)
        self.assertNotEqual(before_sig, after_sig)

        after_rows = {r["career"].title: r for r in recommend(self.user, top_n=5)}
        self.assertEqual(after_rows["Data Analyst"]["skill_pct"], 100.0)
        matched = {m["name"]: m["sources"] for m in after_rows["Data Analyst"]["matched_skills"]}
        self.assertEqual(set(matched["Python"]), {"self_report", "resume_confirmed"})
        self.assertEqual(matched["SQL"], ["resume_confirmed"])

    def test_career_changer_ignore_past_degree_renormalizes_weights(self):
        rows_with_degree = {r["career"].title: r for r in recommend(self.user, top_n=5)}
        self.assertTrue(rows_with_degree["Data Analyst"]["components"]["background"]["available"])

        self.profile.ignore_past_degree_in_matching = True
        self.profile.save(update_fields=["ignore_past_degree_in_matching"])
        rows_no_degree = {r["career"].title: r for r in recommend(self.user, top_n=5)}
        bg = rows_no_degree["Data Analyst"]["components"]["background"]
        self.assertFalse(bg["available"])
        self.assertEqual(bg["method"], "career_changer_degree_excluded")
        self.assertEqual(bg["effective_weight"], 0)
        self.assertAlmostEqual(
            rows_no_degree["Data Analyst"]["components"]["interest"]["effective_weight"]
            + rows_no_degree["Data Analyst"]["components"]["skill"]["effective_weight"],
            1.0,
        )

    def test_explore_detail_compare_and_bookmark_isolation(self):
        self.client.force_login(self.user)

        resp = self.client.get(reverse("recommender:explore"), {"q": "SQL"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Data Analyst")
        self.assertNotContains(resp, "UI Designer")

        resp = self.client.get(reverse("recommender:career_detail", args=[self.data_career.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Data Analyst")
        self.assertContains(resp, "Python")

        resp = self.client.post(reverse("recommender:toggle_bookmark", args=[self.data_career.pk]))
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(SavedCareer.objects.filter(user=self.user, career=self.data_career).exists())

        # Bookmark isolation: other user sees no saved careers
        self.client.force_login(self.other)
        resp = self.client.get(reverse("recommender:explore"), {"saved": "1"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["page"].paginator.count, 0)

        # Compare two careers
        self.client.force_login(self.user)
        resp = self.client.get(reverse("recommender:compare"), {"ids": f"{self.data_career.pk},{self.design_career.pk}"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Data Analyst")
        self.assertContains(resp, "UI Designer")
