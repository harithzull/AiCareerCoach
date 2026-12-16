from django.contrib import admin
from .models import JobMatchAnalysis


@admin.register(JobMatchAnalysis)
class JobMatchAnalysisAdmin(admin.ModelAdmin):
    list_display = ("user", "job_title", "company_name", "match_score", "tailoring_source", "created_at")
    list_filter = ("tailoring_source",)
    readonly_fields = ("id", "user", "job_title", "company_name", "match_score", "created_at")

    def has_add_permission(self, request):
        return False
