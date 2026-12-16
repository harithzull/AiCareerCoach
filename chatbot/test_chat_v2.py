import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse

from accounts.models import UserProfile
from careercoach.test_utils import UserDataTestCase
from chatbot.models import ChatMessage, ChatThread
from chatbot.services.context import build_system_prompt
from recommender.models import Skill
from resume.models import ResumeDocument, ResumeSuggestion
from resume.services.intelligence import analyze, review
from roadmap.generator import RoadmapStep, _steps_to_json
from roadmap.models import RoadmapProgress, SavedRoadmap


@override_settings(GROQ_API_KEY="test-placeholder")
class PersistentStreamingChatTests(UserDataTestCase):
    def test_thread_lifecycle_and_two_user_isolation(self):
        resp = self.client.post(
            reverse("chatbot:create_thread"),
            {"career_id": str(self.career.pk)},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        tid = resp.json()["id"]
        thread = ChatThread.objects.get(pk=tid)
        self.assertEqual(thread.user, self.user)
        self.assertEqual(thread.career, self.career)

        # Other user cannot open, stream to, or delete this thread
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("chatbot:thread", args=[tid])).status_code, 404)
        self.assertEqual(
            self.client.post(
                reverse("chatbot:stream_message", args=[tid]),
                json.dumps({"message": "Hi"}),
                content_type="application/json",
            ).status_code,
            404,
        )
        self.assertEqual(self.client.post(reverse("chatbot:delete_thread", args=[tid])).status_code, 404)

        # Owner can delete
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(reverse("chatbot:delete_thread", args=[tid])).status_code, 302)
        self.assertFalse(ChatThread.objects.filter(pk=tid).exists())

    @patch("groq.Groq")
    def test_stream_message_persists_messages_and_auto_titles_thread(self, groq):
        thread = ChatThread.objects.create(user=self.user)
        client = groq.return_value.__enter__.return_value
        client.chat.completions.create.return_value = iter([
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Focus on "))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="**SQL** first."))]),
        ])

        resp = self.client.post(
            reverse("chatbot:stream_message", args=[thread.pk]),
            json.dumps({"message": "What should I learn first for analytics?"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "text/event-stream")
        body = b"".join(resp.streaming_content).decode("utf-8")
        self.assertIn("Focus on ", body)
        self.assertIn("**SQL** first.", body)
        self.assertIn('"done": true', body)

        msgs = list(thread.messages.all())
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0].role, ChatMessage.Role.USER)
        self.assertEqual(msgs[1].role, ChatMessage.Role.ASSISTANT)
        self.assertEqual(msgs[1].content, "Focus on **SQL** first.")
        thread.refresh_from_db()
        self.assertIn("What should I learn first", thread.title)

    def test_context_respects_ai_resume_consent_and_includes_roadmap_progress(self):
        profile = UserProfile.objects.get(user=self.user)
        profile.career_stage = "career_changer"
        profile.current_role = "Operations Analyst"
        profile.ai_resume_consent = False
        profile.save()

        py = Skill.objects.create(name="Python")
        doc = ResumeDocument.objects.create(
            owner=self.user,
            original_filename="cv.pdf",
            file_type="pdf",
            file_size=512,
            checksum=hashlib.sha256(b"bytes").hexdigest(),
            status=ResumeDocument.Status.COMPLETED,
            extracted_text="Contact: secret@example.com\nSkills\nPython\n",
        )
        analysis = analyze(self.user, doc.pk)
        sugg = analysis.suggestions.filter(category=ResumeSuggestion.Category.SKILL, canonical_skill=py).first()
        review(self.user, doc.pk, analysis.pk, sugg.pk, decision="confirmed", expected_version=sugg.review_version)
        profile.active_resume = doc
        profile.save(update_fields=["active_resume"])

        SavedRoadmap.objects.create(
            user=self.user,
            career=self.career,
            title="Plan",
            steps_json=_steps_to_json([
                RoadmapStep(index=0, label="Step A", title="Learn SQL"),
                RoadmapStep(index=1, label="Step B", title="Build Portfolio"),
            ]),
        )
        RoadmapProgress.objects.create(user=self.user, career=self.career, step_index=0)

        # Without consent: resume summary MUST NOT appear; roadmap progress MUST appear
        prompt_no_consent = build_system_prompt(self.user, career=self.career)
        self.assertNotIn("USER-CONFIRMED RESUME SUMMARY", prompt_no_consent)
        self.assertNotIn("secret@example.com", prompt_no_consent)
        self.assertIn("1/2 steps completed", prompt_no_consent)
        self.assertIn("Build Portfolio", prompt_no_consent)
        self.assertIn("Career changer", prompt_no_consent)

        # With consent: confirmed skill appears, raw PII still never appears
        profile.ai_resume_consent = True
        profile.save(update_fields=["ai_resume_consent"])
        self.user.refresh_from_db()
        prompt_with_consent = build_system_prompt(self.user, career=self.career)
        self.assertIn("USER-CONFIRMED RESUME SUMMARY", prompt_with_consent)
        self.assertIn("Python", prompt_with_consent)
        self.assertNotIn("secret@example.com", prompt_with_consent)
