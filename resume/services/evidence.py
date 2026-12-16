"""Read-only bridge exposing owner-confirmed resume evidence to downstream apps.

Privacy & provenance contract:
- Only reads from the user's explicitly selected `UserProfile.active_resume`.
- Verifies document ownership, COMPLETED status, and current-source analysis match.
- Includes ONLY suggestions with review_state in (CONFIRMED, CORRECTED) and
  support != UNSUPPORTED. Never exposes pending, rejected, unsupported items,
  or raw `extracted_text`.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json

from django.views.decorators.debug import sensitive_variables

from resume.models import ResumeDocument, ResumeSuggestion
from resume.services.intelligence import source_matches


MAX_CONFIRMED_SKILLS = 60
MAX_CONFIRMED_RECORDS = 12


@dataclass(frozen=True)
class ResumeSkillEvidence:
    suggestion_id: str
    skill_id: int | None
    name: str
    surface_value: str
    method: str
    review_state: str


@dataclass(frozen=True)
class ResumeRecordEvidence:
    suggestion_id: str
    category: str
    value: str
    fields: dict
    review_state: str


@dataclass(frozen=True)
class ResumeEvidenceSnapshot:
    document_id: str
    filename: str
    analysis_id: str
    analysis_revision: int
    extractor_version: str
    skills: tuple[ResumeSkillEvidence, ...]
    education: tuple[ResumeRecordEvidence, ...]
    experience: tuple[ResumeRecordEvidence, ...]
    projects: tuple[ResumeRecordEvidence, ...]
    checksum: str

    @property
    def has_confirmed_evidence(self) -> bool:
        return bool(self.skills or self.education or self.experience or self.projects)

    def as_fingerprint_payload(self) -> dict:
        return {
            "document_id": self.document_id,
            "analysis_id": self.analysis_id,
            "analysis_revision": self.analysis_revision,
            "skills": [
                {"skill_id": s.skill_id, "name": s.name, "review_state": s.review_state}
                for s in self.skills
            ],
            "education_count": len(self.education),
            "experience_count": len(self.experience),
            "project_count": len(self.projects),
        }

    def ai_summary_lines(self) -> list[str]:
        """Structured, PII-free summary suitable for opt-in LLM context."""
        lines: list[str] = []
        if self.skills:
            skill_names = ", ".join(s.name for s in self.skills[:30])
            lines.append(f"Confirmed resume skills ({len(self.skills)}): {skill_names}")
        if self.education:
            edu_parts = []
            for item in self.education[:5]:
                inst = item.fields.get("institution", "")
                edu_parts.append(f"{item.value} ({inst})" if inst else item.value)
            lines.append("Confirmed education: " + "; ".join(edu_parts))
        if self.experience:
            exp_parts = []
            for item in self.experience[:6]:
                employer = item.fields.get("employer", "")
                dates = item.fields.get("dates", "")
                label = f"{item.value} at {employer}" if employer else item.value
                if dates:
                    label += f" ({dates})"
                exp_parts.append(label)
            lines.append("Confirmed work experience: " + "; ".join(exp_parts))
        if self.projects:
            proj_parts = []
            for item in self.projects[:6]:
                tech = item.fields.get("technologies", "")
                proj_parts.append(f"{item.value} [{tech}]" if tech else item.value)
            lines.append("Confirmed projects: " + "; ".join(proj_parts))
        return lines


def _sanitize_fields(raw_fields: dict) -> dict:
    """Keep only bounded string field values; exclude email/phone-like keys."""
    if not isinstance(raw_fields, dict):
        return {}
    cleaned = {}
    blocked = {"email", "phone", "address", "ic", "nric", "contact"}
    for key, value in raw_fields.items():
        if not isinstance(key, str) or key.lower() in blocked:
            continue
        if isinstance(value, str):
            text = " ".join(value.split())[:240]
            if text:
                cleaned[key] = text
    return cleaned


@sensitive_variables()
def active_resume_evidence(user) -> ResumeEvidenceSnapshot | None:
    """Return owner-confirmed evidence for the user's active resume, or None."""
    from accounts.models import UserProfile

    profile = (
        UserProfile.objects
        .select_related("active_resume")
        .filter(user=user)
        .first()
    )
    if not profile or not profile.active_resume_id:
        return None
    return resume_evidence_for_document(user, profile.active_resume)


