import uuid

from django.contrib.auth.models import User
from django.db import models
from django.db.models import Q


class MockInterviewSession(models.Model):
    class InterviewType(models.TextChoices):
        MIXED = "mixed", "Mixed (Behavioral + Technical)"
        BEHAVIORAL = "behavioral", "Behavioral (STAR)"
        TECHNICAL = "technical", "Technical & Problem Solving"

    class Difficulty(models.TextChoices):
        ENTRY = "entry", "Student / Fresh Graduate"
        TRANSITION = "transition", "Career Changer (Transferable Skills)"
        MID = "mid", "Experienced / Mid-Level"

    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress", "In progress"
        COMPLETED = "completed", "Completed"

    class Source(models.TextChoices):
        LLM = "llm", "AI Generated"
        FALLBACK = "fallback", "Rule-Based"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="interview_sessions")
    career = models.ForeignKey("recommender.Career", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    job_match = models.ForeignKey("jobmatch.JobMatchAnalysis", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    role_title = models.CharField(max_length=160)
    interview_type = models.CharField(max_length=16, choices=InterviewType, default=InterviewType.MIXED)
    difficulty = models.CharField(max_length=16, choices=Difficulty, default=Difficulty.ENTRY)
    question_count = models.PositiveSmallIntegerField(default=3)
    status = models.CharField(max_length=16, choices=Status, default=Status.IN_PROGRESS)
    generation_source = models.CharField(max_length=16, choices=Source, default=Source.FALLBACK)
    summary = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["user", "-created_at"], name="interview_user_created"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(question_count__in=[3, 5]), name="interview_valid_qcount"),
        ]

    def __str__(self):
        return f"MockInterview({self.user.username}: {self.role_title} [{self.status}])"


class InterviewQuestion(models.Model):
    class Category(models.TextChoices):
        BEHAVIORAL = "behavioral", "Behavioral"
        TECHNICAL = "technical", "Technical"
        SITUATIONAL = "situational", "Situational"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(MockInterviewSession, on_delete=models.CASCADE, related_name="questions")
    position = models.PositiveSmallIntegerField()
    category = models.CharField(max_length=16, choices=Category, default=Category.BEHAVIORAL)
    skill_focus = models.CharField(max_length=120, blank=True, default="")
    prompt = models.TextField()
    hint = models.CharField(max_length=300, blank=True, default="")
    answer_text = models.TextField(blank=True, default="")
    answered_at = models.DateTimeField(null=True, blank=True)
    evaluation_source = models.CharField(max_length=16, blank=True, default="")
    rubric = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["session", "position"], name="unique_interview_question_pos"),
        ]

    @property
    def is_answered(self) -> bool:
        return self.answered_at is not None
