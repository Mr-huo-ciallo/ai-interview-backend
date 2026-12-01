from __future__ import annotations

import copy
import difflib
import unicodedata
import re
from typing import Any

from services.career_rules import extract_skills
from services.resume_facts import (
    extract_metrics_from_text,
    fact_bank_to_resume_text,
    has_fact_bank_content,
    normalize_fact_bank,
)


_NUMBER_TOKEN_PATTERN = re.compile(r"\d+(?:\.\d+)?(?:\s*(?:%|％|倍|x|X|ms|秒|s|分钟|小时|个月|天|年|万元|万|亿|千|百|GB|TB|MB|QPS|TPS|RPS|DAU|MAU|PV|UV|w|W|k|K|M|G|人|家|个|项|次|条|元|\+))?")


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"[ \t]+", " ", str(value)).strip()


def _extract_numeric_tokens(text: str) -> list[str]:
    if not text:
        return []
    seen: set[str] = set()
    tokens: list[str] = []
    for match in _NUMBER_TOKEN_PATTERN.finditer(text):
        token = re.sub(r"\s+", "", match.group(0))
        if not token:
            continue
        # Ignore 4-digit calendar years like 2023/2026 when comparing metrics
        if re.fullmatch(r"20\d{2}|19\d{2}", token):
            continue
        key = token.casefold()
        if key not in seen:
            seen.add(key)
            tokens.append(token)
    return tokens


def _numeric_core(token: str) -> str:
    match = re.match(r"\d+(?:\.\d+)?", token)
    return match.group(0) if match else token


def _find_unverified_numbers(candidate_text: str, allowed_source_text: str) -> list[str]:
    allowed_tokens = _extract_numeric_tokens(allowed_source_text)
    allowed_exact = {tok.casefold() for tok in allowed_tokens}
    allowed_cores = {_numeric_core(tok) for tok in allowed_tokens}

    unverified: list[str] = []
    seen: set[str] = set()
    for token in _extract_numeric_tokens(candidate_text):
        key = token.casefold()
        if key in allowed_exact or _numeric_core(token) in allowed_cores:
            continue
        if key not in seen:
            seen.add(key)
            unverified.append(token)
    return unverified


def index_fact_bank(facts: dict) -> dict[str, dict]:
    normalized = normalize_fact_bank(facts)
    index: dict[str, dict] = {}
    for exp in normalized["experience"]:
        entry_title = " · ".join(v for v in (exp["company"], exp["title"]) if v) or exp["id"]
        for fact in exp["facts"]:
            index[fact["id"]] = {
                "factId": fact["id"],
                "section": "experience",
                "entryId": exp["id"],
                "entryTitle": entry_title,
                "text": fact["text"],
                "metrics": list(fact["metrics"]),
            }
    for proj in normalized["projects"]:
        entry_title = " · ".join(v for v in (proj["name"], proj["role"]) if v) or proj["id"]
        for fact in proj["facts"]:
            index[fact["id"]] = {
                "factId": fact["id"],
                "section": "projects",
                "entryId": proj["id"],
                "entryTitle": entry_title,
                "text": fact["text"],
                "metrics": list(fact["metrics"]),
            }
    return index


def _allowed_skill_lookup(facts: dict, baseline_text: str) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for skill in facts.get("skills") or []:
        cleaned = _clean_text(skill)
        if cleaned:
            lookup[cleaned.casefold()] = cleaned
    for proj in facts.get("projects") or []:
        for tech in proj.get("technologies") or []:
            cleaned = _clean_text(tech)
            if cleaned and cleaned.casefold() not in lookup:
                lookup[cleaned.casefold()] = cleaned
    for skill in extract_skills(baseline_text or ""):
        if skill.casefold() not in lookup:
            lookup[skill.casefold()] = skill
    return lookup


