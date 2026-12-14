"""Deterministic JD skill extraction + grounded resume tailoring."""
from __future__ import annotations

import json
import logging
import re
from time import monotonic

from django.conf import settings

from accounts.models import UserProfile
from assessment.models import UserResponse
from jobmatch.models import JobMatchAnalysis
from recommender.models import Skill, SkillAlias
from recommender.normalization import normalize_label
from resume.intelligence.matching import Catalog, MATCH_PRIORITY
from resume.services.evidence import active_resume_evidence, resume_evidence_for_document

logger = logging.getLogger(__name__)

MAX_JD_CHARS = 15000
MAX_JD_LINES = 400
MAX_JD_SKILLS = 50
MAX_SAVED_MATCHES = 50

_PREFERRED_RE = re.compile(
    r"\b(?:preferred|nice[\s-]to[\s-]have|bonus|plus|desirable|advantageous|optional|good to have)\b",
    re.IGNORECASE,
)
_REQUIRED_RE = re.compile(
    r"\b(?:required|must[\s-]have|essential|mandatory|minimum qualifications?|requirements?|proficiency in|strong knowledge)\b",
    re.IGNORECASE,
)


class JobMatchLimitError(Exception):
    pass


def extract_jd_skills(jd_text: str) -> list[dict]:
    """Extract canonical catalog skills mentioned in a job description with line excerpts."""
    cleaned = (jd_text or "").replace("\r\n", "\n").replace("\r", "\n")[:MAX_JD_CHARS]
    if not cleaned.strip():
        return []

    deadline = monotonic() + 4.0

    def check_budget():
        if monotonic() > deadline:
            raise TimeoutError("JD extraction time budget exceeded")

    catalog = Catalog(check_budget)
    skill_names = dict(Skill.objects.values_list("pk", "name"))

    found: dict[int, dict] = {}
    section_kind = "mentioned"

    for raw_line in cleaned.splitlines()[:MAX_JD_LINES]:
        check_budget()
        line = raw_line.strip()[:2000]
        if not line:
            continue

        # Track section headings to classify requirement strength honestly.
        if len(line) <= 80:
            if _PREFERRED_RE.search(line):
                section_kind = "preferred"
            elif _REQUIRED_RE.search(line):
                section_kind = "required"

        line_kind = section_kind
        if _PREFERRED_RE.search(line):
            line_kind = "preferred"
        elif _REQUIRED_RE.search(line):
            line_kind = "required"

        for start, end, (ids, method, _alias_id) in catalog.matches(line):
            if method not in MATCH_PRIORITY or not ids:
                continue
            skill_id = ids[0]
            if skill_id in found:
                # Upgrade mentioned -> required if mentioned again in a required line
                if found[skill_id]["requirement_kind"] != "required" and line_kind == "required":
                    found[skill_id]["requirement_kind"] = "required"
                continue
            if len(found) >= MAX_JD_SKILLS:
                break
            excerpt = line[max(0, start - 35):min(len(line), end + 75)].strip()
            found[skill_id] = {
                "skill_id": skill_id,
                "name": skill_names.get(skill_id, line[start:end]),
                "surface": line[start:end],
                "method": method,
                "requirement_kind": line_kind,
                "excerpt": excerpt[:160],
            }

    order = {"required": 0, "mentioned": 1, "preferred": 2}
    return sorted(found.values(), key=lambda r: (order.get(r["requirement_kind"], 1), normalize_label(r["name"])))


def collect_user_skill_index(user, resume_document=None) -> tuple[dict[int, dict], object | None]:
    """Return ({skill_id: {name, sources}}, ResumeEvidenceSnapshot | None)."""
    evidence = (
        resume_evidence_for_document(user, resume_document)
        if resume_document is not None
        else active_resume_evidence(user)
    )

    canonical_by_norm = {}
    for pk, name in Skill.objects.order_by("pk").values_list("pk", "name"):
        norm = normalize_label(name)
        canonical_by_norm.setdefault(norm, []).append((pk, name))
    resolved = {norm: rows[0] for norm, rows in canonical_by_norm.items() if len(rows) == 1}
    for alias in SkillAlias.objects.select_related("skill").filter(kind="exact", review_status="reviewed"):
        if isinstance(alias.review_metadata, dict) and alias.review_metadata.get("evidence"):
            resolved.setdefault(alias.normalized_name, (alias.skill_id, alias.skill.name))

    index: dict[int, dict] = {}

    if evidence:
        for rs in evidence.skills:
            sid = rs.skill_id
            sname = rs.name
            if sid is None:
                hit = resolved.get(normalize_label(rs.name))
                if hit:
                    sid, sname = hit
            if sid is not None:
                entry = index.setdefault(sid, {"name": sname, "sources": []})
                if "resume_confirmed" not in entry["sources"]:
                    entry["sources"].append("resume_confirmed")

    response = UserResponse.objects.prefetch_related("skill_ratings").filter(user=user).first()
    if response:
        for sr in response.skill_ratings.all():
            hit = resolved.get(normalize_label(sr.skill_name))
            if hit:
                sid, sname = hit
                entry = index.setdefault(sid, {"name": sname, "sources": []})
                if "self_report" not in entry["sources"]:
                    entry["sources"].append("self_report")

    return index, evidence


