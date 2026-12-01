import json
import re

from fastapi import HTTPException

from crud import serialize_question
from models import HistoryRecordModel, InterviewQuestionModel, ResumeProfileModel


def _json(value, default):
    try:
        return json.loads(value) if value else default
    except (ValueError, TypeError):
        return default


def _rows(value):
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        return _rows(value.get("questionRows", []))
    return []


def _tags(value):
    if isinstance(value, list):
        return [tag.strip() for tag in value if isinstance(tag, str) and tag.strip()]
    if isinstance(value, str):
        return [tag.strip() for tag in re.split(r"[,，、;；|\n]+", value) if tag.strip()]
    return []


def _signals(record):
    answers = _rows(_json(record.answers_json, []))
    matrix = _rows(_json(record.feature_matrix_json, []))
    # Matrix rows and answers describe the same questions; avoid counting the
    # same missing point twice when both assessments and missing lists contain it.
    for index in range(max(len(answers), len(matrix))):
        answer = answers[index] if index < len(answers) else {}
        row = matrix[index] if index < len(matrix) else {}
        features = row.get("features") if isinstance(row.get("features"), dict) else row
        evidence = str(row.get("question") or answer.get("question") or "").strip()
        seen = set()
        for source in (features, answer):
            assessments = source.get("keyPointAssessments") or []
            for assessment in assessments if isinstance(assessments, list) else []:
                if not isinstance(assessment, dict):
                    continue
                status = assessment.get("status")
                point = assessment.get("point") or assessment.get("keyPoint")
                if status in ("missing", "partial") and isinstance(point, str) and point.strip():
                    key = point.strip().casefold()
                    if key not in seen:
                        seen.add(key)
                        yield point.strip(), status, evidence or point.strip()
            missing = source.get("missingKeyPoints") or []
            for point in missing if isinstance(missing, list) else []:
                if isinstance(point, str) and point.strip() and point.strip().casefold() not in seen:
                    seen.add(point.strip().casefold())
                    yield point.strip(), "missing", evidence or point.strip()
        coverage = features.get("keyPointCoverage", answer.get("keyPointCoverage"))
        score = answer.get("score", row.get("score"))
        low = (isinstance(coverage, (int, float)) and coverage < 0.6) or (
            isinstance(score, (int, float)) and score < (0.6 if score <= 1 else 60)
        )
        if low:
            for tag in _tags(answer.get("tags") or row.get("tags")):
                if tag.casefold() not in seen:
                    seen.add(tag.casefold())
                    yield tag, "partial", evidence or tag


def _matches(question, topic):
    needle = topic.casefold()
    return any(needle in (value or "").casefold() for value in (question.tags, question.key_points, question.content))


def build_user_weakness_profile(db, user_id: int, role: str | None = None, limit: int = 12) -> dict:
    query = db.query(HistoryRecordModel).filter(HistoryRecordModel.user_id == user_id)
    if role is not None:
        query = query.filter(HistoryRecordModel.role == role)
    records = query.order_by(HistoryRecordModel.created_at.desc(), HistoryRecordModel.id.desc()).all()
    items = {}
    for record in records:
        for topic, status, evidence in _signals(record):
            key = (record.role, topic.casefold())
            if key not in items:
                items[key] = {"topic": topic, "role": record.role, "count": 0, "missingCount": 0,
                              "partialCount": 0, "lastSeenAt": record.created_at.isoformat() if record.created_at else record.submit_time,
                              "evidence": evidence[:160]}
            item = items[key]
            item["count"] += 1
            item["missingCount" if status == "missing" else "partialCount"] += 1
    questions = db.query(InterviewQuestionModel).all() if items else []
    for item in items.values():
        item["availableQuestions"] = sum(q.role == item["role"] and _matches(q, item["topic"]) for q in questions)
    ranked = sorted(items.values(), key=lambda item: (-item["count"], -item["missingCount"], item["topic"].casefold()))[:limit]
    return {"totalRecords": len(records), "roleFilter": role, "items": ranked, "topTopics": [item["topic"] for item in ranked[:5]]}


def select_targeted_practice_questions(db, user_id: int, role: str | None = None, topics: list[str] | None = None,
                                       history_id: int | None = None, count: int = 5) -> dict:
    history = None
    if history_id is not None:
        history = db.query(HistoryRecordModel).filter_by(id=history_id, user_id=user_id).first()
        if not history:
            raise HTTPException(status_code=404, detail="历史记录不存在")
    profile = build_user_weakness_profile(db, user_id, role=role)
    if topics is None:
        topics = [signal[0] for signal in _signals(history)] if history else [item["topic"] for item in profile["items"][:3]]
    target_topics = list(dict.fromkeys(topic.strip() for topic in topics if isinstance(topic, str) and topic.strip()))
    resume = db.query(ResumeProfileModel).filter_by(user_id=user_id).first()
    effective_role = role or (history.role if history else None) or (profile["items"][0]["role"] if profile["items"] else None) or (resume.target_role if resume else None) or "python"
    pool = db.query(InterviewQuestionModel).filter_by(role=effective_role).all()
    recent = db.query(HistoryRecordModel).filter_by(user_id=user_id).order_by(HistoryRecordModel.created_at.desc(), HistoryRecordModel.id.desc()).limit(10).all()
    ids, texts = set(), set()
    for record in recent:
        for answer in _rows(_json(record.answers_json, [])):
            question_id = answer.get("questionId", answer.get("id"))
            if question_id is not None:
                ids.add(str(question_id))
            if isinstance(answer.get("question"), str):
                texts.add(answer["question"].strip().casefold())
    def rank(question):
        matches = sum(_matches(question, topic) for topic in target_topics)
        recent_penalty = str(question.id) in ids or question.content.strip().casefold() in texts
        return (-(matches * 100 + (10 if question.difficulty in ("medium", "hard") else 0) - (1000 if recent_penalty else 0)), question.sort_order, question.id)
    selected = sorted(pool, key=rank)[:count]
    return {"role": effective_role, "topics": target_topics, "questions": [serialize_question(q) for q in selected],
            "matchedCount": sum(any(_matches(q, topic) for topic in target_topics) for q in selected)}
