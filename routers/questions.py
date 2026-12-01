import logging
import unicodedata
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from crud import (
    add_question,
    delete_question,
    get_all_questions,
    get_question_by_role_and_content,
    get_questions_by_role,
    update_question,
)
from db import get_db
from dependencies import get_optional_current_user, require_admin_user
from llm_client import call_llm_for_followup
from llm_payloads import build_question_context
from models import InterviewQuestionModel
from rate_limit import create_rate_limiter
from schemas import FollowUpRequest, QuestionCreateRequest
from scoring.config import SUPPORTED_ROLES


logger = logging.getLogger(__name__)
router = APIRouter()
followup_rate_limit = create_rate_limiter("followup", "RATE_LIMIT_FOLLOWUP_MAX", 20)


@router.get("/api/questions")
def get_questions(role: str = "java", db=Depends(get_db)):
    questions = get_questions_by_role(db, role)

    if not questions and role not in SUPPORTED_ROLES:
        questions = get_questions_by_role(db, "java")

    return {"role": role, "questions": questions}


@router.post("/api/interview/follow-up")
def generate_followup(
    data: FollowUpRequest,
    _rate_limit=Depends(followup_rate_limit),
    _current_user=Depends(get_optional_current_user),
    db=Depends(get_db),
):
    fallback_map = {
        "project": "你在这个项目中具体负责哪些模块？遇到过什么技术难点？",
        "technical": "你能进一步解释一下这个技术点背后的原理或适用场景吗？",
        "scenario": "如果让你一步步落地解决，你会先从哪一步开始排查？",
    }
    follow_up_question = fallback_map.get(
        data.type,
        "你可以结合具体项目经验，再进一步展开说明吗？",
    )
    if data.role == "product_manager":
        follow_up_question = {
            "project": "你如何确认用户问题，并验证最终方案产生了预期效果？",
            "technical": "你会用哪些证据支持这个产品判断？",
            "scenario": "在资源有限时，你会如何比较方案的价值、成本和风险？",
        }.get(data.type, "你会如何验证这个产品方案是否有效？")

    try:
        question_meta = get_question_by_role_and_content(db, data.role, data.question)
        if not question_meta and (data.keyPoints or data.scoringFocus or data.followupFocus or data.tags):
            question_meta = {
                "difficulty": data.difficulty or "medium",
                "tags": data.tags,
                "keyPoints": data.keyPoints,
                "scoringFocus": data.scoringFocus,
                "followupFocus": data.followupFocus,
            }
        logger.debug("追问题库信息已加载 role=%s found=%s", data.role, bool(question_meta))
        llm_question = call_llm_for_followup({
            "role": data.role,
            "roleName": data.roleName,
            "question": data.question,
            "type": data.type,
            "answer": data.answer,
            **build_question_context(question_meta),
        })
        if llm_question:
            follow_up_question = llm_question
    except Exception:
        logger.warning("追问生成失败，已回退到默认追问", exc_info=True)

    return {"followUpQuestion": follow_up_question}


@router.get("/api/admin/questions")
def admin_get_questions(
    role: Optional[str] = None,
    _admin_user=Depends(require_admin_user),
    db=Depends(get_db),
):
    return {"questions": get_all_questions(db, role)}


@router.post("/api/admin/questions")
def admin_add_question(
    data: QuestionCreateRequest,
    _admin_user=Depends(require_admin_user),
    db=Depends(get_db),
):
    return {
        "message": "question added successfully",
        "question": add_question(db, data.model_dump()),
    }


class QuestionBatchDeleteRequest(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=200)


class QuestionImportRequest(BaseModel):
    questions: list[QuestionCreateRequest] = Field(min_length=1, max_length=200)


def _normalized_content(content: str) -> str:
    return "".join(
        char for char in content.lower()
        if not char.isspace() and not unicodedata.category(char).startswith("P")
    )


def _blank(value: Optional[str]) -> bool:
    return not value or not value.strip()