def _fallback_tailoring(job_title: str, matched: list[dict], missing: list[dict], evidence) -> dict:
    req_missing = [m["name"] for m in missing if m.get("requirement_kind") == "required"]
    other_missing = [m["name"] for m in missing if m.get("requirement_kind") != "required"]
    matched_names = [m["name"] for m in matched]

    if matched_names:
        summary = (
            f"Your profile/resume already aligns on {len(matched_names)} catalog skill(s) for {job_title} "
            f"({', '.join(matched_names[:6])}). Focus your top resume bullets on concrete outcomes using these skills."
        )
    else:
        summary = (
            f"No confirmed resume or assessment skills overlapped with extracted catalog terms for {job_title}. "
            "Review your resume analysis or add relevant skills in your assessment if you already have them."
        )

    bullets = []
    if evidence and evidence.experience:
        first_exp = evidence.experience[0]
        top_skills = ", ".join(matched_names[:3]) or "relevant transferable skills"
        bullets.append({
            "anchor": first_exp.value,
            "suggestion": (
                f"Under '{first_exp.value}', lead with a concrete outcome demonstrating {top_skills}, "
                "using the exact terminology from the job posting where accurate."
            ),
        })
    if evidence and evidence.projects:
        first_proj = evidence.projects[0]
        top_skills = ", ".join(matched_names[:3]) or "tools mentioned in this role"
        bullets.append({
            "anchor": first_proj.value,
            "suggestion": (
                f"Highlight '{first_proj.value}' near the top of your resume and explicitly name the tools used ({top_skills}) "
                "plus the problem it solved."
            ),
        })
    if not bullets:
        bullets.append({
            "anchor": "Experience / Projects section",
            "suggestion": (
                "Lead each role or project with an action verb + tool/skill + measurable result, mirroring the matched keywords "
                "only where they reflect your real work."
            ),
        })

    gap_actions = []
    for name in req_missing[:4]:
        gap_actions.append(
            f"Required keyword '{name}' not yet confirmed: if you have used it, add it with evidence; otherwise build a small demo project or note transferable coursework."
        )
    for name in other_missing[:3]:
        gap_actions.append(
            f"Explore '{name}' — mentioned in the posting; even foundational familiarity helps in interviews."
        )
    if not gap_actions:
        gap_actions.append("All extracted catalog keywords are covered — tailor your summary and prepare concrete STAR examples for interviews.")

    return {
        "summary": summary,
        "priority_keywords": (req_missing + other_missing)[:8],
        "bullet_suggestions": bullets,
        "gap_actions": gap_actions,
        "grounding_note": "Generated locally from your confirmed skills and catalog keyword matching. Never add skills you cannot substantiate.",
    }