@sensitive_variables()
def resume_evidence_for_document(user, document: ResumeDocument) -> ResumeEvidenceSnapshot | None:
    """Return owner-confirmed evidence for a specific ResumeDocument, or None."""
    if document is None or document.owner_id != user.pk or document.status != ResumeDocument.Status.COMPLETED:
        return None

    # Find latest analysis matching the document's current source text & checksum.
    analysis = None
    for candidate in document.analyses.all()[:5]:
        if source_matches(candidate, document):
            analysis = candidate
            break
    if analysis is None:
        return None

    states = (
        ResumeSuggestion.ReviewState.CONFIRMED,
        ResumeSuggestion.ReviewState.CORRECTED,
    )
    suggestions = (
        analysis.suggestions
        .select_related("canonical_skill", "corrected_skill")
        .filter(review_state__in=states)
        .exclude(support=ResumeSuggestion.Support.UNSUPPORTED)
        .order_by("position")
    )

    skills: list[ResumeSkillEvidence] = []
    education: list[ResumeRecordEvidence] = []
    experience: list[ResumeRecordEvidence] = []
    projects: list[ResumeRecordEvidence] = []

    for item in suggestions:
        corrected = item.review_state == ResumeSuggestion.ReviewState.CORRECTED
        corr_dict = item.correction if isinstance(item.correction, dict) else {}

        if item.category == ResumeSuggestion.Category.SKILL:
            if len(skills) >= MAX_CONFIRMED_SKILLS:
                continue
            if corrected:
                skill_obj = item.corrected_skill
                name = (
                    skill_obj.name
                    if skill_obj
                    else str(corr_dict.get("value") or item.value).strip()[:255]
                )
                skill_id = skill_obj.pk if skill_obj else None
                method = "user_corrected_canonical" if skill_obj else "user_corrected_custom"
            else:
                skill_obj = item.canonical_skill
                name = skill_obj.name if skill_obj else item.value.strip()[:255]
                skill_id = skill_obj.pk if skill_obj else None
                method = item.method or "confirmed"
            if name:
                skills.append(
                    ResumeSkillEvidence(
                        suggestion_id=str(item.pk),
                        skill_id=skill_id,
                        name=name,
                        surface_value=item.value[:255],
                        method=method,
                        review_state=item.review_state,
                    )
                )
        else:
            raw_fields = dict(item.fields) if isinstance(item.fields, dict) else {}
            if corrected and isinstance(corr_dict.get("fields"), dict):
                raw_fields.update(corr_dict["fields"])
            value = (
                str(corr_dict.get("value") or item.value).strip()[:255]
                if corrected
                else item.value.strip()[:255]
            )
            if not value:
                continue
            record = ResumeRecordEvidence(
                suggestion_id=str(item.pk),
                category=item.category,
                value=value,
                fields=_sanitize_fields(raw_fields),
                review_state=item.review_state,
            )
            if item.category == ResumeSuggestion.Category.EDUCATION and len(education) < MAX_CONFIRMED_RECORDS:
                education.append(record)
            elif item.category == ResumeSuggestion.Category.EXPERIENCE and len(experience) < MAX_CONFIRMED_RECORDS:
                experience.append(record)
            elif item.category == ResumeSuggestion.Category.PROJECT and len(projects) < MAX_CONFIRMED_RECORDS:
                projects.append(record)

    payload = {
        "document_id": str(document.pk),
        "analysis_id": str(analysis.pk),
        "analysis_revision": analysis.revision,
        "skills": [(s.skill_id, s.name, s.review_state) for s in skills],
        "education": [(r.value, r.fields) for r in education],
        "experience": [(r.value, r.fields) for r in experience],
        "projects": [(r.value, r.fields) for r in projects],
    }
    checksum = hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()

    return ResumeEvidenceSnapshot(
        document_id=str(document.pk),
        filename=document.original_filename,
        analysis_id=str(analysis.pk),
        analysis_revision=analysis.revision,
        extractor_version=analysis.extractor_version,
        skills=tuple(skills),
        education=tuple(education),
        experience=tuple(experience),
        projects=tuple(projects),
        checksum=checksum,
    )


def resume_status_summary(user) -> dict:
    """Lightweight status dict for Dashboard, Profile, and Skills pages."""
    from accounts.models import UserProfile

    profile = (
        UserProfile.objects
        .select_related("active_resume")
        .filter(user=user)
        .first()
    )
    total_docs = ResumeDocument.objects.filter(owner=user).count()
    snapshot = active_resume_evidence(user)
    pending_count = 0
    if snapshot:
        pending_count = ResumeSuggestion.objects.filter(
            analysis_id=snapshot.analysis_id,
            review_state=ResumeSuggestion.ReviewState.PENDING,
        ).exclude(support=ResumeSuggestion.Support.UNSUPPORTED).count()

    return {
        "total_documents": total_docs,
        "has_active_resume": bool(snapshot),
        "active_document": profile.active_resume if (profile and profile.active_resume_id) else None,
        "snapshot": snapshot,
        "confirmed_skill_count": len(snapshot.skills) if snapshot else 0,
        "confirmed_record_count": (
            len(snapshot.education) + len(snapshot.experience) + len(snapshot.projects)
            if snapshot else 0
        ),
        "pending_review_count": pending_count,
        "ai_resume_consent": bool(profile and profile.ai_resume_consent),
    }