@router.get("/api/admin/questions/audit")
def admin_audit_questions(_admin_user=Depends(require_admin_user), db=Depends(get_db)):
    questions = db.query(InterviewQuestionModel).order_by(InterviewQuestionModel.id).all()
    summary = {"missingKeyPoints": 0, "missingReferenceAnswer": 0, "missingFollowUp": 0}
    roles = {}
    groups = {}
    for question in questions:
        role = roles.setdefault(question.role, {
            "role": question.role, "total": 0,
            "byDifficulty": {key: 0 for key in ("easy", "medium", "hard")},
            "byType": {key: 0 for key in ("technical", "scenario", "project")},
            **dict.fromkeys(summary, 0),
        })
        role["total"] += 1
        if question.difficulty in role["byDifficulty"]:
            role["byDifficulty"][question.difficulty] += 1
        if question.type in role["byType"]:
            role["byType"][question.type] += 1
        missing = {
            "missingKeyPoints": _blank(question.key_points),
            "missingReferenceAnswer": _blank(question.reference_answer_basic) and _blank(question.reference_answer_good),
            "missingFollowUp": _blank(question.followup_focus) and _blank(question.followup_examples),
        }
        for key, is_missing in missing.items():
            summary[key] += int(is_missing)
            role[key] += int(is_missing)
        groups.setdefault((question.role, _normalized_content(question.content)), []).append({
            "id": question.id, "content": question.content,
            "type": question.type, "difficulty": question.difficulty,
        })
    duplicates = [
        {"role": role, "count": len(items), "items": items}
        for (role, _), items in groups.items() if len(items) >= 2
    ]
    return {
        "totalQuestions": len(questions), "missingSummary": summary,
        "byRole": sorted(roles.values(), key=lambda role: (-role["total"], role["role"])),
        "duplicateGroups": duplicates[:50],
    }


@router.post("/api/admin/questions/batch-delete")
def admin_batch_delete_questions(data: QuestionBatchDeleteRequest, _admin_user=Depends(require_admin_user), db=Depends(get_db)):
    count = db.query(InterviewQuestionModel).filter(InterviewQuestionModel.id.in_(data.ids)).delete(synchronize_session=False)
    db.commit()
    return {"deletedCount": count}


@router.post("/api/admin/questions/import")
def admin_import_questions(data: QuestionImportRequest, _admin_user=Depends(require_admin_user), db=Depends(get_db)):
    existing = {
        (role, _normalized_content(content))
        for role, content in db.query(InterviewQuestionModel.role, InterviewQuestionModel.content).all()
    }
    inserted = 0
    for question in data.questions:
        key = (question.role, _normalized_content(question.content))
        if key in existing:
            continue
        existing.add(key)
        db.add(InterviewQuestionModel(
            role=question.role, type=question.type, content=question.content,
            sort_order=question.sortOrder, difficulty=question.difficulty, tags=question.tags,
            key_points=question.keyPoints, scoring_focus=question.scoringFocus,
            reference_answer_basic=question.referenceAnswerBasic,
            reference_answer_good=question.referenceAnswerGood,
            followup_focus=question.followupFocus, followup_examples=question.followupExamples,
        ))
        inserted += 1
    db.commit()
    return {"submitted": len(data.questions), "inserted": inserted, "skipped": len(data.questions) - inserted}


@router.put("/api/admin/questions/{question_id}")
def admin_update_question(
    question_id: int,
    data: QuestionCreateRequest,
    _admin_user=Depends(require_admin_user),
    db=Depends(get_db),
):
    question = update_question(db, question_id, data.model_dump())
    if not question:
        raise HTTPException(status_code=404, detail="Question not found")
    return {"message": "question updated successfully", "question": question}


@router.delete("/api/admin/questions/{question_id}")
def admin_delete_question(
    question_id: int,
    _admin_user=Depends(require_admin_user),
    db=Depends(get_db),
):
    if not delete_question(db, question_id):
        raise HTTPException(status_code=404, detail="Question not found")
    return {"message": "question deleted successfully"}
