from django.contrib import admin
from django.urls import path, include

from careercoach.health import healthz
from dashboard import public_views

urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path('resumes/', include('resume.urls')),
    path("admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("dashboard/", include("dashboard.urls")),
    path("assessment/", include("assessment.urls")),
    path("recommendations/", include("recommender.urls")),
    path("roadmap/", include("roadmap.urls")),
    path("chat/",    include("chatbot.urls")),
    path("jobs/",    include("jobmatch.urls")),
    path("interviews/", include("interviews.urls")),
    path("demo/", public_views.demo, name="demo"),
    path("privacy/", public_views.privacy, name="privacy"),
    path("terms/", public_views.terms, name="terms"),
    path("ai-disclosure/", public_views.ai_disclosure, name="ai_disclosure"),
    path("", public_views.landing, name="landing"),
]
