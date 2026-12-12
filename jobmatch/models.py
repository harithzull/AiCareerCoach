import uuid

from django.contrib.auth.models import User
from django.db import models


class JobMatchAnalysis(models.Model):
    """Owner-scoped job description skill match & grounded resume tailoring snapshot."""

    class TailoringSource(models.TextChoices):
        LLM = "llm", "AI Tailoring"
        FALLBACK = "fallback", "Rule-Based"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="job_matches")
    job_title = models.CharField(max_length=160)
    company_name = models.CharField(max_length=160, blank=True, default="")
    job_description = models.TextField()
    career = models.ForeignKey(
        "recommender.Career",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    resume_document = models.ForeignKey(
        "resume.ResumeDocument",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    resume_analysis_revision = models.PositiveSmallIntegerField(null=True, blank=True)
    match_score = models.FloatField(default=0.0)
    extracted_skills = models.JSONField(default=list)
    matched_skills = models.JSONField(default=list)
    missing_skills = models.JSONField(default=list)
    tailoring_source = models.CharField(
        max_length=16,
        choices=TailoringSource,
        default=TailoringSource.FALLBACK,
    )
    tailoring_advice = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["user", "-created_at"], name="jobmatch_user_created"),
        ]

    def __str__(self):
        return f"JobMatch({self.user.username}: {self.job_title} [{self.match_score:.0f}%])"
