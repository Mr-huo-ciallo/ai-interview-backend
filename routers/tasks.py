from fastapi import APIRouter, Depends, HTTPException, Query

from db import get_db
from dependencies import require_current_user
from models import AsyncJob, JobPostModel
from schemas import InterviewSubmitRequest, ResumeDraftGenerateRequest
from services.task_queue import serialize_job, task_queue

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


class ResumeDraftTaskRequest(ResumeDraftGenerateRequest):
    jobId: int


@router.post("/report-generate")
def submit_report(data: InterviewSubmitRequest, user=Depends(require_current_user), db=Depends(get_db)):
    return serialize_job(task_queue.submit_job(db, user.id, "report_generate", data.model_dump()))


@router.post("/resume-draft")
def submit_resume(data: ResumeDraftTaskRequest, user=Depends(require_current_user), db=Depends(get_db)):
    if not db.query(JobPostModel.id).filter_by(id=data.jobId, user_id=user.id).first():
        raise HTTPException(status_code=404, detail="岗位不存在")
    payload = {"jobId": data.jobId, "request": data.model_dump(exclude={"jobId"})}
    return serialize_job(task_queue.submit_job(db, user.id, "resume_draft", payload))


@router.get("")
def list_tasks(limit: int = Query(default=10, ge=1, le=50), jobType: str | None = None, status: str | None = None,
               user=Depends(require_current_user), db=Depends(get_db)):
    query = db.query(AsyncJob).filter_by(user_id=user.id)
    if jobType:
        query = query.filter_by(job_type=jobType)
    if status is not None:
        query = query.filter_by(status=status)
    return {"tasks": [serialize_job(job) for job in query.order_by(AsyncJob.created_at.desc(), AsyncJob.id.desc()).limit(limit).all()]}


@router.get("/{task_id}")
def get_task(task_id: str, user=Depends(require_current_user), db=Depends(get_db)):
    job = db.query(AsyncJob).filter_by(id=task_id, user_id=user.id).first()
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return serialize_job(job)


@router.post("/{task_id}/retry")
def retry_task(task_id: str, user=Depends(require_current_user), db=Depends(get_db)):
    return serialize_job(task_queue.retry_job(db, user.id, task_id))


@router.post("/{task_id}/cancel")
def cancel_task(task_id: str, user=Depends(require_current_user), db=Depends(get_db)):
    return serialize_job(task_queue.cancel_job(db, user.id, task_id))
