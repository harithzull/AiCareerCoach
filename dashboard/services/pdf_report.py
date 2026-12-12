"""Zero-dependency pure-Python PDF 1.4 Career Plan & Readiness Report builder."""
from __future__ import annotations

import json
import textwrap
from django.utils import timezone

from accounts.models import UserProfile
from assessment.models import UserResponse
from assessment.state import is_complete
from interviews.models import MockInterviewSession
from jobmatch.models import JobMatchAnalysis
from recommender.cache import get_cached_or_compute
from recommender.scoring import riasec_profile
from resume.services.evidence import active_resume_evidence
from roadmap.models import RoadmapProgress, SavedRoadmap


def _ascii_safe(text: str) -> str:
    """Normalize text cleanly into PDF WinAnsi-safe ASCII."""
    replacements = {
        "\u2014": "-", "\u2013": "-", "\u2018": "'", "\u2019": "'",
        "\u201c": '"', "\u201d": '"', "\u2022": "-", "\u00b7": "|",
        "\u2192": "->", "\u2194": "<->", "\u2713": "[x]", "\u2026": "...",
    }
    s = str(text or "")
    for src, dst in replacements.items():
        s = s.replace(src, dst)
    return s.encode("ascii", "replace").decode("ascii")


def _pdf_escape(text: str) -> str:
    safe = _ascii_safe(text)
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


class SimplePDFWriter:
    """Minimal, standards-compliant PDF 1.4 writer (A4, Helvetica + Helvetica-Bold)."""

    PAGE_W = 595
    PAGE_H = 842
    MARGIN_X = 48
    TOP_Y = 790
    BOTTOM_Y = 64

    def __init__(self, header_title: str, footer_note: str):
        self.header_title = header_title
        self.footer_note = footer_note
        self.pages: list[list[str]] = []
        self.y = self.TOP_Y
        self._new_page(first=True)

    def _new_page(self, *, first: bool = False):
        cmds: list[str] = []
        if first:
            # Deep moss header banner (#1e3f34)
            cmds.append("0.118 0.247 0.204 rg")
            cmds.append(f"0 {self.PAGE_H - 92} {self.PAGE_W} 92 re f")
            cmds.append("1 1 1 rg")
            cmds.append("BT /F2 20 Tf 48 796 Td (" + _pdf_escape(self.header_title) + ") Tj ET")
            cmds.append("0.78 0.86 0.82 rg")
            cmds.append("BT /F1 9.5 Tf 48 774 Td (CareerCoach Personalised Career Plan & Readiness Report) Tj ET")
            self.y = self.PAGE_H - 120
        else:
            cmds.append("0.42 0.39 0.34 rg")
            cmds.append("BT /F1 8.5 Tf 48 812 Td (" + _pdf_escape(self.header_title) + ") Tj ET")
            cmds.append("0.85 0.81 0.74 RG 0.6 w 48 804 m 547 804 l S")
            self.y = 784
        self.pages.append(cmds)

    def _ensure_space(self, needed: float):
        if self.y - needed < self.BOTTOM_Y:
            self._new_page(first=False)

    def section(self, title: str):
        self._ensure_space(36)
        self.y -= 8
        cmds = self.pages[-1]
        cmds.append("0.184 0.369 0.306 rg")
        cmds.append(f"BT /F2 12.5 Tf {self.MARGIN_X} {self.y:.1f} Td ({_pdf_escape(title)}) Tj ET")
        self.y -= 6
        cmds.append(f"0.84 0.81 0.74 RG 0.7 w {self.MARGIN_X} {self.y:.1f} m {self.PAGE_W - self.MARGIN_X} {self.y:.1f} l S")
        self.y -= 14

    def paragraph(self, text: str, *, bold: bool = False, size: float = 9.8, indent: float = 0, muted: bool = False):
        max_chars = max(35, int((self.PAGE_W - 2 * self.MARGIN_X - indent) / (size * 0.52)))
        wrapped = textwrap.wrap(_ascii_safe(text), width=max_chars) or [""]
        line_h = size + 4.2
        font = "/F2" if bold else "/F1"
        color = "0.42 0.39 0.34 rg" if muted else "0.08 0.13 0.11 rg"
        for line in wrapped:
            self._ensure_space(line_h + 2)
            cmds = self.pages[-1]
            cmds.append(color)
            cmds.append(f"BT {font} {size:.1f} Tf {self.MARGIN_X + indent:.1f} {self.y:.1f} Td ({_pdf_escape(line)}) Tj ET")
            self.y -= line_h
        self.y -= 3

    def bullet(self, text: str, *, size: float = 9.5):
        self.paragraph(f"- {text}", size=size, indent=10)

    def build(self) -> bytes:
        total_pages = len(self.pages)
        # Stamp page footers
        for idx, cmds in enumerate(self.pages, 1):
            cmds.append("0.85 0.81 0.74 RG 0.5 w 48 46 m 547 46 l S")
            cmds.append("0.42 0.39 0.34 rg")
            cmds.append(f"BT /F1 8 Tf 48 32 Td ({_pdf_escape(self.footer_note)}) Tj ET")
            cmds.append(f"BT /F1 8 Tf 500 32 Td (Page {idx} of {total_pages}) Tj ET")

        objects: list[bytes] = []

        def add_obj(body: bytes) -> int:
            objects.append(body)
            return len(objects)

        font_regular = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        font_bold = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")

        page_ids: list[int] = []
        pages_placeholder = add_obj(b"")  # will be filled after pages are added

        for cmds in self.pages:
            stream_bytes = ("\n".join(cmds) + "\n").encode("latin-1", "replace")
            content_id = add_obj(
                f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
                + stream_bytes
                + b"endstream"
            )
            page_id = add_obj(
                (
                    f"<< /Type /Page /Parent {pages_placeholder} 0 R "
                    f"/MediaBox [0 0 {self.PAGE_W} {self.PAGE_H}] "
                    f"/Resources << /Font << /F1 {font_regular} 0 R /F2 {font_bold} 0 R >> >> "
                    f"/Contents {content_id} 0 R >>"
                ).encode("ascii")
            )
            page_ids.append(page_id)

        kids = " ".join(f"{pid} 0 R" for pid in page_ids)
        objects[pages_placeholder - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
        catalog_id = add_obj(f"<< /Type /Catalog /Pages {pages_placeholder} 0 R >>".encode("ascii"))

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]
        for idx, obj in enumerate(objects, 1):
            offsets.append(len(out))
            out.extend(f"{idx} 0 obj\n".encode("ascii"))
            out.extend(obj)
            out.extend(b"\nendobj\n")

        xref_pos = len(out)
        out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        out.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        out.extend(
            (
                f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
                f"startxref\n{xref_pos}\n%%EOF\n"
            ).encode("ascii")
        )
        return bytes(out)


