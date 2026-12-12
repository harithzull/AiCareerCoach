from django.contrib import admin
from .models import MockInterviewSession


@admin.register(MockInterviewSession)
class MockInterviewSessionAdmin(admin.ModelAdmin):
    list_display = ("user", "role_title", "interview_type", "difficulty", "status", "created_at")
    list_filter = ("status", "interview_type", "difficulty")
    readonly_fields = ("id", "user", "role_title", "status", "created_at", "completed_at")

    def has_add_permission(self, request):
        return False
