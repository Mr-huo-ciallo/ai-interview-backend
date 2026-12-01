import logging
import hashlib
import json
from collections import OrderedDict
from threading import Lock

import config
import llm_client
from models import UserModel

from fastapi import HTTPException
from pydantic import ValidationError

from crud import (
    complete_follow_up,
    create_follow_up,
    create_job,
    create_jobs,
    create_resume_version,
    delete_job,
    delete_resume_version,
    get_job_by_id,
    get_jobs_by_user,
    get_pending_follow_ups,
    get_resume_import_stats,
    get_resume_profile,
    get_role_recommendation_cache,
    save_role_recommendation_cache,
    get_resume_version_by_id,
    get_resume_versions,
    record_resume_import_log,
    save_resume_profile,
    save_resume_template_source,
    get_resume_template_source,
    update_job,
    update_job_status,
    update_resume_version,
)
from services.career_analytics import build_career_analytics
from services.resume_export import build_export_filename, render_ats_docx
from services.resume_facts import (
    empty_fact_bank,
    fact_bank_to_resume_text,
    has_fact_bank_content,
    normalize_fact_bank,
    summarize_fact_bank,
)
from services.resume_import import ResumeImportError, extract_facts_from_resume_text
from services.resume_tailor import (
    build_fact_tailor_llm_payload,
    build_rule_tailor_followups,
    add_supplement_facts,
    index_fact_bank,
    build_rule_tailored_draft,
    verify_and_assemble_tailored_draft,
    verify_plain_tailored_draft,
)
from services.weakness_profile import build_user_weakness_profile
from services import role_matcher
from services.career_rules import (
    build_daily_action_plan,
    build_job_interview_questions,
    build_job_preparation,
    parse_job_jd_rule,
    score_job_match,
)
from llm_client import (
    call_llm_for_daily_action_plan,
    call_llm_for_role_recommendations,
    call_llm_for_fact_tailored_resume,
    call_llm_for_jd_parse,
    call_llm_for_job_interview_questions,
    call_llm_for_job_preparation,
    call_llm_for_tailored_resume,
)
from llm_payloads import build_job_context
from schemas import JobCreateRequest


logger = logging.getLogger(__name__)
_PENDING_TEMPLATES = OrderedDict()
_PENDING_LOCK = Lock()

ALLOWED_JOB_STATUSES = {"saved", "applied", "interviewing", "offer", "rejected"}


