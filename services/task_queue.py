"""Process-local workers backed by persistent job records."""
from time_utils import utc_now_naive
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import threading
import time
import uuid

import httpx
from fastapi import HTTPException

import db as database
from llm_client import use_llm_config
from models import AsyncJob, UserModel
from schemas import InterviewSubmitRequest, ResumeDraftGenerateRequest
from services.career import CareerService
from services.llm_monitor import use_llm_context
from services.llm_settings import get_user_active_llm_runtime_config
from routers import reports

logger = logging.getLogger(__name__)


def _transient(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return isinstance(exc, (httpx.TimeoutException, TimeoutError, httpx.RequestError))


def serialize_job(job):
    return {
        "taskId": job.id, "jobType": job.job_type, "status": job.status,
        "progress": job.progress, "stageLabel": job.stage_label,
        "attempt": job.attempt, "maxAttempts": job.max_attempts,
        "result": json.loads(job.result_json) if job.result_json is not None else None,
        "errorMessage": job.error_message,
        "createdAt": job.created_at.isoformat(), "updatedAt": job.updated_at.isoformat(),
        "finishedAt": job.finished_at.isoformat() if job.finished_at else None,
    }


class TaskQueueManager:
    def __init__(self, backoff_base_seconds=1.5):
        self.backoff_base_seconds = backoff_base_seconds
        self._executor = None
        self._lock = threading.RLock()

    def start(self):
        with self._lock:
            if self._executor is not None:
                return
            self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="async-job")
            self.recover_stale_running_jobs()

    def stop(self):
        with self._lock:
            executor, self._executor = self._executor, None
        if executor:
            executor.shutdown(wait=True)

    def recover_stale_running_jobs(self):
        with database.SessionLocal() as session:
            now = utc_now_naive()
            session.query(AsyncJob).filter(AsyncJob.status == "running").update(
                {AsyncJob.status: "pending", AsyncJob.stage_label: "等待处理中", AsyncJob.updated_at: now},
                synchronize_session=False,
            )
            session.commit()
            ids = [row[0] for row in session.query(AsyncJob.id).filter(AsyncJob.status == "pending").all()]
        for task_id in ids:
            self.enqueue(task_id)

    def enqueue(self, task_id):
        with self._lock:
            if self._executor is not None:
                self._executor.submit(self._run, task_id)

    def submit_job(self, db, user_id, job_type, payload, max_attempts=3):
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        job = AsyncJob(id=str(uuid.uuid4()), user_id=user_id, job_type=job_type,
                       payload_json=json.dumps(payload, ensure_ascii=False), max_attempts=max_attempts)
        db.add(job)
        db.commit()
        db.refresh(job)
        self.enqueue(job.id)
        return job

    def cancel_job(self, db, user_id, task_id):
        job = db.query(AsyncJob).filter_by(id=task_id, user_id=user_id).first()
        if not job:
            raise HTTPException(status_code=404, detail="任务不存在")
        now = utc_now_naive()
        changed = db.query(AsyncJob).filter_by(id=task_id, user_id=user_id, status="pending").update({
            AsyncJob.status: "cancelled", AsyncJob.stage_label: "已取消",
            AsyncJob.finished_at: now, AsyncJob.updated_at: now,
        }, synchronize_session=False)
        if not changed:
            raise HTTPException(status_code=400, detail="仅排队中的任务可以取消")
        db.commit()
        db.refresh(job)
        return job

    def retry_job(self, db, user_id, task_id):
        job = db.query(AsyncJob).filter_by(id=task_id, user_id=user_id).first()
        if not job:
            raise HTTPException(status_code=404, detail="任务不存在")
        changed = db.query(AsyncJob).filter_by(id=task_id, user_id=user_id, status="failed").update({
            AsyncJob.status: "pending", AsyncJob.attempt: 0, AsyncJob.progress: 0,
            AsyncJob.stage_label: "等待重新处理", AsyncJob.error_message: None,
            AsyncJob.result_json: None, AsyncJob.finished_at: None, AsyncJob.updated_at: utc_now_naive(),
        }, synchronize_session=False)
        if not changed:
            raise HTTPException(status_code=400, detail="只有失败的任务可以重试")
        db.commit()
        db.refresh(job)
        self.enqueue(task_id)
        return job

    def _run(self, task_id):
        try:
            with database.SessionLocal() as session:
                claimed = session.query(AsyncJob).filter_by(id=task_id, status="pending").update(
                    {AsyncJob.status: "running", AsyncJob.updated_at: utc_now_naive()}, synchronize_session=False)
                session.commit()
                if not claimed:
                    return
                job = session.get(AsyncJob, task_id)
                while True:
                    job.attempt += 1
                    job.updated_at = utc_now_naive()
                    session.commit()
                    try:
                        user = session.get(UserModel, job.user_id)
                        if user is None:
                            raise ValueError("用户不存在")
                        config = get_user_active_llm_runtime_config(session, job.user_id)
                        payload = json.loads(job.payload_json)

                        def progress(value, label):
                            job.progress, job.stage_label, job.updated_at = value, label, utc_now_naive()
                            session.commit()

                        with use_llm_config(config), use_llm_context(user_id=job.user_id):
                            if job.job_type == "report_generate":
                                result = reports.run_generate_report(InterviewSubmitRequest.model_validate(payload), user, session, progress)
                            elif job.job_type == "resume_draft":
                                progress(20, "正在准备简历和岗位信息")
                                request = ResumeDraftGenerateRequest.model_validate(payload["request"])
                                progress(55, "正在生成定制简历")
                                draft = CareerService(session, user.id).generate_resume_draft(payload["jobId"], request.model_dump())
                                result = {"jobId": payload["jobId"], "draft": draft}
                            else:
                                raise ValueError("未知任务类型")
                        job.result_json = json.dumps(result, ensure_ascii=False)
                        job.status, job.progress, job.stage_label = "succeeded", 100, "处理完成"
                        job.error_message = None
                        job.finished_at = job.updated_at = utc_now_naive()
                        session.commit()
                        return
                    except Exception as exc:
                        session.rollback()
                        job = session.get(AsyncJob, task_id)
                        if _transient(exc) and job.attempt < job.max_attempts:
                            job.stage_label = f"模型请求波动，正在进行第 {job.attempt + 1} 次尝试..."
                            job.updated_at = utc_now_naive()
                            session.commit()
                            time.sleep(self.backoff_base_seconds * (2 ** (job.attempt - 1)))
                            continue
                        logger.warning("Async job %s failed", task_id, exc_info=True)
                        job.status = "failed"
                        job.error_message = (str(exc) or type(exc).__name__)[:500]
                        job.finished_at = job.updated_at = utc_now_naive()
                        session.commit()
                        return
        except Exception:
            logger.exception("Async worker failed for %s", task_id)


task_queue = TaskQueueManager()
