from django.shortcuts import render
from django.views.decorators.http import require_GET


@require_GET
def landing(request):
    return render(request, "public/landing.html")


@require_GET
def demo(request):
    """Read-only sample walkthrough for visitors before creating an account."""
    sample = {
        "persona": "Aina · Career Changer (Operations Coordinator -> Data Analytics)",
        "riasec": [("I", 88), ("C", 76), ("E", 64), ("S", 58), ("A", 42), ("R", 38)],
        "matches": [
            {
                "title": "Data Analyst",
                "industry": "Data & AI",
                "score": 84.5,
                "interest": 82.0,
                "skill": 87.5,
                "matched": [("SQL", "Resume"), ("Python", "Resume"), ("Excel Reporting", "Self-rated"), ("Data Visualization", "Resume")],
                "explore": ["Power BI", "Statistical Testing", "ETL Pipelines"],
                "why": "Strong Investigative/Conventional interest alignment with 4 confirmed canonical skills; past degree excluded by career-changer preference.",
            },
            {
                "title": "Business Intelligence Analyst",
                "industry": "Business",
                "score": 78.2,
                "interest": 75.0,
                "skill": 81.8,
                "matched": [("SQL", "Resume"), ("Dashboard Design", "Self-rated"), ("Stakeholder Communication", "Resume")],
                "explore": ["Looker / Tableau", "Data Modeling"],
                "why": "Combines confirmed operations reporting experience with SQL and analytical interests.",
            },
        ],
        "jd_match": {
            "role": "Junior Data Analyst",
            "company": "Sample Tech Sdn Bhd",
            "overlap": 75,
            "matched": ["Python", "SQL", "Data Visualization"],
            "missing": ["Power BI"],
            "bullet": "Under 'Operations Coordinator', quantify weekly reporting hours saved using your automated Python + SQL pipeline.",
        },
        "interview": {
            "clarity": 4,
            "relevance": 5,
            "depth": 4,
            "impact": 4,
            "overall": 4.3,
        },
    }
    return render(request, "public/demo.html", {"sample": sample})


@require_GET
def privacy(request):
    return render(request, "public/privacy.html")


@require_GET
def terms(request):
    return render(request, "public/terms.html")


@require_GET
def ai_disclosure(request):
    return render(request, "public/ai_disclosure.html")