def _job_keywords(job: dict, match: dict) -> list[str]:
    raw_terms: list[str] = []
    raw_terms.extend(match.get("matchedSkills") or [])
    raw_terms.extend(match.get("requiredSkills") or [])
    req_text = f"{job.get('title', '')} {job.get('requiredSkills', '')} {job.get('description', '')}"
    raw_terms.extend(extract_skills(req_text))
    for piece in re.split(r"[,，、;/|\s]+", str(job.get("requiredSkills") or "")):
        cleaned = piece.strip()
        if len(cleaned) >= 2:
            raw_terms.append(cleaned)
    seen: set[str] = set()
    keywords: list[str] = []
    for term in raw_terms:
        cleaned = _clean_text(term)
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            keywords.append(cleaned)
    return keywords


def _keyword_score(text: str, keywords: list[str]) -> int:
    lower = (text or "").casefold()
    return sum(1 for kw in keywords if kw.casefold() in lower)


def _reorder_skills_for_job(skills: list[str], keywords: list[str]) -> list[str]:
    kw_set = {kw.casefold() for kw in keywords}
    matched = [s for s in skills if s.casefold() in kw_set or any(kw in s.casefold() for kw in kw_set)]
    others = [s for s in skills if s not in matched]
    return matched + others


def _is_cosmetic_only_change(original: str, rewritten: str, keywords: list[str]) -> bool:
    def normalized(text):
        return "".join(c.casefold() for c in text if not c.isspace() and not unicodedata.category(c).startswith(("P", "S")))
    left, right = normalized(original), normalized(rewritten)
    if left == right:
        return True
    introduced = any(k.casefold() in rewritten.casefold() and k.casefold() not in original.casefold() for k in keywords if k)
    return not introduced and abs(len(left) - len(right)) <= 4 and difflib.SequenceMatcher(None, left, right).ratio() >= 0.94


def add_supplement_facts(facts_raw: dict, supplements: list[dict], job: dict, match: dict) -> tuple[dict, set[str]]:
    facts = normalize_fact_bank(facts_raw)
    entries = facts["projects"] + facts["experience"]
    if not entries:
        return facts, set()
    keywords = _job_keywords(job, match)
    entries.sort(key=lambda e: -_keyword_score(str(e), keywords))
    existing = {item["text"].strip().casefold() for entry in entries for item in entry["facts"]}
    ids = set(index_fact_bank(facts))
    added = set()
    counter = 1
    for item in supplements:
        answer = _clean_text(item.get("answer"))
        if not answer or answer.casefold() in existing:
            continue
        while f"sup-{counter}" in ids:
            counter += 1
        fact_id = f"sup-{counter}"
        target = next((entry for entry in entries if entry["id"] == item.get("targetEntryId")), entries[0])
        target["facts"].append({"id": fact_id, "text": answer, "metrics": extract_metrics_from_text(answer)})
        ids.add(fact_id)
        added.add(fact_id)
        existing.add(answer.casefold())
    return facts, added


