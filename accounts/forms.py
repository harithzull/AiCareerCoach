from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django import forms

from .models import UserProfile


class RegisterForm(UserCreationForm):
    email = forms.EmailField(required=True)

    class Meta:
        model = User
        fields = ("username", "email", "password1", "password2")

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data["email"]
        if commit:
            user.save()
        return user


class ProfileForm(forms.ModelForm):
    preferred_work_mode = forms.ChoiceField(
        choices=UserProfile._meta.get_field("preferred_work_mode").choices,
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="Preferred work mode",
    )

    class Meta:
        model = UserProfile
        fields = (
            "career_stage",
            "field_of_study",
            "experience_level",
            "current_role",
            "preferred_work_mode",
            "weekly_learning_hours",
            "ignore_past_degree_in_matching",
            "ai_resume_consent",
        )
        widgets = {
            "career_stage": forms.Select(attrs={"class": "form-select"}),
            "field_of_study": forms.Select(attrs={"class": "form-select"}),
            "experience_level": forms.Select(attrs={"class": "form-select"}),
            "current_role": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "e.g., Retail Supervisor, CS Undergrad, QA Analyst",
                "maxlength": 120,
            }),
            "weekly_learning_hours": forms.NumberInput(attrs={
                "class": "form-control",
                "min": 1,
                "max": 40,
                "placeholder": "e.g., 8",
            }),
            "ignore_past_degree_in_matching": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "ai_resume_consent": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
        labels = {
            "career_stage": "Career stage",
            "field_of_study": "Field of study / discipline",
            "experience_level": "Work experience level",
            "current_role": "Current or most recent role (optional)",
            "weekly_learning_hours": "Weekly learning hours (optional)",
            "ignore_past_degree_in_matching": "Don't weight my past field of study in career matches",
            "ai_resume_consent": "Share confirmed resume summary with AI Coach & Roadmap generator",
        }
        help_texts = {
            "ignore_past_degree_in_matching": (
                "Recommended for career changers: re-normalizes matches across interests and transferable skills."
            ),
            "ai_resume_consent": (
                "Only your reviewed skills, education, roles, and project titles are shared — never raw resume text."
            ),
            "weekly_learning_hours": "Used to pace your learning roadmap (1–40 hours/week).",
        }

    def clean_preferred_work_mode(self):
        return self.cleaned_data.get("preferred_work_mode") or "any"

    def clean_current_role(self):
        return " ".join((self.cleaned_data.get("current_role") or "").split())

    def clean_weekly_learning_hours(self):
        hours = self.cleaned_data.get("weekly_learning_hours")
        if hours is not None and not (1 <= hours <= 40):
            raise forms.ValidationError("Enter a number between 1 and 40 hours per week.")
        return hours