def build_career_report_context(user) -> dict:
    profile, _ = UserProfile.objects.get_or_create(user=user)
    has_assessment = is_complete(user)
    riasec_scores = []
    holland_code = ""
    self_skills = []

    if has_assessment:
        response = UserResponse.objects.select_related("active_session").prefetch_related(
            "riasec_answers__question", "skill_ratings"
        ).filter(user=user, completed_at__isnull=False).first()
        if response:
            raw_scores = riasec_profile(response)
            if response.active_session_id and isinstance(response.active_session.result, dict):
                display = response.active_session.result.get("scores", {})
                holland_code = response.active_session.result.get("holland_code", "")
                riasec_scores = sorted(
                    [(dim, display.get(dim, round(val * 100))) for dim, val in raw_scores.items()],
                    key=lambda x: -x[1],
                )
            else:
                riasec_scores = sorted(
                    [(dim, round(val * 100)) for dim, val in raw_scores.items()],
                    key=lambda x: -x[1],
                )
            self_skills = [
                f"{s.skill_name} ({s.rating}/5)"
                for s in sorted(response.skill_ratings.all(), key=lambda r: -r.rating)[:15]
            ]

    recommendations = []
    if has_assessment and profile.is_complete():
        from django.conf import settings
        fast_v2 = (
            getattr(settings, "RECOMMENDATION_ENGINE", "v2") == "v2"
            and not getattr(settings, "RECOMMENDATION_SEMANTIC_ENABLED", False)
        )
        recommendations = get_cached_or_compute(user, top_n=5, compute=fast_v2)

    resume_evidence = active_resume_evidence(user)

    roadmaps = []
    for plan in SavedRoadmap.objects.filter(user=user, is_active=True).select_related("career").order_by("-created_at")[:5]:
        try:
            steps = json.loads(plan.steps_json)
        except (ValueError, TypeError):
            steps = []
        progress_map = {
            p.step_index: p
            for p in RoadmapProgress.objects.filter(user=user, career=plan.career)
        }
        step_rows = []
        for s in steps:
            if not isinstance(s, dict):
                continue
            idx = s.get("index", 0)
            prog = progress_map.get(idx)
            step_rows.append({
                "title": s.get("title", f"Step {idx + 1}"),
                "phase": s.get("phase", ""),
                "estimated_time": s.get("estimated_time", ""),
                "done": prog is not None,
                "evidence_url": prog.evidence_url if prog else "",
            })
        done_count = sum(1 for r in step_rows if r["done"])
        total = len(step_rows)
        roadmaps.append({
            "plan": plan,
            "steps": step_rows,
            "done": done_count,
            "total": total,
            "progress_pct": round(done_count / total * 100) if total else 0,
        })

    job_matches = list(JobMatchAnalysis.objects.filter(user=user)[:5])
    interviews = list(MockInterviewSession.objects.filter(user=user, status=MockInterviewSession.Status.COMPLETED)[:5])

    return {
        "generated_at": timezone.now(),
        "display_name": user.get_full_name() or user.username,
        "profile": profile,
        "has_assessment": has_assessment,
        "holland_code": holland_code,
        "riasec_scores": riasec_scores,
        "self_skills": self_skills,
        "resume_evidence": resume_evidence,
        "recommendations": recommendations,
        "roadmaps": roadmaps,
        "job_matches": job_matches,
        "interviews": interviews,
    }