def build_rule_tailor_followups(resume: dict, job: dict, match: dict) -> dict:
    facts = normalize_fact_bank(resume.get("facts"))
    keywords = _job_keywords(job, match)
    entries = facts["projects"] + facts["experience"]
    entries.sort(key=lambda e: -_keyword_score(str(e), keywords))
    focus = (match.get("missingSkills") or keywords or [job.get("title") or "岗位要求"])
    company = job.get("company") or "目标公司"
    job_title = job.get("title") or "目标岗位"
    expansion_angles = [
        ("补充业务场景", "服务的业务对象、实际使用场景，以及与该岗位职责相关的应用环节",
         "例：针对XX业务场景交付XX功能，为XX业务方提供XX服务"),
        ("补充工程交付", "实际负责的模块、接入的工具或接口，以及交付给业务方的功能或系统",
         "例：负责XX模块开发，接入XX接口，交付供XX业务方使用的XX功能"),
        ("补充量化指标", "真实记录的处理规模、性能或业务效果；有前后对比时补充原始值与结果值，无数据可只写交付物",
         "例：针对XX场景优化XX模块，将XX指标从X改善至Y（仅填写真实数据，无数据时改写实际交付物）"),
    ]
    questions = []
    if entries:
        for i in range(3):
            entry = entries[i % len(entries)]
            title = entry.get("name") or entry.get("company") or entry["id"]
            term = str(focus[i % len(focus)])
            angle, material, placeholder = expansion_angles[i]
            questions.append({"id": f"q-{i+1}", "targetEntryId": entry["id"], "targetEntryTitle": title,
                              "focus": term, "resumeAngle": angle,
                              "jdAlignment": f"{company}的{job_title}筛选关注{term}相关交付素材。"[:45],
                              "question": f"面向{company}的{job_title}，请为「{title}」补充可直接写入简历、与{term}相关的素材：{material}。仅填写实际做过的内容，未做过可直接留空。",
                              "placeholder": placeholder})
    indexed = index_fact_bank(facts)
    omissions = [{"factId": x["factId"], "entryTitle": x["entryTitle"], "text": x["text"], "reason": f"与{company}的{job_title}岗位关键词关联较弱，建议精简以留出篇幅呈现相关交付与成果"}
                 for x in indexed.values() if keywords and _keyword_score(x["text"], keywords) == 0]
    return {"source": "rule", "summary": f"围绕{company}的{job_title}职责，优先补充已有项目中的业务场景、工程交付与真实效果指标。建议精简与岗位关联较弱的内容，将篇幅用于相关实战成果。", "questions": questions, "suggestedOmissions": omissions}


def build_rule_tailored_draft(resume: dict, job: dict, match: dict, supplements: list[dict] | None = None, omittedFactIds: list[str] | None = None, added_ids: set[str] | None = None) -> dict:
    title = f"{job['company']} · {job['title']} · 事实定制简历"
    baseline_text = (resume.get("resumeText") or "").strip()
    raw_facts = resume.get("facts")

    if not has_fact_bank_content(raw_facts):
        return {
            "source": "rule",
            "title": title,
            "content": baseline_text,
            "baselineText": baseline_text,
            "usedFactBank": False,
            "factIdsUsed": [],
            "citations": [],
            "validation": {
                "verified": True,
                "totalCitations": 0,
                "rewrittenCount": 0, "omittedCount": 0, "addedCount": 0, "keptCount": 0,
                "invalidFactIds": [],
                "unverifiedMetrics": [],
                "unverifiedEntities": [],
                "warnings": ["当前尚未建立结构化事实库，已返回原始简历；建议先在简历工作台沉淀事实库以启用溯源校验。"],
            },
            "structuredContent": None,
        }

    if supplements:
        raw_facts, new_ids = add_supplement_facts(raw_facts, supplements, job, match)
        added_ids = (added_ids or set()) | new_ids
    if omittedFactIds or added_ids:
        result = verify_and_assemble_tailored_draft(raw_facts, job, match, {}, baseline_text=baseline_text,
                                                    omitted_fact_ids=omittedFactIds, added_ids=added_ids)
        result["source"] = "fact_rule"
        return result
    facts = normalize_fact_bank(raw_facts)
    keywords = _job_keywords(job, match)
    structured = copy.deepcopy(facts)
    structured["skills"] = _reorder_skills_for_job(structured["skills"], keywords)

    citations: list[dict] = []
    fact_ids_used: list[str] = []

    for exp in structured["experience"]:
        entry_title = " · ".join(v for v in (exp["company"], exp["title"]) if v) or exp["id"]
        exp["facts"].sort(key=lambda item: (-_keyword_score(item["text"], keywords), item["id"]))
        for fact in exp["facts"]:
            fact_ids_used.append(fact["id"])
            score = _keyword_score(fact["text"], keywords)
            citations.append({
                "factId": fact["id"],
                "section": "experience",
                "entryId": exp["id"],
                "entryTitle": entry_title,
                "originalText": fact["text"],
                "rewrittenText": fact["text"],
                "reason": "命中岗位关键词，已前置排序" if score > 0 else "保留原始真实事实",
                "changed": False,
                "action": "keep",
                "status": "verified",
                "warnings": [],
            })

    for proj in structured["projects"]:
        entry_title = " · ".join(v for v in (proj["name"], proj["role"]) if v) or proj["id"]
        proj["facts"].sort(key=lambda item: (-_keyword_score(item["text"], keywords), item["id"]))
        for fact in proj["facts"]:
            fact_ids_used.append(fact["id"])
            score = _keyword_score(fact["text"], keywords)
            citations.append({
                "factId": fact["id"],
                "section": "projects",
                "entryId": proj["id"],
                "entryTitle": entry_title,
                "originalText": fact["text"],
                "rewrittenText": fact["text"],
                "reason": "命中岗位关键词，已前置排序" if score > 0 else "保留原始真实事实",
                "changed": False,
                "action": "keep",
                "status": "verified",
                "warnings": [],
            })

    for section in ("projects", "experience"):
        structured[section].sort(key=lambda entry: -sum(_keyword_score(fact["text"], keywords) for fact in entry["facts"]))
    content = fact_bank_to_resume_text(structured)
    return {
        "source": "fact_rule",
        "title": title,
        "content": content,
        "baselineText": baseline_text or fact_bank_to_resume_text(facts),
        "usedFactBank": True,
        "factIdsUsed": fact_ids_used,
        "citations": citations,
        "validation": {
            "verified": True,
            "totalCitations": len(citations),
            "rewrittenCount": 0, "omittedCount": 0, "addedCount": 0, "keptCount": len(citations),
            "invalidFactIds": [],
            "unverifiedMetrics": [],
            "unverifiedEntities": [],
            "warnings": [],
        },
        "structuredContent": structured,
    }


