from django.urls import path
from . import report_views, views

app_name = "dashboard"

urlpatterns = [
    path("", views.index, name="index"),
    path("report/", report_views.report_preview, name="report"),
    path("report/pdf/", report_views.report_pdf, name="report_pdf"),
]