def _call_groq_tailoring(user, *, job_title, company_name, matched, missing, evidence) -> dict | None:
    from careercoach.security import consume_global_ai_budget

    api_key = getattr(settings, "GROQ_API_KEY", "").strip()
    if not api_key or not consume_global_ai_budget():
        return None
    profile = UserProfile.objects.filter(user=user).first()
    resume_lines = evidence.ai_summary_lines() if (evidence and evidence.has_confirmed_evidence) else ["No confirmed resume records provided."]
    prompt = "\n".join([
        "You are an honest, evidence-grounded ATS & resume tailoring advisor.",
        "STRICT RULES:",
        "1. NEVER fabricate experience, employers, degrees, metrics, or skills the candidate does not possess.",
        "2. Anchor every bullet rewrite suggestion strictly to the candidate's confirmed roles/projects listed below.",
        "3. For missing skills, recommend honest gap-closing actions (e.g., confirm existing experience, build a mini-project, or frame transferable skills).",
        "4. Return ONLY valid JSON (no markdown fences).",
        "",
        f"Target role: {job_title}" + (f" at {company_name}" if company_name else ""),
        f"Career stage: {profile.get_career_stage_display() if profile and profile.career_stage else 'Not specified'}",
        "Matched skills: " + (", ".join(m["name"] for m in matched) or "None"),
        "Missing JD skills: " + (", ".join(f"{m['name']} ({m['requirement_kind']})" for m in missing[:15]) or "None"),
        "Candidate confirmed background:",
        *resume_lines,
        "",
        'JSON schema: {"summary": "...", "priority_keywords": ["..."], "bullet_suggestions": [{"anchor": "...", "suggestion": "..."}], "gap_actions": ["..."]}',
    ])
    try:
        from groq import Groq
        with Groq(api_key=api_key, timeout=settings.GROQ_TIMEOUT_SECONDS, max_retries=0) as client:
            completion = client.chat.completions.create(
                model=settings.GROQ_MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=900,
                temperature=0.4,
            )
        raw = completion.choices[0].message.content.strip()
        if raw.startswith("```"):
            raw = raw.split("```", 2)[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.rsplit("```", 1)[0].strip()
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("summary"), str):
            raise ValueError("Invalid tailoring JSON")
        bullets = []
        for item in (data.get("bullet_suggestions") or [])[:5]:
            if isinstance(item, dict) and isinstance(item.get("anchor"), str) and isinstance(item.get("suggestion"), str):
                bullets.append({"anchor": item["anchor"][:160], "suggestion": item["suggestion"][:500]})
        return {
            "summary": data["summary"][:800],
            "priority_keywords": [str(k)[:100] for k in (data.get("priority_keywords") or [])[:10] if isinstance(k, str)],
            "bullet_suggestions": bullets,
            "gap_actions": [str(g)[:300] for g in (data.get("gap_actions") or [])[:6] if isinstance(g, str)],
            "grounding_note": "AI suggestions grounded in your confirmed resume summary. Verify every bullet reflects your real experience.",
        }
    except Exception as exc:
        logger.warning("Groq JD tailoring failed (%s)", type(exc).__name__)
        return None


def analyze_job_description(
    user,
    *,
    job_title: str,
    company_name: str,
    jd_text: str,
    resume_document=None,
    career=None,
    use_ai: bool = False,
) -> JobMatchAnalysis:
    if JobMatchAnalysis.objects.filter(user=user).count() >= MAX_SAVED_MATCHES:
        raise JobMatchLimitError(f"Delete an older job match before creating another (maximum {MAX_SAVED_MATCHES}).")

    extracted = extract_jd_skills(jd_text)
    user_skills, evidence = collect_user_skill_index(user, resume_document=resume_document)

    matched: list[dict] = []
    missing: list[dict] = []
    for item in extracted:
        sid = item["skill_id"]
        if sid in user_skills:
            matched.append({
                "skill_id": sid,
                "name": item["name"],
                "sources": user_skills[sid]["sources"],
                "requirement_kind": item["requirement_kind"],
                "excerpt": item["excerpt"],
            })
        else:
            missing.append({
                "skill_id": sid,
                "name": item["name"],
                "requirement_kind": item["requirement_kind"],
                "excerpt": item["excerpt"],
            })

    score = round((len(matched) / len(extracted)) * 100, 1) if extracted else 0.0

    profile = UserProfile.objects.filter(user=user).first()
    can_send_resume_to_ai = bool(use_ai and (evidence is None or (profile and profile.ai_resume_consent)))
    ai_advice = None
    if use_ai:
        ai_advice = _call_groq_tailoring(
            user,
            job_title=job_title,
            company_name=company_name,
            matched=matched,
            missing=missing,
            evidence=evidence if can_send_resume_to_ai else None,
        )

    if ai_advice:
        source = JobMatchAnalysis.TailoringSource.LLM
        advice = ai_advice
    else:
        source = JobMatchAnalysis.TailoringSource.FALLBACK
        advice = _fallback_tailoring(job_title, matched, missing, evidence)

    return JobMatchAnalysis.objects.create(
        user=user,
        job_title=job_title[:160],
        company_name=company_name[:160],
        job_description=jd_text[:MAX_JD_CHARS],
        career=career,
        resume_document=resume_document or (profile.active_resume if profile and profile.active_resume_id else None),
        resume_analysis_revision=evidence.analysis_revision if evidence else None,
        match_score=score,
        extracted_skills=extracted,
        matched_skills=matched,
        missing_skills=missing,
        tailoring_source=source,
        tailoring_advice=advice,
    )