def build_fact_tailor_llm_payload(resume: dict, job: dict, match: dict) -> dict:
    facts = normalize_fact_bank(resume.get("facts"))
    fact_index = index_fact_bank(facts)
    return {
        "jobTitle": job.get("title", ""),
        "company": job.get("company", ""),
        "jobRequirements": job.get("requiredSkills", ""),
        "jobDescription": job.get("description", ""),
        "match": match,
        "basic": facts["basic"],
        "skills": facts["skills"],
        "entries": [
            {"entryId": entry["id"], "entryTitle": entry.get("name") or entry.get("company") or entry["id"],
             "section": section}
            for section in ("projects", "experience") for entry in facts[section]
        ],
        "indexedFacts": list(fact_index.values()),
    }


def verify_and_assemble_tailored_draft(
    facts_raw: dict,
    job: dict,
    match: dict,
    llm_result: dict,
    baseline_text: str = "",
    omitted_fact_ids: list[str] | None = None,
    added_ids: set[str] | None = None,
) -> dict:
    facts = normalize_fact_bank(facts_raw)
    baseline = (baseline_text or "").strip() or fact_bank_to_resume_text(facts)
    fact_index = index_fact_bank(facts)
    allowed_skills = _allowed_skill_lookup(facts, baseline + " " + " ".join(x["text"] for x in fact_index.values()))
    keywords = _job_keywords(job, match)

    warnings: list[str] = []
    invalid_fact_ids: list[str] = []
    unverified_metrics: list[str] = []
    unverified_entities: list[str] = []

    # 1. Filter skills strictly against fact bank / baseline resume
    raw_selected_skills = llm_result.get("selectedSkills") if isinstance(llm_result.get("selectedSkills"), list) else []
    verified_skills: list[str] = []
    seen_skills: set[str] = set()
    for skill in raw_selected_skills:
        cleaned = _clean_text(skill)
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in allowed_skills:
            canonical = allowed_skills[key]
            if canonical.casefold() not in seen_skills:
                seen_skills.add(canonical.casefold())
                verified_skills.append(canonical)
        else:
            if cleaned not in unverified_entities:
                unverified_entities.append(cleaned)
    if unverified_entities:
        warnings.append(f"已拦截事实库中不存在的技能：{', '.join(unverified_entities)}")
    # Append remaining real skills so no user skill is accidentally lost
    for skill in (_reorder_skills_for_job(facts["skills"], keywords) if len(verified_skills) < 3 else []):
        if skill.casefold() not in seen_skills:
            seen_skills.add(skill.casefold())
            verified_skills.append(skill)

    # 2. Validate & map LLM rewrites by factId
    rewrite_map: dict[str, dict] = {}
    for item in llm_result.get("rewrites") or []:
        if not isinstance(item, dict):
            continue
        fact_id = _clean_text(item.get("factId"))
        rewritten_text = _clean_text(item.get("rewrittenText"))
        reason = _clean_text(item.get("reason"))
        if not fact_id or fact_id not in fact_index:
            if fact_id and fact_id not in invalid_fact_ids:
                invalid_fact_ids.append(fact_id)
            continue
        if not rewritten_text:
            continue
        rewrite_map[fact_id] = {
            "rewrittenText": rewritten_text,
            "reason": reason or "结合目标岗位关键词优化表达",
        }
    if invalid_fact_ids:
        warnings.append(f"已丢弃无效事实引用 ID：{', '.join(invalid_fact_ids)}")

    # 3. Validate tailored summary against whole fact bank numbers
    all_fact_source_text = " ".join(
        [
            baseline,
            facts["basic"].get("summary", ""),
            *[entry["text"] for entry in fact_index.values()],
        ]
    )
    tailored_summary = _clean_text(llm_result.get("summary"))
    if tailored_summary:
        summary_unverified = _find_unverified_numbers(tailored_summary, all_fact_source_text)
        if summary_unverified:
            for num in summary_unverified:
                if num not in unverified_metrics:
                    unverified_metrics.append(num)
            warnings.append(f"个人简介中包含事实库未出现的数据：{', '.join(summary_unverified)}，请人工复核。")
    else:
        tailored_summary = facts["basic"].get("summary", "")

    # 4. Assemble structured tailored resume & per-fact citations
    structured = copy.deepcopy(facts)
    structured["basic"]["summary"] = tailored_summary
    structured["skills"] = verified_skills

    citations: list[dict] = []
    fact_ids_used: list[str] = []

    requested = set(omitted_fact_ids or []) | set(llm_result.get("omittedFactIds") or [])
    omitted = requested & set(fact_index)
    if fact_index and len(omitted) == len(fact_index):
        omitted.remove(next(iter(fact_index)))
    added_ids = added_ids or set()

    def process_section(entries: list[dict], section_name: str):
        for entry in entries:
            if section_name == "experience":
                entry_title = " · ".join(v for v in (entry["company"], entry["title"]) if v) or entry["id"]
            else:
                entry_title = " · ".join(v for v in (entry["name"], entry["role"]) if v) or entry["id"]

            rebuilt_facts: list[dict] = []
            for fact in entry["facts"]:
                fact_id = fact["id"]
                original_text = fact["text"]
                rewrite = rewrite_map.get(fact_id)
                rewritten_text = rewrite["rewrittenText"] if rewrite else original_text
                reason = rewrite["reason"] if rewrite else "保留原始真实事实"

                action = "added" if fact_id in added_ids else "rewrite" if rewrite else "keep"
                if action == "rewrite" and _is_cosmetic_only_change(original_text, rewritten_text, keywords):
                    rewritten_text, action, reason = original_text, "keep", "原文已贴合，保持原样"
                if fact_id in omitted:
                    action, rewritten_text, reason = "omit", "", "按岗位相关性移除"
                item_warnings: list[str] = []
                extra_nums = _find_unverified_numbers(rewritten_text, original_text + " " + " ".join(fact_index[x]["text"] for x in added_ids if x in fact_index))
                if extra_nums:
                    for num in extra_nums:
                        if num not in unverified_metrics:
                            unverified_metrics.append(num)
                    item_warnings.append(f"出现原事实未包含的数字/指标：{', '.join(extra_nums)}")

                status = "warning" if item_warnings else "verified"
                if action != "omit":
                    fact_ids_used.append(fact_id)
                citations.append({
                    "factId": fact_id,
                    "section": section_name,
                    "entryId": entry["id"],
                    "entryTitle": entry_title,
                    "originalText": "" if action == "added" else original_text,
                    "rewrittenText": rewritten_text,
                    "action": action,
                    "reason": reason,
                    "changed": action != "keep",
                    "status": status,
                    "warnings": item_warnings,
                })
                if action == "omit":
                    continue
                rebuilt_facts.append({
                    "id": fact_id,
                    "text": rewritten_text,
                    "metrics": extract_metrics_from_text(rewritten_text) or list(fact["metrics"]),
                })
            # Prioritize JD-matching bullets first
            rebuilt_facts.sort(key=lambda item: (-_keyword_score(item["text"], keywords), item["id"]))
            entry["facts"] = rebuilt_facts

    process_section(structured["experience"], "experience")
    process_section(structured["projects"], "projects")
    for section, order_key in (("projects", "projectOrder"), ("experience", "experienceOrder")):
        order = llm_result.get(order_key) or []
        structured[section] = [entry for entry in structured[section] if entry["facts"]]
        structured[section].sort(key=lambda entry: (order.index(entry["id"]) if entry["id"] in order else len(order),
                                                     -sum(_keyword_score(f["text"], keywords) for f in entry["facts"])))

    if unverified_metrics:
        warnings.append(f"检测到 {len(unverified_metrics)} 处原事实未出现的数字/指标，保存前请核实。")

    content = fact_bank_to_resume_text(structured)
    title = _clean_text(llm_result.get("title")) or f"{job['company']} · {job['title']} · 事实定制简历"
    verified = not (invalid_fact_ids or unverified_metrics or unverified_entities)

    return {
        "source": "fact_llm",
        "title": title,
        "content": content,
        "baselineText": baseline,
        "usedFactBank": True,
        "factIdsUsed": fact_ids_used,
        "citations": citations,
        "validation": {
            "verified": verified,
            "totalCitations": len(citations),
            **{name + "Count": sum(c["action"] == action for c in citations) for name, action in (("rewritten", "rewrite"), ("omitted", "omit"), ("added", "added"), ("kept", "keep"))},
            "invalidFactIds": invalid_fact_ids,
            "unverifiedMetrics": unverified_metrics,
            "unverifiedEntities": unverified_entities,
            "warnings": warnings,
        },
        "structuredContent": structured,
    }


def verify_plain_tailored_draft(baseline_text: str, draft: dict) -> dict:
    content = (draft.get("content") or "").strip()
    unverified_metrics = _find_unverified_numbers(content, baseline_text or "")
    warnings: list[str] = [
        "当前基于纯文本简历生成，建议先在简历工作台建立结构化事实库以启用逐条 factId 溯源。"
    ]
    if unverified_metrics:
        warnings.append(f"草稿中出现原简历未包含的数字/指标：{', '.join(unverified_metrics)}，请人工核实。")
    return {
        "source": draft.get("source", "llm"),
        "title": draft.get("title", "JD 定制简历草稿"),
        "content": content,
        "baselineText": (baseline_text or "").strip(),
        "usedFactBank": False,
        "factIdsUsed": [],
        "citations": [],
        "validation": {
            "verified": not unverified_metrics,
            "totalCitations": 0,
            "rewrittenCount": 0, "omittedCount": 0, "addedCount": 0, "keptCount": 0,
            "invalidFactIds": [],
            "unverifiedMetrics": unverified_metrics,
            "unverifiedEntities": [],
            "warnings": warnings,
        },
        "structuredContent": None,
    }
