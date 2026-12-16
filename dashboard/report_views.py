from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from dashboard.services.pdf_report import build_career_report_context, render_career_report_pdf


@login_required
@require_GET
@never_cache
def report_preview(request):
    context = build_career_report_context(request.user)
    return render(request, "dashboard/report.html", context)


@login_required
@require_GET
@never_cache
def report_pdf(request):
    context = build_career_report_context(request.user)
    pdf_bytes = render_career_report_pdf(context)
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="CareerCoach-Career-Plan.pdf"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
