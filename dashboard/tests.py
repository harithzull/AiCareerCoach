from unittest.mock import patch

from django.test import override_settings

from assessment.models import UserResponse
from careercoach.test_utils import UserDataTestCase


class DashboardTests(UserDataTestCase):
    def test_partial_assessment_is_not_marked_complete(self):
        UserResponse.objects.filter(user=self.user).update(completed_at=None)
        response = self.client.get("/dashboard/")
        self.assertFalse(response.context["has_assessment"])
        self.assertIsNone(response.context["top_rec"])

    @patch("recommender.cache.get_recommendations", return_value=[])
    def test_completed_user_dashboard_preserves_navigation(self, compute):
        response = self.client.get("/dashboard/")
        self.assertTrue(response.context["has_assessment"])
        self.assertContains(response, "/assessment/retake/")
        self.assertContains(response, "/chat/")
        self.assertContains(response, "/recommendations/explore/")
        self.assertContains(response, "/roadmap/")
        self.assertNotContains(response, "FYP PROJECT")
        self.assertNotContains(response, "cdn.jsdelivr.net")
        self.assertNotContains(response, "fonts.googleapis.com")

    @override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver"], SECURE_SSL_REDIRECT=True,
                       SESSION_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True, SECURE_HSTS_SECONDS=3600)
    def test_https_redirect_and_security_headers(self):
        response = self.client.get("/accounts/login/")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response.url, "https://testserver/accounts/login/")
        response = self.client.get("/accounts/login/", secure=True)
        self.assertEqual(response["Strict-Transport-Security"], "max-age=3600")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertTrue(response.cookies["csrftoken"]["secure"])

    @override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver"])
    def test_invalid_host_is_rejected_without_debug_trace(self):
        response = self.client.get("/", HTTP_HOST="evil.example")
        self.assertEqual(response.status_code, 400)
        self.assertNotContains(response, "Traceback", status_code=400)

    def test_career_report_preview_and_valid_pdf_download(self):
        from io import BytesIO
        from pypdf import PdfReader
        from roadmap.generator import RoadmapStep, _steps_to_json
        from roadmap.models import RoadmapProgress, SavedRoadmap

        SavedRoadmap.objects.create(
            user=self.user,
            career=self.career,
            title="Software Plan",
            steps_json=_steps_to_json([RoadmapStep(index=0, label="Step 1", title="Build Portfolio Project")]),
        )
        RoadmapProgress.objects.create(
            user=self.user,
            career=self.career,
            step_index=0,
            evidence_url="https://github.com/student/demo",
        )

        preview = self.client.get("/dashboard/report/")
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "Software Plan")
        self.assertContains(preview, "Build Portfolio Project")

        pdf_resp = self.client.get("/dashboard/report/pdf/")
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.assertIn("attachment;", pdf_resp["Content-Disposition"])
        self.assertIn("private", pdf_resp["Cache-Control"])
        self.assertIn("no-store", pdf_resp["Cache-Control"])

        reader = PdfReader(BytesIO(pdf_resp.content))
        self.assertGreaterEqual(len(reader.pages), 1)
        extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("Software Plan", extracted)
        self.assertIn("Build Portfolio Project", extracted)
        self.assertIn("ESCO", extracted)

        # Other user's PDF does not contain self.user's private roadmap
        self.client.force_login(self.other)
        other_pdf = self.client.get("/dashboard/report/pdf/")
        other_text = "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(other_pdf.content)).pages)
        self.assertNotIn("Software Plan", other_text)

    def test_public_landing_demo_and_legal_pages_accessible_anonymously(self):
        self.client.logout()
        for path, snippet in [
            ("/", "Map your skills"),
            ("/demo/", "Interactive Preview"),
            ("/privacy/", "Privacy Policy"),
            ("/terms/", "Terms of Service"),
            ("/ai-disclosure/", "How Scoring"),
        ]:
            with self.subTest(path=path):
                resp = self.client.get(path)
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, snippet)