class CareerService:
    def __init__(self, db, user_id: int):
        self.db = db
        self.user_id = user_id

    def _resume(self):
        return get_resume_profile(self.db, self.user_id)

    def _job(self, job_id: int):
        job = get_job_by_id(self.db, self.user_id, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="职位不存在")
        return job

    def _enriched_jobs(self, resume):
        jobs = get_jobs_by_user(self.db, self.user_id)
        segments = role_matcher.resume_segments(resume) if resume and jobs else []
        vectors = role_matcher.embed_texts([part["text"] for part in segments] + [role_matcher.job_text(job) for job in jobs]) if segments else None
        resume_vector = role_matcher.weighted_resume_vector(segments, vectors[:len(segments)]) if vectors else None
        return [
            {**job, "match": score_job_match(resume, job, [resume_vector, vectors[len(segments) + index]] if vectors else False)}
            for index, job in enumerate(jobs)
        ]

    def analytics(self):
        resume = self._resume()
        return build_career_analytics(self.db, self.user_id, resume, self._enriched_jobs(resume))

    def dashboard(self):
        resume = self._resume()
        enriched_jobs = self._enriched_jobs(resume)
        status_counts = {status: 0 for status in ALLOWED_JOB_STATUSES}
        for job in enriched_jobs:
            status = job["applicationStatus"]
            status_counts[status] = status_counts.get(status, 0) + 1
        average_match = (
            round(sum(job["match"]["score"] for job in enriched_jobs) / len(enriched_jobs))
            if enriched_jobs
            else 0
        )
        progressed_count = sum(status_counts[status] for status in ("applied", "interviewing", "offer", "rejected"))
        interview_count = status_counts["interviewing"] + status_counts["offer"]
        return {
            "resume": resume,
            "jobs": enriched_jobs,
            "resumeVersions": get_resume_versions(self.db, self.user_id, limit=20),
            "followUps": get_pending_follow_ups(self.db, self.user_id),
            "summary": {
                "jobCount": len(enriched_jobs),
                "averageMatch": average_match,
                "statusCounts": status_counts,
                "funnel": {
                    "stages": [
                        {"key": "saved", "label": "已收藏", "count": status_counts["saved"]},
                        {"key": "applied", "label": "已投递", "count": status_counts["applied"]},
                        {"key": "interviewing", "label": "进入面试", "count": status_counts["interviewing"]},
                        {"key": "offer", "label": "已获 Offer", "count": status_counts["offer"]},
                    ],
                    "progressedCount": progressed_count,
                    "interviewRate": round(interview_count / progressed_count * 100) if progressed_count else 0,
                    "offerRate": round(status_counts["offer"] / progressed_count * 100) if progressed_count else 0,
                },
            },
        }

    def role_recommendations(self, resume_text: str = "", target_role: str = "", force_refresh: bool = False):
        saved = self._resume() or {}
        text = (resume_text or "").strip()
        saved_request = bool(saved) and (not text or text == (saved.get("resumeText") or "").strip())
        text = text or (saved.get("resumeText") or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="请先保存简历后再获取岗位推荐")
        target_role = (target_role or "").strip() or (saved.get("targetRole", "") if saved_request else "")
        resume = {**saved, "resumeText": text, "targetRole": target_role} if saved_request else {"resumeText": text, "targetRole": target_role}
        fingerprint = hashlib.sha256(json.dumps({"strategy_version": "a-b-v2", "resumeText": text, "targetRole": target_role, "facts": resume.get("facts"), "embedding_mode": [config.OLLAMA_EMBEDDING_URL, config.OLLAMA_EMBEDDING_MODEL]}, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        cached = get_role_recommendation_cache(self.db, self.user_id) if saved_request and not force_refresh else None
        if cached and cached.get('hash') == fingerprint and isinstance(cached.get('result'), dict):
            result = dict(cached['result'])
            result['cached'] = True
            if result.get('analysisSource') == 'llm':
                result['analysisSource'] = 'llm_cached'
            return result
        segments = role_matcher.resume_segments(resume)
        roles = role_matcher.load_model()['roles']
        vectors = role_matcher.embed_texts([part['text'] for part in segments] + [role_matcher.ROLE_PROFILES[role]['prototypeText'] for role in roles]) if segments else None
        profile = {'segments': segments, 'vectors': vectors[:len(segments)] if vectors else []}
        profile['vector'] = role_matcher.weighted_resume_vector(segments, profile['vectors'])
        prototypes = dict(zip(roles, vectors[len(segments):])) if vectors else None
        result = role_matcher.recommend_roles(text, target_role, profile['vector'], resume, profile, prototypes)
        result['analysisSource'] = 'embedding' if profile['vector'] is not None else 'rule_fallback'
        result['cached'] = False
        llm_config = llm_client.get_effective_llm_config()
        llm_enabled = bool(llm_config.get('base_url') and llm_config.get('model') and (llm_config.get('api_key') or llm_config.get('provider') == 'custom'))
        llm_succeeded = False
        if llm_enabled:
            try:
                payload = {'facts': resume.get('facts'), 'resumeText': None if resume.get('facts') else role_matcher.clean_text(text), 'targetRole': target_role, 'recommendations': result['recommendations']}
                enrichment = call_llm_for_role_recommendations(payload)
                role_data = enrichment.get('roles') if isinstance(enrichment, dict) else None
                if not isinstance(enrichment.get('profileSummary'), str) or not isinstance(role_data, dict):
                    raise ValueError('invalid role recommendation enrichment')
                for key, value in role_data.items():
                    if key not in roles or not isinstance(value, dict) or not isinstance(value.get('reason'), str) or not isinstance(value.get('gapSummary'), str) or not isinstance(value.get('evidence'), list) or not all(isinstance(x, str) for x in value['evidence']):
                        raise ValueError('invalid role recommendation item')
                result['profileSummary'] = enrichment['profileSummary']
                for item in result['recommendations']:
                    if item['role'] in role_data:
                        item.update({key: role_data[item['role']][key] for key in ('reason', 'evidence', 'gapSummary')})
                result['analysisSource'] = 'llm'
                llm_succeeded = True
            except Exception:
                logger.warning('岗位推荐解释生成失败，已回退到后端分析', exc_info=True)
        if saved_request and (llm_succeeded or not llm_enabled):
            save_role_recommendation_cache(self.db, self.user_id, {'hash': fingerprint, 'result': result})
        return result

    def _pending_template_key(self):
        user = self.db.query(UserModel).filter(UserModel.id == self.user_id).first()
        return (self.user_id, user.created_at if user else None)

    def save_uploaded_template(self, template_meta: dict | None, docx_blob: bytes | None):
        if not template_meta:
            return
        key = self._pending_template_key()
        with _PENDING_LOCK:
            _PENDING_TEMPLATES[key] = (template_meta, docx_blob)
            _PENDING_TEMPLATES.move_to_end(key)
            while len(_PENDING_TEMPLATES) > 100:
                _PENDING_TEMPLATES.popitem(last=False)
        save_resume_template_source(self.db, self.user_id, template_meta, docx_blob)

    def save_resume(self, resume_text: str, target_role: str, facts: dict | None = None, template_meta: dict | None = None):
        normalized_facts = (
            normalize_fact_bank(facts, fallback_target_role=target_role)
            if facts is not None
            else None
        )
        cleaned_text = (resume_text or "").strip()
        if not cleaned_text and normalized_facts is not None and has_fact_bank_content(normalized_facts):
            cleaned_text = fact_bank_to_resume_text(normalized_facts)
        if not cleaned_text:
            raise HTTPException(status_code=400, detail="简历内容不能为空")
        effective_role = (target_role or "").strip()
        if not effective_role and normalized_facts is not None:
            effective_role = normalized_facts["basic"].get("targetRole", "")
        key = self._pending_template_key()
        with _PENDING_LOCK:
            pending = _PENDING_TEMPLATES.pop(key, None)
        effective_meta = template_meta or (pending[0] if pending else None)
        result = save_resume_profile(self.db, self.user_id, cleaned_text, effective_role,
                                     facts=normalized_facts, template_meta=effective_meta)
        if pending and (template_meta is None or template_meta == pending[0]):
            save_resume_template_source(self.db, self.user_id, pending[0], pending[1])
        return result

    def get_resume_facts(self):
        resume = self._resume()
        if not resume:
            empty = empty_fact_bank()
            return {
                "facts": empty,
                "factsSummary": summarize_fact_bank(empty),
                "resumeText": "",
                "targetRole": "",
                "skills": [],
                "updatedAt": "",
            }
        facts = resume.get("facts") or empty_fact_bank(resume.get("targetRole", ""))
        return {
            "facts": facts,
            "factsSummary": resume.get("factsSummary") or summarize_fact_bank(facts),
            "resumeText": resume.get("resumeText", ""),
            "targetRole": resume.get("targetRole", ""),
            "skills": resume.get("skills", []),
            "updatedAt": resume.get("updatedAt", ""),
        }

    def save_resume_facts(
        self,
        facts: dict,
        resume_text: str | None = None,
        sync_resume_text: bool = True,
    ):
        existing = self._resume()
        fallback_role = (existing or {}).get("targetRole", "")
        normalized = normalize_fact_bank(facts, fallback_target_role=fallback_role)
        if not has_fact_bank_content(normalized):
            raise HTTPException(status_code=400, detail="请至少填写一项有效的简历事实信息")

        target_role = normalized["basic"].get("targetRole", "") or fallback_role
        if sync_resume_text:
            final_text = fact_bank_to_resume_text(normalized)
        else:
            final_text = (
                (resume_text or "").strip()
                or ((existing or {}).get("resumeText", "").strip())
                or fact_bank_to_resume_text(normalized)
            )
        return save_resume_profile(
            self.db,
            self.user_id,
            final_text,
            target_role,
            facts=normalized,
        )

    def resolve_resume_extract_source(self, resume_text: str = "", target_role: str = "") -> tuple[str, str]:
        existing = self._resume()
        source_text = (resume_text or "").strip() or (existing or {}).get("resumeText", "").strip()
        effective_role = (target_role or "").strip() or (existing or {}).get("targetRole", "")
        if not source_text:
            raise HTTPException(status_code=400, detail="请先保存或输入简历文本，再抽取事实库")
        return source_text, effective_role

    def extract_resume_facts(self, resume_text: str = "", target_role: str = ""):
        source_text, effective_role = self.resolve_resume_extract_source(resume_text, target_role)
        try:
            return extract_facts_from_resume_text(source_text, effective_role)
        except ResumeImportError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    def record_import_attempt(
        self,
        file_type: str,
        status: str,
        extraction_method: str | None = None,
        failure_category: str | None = None,
        page_count: int = 0,
        warning_count: int = 0,
    ):
        record_resume_import_log(
            self.db,
            self.user_id,
            file_type=file_type,
            status=status,
            extraction_method=extraction_method,
            failure_category=failure_category,
            page_count=page_count,
            warning_count=warning_count,
        )

    def get_import_stats(self):
        return get_resume_import_stats(self.db, self.user_id)

    def add_job(self, data: dict):
        self._validate_job(data)
        job = create_job(self.db, self.user_id, data)
        return {**job, "match": score_job_match(self._resume(), job)}

    def parse_job_jd(self, raw_text: str, source_url: str = ""):
        cleaned = (raw_text or "").strip()
        if len(cleaned) < 10:
            raise HTTPException(status_code=400, detail="请粘贴至少 10 个字的职位描述文本")
        parsed = parse_job_jd_rule(cleaned, source_url)
        try:
            llm_parsed = call_llm_for_jd_parse(cleaned)
            merged = {
                **parsed,
                **{k: v for k, v in llm_parsed.items() if v},
                "source": "llm",
                "sourceUrl": (source_url or "").strip(),
            }
            parsed = merged
        except Exception:
            logger.warning("JD AI 解析失败，已回退到本地规则解析", exc_info=True)
        return parsed

    def preview_job_import(self, items: list[dict]):
        if not items:
            raise HTTPException(status_code=400, detail="JSON 中没有可导入的职位")
        if len(items) > 100:
            raise HTTPException(status_code=400, detail="单次最多导入 100 个职位")

        existing_keys = {self._job_key(job) for job in get_jobs_by_user(self.db, self.user_id)}
        file_keys = set()
        preview = []
        for index, raw_item in enumerate(items):
            errors = []
            normalized = None
            if not isinstance(raw_item, dict):
                errors.append("职位必须是 JSON 对象")
            else:
                try:
                    normalized = JobCreateRequest.model_validate(raw_item).model_dump()
                    self._validate_job(normalized)
                except ValidationError as exc:
                    errors.extend(error["msg"] for error in exc.errors())
                except HTTPException as exc:
                    errors.append(str(exc.detail))

            duplicate = False
            if normalized:
                key = self._job_key(normalized)
                duplicate = key in existing_keys or key in file_keys
                file_keys.add(key)
            preview.append({
                "index": index,
                "valid": not errors,
                "duplicate": duplicate,
                "errors": errors,
                "job": normalized or raw_item,
            })
        return {
            "items": preview,
            "summary": {
                "total": len(preview),
                "valid": sum(1 for item in preview if item["valid"] and not item["duplicate"]),
                "duplicate": sum(1 for item in preview if item["duplicate"]),
                "invalid": sum(1 for item in preview if not item["valid"]),
            },
        }

    def confirm_job_import(self, items: list[dict]):
        preview = self.preview_job_import(items)
        importable = [item["job"] for item in preview["items"] if item["valid"] and not item["duplicate"]]
        if not importable:
            raise HTTPException(status_code=400, detail="没有可导入的职位")
        created = create_jobs(self.db, self.user_id, importable)
        resume = self._resume()
        return {
            "jobs": [{**job, "match": score_job_match(resume, job)} for job in created],
            "importedCount": len(created),
            "skippedCount": len(items) - len(created),
        }

    def change_job_status(self, job_id: int, application_status: str):
        if application_status not in ALLOWED_JOB_STATUSES:
            raise HTTPException(status_code=400, detail="不支持的职位状态")
        job = update_job_status(self.db, self.user_id, job_id, application_status)
        if not job:
            raise HTTPException(status_code=404, detail="职位不存在")
        return {**job, "match": score_job_match(self._resume(), job)}

    def edit_job(self, job_id: int, data: dict):
        self._validate_job(data)
        job = update_job(self.db, self.user_id, job_id, data)
        if not job:
            raise HTTPException(status_code=404, detail="职位不存在")
        return {**job, "match": score_job_match(self._resume(), job)}

    def remove_job(self, job_id: int):
        if not delete_job(self.db, self.user_id, job_id):
            raise HTTPException(status_code=404, detail="职位不存在")

    def add_follow_up(self, job_id: int, due_at: str, note: str):
        if not due_at.strip() or not note.strip():
            raise HTTPException(status_code=400, detail="请填写跟进时间和跟进事项")
        self._job(job_id)
        return create_follow_up(self.db, self.user_id, job_id, due_at.strip(), note.strip())

    def finish_follow_up(self, follow_up_id: int):
        follow_up = complete_follow_up(self.db, self.user_id, follow_up_id)
        if not follow_up:
            raise HTTPException(status_code=404, detail="跟进事项不存在")
        return follow_up

    def prepare_job(self, job_id: int):
        resume = self._require_resume("请先保存简历，再生成职位准备建议")
        job = self._job(job_id)
        match = score_job_match(resume, job)
        preparation = build_job_preparation(resume, job, match)
        try:
            llm_result = call_llm_for_job_preparation(build_job_context(resume, job, match))
            if llm_result.get("summary"):
                preparation = llm_result
        except Exception:
            logger.warning("职位准备建议 AI 生成失败，已回退到规则建议", exc_info=True)
        return preparation

    def generate_resume_followups(self, job_id: int):
        resume = self._require_resume("请先保存简历，再生成追问")
        job = self._job(job_id)
        match = score_job_match(resume, job)
        fallback = build_rule_tailor_followups(resume, job, match)
        config_data = llm_client.get_effective_llm_config()
        enabled = config_data.get("base_url") and config_data.get("model") and (config_data.get("api_key") or config_data.get("provider") == "custom")
        if enabled:
            try:
                result = llm_client.call_llm_for_resume_tailor_followups(build_fact_tailor_llm_payload(resume, job, match))
                entries = {e["id"]: e for e in (resume.get("facts") or {}).get("projects", []) + (resume.get("facts") or {}).get("experience", [])}
                questions = []
                for q in result.get("questions", []):
                    if not isinstance(q, dict) or q.get("targetEntryId") not in entries or not q.get("question"):
                        continue
                    entry = entries[q["targetEntryId"]]
                    questions.append({"id": str(q.get("id") or f"q-{len(questions)+1}"),
                                      "targetEntryId": q["targetEntryId"],
                                      "targetEntryTitle": entry.get("name") or entry.get("company") or entry["id"],
                                      "focus": str(q.get("focus") or ""), "question": str(q["question"]),
                                      "jdAlignment": str(q.get("jdAlignment") or ""),
                                      "resumeAngle": str(q.get("resumeAngle") or ""),
                                      "placeholder": str(q.get("placeholder") or "请填写实际经历与成果")})
                questions = questions[:5]
                if len(questions) < 3:
                    raise ValueError("insufficient grounded questions")
                index = index_fact_bank(resume.get("facts"))
                omissions = [{"factId": o["factId"], "entryTitle": index[o["factId"]]["entryTitle"],
                              "text": index[o["factId"]]["text"], "reason": str(o.get("reason") or "与岗位关联较弱")}
                             for o in result.get("suggestedOmissions", []) if isinstance(o, dict) and o.get("factId") in index]
                fallback = {"source": "llm", "summary": result.get("summary", ""), "questions": questions, "suggestedOmissions": omissions}
            except Exception:
                logger.warning("简历追问生成失败，已回退规则", exc_info=True)
        return {"jobId": job_id, **fallback}

    def generate_resume_draft(self, job_id: int, data: dict | None = None):
        data = data or {}
        resume = self._require_resume("请先保存原始简历，再生成定制草稿")
        job = self._job(job_id)
        match = score_job_match(resume, job)
        supplements = data.get("supplements") or []
        omitted = data.get("omittedFactIds") or []
        added_ids = set()
        if has_fact_bank_content(resume.get("facts")) and supplements:
            facts, added_ids = add_supplement_facts(resume["facts"], supplements, job, match)
            resume = {**resume, "facts": facts}
            if added_ids and data.get("persistSupplements", True):
                save_resume_profile(self.db, self.user_id, resume["resumeText"], resume.get("targetRole", ""), facts=facts)
        baseline_draft = build_rule_tailored_draft(resume, job, match, omittedFactIds=omitted, added_ids=added_ids)
        if baseline_draft["usedFactBank"]:
            try:
                payload = build_fact_tailor_llm_payload(resume, job, match)
                payload.update(supplements=supplements, omittedFactIds=omitted)
                result = call_llm_for_fact_tailored_resume(payload)
                return verify_and_assemble_tailored_draft(resume["facts"], job, match, result,
                    baseline_text=baseline_draft["baselineText"], omitted_fact_ids=omitted, added_ids=added_ids)
            except Exception:
                logger.warning("事实约束定制简历 AI 生成失败，已回退到事实库规则重排", exc_info=True)
                return baseline_draft
        try:
            llm_plain = call_llm_for_tailored_resume(build_job_context(resume, job, match))
            return verify_plain_tailored_draft(resume.get("resumeText", ""), llm_plain)
        except Exception:
            logger.warning("定制简历草稿 AI 生成失败，已回退到原始简历", exc_info=True)
            return baseline_draft

    def generate_interview_questions(self, job_id: int):
        resume = self._require_resume("请先保存简历，再生成 JD 专项面试题")
        job = self._job(job_id)
        match = score_job_match(resume, job)
        questions = build_job_interview_questions(job, match)
        source = "rule"
        try:
            llm_questions = call_llm_for_job_interview_questions(build_job_context(resume, job, match))
            if llm_questions:
                questions = llm_questions
                source = "llm"
        except Exception:
            logger.warning("JD 专项面试题 AI 生成失败，已回退到规则题目", exc_info=True)
        return {"source": source, "questions": questions}

    def list_resume_versions(self, job_id: int | None = None):
        return get_resume_versions(self.db, self.user_id, job_id=job_id, limit=50)

    def save_resume_version(self, data: dict):
        if not data["title"].strip() or not data["content"].strip():
            raise HTTPException(status_code=400, detail="版本名称和简历内容不能为空")
        if data.get("jobId"):
            self._job(data["jobId"])
        return create_resume_version(self.db, self.user_id, data)

    def edit_resume_version(self, version_id: int, data: dict):
        if not data["title"].strip() or not data["content"].strip():
            raise HTTPException(status_code=400, detail="版本名称和简历内容不能为空")
        if data.get("jobId"):
            self._job(data["jobId"])
        updated = update_resume_version(self.db, self.user_id, version_id, data)
        if not updated:
            raise HTTPException(status_code=404, detail="简历版本不存在")
        return updated

    def remove_resume_version(self, version_id: int):
        if not delete_resume_version(self.db, self.user_id, version_id):
            raise HTTPException(status_code=404, detail="简历版本不存在")

    def export_resume_version_docx(self, version_id: int, template: str = "classic") -> tuple[bytes, str]:
        version = get_resume_version_by_id(self.db, self.user_id, version_id)
        if not version:
            raise HTTPException(status_code=404, detail="简历版本不存在")
        resume = self._resume()
        structured = (version.get("tailoredMeta") or {}).get("structuredContent")
        docx_bytes = render_ats_docx(
            title=version["title"],
            content=version["content"],
            structured=structured,
            fallback_facts=(resume or {}).get("facts"),
            template=template,
            source_docx_blob=get_resume_template_source(self.db, self.user_id)[1],
            citations=(version.get("tailoredMeta") or {}).get("citations"),
        )
        return docx_bytes, build_export_filename(version["title"], "docx")

    def export_custom_resume_docx(
        self,
        title: str,
        content: str = "",
        structured_content: dict | None = None,
        template: str = "classic",
        citations: list[dict] | None = None,
    ) -> tuple[bytes, str]:
        resume = self._resume()
        fallback_facts = (resume or {}).get("facts")
        effective_content = (content or "").strip()
        if not effective_content and not structured_content and not fallback_facts:
            raise HTTPException(status_code=400, detail="暂无可导出的简历内容")
        docx_bytes = render_ats_docx(
            title=title or "个人简历",
            content=effective_content,
            structured=structured_content,
            fallback_facts=fallback_facts,
            template=template,
            source_docx_blob=get_resume_template_source(self.db, self.user_id)[1],
            citations=citations,
        )
        return docx_bytes, build_export_filename(title or "个人简历", "docx")

    def action_plan(self):
        resume = self._resume()
        jobs = get_jobs_by_user(self.db, self.user_id)
        enriched_jobs = [{**job, "match": score_job_match(resume, job)} for job in jobs]
        plan = build_daily_action_plan(resume, enriched_jobs)
        try:
            llm_result = call_llm_for_daily_action_plan({
                "resume": resume,
                "jobs": enriched_jobs,
                "rulePlan": plan,
            })
            if llm_result.get("summary"):
                plan = llm_result
        except Exception:
            logger.warning("每日行动计划 AI 生成失败，已回退到规则计划", exc_info=True)
        profile = build_user_weakness_profile(self.db, self.user_id, limit=5)
        actions = plan.setdefault("actions", [])
        if not isinstance(actions, list):
            actions = plan["actions"] = []
        if profile["items"] and not any(isinstance(action, dict) and action.get("actionType") == "targeted_practice" for action in actions):
            top = profile["items"][0]
            actions.insert(0, {
                "priority": "P0",
                "title": f"针对「{top['topic']}」等薄弱项完成一次专项复练",
                "detail": f"近期模拟面试在「{top['topic']}」累计暴露 {top['count']} 次短板，建议立即完成 5 题靶向巩固。",
                "actionType": "targeted_practice",
                "role": top["role"],
                "topics": [item["topic"] for item in profile["items"][:3]],
            })
        return plan

    def _require_resume(self, detail: str):
        resume = self._resume()
        if not resume:
            raise HTTPException(status_code=400, detail=detail)
        return resume

    @staticmethod
    def _validate_job(data: dict):
        if not data["title"].strip() or not data["company"].strip():
            raise HTTPException(status_code=400, detail="职位名称和公司名称不能为空")

    @staticmethod
    def _job_key(data: dict):
        source_url = str(data.get("sourceUrl", "")).strip().casefold()
        if source_url:
            return ("url", source_url)
        return (
            "fields",
            str(data.get("company", "")).strip().casefold(),
            str(data.get("title", "")).strip().casefold(),
            str(data.get("location", "")).strip().casefold(),
        )
