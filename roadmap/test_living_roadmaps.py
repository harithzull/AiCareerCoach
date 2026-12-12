import json
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse

from careercoach.test_utils import UserDataTestCase
from roadmap.generator import RoadmapStep, _steps_to_json
from roadmap.models import RoadmapProgress, SavedRoadmap


class LivingRoadmapsTests(UserDataTestCase):
    def save_plan(self, user=None):
        return SavedRoadmap.objects.create(
            user=user or self.user,
            career=self.career,
            title="Initial plan",
            steps_json=_steps_to_json([
                RoadmapStep(index=0, label="Step 1", title="Learn SQL"),
                RoadmapStep(index=1, label="Step 2", title="Build Portfolio"),
            ]),
        )

    def test_roadmap_index_hub_lists_only_current_users_active_plans(self):
        self.save_plan(self.user)
        self.save_plan(self.other)
        RoadmapProgress.objects.create(user=self.user, career=self.career, step_index=0)

        resp = self.client.get(reverse("roadmap:index"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["cards"]), 1)
        self.assertEqual(resp.context["cards"][0]["progress_pct"], 50)
        self.assertContains(resp, "Initial plan")

    @patch("roadmap.generator.semantic_skill_match", return_value=(0.4, ["SQL"]))
    def test_regenerate_archives_previous_revision_and_increments_revision(self, _match):
        first = self.save_plan(self.user)
        RoadmapProgress.objects.create(user=self.user, career=self.career, step_index=0)

        resp = self.client.post(reverse("roadmap:regenerate", args=[self.career.pk]))
        self.assertEqual(resp.status_code, 302)

        first.refresh_from_db()
        self.assertFalse(first.is_active)
        self.assertEqual(first.revision, 1)

        active = SavedRoadmap.objects.get(user=self.user, career=self.career, is_active=True)
        self.assertEqual(active.revision, 2)
        self.assertFalse(RoadmapProgress.objects.filter(user=self.user, career=self.career).exists())

    def test_update_step_saves_evidence_url_and_rejects_javascript_scheme(self):
        self.save_plan(self.user)
        url = reverse("roadmap:update_step", args=[self.career.pk, 0])

        # Reject dangerous URL scheme
        bad = self.client.post(
            url,
            json.dumps({"done": True, "evidence_url": "javascript:alert(1)", "notes": "bad"}),
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400)

        # Accept valid https URL + notes
        ok = self.client.post(
            url,
            json.dumps({
                "done": True,
                "evidence_url": "https://github.com/harith/sql-project",
                "notes": "Completed window functions exercises",
            }),
            content_type="application/json",
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["progress_pct"], 50)
        prog = RoadmapProgress.objects.get(user=self.user, career=self.career, step_index=0)
        self.assertEqual(prog.evidence_url, "https://github.com/harith/sql-project")
        self.assertEqual(prog.notes, "Completed window functions exercises")

        # Toggle off removes progress
        off = self.client.post(url, json.dumps({"done": False}), content_type="application/json")
        self.assertEqual(off.status_code, 200)
        self.assertEqual(off.json()["progress_pct"], 0)
        self.assertFalse(RoadmapProgress.objects.filter(user=self.user, career=self.career, step_index=0).exists())
