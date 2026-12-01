"""Owner-scoped real interview reviews and targeted practice."""
from time_utils import utc_now_naive
import json
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

import llm_client
from db import get_db
from dependencies import require_current_user
from models import JobPostModel, RealInterviewReviewModel
from services.llm_monitor import use_llm_context

router = APIRouter(prefix="/api/career/real-reviews", tags=["real-reviews"])


class ReviewCreate(BaseModel):
    company: str = Field(max_length=120)
    position: str = Field(max_length=120)
    rawNotes: str
    jobId: int | None = None
    role: str = Field(default="python", max_length=64)
    interviewRound: str = Field(default="一面", max_length=64)
    interviewDate: str = Field(default="", max_length=32)
    result: Literal["pending", "passed", "rejected", "offer"] = "pending"

    @field_validator("company", "position", "rawNotes")
    @classmethod
    def nonempty(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value


class ReviewUpdate(BaseModel):
    company: str | None = Field(default=None, max_length=120)
    position: str | None = Field(default=None, max_length=120)
    rawNotes: str | None = None
    jobId: int | None = None
    role: str | None = Field(default=None, max_length=64)
    interviewRound: str | None = Field(default=None, max_length=64)
    interviewDate: str | None = Field(default=None, max_length=32)
    result: Literal["pending", "passed", "rejected", "offer"] | None = None

    @field_validator("company", "position", "rawNotes")
    @classmethod
    def nonempty(cls, value):
        if value is None or not value.strip():
            raise ValueError("must not be empty")
        return value.strip()

    @field_validator("role", "interviewRound", "interviewDate", "result")
    @classmethod
    def not_null(cls, value):
        if value is None:
            raise ValueError("must not be null")
        return value


class QAItem(BaseModel):
    question: str = Field(min_length=1)
    myPerformance: Literal["weak", "partial", "strong"]
    gapAnalysis: str
    betterAnswer: str
    tags: str


class Summary(BaseModel):
    overallAssessment: str
    highlights: list[str]
    weaknesses: list[str]
    nextRoundFocus: list[str]
    qaItems: list[QAItem]


FIELDS = {"jobId": "job_id", "rawNotes": "raw_notes", "interviewRound": "interview_round", "interviewDate": "interview_date"}


def serialize(review):
    try:
        summary = json.loads(review.summary_json) if review.summary_json else None
    except (ValueError, TypeError):
        summary = None
    return {"id": review.id, "jobId": review.job_id, "company": review.company,
            "position": review.position, "role": review.role, "interviewRound": review.interview_round,
            "interviewDate": review.interview_date, "result": review.result, "rawNotes": review.raw_notes,
            "summary": summary, "createdAt": review.created_at.isoformat(), "updatedAt": review.updated_at.isoformat()}


def owned_review(db, user_id, review_id):
    review = db.query(RealInterviewReviewModel).filter_by(id=review_id, user_id=user_id).first()
    if review is None:
        raise HTTPException(status_code=404, detail="复盘记录不存在")
    return review


def check_job(db, user_id, job_id):
    if job_id is not None and not db.query(JobPostModel.id).filter_by(id=job_id, user_id=user_id).first():
        raise HTTPException(status_code=404, detail="职位不存在")


def fallback_summary(notes):
    lines = [re.sub(r"^\s*(?:[-*•]|\d+[.、)])\s*", "", line).strip()
             for line in re.split(r"[\n\r]+|(?<=[?？])", notes)]
    lines = [line for line in lines if line]
    return {"overallAssessment": "根据面试记录整理，请结合实际表现完善复盘。", "highlights": [],
            "weaknesses": [], "nextRoundFocus": [],
            "qaItems": [{"question": line, "myPerformance": "partial", "gapAnalysis": "",
                         "betterAnswer": "", "tags": ""} for line in lines]}


@router.get("")
def list_reviews(current_user=Depends(require_current_user), db=Depends(get_db)):
    reviews = (db.query(RealInterviewReviewModel).filter_by(user_id=current_user.id)
               .order_by(RealInterviewReviewModel.created_at.desc(), RealInterviewReviewModel.id.desc()).all())
    return {"reviews": [serialize(review) for review in reviews]}


@router.post("")
def create_review(data: ReviewCreate, current_user=Depends(require_current_user), db=Depends(get_db)):
    check_job(db, current_user.id, data.jobId)
    review = RealInterviewReviewModel(user_id=current_user.id, **{FIELDS.get(k, k): v for k, v in data.model_dump().items()})
    db.add(review)
    db.commit()
    db.refresh(review)
    return {"review": serialize(review)}


@router.put("/{review_id}")
def update_review(review_id: int, data: ReviewUpdate, current_user=Depends(require_current_user), db=Depends(get_db)):
    review = owned_review(db, current_user.id, review_id)
    changes = data.model_dump(exclude_unset=True)
    if "jobId" in changes:
        check_job(db, current_user.id, changes["jobId"])
    if "rawNotes" in changes and changes["rawNotes"] != review.raw_notes:
        review.summary_json = None
    for key, value in changes.items():
        setattr(review, FIELDS.get(key, key), value)
    review.updated_at = utc_now_naive()
    db.commit()
    db.refresh(review)
    return {"review": serialize(review)}


@router.delete("/{review_id}")
def delete_review(review_id: int, current_user=Depends(require_current_user), db=Depends(get_db)):
    review = owned_review(db, current_user.id, review_id)
    db.delete(review)
    db.commit()
    return {"deleted": True, "id": review_id}


@router.post("/{review_id}/analyze")
def analyze_review(review_id: int, current_user=Depends(require_current_user), db=Depends(get_db)):
    review = owned_review(db, current_user.id, review_id)
    try:
        with use_llm_context(feature="real_interview_review"):
            response = llm_client._chat_completion(
                "分析真实面试记录，只返回 JSON。字段：overallAssessment 字符串，highlights、weaknesses、nextRoundFocus 字符串数组，qaItems 数组；每个问题包含 question、myPerformance（weak、partial 或 strong）、gapAnalysis、betterAnswer、tags 字符串。",
                review.raw_notes, 0.2, json_mode=True)
        summary = Summary.model_validate_json(response).model_dump()
    except Exception:
        summary = fallback_summary(review.raw_notes)
    review.summary_json = json.dumps(summary, ensure_ascii=False)
    review.updated_at = utc_now_naive()
    db.commit()
    db.refresh(review)
    return {"review": serialize(review)}


@router.post("/{review_id}/practice")
def practice_review(review_id: int, current_user=Depends(require_current_user), db=Depends(get_db)):
    review = owned_review(db, current_user.id, review_id)
    try:
        summary = Summary.model_validate_json(review.summary_json) if review.summary_json else None
        items = [item.model_dump() for item in summary.qaItems] if summary else []
    except (ValueError, TypeError):
        items = []
    if not items:
        items = fallback_summary(review.raw_notes)["qaItems"]
    selected = [item for item in items if item["myPerformance"] in ("weak", "partial")] or items
    questions = [{"id": f"real-review-{review.id}-{index}", "role": review.role, "type": "technical",
                  "difficulty": "medium", "content": item["question"], "tags": item["tags"],
                  "keyPoints": item["gapAnalysis"], "referenceAnswerBasic": item["betterAnswer"],
                  "referenceAnswerGood": item["betterAnswer"], "followupExamples": "", "sortOrder": index}
                 for index, item in enumerate(selected, 1)]
    return {"role": review.role, "company": review.company, "position": review.position, "questions": questions}
