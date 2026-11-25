from __future__ import annotations

import re
from typing import Any

from schemas import ResumeFactBank, ResumeStructuredData
from services.career_rules import extract_skills


_METRIC_PATTERN = re.compile(
    r"(?:"
    r"\d+(?:\.\d+)?\s*(?:%|％|倍|x|X)"
    r"|\d+(?:\.\d+)?\s*(?:ms|秒|s|分钟|小时|个月|天|年|万元|万|亿|千|百|GB|TB|MB|QPS|TPS|RPS|DAU|MAU|PV|UV|w|W|k|K|M|G|人|家|个|项|次|条|元)"
    r"|\d+(?:\.\d+)?\+"
    r")",
)


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"[ \t]+", " ", str(value)).strip()


def _dedupe_strings(items: list[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        text = _clean_text(raw)
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result


def extract_metrics_from_text(text: str) -> list[str]:
    cleaned = _clean_text(text)
    if not cleaned:
        return []
    matches = [re.sub(r"\s+", "", m.group(0)) for m in _METRIC_PATTERN.finditer(cleaned)]
    return _dedupe_strings(matches)[:6]


def _next_unique_id(preferred: str, prefix: str, used: set[str]) -> str:
    candidate = _clean_text(preferred)
    if candidate and candidate not in used:
        used.add(candidate)
        return candidate
    index = 1
    while f"{prefix}-{index}" in used:
        index += 1
    generated = f"{prefix}-{index}"
    used.add(generated)
    return generated


def _normalize_fact_items(items: list[Any], parent_id: str, used_fact_ids: set[str]) -> list[dict]:
    normalized: list[dict] = []
    for raw in items or []:
        if isinstance(raw, str):
            text = _clean_text(raw)
            preferred_id = ""
            raw_metrics: list[Any] = []
        elif isinstance(raw, dict):
            text = _clean_text(raw.get("text"))
            preferred_id = _clean_text(raw.get("id"))
            raw_metrics = raw.get("metrics") or []
        else:
            text = _clean_text(getattr(raw, "text", ""))
            preferred_id = _clean_text(getattr(raw, "id", ""))
            raw_metrics = getattr(raw, "metrics", []) or []

        if not text:
            continue
        metrics = _dedupe_strings(raw_metrics) or extract_metrics_from_text(text)
        fact_id = _next_unique_id(preferred_id, f"{parent_id}-f", used_fact_ids)
        normalized.append({
            "id": fact_id,
            "text": text,
            "metrics": metrics,
        })
    return normalized


def empty_fact_bank(target_role: str = "") -> dict:
    return {
        "basic": {
            "fullName": "",
            "email": "",
            "phone": "",
            "location": "",
            "targetRole": _clean_text(target_role),
            "summary": "",
        },
        "skills": [],
        "certifications": [],
        "education": [],
        "experience": [],
        "projects": [],
    }


def structured_to_fact_bank(structured: ResumeStructuredData | dict) -> dict:
    data = structured.model_dump() if isinstance(structured, ResumeStructuredData) else dict(structured or {})
    raw_bank = {
        "basic": {
            "fullName": data.get("fullName", ""),
            "email": data.get("email", ""),
            "phone": data.get("phone", ""),
            "location": data.get("location", ""),
            "targetRole": data.get("targetRole", ""),
            "summary": data.get("summary", ""),
        },
        "skills": data.get("skills") or [],
        "certifications": data.get("certifications") or [],
        "education": [
            {
                "school": item.get("school", ""),
                "degree": item.get("degree", ""),
                "major": item.get("major", ""),
                "startDate": item.get("startDate", ""),
                "endDate": item.get("endDate", ""),
                "highlights": item.get("highlights") or [],
            }
            for item in (data.get("education") or [])
            if isinstance(item, dict)
        ],
        "experience": [
            {
                "company": item.get("company", ""),
                "title": item.get("title", ""),
                "startDate": item.get("startDate", ""),
                "endDate": item.get("endDate", ""),
                "facts": [{"text": text} for text in (item.get("highlights") or [])],
            }
            for item in (data.get("experience") or [])
            if isinstance(item, dict)
        ],
        "projects": [
            {
                "name": item.get("name", ""),
                "role": item.get("role", ""),
                "startDate": item.get("startDate", ""),
                "endDate": item.get("endDate", ""),
                "technologies": item.get("technologies") or [],
                "facts": [{"text": text} for text in (item.get("highlights") or [])],
            }
            for item in (data.get("projects") or [])
            if isinstance(item, dict)
        ],
    }
    return normalize_fact_bank(raw_bank)


def normalize_fact_bank(raw: ResumeFactBank | dict | None, fallback_target_role: str = "") -> dict:
    if raw is None:
        return empty_fact_bank(fallback_target_role)
    data = raw.model_dump() if isinstance(raw, ResumeFactBank) else dict(raw)
    raw_basic = data.get("basic") if isinstance(data.get("basic"), dict) else {}

    target_role = _clean_text(raw_basic.get("targetRole")) or _clean_text(fallback_target_role)
    basic = {
        "fullName": _clean_text(raw_basic.get("fullName")),
        "email": _clean_text(raw_basic.get("email")),
        "phone": _clean_text(raw_basic.get("phone")),
        "location": _clean_text(raw_basic.get("location")),
        "targetRole": target_role,
        "summary": _clean_text(raw_basic.get("summary")),
    }

    used_edu_ids: set[str] = set()
    education: list[dict] = []
    for item in data.get("education") or []:
        if not isinstance(item, dict):
            continue
        entry = {
            "school": _clean_text(item.get("school")),
            "degree": _clean_text(item.get("degree")),
            "major": _clean_text(item.get("major")),
            "startDate": _clean_text(item.get("startDate")),
            "endDate": _clean_text(item.get("endDate")),
            "highlights": _dedupe_strings(item.get("highlights") or []),
        }
        if not any([entry["school"], entry["degree"], entry["major"], entry["highlights"]]):
            continue
        entry["id"] = _next_unique_id(item.get("id", ""), "edu", used_edu_ids)
        education.append(entry)

    used_exp_ids: set[str] = set()
    used_fact_ids: set[str] = set()
    experience: list[dict] = []
    for item in data.get("experience") or []:
        if not isinstance(item, dict):
            continue
        company = _clean_text(item.get("company"))
        title = _clean_text(item.get("title"))
        start_date = _clean_text(item.get("startDate"))
        end_date = _clean_text(item.get("endDate"))
        raw_facts = item.get("facts") if item.get("facts") is not None else item.get("highlights") or []
        if not any([company, title, raw_facts]):
            continue
        exp_id = _next_unique_id(item.get("id", ""), "exp", used_exp_ids)
        facts = _normalize_fact_items(raw_facts, exp_id, used_fact_ids)
        if not any([company, title, facts]):
            continue
        experience.append({
            "id": exp_id,
            "company": company,
            "title": title,
            "startDate": start_date,
            "endDate": end_date,
            "facts": facts,
        })

    used_proj_ids: set[str] = set()
    projects: list[dict] = []
    for item in data.get("projects") or []:
        if not isinstance(item, dict):
            continue
        name = _clean_text(item.get("name"))
        role = _clean_text(item.get("role"))
        start_date = _clean_text(item.get("startDate"))
        end_date = _clean_text(item.get("endDate"))
        technologies = _dedupe_strings(item.get("technologies") or [])
        raw_facts = item.get("facts") if item.get("facts") is not None else item.get("highlights") or []
        if not any([name, role, technologies, raw_facts]):
            continue
        proj_id = _next_unique_id(item.get("id", ""), "proj", used_proj_ids)
        facts = _normalize_fact_items(raw_facts, proj_id, used_fact_ids)
        if not any([name, role, technologies, facts]):
            continue
        projects.append({
            "id": proj_id,
            "name": name,
            "role": role,
            "startDate": start_date,
            "endDate": end_date,
            "technologies": technologies,
            "facts": facts,
        })

    return {
        "basic": basic,
        "skills": _dedupe_strings(data.get("skills") or []),
        "certifications": _dedupe_strings(data.get("certifications") or []),
        "education": education,
        "experience": experience,
        "projects": projects,
    }


def has_fact_bank_content(facts: dict | None) -> bool:
    if not isinstance(facts, dict):
        return False
    basic = facts.get("basic") or {}
    return any([
        any(_clean_text(basic.get(k)) for k in ("fullName", "email", "phone", "location", "summary")),
        bool(facts.get("skills")),
        bool(facts.get("certifications")),
        bool(facts.get("education")),
        bool(facts.get("experience")),
        bool(facts.get("projects")),
    ])


def summarize_fact_bank(facts: dict | None) -> dict:
    if not isinstance(facts, dict) or not has_fact_bank_content(facts):
        return {
            "hasFacts": False,
            "educationCount": 0,
            "experienceCount": 0,
            "projectCount": 0,
            "factCount": 0,
            "metricFactCount": 0,
            "skillCount": 0,
        }
    exp_facts = [fact for item in (facts.get("experience") or []) for fact in (item.get("facts") or [])]
    proj_facts = [fact for item in (facts.get("projects") or []) for fact in (item.get("facts") or [])]
    all_facts = exp_facts + proj_facts
    metric_facts = [fact for fact in all_facts if fact.get("metrics")]
    return {
        "hasFacts": True,
        "educationCount": len(facts.get("education") or []),
        "experienceCount": len(facts.get("experience") or []),
        "projectCount": len(facts.get("projects") or []),
        "factCount": len(all_facts),
        "metricFactCount": len(metric_facts),
        "skillCount": len(facts.get("skills") or []),
    }


def merge_resume_skills(resume_text: str, facts: dict | None) -> list[str]:
    combined: list[str] = []
    if isinstance(facts, dict):
        combined.extend(facts.get("skills") or [])
        for project in facts.get("projects") or []:
            combined.extend(project.get("technologies") or [])
    combined.extend(extract_skills(resume_text or ""))
    return _dedupe_strings(combined)


def fact_bank_to_resume_text(facts: dict) -> str:
    normalized = normalize_fact_bank(facts)
    basic = normalized["basic"]
    sections: list[str] = []

    header_lines: list[str] = []
    if basic["fullName"]:
        header_lines.append(basic["fullName"])
    if basic["targetRole"]:
        header_lines.append(f"目标岗位：{basic['targetRole']}")
    contacts = [v for v in (basic["phone"], basic["email"], basic["location"]) if v]
    if contacts:
        header_lines.append(" | ".join(contacts))
    if header_lines:
        sections.append("\n".join(header_lines))

    if basic["summary"]:
        sections.append(f"个人简介\n{basic['summary']}")

    if normalized["skills"]:
        sections.append(f"专业技能\n{'、'.join(normalized['skills'])}")

    if normalized["experience"]:
        lines = ["工作经历"]
        for exp in normalized["experience"]:
            period = " - ".join(v for v in (exp["startDate"], exp["endDate"]) if v)
            headline = " | ".join(v for v in (exp["company"], exp["title"], period) if v)
            if headline:
                lines.append(headline)
            for fact in exp["facts"]:
                lines.append(f"- {fact['text']}")
        sections.append("\n".join(lines))

    if normalized["projects"]:
        lines = ["项目经历"]
        for proj in normalized["projects"]:
            period = " - ".join(v for v in (proj["startDate"], proj["endDate"]) if v)
            headline = " | ".join(v for v in (proj["name"], proj["role"], period) if v)
            if headline:
                lines.append(headline)
            if proj["technologies"]:
                lines.append(f"技术栈：{'、'.join(proj['technologies'])}")
            for fact in proj["facts"]:
                lines.append(f"- {fact['text']}")
        sections.append("\n".join(lines))

    if normalized["education"]:
        lines = ["教育经历"]
        for edu in normalized["education"]:
            period = " - ".join(v for v in (edu["startDate"], edu["endDate"]) if v)
            headline = " | ".join(v for v in (edu["school"], edu["degree"], edu["major"], period) if v)
            if headline:
                lines.append(headline)
            for highlight in edu["highlights"]:
                lines.append(f"- {highlight}")
        sections.append("\n".join(lines))

    if normalized["certifications"]:
        sections.append(f"证书与荣誉\n{'、'.join(normalized['certifications'])}")

    return "\n\n".join(sections).strip()