def render_career_report_pdf(context: dict) -> bytes:
    pdf = SimplePDFWriter(
        header_title=f"Career Plan - {context['display_name']}",
        footer_note="CareerCoach | Uses adapted ESCO classification (European Commission). Scores are not success probabilities.",
    )
    profile = context["profile"]
    pdf.paragraph(
        f"Generated on {context['generated_at']:%Y-%m-%d %H:%M UTC}",
        size=9.0,
        muted=True,
    )

    pdf.section("1. Candidate Profile")
    stage = profile.get_career_stage_display() if profile.career_stage else "Not specified"
    pdf.bullet(f"Career stage: {stage}")
    if profile.current_role:
        pdf.bullet(f"Current / recent role: {profile.current_role}")
    pdf.bullet(f"Field of study: {profile.field_of_study or 'Not set'} | Experience: {profile.experience_level or 'Not set'}")
    if profile.weekly_learning_hours:
        pdf.bullet(f"Weekly learning budget: {profile.weekly_learning_hours} hours/week")
    if profile.ignore_past_degree_in_matching:
        pdf.bullet("Matching mode: Past field of study excluded (focusing on interests & transferable skills).")

    pdf.section("2. Assessment & Confirmed Skills")
    if context["riasec_scores"]:
        riasec_line = ", ".join(f"{k}={v}" for k, v in context["riasec_scores"])
        label = f"RIASEC interest profile (0-100 descriptive scale): {riasec_line}"
        if context["holland_code"]:
            label += f" | Code: {context['holland_code']}"
        pdf.paragraph(label)
    else:
        pdf.paragraph("Career assessment not completed yet.", muted=True)

    if context["self_skills"]:
        pdf.paragraph("Self-rated skills: " + ", ".join(context["self_skills"]))
    if context["resume_evidence"] and context["resume_evidence"].skills:
        res_names = ", ".join(s.name for s in context["resume_evidence"].skills[:25])
        pdf.paragraph(
            f"Resume-confirmed skills ({context['resume_evidence'].filename}, Rev {context['resume_evidence'].analysis_revision}): {res_names}"
        )

    pdf.section("3. Top Career Matches")
    if context["recommendations"]:
        for idx, rec in enumerate(context["recommendations"], 1):
            pdf.paragraph(
                f"{idx}. {rec['career'].title} ({rec['career'].industry}) - {rec['final_score']}/100 ranking points",
                bold=True,
            )
            pdf.paragraph(
                f"Interest: {rec['interest_pct']}/100 | Skill: {rec['skill_pct']}/100 | Background: {rec['background_pct']}/100",
                indent=12,
                size=9.0,
                muted=True,
            )
            if rec.get("why"):
                pdf.paragraph(rec["why"], indent=12, size=9.2)
            if rec.get("missing_skills"):
                pdf.paragraph(
                    "Skills to confirm or explore: " + ", ".join(rec["missing_skills"][:8]),
                    indent=12,
                    size=9.0,
                )
    else:
        pdf.paragraph("Complete your profile and assessment to generate career matches.", muted=True)

    pdf.section("4. Active Learning Roadmaps")
    if context["roadmaps"]:
        for rm in context["roadmaps"]:
            plan = rm["plan"]
            pdf.paragraph(
                f"{plan.title} (Rev {plan.revision}) - {rm['done']}/{rm['total']} steps ({rm['progress_pct']}%)",
                bold=True,
            )
            for s in rm["steps"]:
                mark = "[x]" if s["done"] else "[ ]"
                line = f"{mark} [{s['phase']}] {s['title']}"
                if s["estimated_time"]:
                    line += f" ({s['estimated_time']})"
                if s["evidence_url"]:
                    line += f" - Proof: {s['evidence_url']}"
                pdf.paragraph(line, indent=12, size=9.0)
    else:
        pdf.paragraph("No active learning roadmaps saved yet.", muted=True)

    if context["job_matches"] or context["interviews"]:
        pdf.section("5. Job Application & Interview Readiness")
        for jm in context["job_matches"]:
            comp = f" at {jm.company_name}" if jm.company_name else ""
            pdf.bullet(
                f"JD Match: {jm.job_title}{comp} - {jm.match_score:.0f}% catalog skill overlap "
                f"({len(jm.matched_skills)} matched, {len(jm.missing_skills)} missing)"
            )
        for iv in context["interviews"]:
            overall = iv.summary.get("overall", "-") if isinstance(iv.summary, dict) else "-"
            pdf.bullet(
                f"Mock Interview: {iv.role_title} ({iv.get_interview_type_display()}) - Overall rubric: {overall}/5.0"
            )

    pdf.section("Notes & Attribution")
    pdf.paragraph(
        "Ranking points, skill overlap percentages, and rubric scores are guidance tools based on available evidence "
        "and are not probabilities of career or hiring success. This service uses an adapted subset of the ESCO "
        "classification of the European Commission with CareerCoach enrichment.",
        size=8.8,
        muted=True,
    )
    return pdf.build()
