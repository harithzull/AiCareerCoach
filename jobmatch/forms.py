from django import forms

from jobmatch.services.matcher import MAX_JD_CHARS
from resume.models import ResumeDocument


class JobMatchForm(forms.Form):
    job_title = forms.CharField(
        max_length=160,
        label="Target job title",
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "e.g., Junior Data Analyst, Backend Engineer",
        }),
    )
    company_name = forms.CharField(
        max_length=160,
        required=False,
        label="Company (optional)",
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "e.g., Grab, Petronas, Acme Corp",
        }),
    )
    resume_document = forms.ModelChoiceField(
        queryset=ResumeDocument.objects.none(),
        required=False,
        label="Compare against resume (optional)",
        empty_label="Use active resume + self-rated skills",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    job_description = forms.CharField(
        max_length=MAX_JD_CHARS,
        label="Job description",
        widget=forms.Textarea(attrs={
            "class": "form-control",
            "rows": 10,
            "placeholder": "Paste the full job posting (responsibilities, requirements, preferred skills)…",
        }),
    )
    use_ai_tailoring = forms.BooleanField(
        required=False,
        initial=False,
        label="Generate AI-tailored bullet suggestions (optional)",
        help_text="Uses Groq AI when configured. Confirmed resume details are only shared if AI resume consent is enabled in your profile.",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["resume_document"].queryset = ResumeDocument.objects.filter(
            owner=user,
            status=ResumeDocument.Status.COMPLETED,
        ).order_by("-uploaded_at")

    def clean_job_title(self):
        title = " ".join(self.cleaned_data["job_title"].split())
        if not title:
            raise forms.ValidationError("Enter a job title.")
        return title

    def clean_job_description(self):
        text = self.cleaned_data["job_description"].strip()
        if len(text) < 30:
            raise forms.ValidationError("Paste at least 30 characters from the job description.")
        return text
