from django.contrib.auth.models import User
from django.db import models
from django.db.models import Q

from recommender.models import Career


class SavedRoadmap(models.Model):
    """
    Persisted learning roadmap for a user+career pair with versioned revisions.

    Active plans are reused on reload. Explicit regeneration archives the prior
    revision (is_active=False) and creates revision N+1.
    """

    class Source(models.TextChoices):
        LLM = "llm", "AI Generated"
        FALLBACK = "fallback", "Rule-Based"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="saved_roadmaps")
    career = models.ForeignKey(Career, on_delete=models.CASCADE, related_name="saved_roadmaps")
    revision = models.PositiveSmallIntegerField(default=1)
    is_active = models.BooleanField(default=True)
    generation_source = models.CharField(max_length=16, choices=Source, default=Source.FALLBACK)
    weekly_hours = models.PositiveSmallIntegerField(null=True, blank=True)
    context_snapshot = models.JSONField(default=dict, blank=True)
    title = models.CharField(max_length=200)
    overview = models.TextField(blank=True)
    steps_json = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_active", "-revision", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "career"],
                condition=Q(is_active=True),
                name="one_active_roadmap_per_user_career",
            ),
            models.UniqueConstraint(
                fields=["user", "career", "revision"],
                name="unique_roadmap_revision_per_user_career",
            ),
        ]

    def __str__(self):
        return f"Roadmap({self.user.username} → {self.career.title} r{self.revision})"


class RoadmapProgress(models.Model):
    """Tracks step completion, optional proof-of-work URL, and notes."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="roadmap_progress")
    career = models.ForeignKey(Career, on_delete=models.CASCADE, related_name="roadmap_progress")
    step_index = models.PositiveSmallIntegerField()
    completed_at = models.DateTimeField(null=True, blank=True)
    evidence_url = models.URLField(max_length=500, blank=True, default="")
    notes = models.CharField(max_length=1000, blank=True, default="")

    class Meta:
        unique_together = ("user", "career", "step_index")

    def __str__(self):
        return f"{self.user.username} | {self.career.title} | step {self.step_index}"
