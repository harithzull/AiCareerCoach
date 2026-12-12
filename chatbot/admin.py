from django.contrib import admin
from .models import ChatThread


@admin.register(ChatThread)
class ChatThreadAdmin(admin.ModelAdmin):
    list_display = ("user", "title", "career", "created_at", "updated_at", "is_archived")
    list_filter = ("is_archived",)
    readonly_fields = ("id", "user", "title", "career", "created_at", "updated_at")

    def has_add_permission(self, request):
        return False
