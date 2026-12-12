from django import forms

from interviews.models import MockInterviewSession
from jobmatch.models import JobMatchAnalysis
from recommender.models import Career


class StartInterviewForm(forms.Form):
    role_title = forms.CharField(
        max_length=160,
        label="Role you are practicing for",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Data Analyst, Software Engineer"}),
    )
    interview_type = forms.ChoiceField(
        choices=MockInterviewSession.InterviewType.choices,
        initial=MockInterviewSession.InterviewType.MIXED,
        label="Interview focus",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    difficulty = forms.ChoiceField(
        choices=MockInterviewSession.Difficulty.choices,
        initial=MockInterviewSession.Difficulty.ENTRY,
        label="Candidate level",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    question_count = forms.TypedChoiceField(
        choices=[(3, "Quick practice (3 questions)"), (5, "Full round (5 questions)")],
        coerce=int,
        initial=3,
        label="Session length",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    career = forms.ModelChoiceField(
        queryset=Career.objects.order_by("title"),
        required=False,
        label="Link catalog career (optional)",
        empty_label="None",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    job_match = forms.ModelChoiceField(
        queryset=JobMatchAnalysis.objects.none(),
        required=False,
        label="Link saved Job Match (optional)",
        empty_label="None",
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["job_match"].queryset = JobMatchAnalysis.objects.filter(user=user).order_by("-created_at")

    def clean_role_title(self):
        val = " ".join(self.cleaned_data["role_title"].split())
        if not val:
            raise forms.ValidationError("Enter a role title to practice for.")
        return val
