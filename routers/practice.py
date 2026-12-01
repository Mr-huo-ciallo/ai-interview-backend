from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from db import get_db
from dependencies import require_current_user
from services.weakness_profile import build_user_weakness_profile, select_targeted_practice_questions


router = APIRouter()


class TargetedPracticeRequest(BaseModel):
    role: str | None = None
    topics: list[str] = Field(default_factory=list)
    historyId: int | None = None
    count: int = Field(default=5, ge=1, le=10)


@router.get("/api/profile/weaknesses")
def weaknesses(role: str | None = None, limit: int = Query(12, ge=1, le=50),
               current_user=Depends(require_current_user), db=Depends(get_db)):
    return build_user_weakness_profile(db, current_user.id, role=role, limit=limit)


@router.post("/api/interview/targeted-practice")
def targeted_practice(data: TargetedPracticeRequest, current_user=Depends(require_current_user), db=Depends(get_db)):
    return select_targeted_practice_questions(db, current_user.id, role=data.role, topics=data.topics if "topics" in data.model_fields_set else None,
                                              history_id=data.historyId, count=data.count)
