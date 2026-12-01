import json
from sqlalchemy.orm import Session
from models import (
    UserModel,
    HistoryRecordModel,
    InterviewQuestionModel,
    ResumeProfileModel,
    JobPostModel,
    ResumeVersionModel,
    JobFollowUpModel,
    ResumeImportLogModel,
)
from collections import Counter
from services.career_rules import (  # noqa: F401 - 兼容旧导入路径
    SKILL_CATALOG,
    build_daily_action_plan,
    build_job_interview_questions,
    build_job_preparation,
    extract_skills,
    score_job_match,
)
from services.resume_facts import (
    merge_resume_skills,
    normalize_fact_bank,
    summarize_fact_bank,
)


def _parse_facts_json(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    return normalize_fact_bank(parsed)


def _parse_template_meta(raw):
    try:
        value = json.loads(raw) if raw else None
        return value if isinstance(value, dict) else None
    except (TypeError, ValueError):
        return None


def save_resume_template_source(db, user_id, template_meta: dict, docx_blob: bytes | None = None):
    profile = db.query(ResumeProfileModel).filter(ResumeProfileModel.user_id == user_id).first()
    if profile:
        profile.source_template_meta_json = json.dumps(template_meta, ensure_ascii=False)
        profile.source_docx_blob = docx_blob
        db.commit()


def get_resume_template_source(db, user_id) -> tuple[dict | None, bytes | None]:
    profile = db.query(ResumeProfileModel).filter(ResumeProfileModel.user_id == user_id).first()
    return (_parse_template_meta(profile.source_template_meta_json), profile.source_docx_blob) if profile else (None, None)


def serialize_resume(item: ResumeProfileModel | None):
    if not item:
        return None
    facts = _parse_facts_json(item.facts_json)
    return {
        "id": item.id,
        "userId": item.user_id,
        "resumeText": item.resume_text,
        "skills": json.loads(item.skills_json or "[]"),
        "targetRole": item.target_role or "",
        "facts": facts,
        "templateMeta": _parse_template_meta(item.source_template_meta_json),
        "factsSummary": summarize_fact_bank(facts),
        "updatedAt": item.updated_at.isoformat() if item.updated_at else "",
    }


def get_resume_profile(db: Session, user_id: int):
    return serialize_resume(
        db.query(ResumeProfileModel).filter(ResumeProfileModel.user_id == user_id).first()
    )


def get_role_recommendation_cache(db: Session, user_id: int):
    profile = db.query(ResumeProfileModel).filter(ResumeProfileModel.user_id == user_id).first()
    try:
        value = json.loads(profile.role_recommendation_cache_json) if profile and profile.role_recommendation_cache_json else None
        return value if isinstance(value, dict) else None
    except (TypeError, ValueError):
        return None


def save_role_recommendation_cache(db: Session, user_id: int, value: dict):
    profile = db.query(ResumeProfileModel).filter(ResumeProfileModel.user_id == user_id).first()
    if profile:
        profile.role_recommendation_cache_json = json.dumps(value, ensure_ascii=False)
        db.commit()


def save_resume_profile(
    db: Session,
    user_id: int,
    resume_text: str,
    target_role: str = "",
    facts: dict | None = None,
    template_meta: dict | None = None,
):
    profile = db.query(ResumeProfileModel).filter(ResumeProfileModel.user_id == user_id).first()
    effective_facts = (
        normalize_fact_bank(facts, fallback_target_role=target_role)
        if facts is not None
        else _parse_facts_json(profile.facts_json if profile else None)
    )
    skills = merge_resume_skills(resume_text, effective_facts)
    facts_payload = json.dumps(effective_facts, ensure_ascii=False) if effective_facts is not None else None

    if profile:
        profile.role_recommendation_cache_json = None
        profile.resume_text = resume_text
        profile.skills_json = json.dumps(skills, ensure_ascii=False)
        profile.target_role = target_role
        if facts is not None:
            profile.facts_json = facts_payload
    else:
        profile = ResumeProfileModel(
            user_id=user_id,
            resume_text=resume_text,
            skills_json=json.dumps(skills, ensure_ascii=False),
            facts_json=facts_payload,
            target_role=target_role,
        )
        db.add(profile)
    if template_meta is not None:
        profile.source_template_meta_json = json.dumps(template_meta, ensure_ascii=False)
    db.commit()
    db.refresh(profile)
    return serialize_resume(profile)


def record_resume_import_log(
    db: Session,
    user_id: int,
    file_type: str,
    status: str,
    extraction_method: str | None = None,
    failure_category: str | None = None,
    page_count: int = 0,
    warning_count: int = 0,
):
    log = ResumeImportLogModel(
        user_id=user_id,
        file_type=(file_type or "unknown")[:20],
        status=(status or "failed")[:20],
        extraction_method=(extraction_method or "")[:50] or None,
        failure_category=(failure_category or "")[:50] or None,
        page_count=max(0, int(page_count or 0)),
        warning_count=max(0, int(warning_count or 0)),
    )
    db.add(log)
    db.commit()
    return log


def get_resume_import_stats(db: Session, user_id: int):
    rows = (
        db.query(ResumeImportLogModel)
        .filter(ResumeImportLogModel.user_id == user_id)
        .all()
    )
    total = len(rows)
    completed = sum(1 for row in rows if row.status == "completed")
    failed = sum(1 for row in rows if row.status == "failed")
    failure_rate = round(failed / total, 4) if total else 0.0

    scanned_failed = sum(
        1 for row in rows if row.status == "failed" and row.failure_category == "scanned_no_text"
    )
    scanned_rate = round(scanned_failed / total, 4) if total else 0.0

    by_file_type: dict[str, dict[str, int]] = {}
    failure_categories: dict[str, int] = {}
    for row in rows:
        bucket = by_file_type.setdefault(row.file_type, {"total": 0, "completed": 0, "failed": 0})
        bucket["total"] += 1
        if row.status == "completed":
            bucket["completed"] += 1
        else:
            bucket["failed"] += 1
        if row.status == "failed" and row.failure_category:
            failure_categories[row.failure_category] = failure_categories.get(row.failure_category, 0) + 1

    return {
        "totalCount": total,
        "completedCount": completed,
        "failedCount": failed,
        "failureRate": failure_rate,
        "scannedFailureCount": scanned_failed,
        "scannedFailureRate": scanned_rate,
        "ocrSampleMinimum": 50,
        "ocrRateThreshold": 0.1,
        "ocrThresholdReached": total >= 50 and scanned_rate >= 0.1,
        "byFileType": by_file_type,
        "failureCategories": failure_categories,
    }


def serialize_job(item: JobPostModel):
    return {
        "id": item.id,
        "userId": item.user_id,
        "title": item.title,
        "company": item.company,
        "location": item.location or "",
        "salary": item.salary or "",
        "requiredSkills": item.required_skills or "",
        "description": item.description or "",
        "sourceUrl": item.source_url or "",
        "applicationStatus": item.application_status,
        "createdAt": item.created_at.isoformat() if item.created_at else ""
    }


def _build_job(user_id: int, data: dict):
    return JobPostModel(
        user_id=user_id,
        title=data["title"].strip(),
        company=data["company"].strip(),
        location=data.get("location", "").strip(),
        salary=data.get("salary", "").strip(),
        required_skills=data.get("requiredSkills", "").strip(),
        description=data.get("description", "").strip(),
        source_url=data.get("sourceUrl", "").strip(),
    )


def create_job(db: Session, user_id: int, data: dict):
    job = _build_job(user_id, data)
    db.add(job)
    db.commit()
    db.refresh(job)
    return serialize_job(job)


def create_jobs(db: Session, user_id: int, items: list[dict]):
    jobs = [_build_job(user_id, data) for data in items]
    db.add_all(jobs)
    db.commit()
    for job in jobs:
        db.refresh(job)
    return [serialize_job(job) for job in jobs]


def get_jobs_by_user(db: Session, user_id: int):
    records = (
        db.query(JobPostModel)
        .filter(JobPostModel.user_id == user_id)
        .order_by(JobPostModel.id.desc())
        .all()
    )
    return [serialize_job(item) for item in records]


def get_job_by_id(db: Session, user_id: int, job_id: int):
    item = (
        db.query(JobPostModel)
        .filter(JobPostModel.id == job_id, JobPostModel.user_id == user_id)
        .first()
    )
    return serialize_job(item) if item else None


def update_job_status(db: Session, user_id: int, job_id: int, status: str):
    job = (
        db.query(JobPostModel)
        .filter(JobPostModel.id == job_id, JobPostModel.user_id == user_id)
        .first()
    )
    if not job:
        return None
    job.application_status = status
    db.commit()
    db.refresh(job)
    return serialize_job(job)


def update_job(db: Session, user_id: int, job_id: int, data: dict):
    job = (
        db.query(JobPostModel)
        .filter(JobPostModel.id == job_id, JobPostModel.user_id == user_id)
        .first()
    )
    if not job:
        return None
    job.title = data["title"].strip()
    job.company = data["company"].strip()
    job.location = data.get("location", "").strip()
    job.salary = data.get("salary", "").strip()
    job.required_skills = data.get("requiredSkills", "").strip()
    job.description = data.get("description", "").strip()
    job.source_url = data.get("sourceUrl", "").strip()
    db.commit()
    db.refresh(job)
    return serialize_job(job)


def delete_job(db: Session, user_id: int, job_id: int):
    job = (
        db.query(JobPostModel)
        .filter(JobPostModel.id == job_id, JobPostModel.user_id == user_id)
        .first()
    )
    if not job:
        return False
    db.delete(job)
    db.commit()
    return True


def _parse_tailored_meta(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def serialize_resume_version(item: ResumeVersionModel, job: JobPostModel | None = None):
    return {
        "id": item.id,
        "userId": item.user_id,
        "jobId": item.job_id,
        "jobTitle": job.title if job else "",
        "company": job.company if job else "",
        "title": item.title,
        "content": item.content,
        "source": item.source,
        "tailoredMeta": _parse_tailored_meta(item.tailored_meta_json),
        "createdAt": item.created_at.isoformat() if item.created_at else "",
        "updatedAt": (item.updated_at or item.created_at).isoformat() if (item.updated_at or item.created_at) else "",
    }


def create_resume_version(db: Session, user_id: int, data: dict):
    meta = data.get("tailoredMeta")
    version = ResumeVersionModel(
        user_id=user_id,
        job_id=data.get("jobId"),
        title=data["title"].strip(),
        content=data["content"].strip(),
        source=data.get("source", "manual"),
        tailored_meta_json=json.dumps(meta, ensure_ascii=False) if isinstance(meta, dict) else None,
    )
    db.add(version)
    db.commit()
    db.refresh(version)
    job = db.query(JobPostModel).filter(JobPostModel.id == version.job_id).first() if version.job_id else None
    return serialize_resume_version(version, job)


def get_resume_versions(db: Session, user_id: int, job_id: int | None = None, limit: int = 50):
    query = (
        db.query(ResumeVersionModel, JobPostModel)
        .outerjoin(JobPostModel, ResumeVersionModel.job_id == JobPostModel.id)
        .filter(ResumeVersionModel.user_id == user_id)
    )
    if job_id is not None:
        query = query.filter(ResumeVersionModel.job_id == job_id)
    rows = query.order_by(ResumeVersionModel.id.desc()).limit(limit).all()
    return [serialize_resume_version(item, job) for item, job in rows]


def get_resume_version_by_id(db: Session, user_id: int, version_id: int):
    row = (
        db.query(ResumeVersionModel, JobPostModel)
        .outerjoin(JobPostModel, ResumeVersionModel.job_id == JobPostModel.id)
        .filter(ResumeVersionModel.id == version_id, ResumeVersionModel.user_id == user_id)
        .first()
    )
    if not row:
        return None
    return serialize_resume_version(row[0], row[1])


def update_resume_version(db: Session, user_id: int, version_id: int, data: dict):
    item = (
        db.query(ResumeVersionModel)
        .filter(ResumeVersionModel.id == version_id, ResumeVersionModel.user_id == user_id)
        .first()
    )
    if not item:
        return None
    item.title = data["title"].strip()
    item.content = data["content"].strip()
    if "jobId" in data:
        item.job_id = data.get("jobId")
    if data.get("tailoredMeta") is not None:
        item.tailored_meta_json = json.dumps(data["tailoredMeta"], ensure_ascii=False)
    db.commit()
    db.refresh(item)
    job = db.query(JobPostModel).filter(JobPostModel.id == item.job_id).first() if item.job_id else None
    return serialize_resume_version(item, job)


def delete_resume_version(db: Session, user_id: int, version_id: int):
    item = (
        db.query(ResumeVersionModel)
        .filter(ResumeVersionModel.id == version_id, ResumeVersionModel.user_id == user_id)
        .first()
    )
    if not item:
        return False
    db.delete(item)
    db.commit()
    return True


def serialize_follow_up(item: JobFollowUpModel, job: JobPostModel | None = None):
    return {
        "id": item.id,
        "jobId": item.job_id,
        "jobTitle": job.title if job else "",
        "company": job.company if job else "",
        "dueAt": item.due_at,
        "note": item.note,
        "completed": item.completed,
        "createdAt": item.created_at.isoformat() if item.created_at else ""
    }


def create_follow_up(db: Session, user_id: int, job_id: int, due_at: str, note: str):
    item = JobFollowUpModel(user_id=user_id, job_id=job_id, due_at=due_at, note=note)
    db.add(item)
    db.commit()
    db.refresh(item)
    job = db.query(JobPostModel).filter(JobPostModel.id == job_id).first()
    return serialize_follow_up(item, job)


def get_pending_follow_ups(db: Session, user_id: int, limit: int = 8):
    records = (
        db.query(JobFollowUpModel, JobPostModel)
        .outerjoin(JobPostModel, JobFollowUpModel.job_id == JobPostModel.id)
        .filter(JobFollowUpModel.user_id == user_id, JobFollowUpModel.completed.is_(False))
        .order_by(JobFollowUpModel.due_at.asc(), JobFollowUpModel.id.asc())
        .limit(limit)
        .all()
    )
    return [serialize_follow_up(item, job) for item, job in records]


def complete_follow_up(db: Session, user_id: int, follow_up_id: int):
    item = (
        db.query(JobFollowUpModel)
        .filter(JobFollowUpModel.id == follow_up_id, JobFollowUpModel.user_id == user_id)
        .first()
    )
    if not item:
        return None
    item.completed = True
    db.commit()
    db.refresh(item)
    job = db.query(JobPostModel).filter(JobPostModel.id == item.job_id).first()
    return serialize_follow_up(item, job)


def add_history_record(db: Session, record: dict):
    job_id = record.get("jobId")
    if job_id is not None:
        exists = db.query(JobPostModel.id).filter(JobPostModel.id == job_id).first()
        if not exists:
            job_id = None
    history = HistoryRecordModel(
        user_id=record.get("userId"),
        job_id=job_id,
        job_title=(record.get("jobTitle") or "").strip() or None,
        role=record["role"],
        role_name=record["roleName"],
        total_score=record["totalScore"],
        answer_count=record["answerCount"],
        submit_time=record["submitTime"],
        answers_json=json.dumps(record["answers"], ensure_ascii=False),
        feature_matrix_json=json.dumps(record.get("featureMatrix") or [], ensure_ascii=False),
        score_meta_json=json.dumps(record.get("scoreMeta") or {}, ensure_ascii=False)
    )
    db.add(history)
    db.commit()
    db.refresh(history)
    return history


def get_history_list(db: Session, user_id: int | None = None, job_id: int | None = None):
    query = db.query(HistoryRecordModel)

    if user_id is not None:
        query = query.filter(HistoryRecordModel.user_id == user_id)
    if job_id is not None:
        query = query.filter(HistoryRecordModel.job_id == job_id)

    records = query.order_by(HistoryRecordModel.id.desc()).all()

    result = []
    for item in records:
        result.append({
            "id": item.id,
            "userId": item.user_id,
            "jobId": item.job_id,
            "jobTitle": item.job_title or "",
            "role": item.role,
            "roleName": item.role_name,
            "totalScore": item.total_score,
            "answerCount": item.answer_count,
            "submitTime": item.submit_time,
            "answers": json.loads(item.answers_json),
            "featureMatrix": json.loads(item.feature_matrix_json or "[]"),
            "scoreMeta": json.loads(item.score_meta_json or "{}")
        })
    return result


def clear_history_records(db: Session, user_id: int | None = None):
    query = db.query(HistoryRecordModel)

    if user_id is not None:
        query = query.filter(HistoryRecordModel.user_id == user_id)

    query.delete()
    db.commit()


def serialize_question(item: InterviewQuestionModel):
    return {
        "id": item.id,
        "role": item.role,
        "type": item.type,
        "content": item.content,
        "sortOrder": item.sort_order,
        "difficulty": item.difficulty,
        "tags": item.tags,
        "keyPoints": item.key_points,
        "scoringFocus": item.scoring_focus,
        "referenceAnswerBasic": item.reference_answer_basic,
        "referenceAnswerGood": item.reference_answer_good,
        "followupFocus": item.followup_focus,
        "followupExamples": item.followup_examples
    }


def get_questions_by_role(db: Session, role: str):
    records = (
        db.query(InterviewQuestionModel)
        .filter(InterviewQuestionModel.role == role)
        .order_by(InterviewQuestionModel.sort_order.asc(), InterviewQuestionModel.id.asc())
        .all()
    )

    return [serialize_question(item) for item in records]


def get_all_questions(db: Session, role: str | None = None):
    query = db.query(InterviewQuestionModel)

    if role:
        query = query.filter(InterviewQuestionModel.role == role)

    records = query.order_by(
        InterviewQuestionModel.role.asc(),
        InterviewQuestionModel.sort_order.asc(),
        InterviewQuestionModel.id.asc()
    ).all()

    return [serialize_question(item) for item in records]


def add_question(db: Session, question_data: dict):
    question = InterviewQuestionModel(
        role=question_data["role"],
        type=question_data["type"],
        content=question_data["content"],
        sort_order=question_data.get("sortOrder", 1),
        difficulty=question_data.get("difficulty", "medium"),
        tags=question_data.get("tags"),
        key_points=question_data.get("keyPoints"),
        scoring_focus=question_data.get("scoringFocus"),
        reference_answer_basic=question_data.get("referenceAnswerBasic"),
        reference_answer_good=question_data.get("referenceAnswerGood"),
        followup_focus=question_data.get("followupFocus"),
        followup_examples=question_data.get("followupExamples")
    )
    db.add(question)
    db.commit()
    db.refresh(question)

    return serialize_question(question)


def get_question_by_id(db: Session, question_id: int):
    item = db.query(InterviewQuestionModel).filter(
        InterviewQuestionModel.id == question_id
    ).first()

    if not item:
        return None

    return serialize_question(item)


def update_question(db: Session, question_id: int, question_data: dict):
    item = db.query(InterviewQuestionModel).filter(
        InterviewQuestionModel.id == question_id
    ).first()

    if not item:
        return None

    item.role = question_data["role"]
    item.type = question_data["type"]
    item.content = question_data["content"]
    item.sort_order = question_data.get("sortOrder", 1)
    item.difficulty = question_data.get("difficulty", "medium")
    item.tags = question_data.get("tags")
    item.key_points = question_data.get("keyPoints")
    item.scoring_focus = question_data.get("scoringFocus")
    item.reference_answer_basic = question_data.get("referenceAnswerBasic")
    item.reference_answer_good = question_data.get("referenceAnswerGood")
    item.followup_focus = question_data.get("followupFocus")
    item.followup_examples = question_data.get("followupExamples")

    db.commit()
    db.refresh(item)

    return serialize_question(item)


def delete_question(db: Session, question_id: int):
    question = db.query(InterviewQuestionModel).filter(
        InterviewQuestionModel.id == question_id
    ).first()

    if not question:
        return False

    db.delete(question)
    db.commit()
    return True


def get_question_by_role_and_content(db: Session, role: str, content: str):
    item = (
        db.query(InterviewQuestionModel)
        .filter(
            InterviewQuestionModel.role == role,
            InterviewQuestionModel.content == content
        )
        .first()
    )

    if not item:
        return None

    return serialize_question(item)
def create_user(db: Session, username: str, password_hash: str, is_admin: bool = False):
    user = UserModel(
        username=username,
        password_hash=password_hash,
        is_admin=is_admin,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def get_user_by_username(db: Session, username: str):
    return db.query(UserModel).filter(UserModel.username == username).first()


def get_user_by_id(db: Session, user_id: int):
    return db.query(UserModel).filter(UserModel.id == user_id).first()

def get_user_history_summary(db: Session, user_id: int):
    records = (
        db.query(HistoryRecordModel)
        .filter(HistoryRecordModel.user_id == user_id)
        .order_by(HistoryRecordModel.id.desc())
        .all()
    )

    if not records:
        return {
            "interviewCount": 0,
            "avgScore": 0,
            "bestScore": 0,
            "worstScore": 0,
            "topRoles": [],
            "topQuestionTypes": [],
            "topTags": [],
            "recommendedFocus": []
        }

    total_scores = [item.total_score for item in records]
    avg_score = round(sum(total_scores) / len(total_scores), 1)
    best_score = max(total_scores)
    worst_score = min(total_scores)

    role_counter = Counter()
    question_type_counter = Counter()
    tag_counter = Counter()

    for record in records:
        role_counter[record.role] += 1

        answers = json.loads(record.answers_json)
        for answer in answers:
            q_type = answer.get("type")
            question = answer.get("question")

            if q_type:
                question_type_counter[q_type] += 1

            if question and record.role:
                question_meta = (
                    db.query(InterviewQuestionModel)
                    .filter(
                        InterviewQuestionModel.role == record.role,
                        InterviewQuestionModel.content == question
                    )
                    .first()
                )

                if question_meta and question_meta.tags:
                    raw_tags = question_meta.tags.replace("；", ",").replace("，", ",")
                    tag_list = [tag.strip() for tag in raw_tags.split(",") if tag.strip()]
                    for tag in tag_list:
                        tag_counter[tag] += 1

    top_roles = [item[0] for item in role_counter.most_common(3)]
    top_question_types = [item[0] for item in question_type_counter.most_common(3)]
    top_tags = [item[0] for item in tag_counter.most_common(5)]

    recommended_focus = []

    if "Redis" in top_tags or "缓存" in top_tags:
        recommended_focus.append("建议继续强化 Redis、缓存一致性与高并发场景相关知识点。")
    if "MySQL" in top_tags or "索引" in top_tags:
        recommended_focus.append("建议重点复习 MySQL 索引、执行计划与 SQL 优化。")
    if "前端性能优化" in top_tags or "性能优化" in top_tags:
        recommended_focus.append("建议继续训练性能优化题，强化加载优化与渲染优化表达。")
    if "项目经历" in top_tags or "项目题" in top_question_types:
        recommended_focus.append("建议项目题继续按照“背景-职责-难点-结果”结构展开。")
    if "scenario" in top_question_types:
        recommended_focus.append("建议场景题回答中强化“排查顺序-分析依据-解决方案-验证结果”的表达。")

    if not recommended_focus:
        recommended_focus.append("建议继续扩大练习题覆盖范围，并针对薄弱知识点进行专项训练。")

    return {
        "interviewCount": len(records),
        "avgScore": avg_score,
        "bestScore": best_score,
        "worstScore": worst_score,
        "topRoles": top_roles,
        "topQuestionTypes": top_question_types,
        "topTags": top_tags,
        "recommendedFocus": recommended_focus
    }
