from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class SecurityCounter(models.Model):
    """Shared, expiring rate counters and short-lived work leases; no raw IPs."""
    key = models.CharField(max_length=128, primary_key=True)
    count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)


FIELD_OF_STUDY_CHOICES = [
    ("Computing/IT",     "Computing / IT"),
    ("Business",         "Business"),
    ("Engineering",      "Engineering"),
    ("Health Sciences",  "Health Sciences"),
    ("Arts & Design",    "Arts & Design"),
    ("Social Sciences",  "Social Sciences"),
    ("Science/Research", "Science / Research"),
    ("Other",            "Other"),
]

EXPERIENCE_CHOICES = [
    ("No experience", "No experience"),
    ("Internship",    "Internship / part-time"),
    ("1-2 years",     "1–2 years"),
    ("3+ years",      "3+ years"),
]

CAREER_STAGE_CHOICES = [
    ("student",        "Student"),
    ("fresh_grad",     "Fresh graduate"),
    ("career_changer", "Career changer"),
    ("mid_career",     "Mid-career / advancing"),
]

WORK_MODE_CHOICES = [
    ("any",    "No preference"),
    ("remote", "Remote"),
    ("hybrid", "Hybrid"),
    ("onsite", "On-site"),
]


class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    field_of_study = models.CharField(max_length=30, choices=FIELD_OF_STUDY_CHOICES, blank=True)
    experience_level = models.CharField(max_length=20, choices=EXPERIENCE_CHOICES, blank=True)
    career_stage = models.CharField(max_length=20, choices=CAREER_STAGE_CHOICES, blank=True, default="")
    current_role = models.CharField(max_length=120, blank=True, default="")
    preferred_work_mode = models.CharField(max_length=10, choices=WORK_MODE_CHOICES, default="any")
    weekly_learning_hours = models.PositiveSmallIntegerField(null=True, blank=True)
    ignore_past_degree_in_matching = models.BooleanField(default=False)
    active_resume = models.ForeignKey(
        "resume.ResumeDocument",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    ai_resume_consent = models.BooleanField(default=False)
    email_verified = models.BooleanField(default=False)
    email_verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(weekly_learning_hours__isnull=True)
                | Q(weekly_learning_hours__gte=1, weekly_learning_hours__lte=40),
                name="profile_weekly_hours_1_to_40",
            ),
        ]

    def clean(self):
        super().clean()
        if self.active_resume_id and self.active_resume.owner_id != self.user_id:
            raise ValidationError({"active_resume": "Active resume must belong to this user."})

    def is_complete(self) -> bool:
        return bool(self.field_of_study and self.experience_level)

    def __str__(self):
        return f"Profile({self.user.username})"


class SocialAccount(models.Model):
    """Links an external OIDC/OAuth identity (e.g. Google) to a local User."""

    class Provider(models.TextChoices):
        GOOGLE = "google", "Google"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="social_accounts")
    provider = models.CharField(max_length=24, choices=Provider)
    provider_sub = models.CharField(max_length=255)
    email = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "provider_sub"],
                name="unique_social_provider_sub",
            ),
        ]

    def __str__(self):
        return f"SocialAccount({self.provider}:{self.user.username})"
