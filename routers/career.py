import logging

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.concurrency import run_in_threadpool

from db import get_db
from dependencies import require_current_user
from schemas import (
    FollowUpCreateRequest,
    JobCreateRequest,
    JobImportConfirmRequest,
    JobImportRequest,
    JobJdParseRequest,
    JobStatusRequest,
    ResumeExportDocxRequest,
    ResumeDraftGenerateRequest,
    ResumeFactsExtractRequest,
    ResumeFactsUpdateRequest,
    ResumeProfileRequest,
    RoleRecommendationRequest,
    ResumeVersionCreateRequest,
    ResumeVersionUpdateRequest,
)
from services.career import CareerService
from services.resume_export import build_content_disposition
from services.resume_import import (
    MAX_RESUME_BYTES,
    ResumeImportError,
    ResumeImportService,
    UnifiedResumeParser,
    detect_resume_file_type,
    extract_facts_from_resume_text,
)


router = APIRouter(prefix="/api/career", tags=["career"])
logger = logging.getLogger(__name__)


def get_career_service(current_user=Depends(require_current_user), db=Depends(get_db)):
    return CareerService(db, current_user.id)


@router.get("/analytics")
def get_career_analytics(service: CareerService = Depends(get_career_service)):
    return service.analytics()


@router.get("/dashboard")
def get_career_dashboard(service: CareerService = Depends(get_career_service)):
    return service.dashboard()


@router.get("/role-recommendations")
def get_role_recommendations(service: CareerService = Depends(get_career_service)):
    return service.role_recommendations()


@router.post("/role-recommendations")
def post_role_recommendations(data: RoleRecommendationRequest, service: CareerService = Depends(get_career_service)):
    return service.role_recommendations(data.resumeText, data.targetRole, data.forceRefresh)


@router.put("/resume")
def upsert_resume(data: ResumeProfileRequest, service: CareerService = Depends(get_career_service)):
    facts_payload = data.facts.model_dump() if data.facts is not None else None
    return {"resume": service.save_resume(data.resumeText, data.targetRole, facts=facts_payload, template_meta=data.templateMeta)}


@router.get("/resume/facts")
def get_resume_facts(service: CareerService = Depends(get_career_service)):
    return service.get_resume_facts()


@router.put("/resume/facts")
def update_resume_facts(
    data: ResumeFactsUpdateRequest,
    service: CareerService = Depends(get_career_service),
):
    resume = service.save_resume_facts(
        data.facts.model_dump(),
        resume_text=data.resumeText,
        sync_resume_text=data.syncResumeText,
    )
    return {"resume": resume}


@router.post("/resume/extract-facts")
async def extract_resume_facts(
    data: ResumeFactsExtractRequest,
    service: CareerService = Depends(get_career_service),
):
    source_text, effective_role = service.resolve_resume_extract_source(
        data.resumeText,
        data.targetRole,
    )
    try:
        result = await run_in_threadpool(
            extract_facts_from_resume_text,
            source_text,
            effective_role,
        )
    except ResumeImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"extraction": result}


@router.get("/resume/import-stats")
def get_resume_import_stats(service: CareerService = Depends(get_career_service)):
    return {"stats": service.get_import_stats()}


@router.post("/resume/import")
async def import_resume_file(
    file: UploadFile = File(...),
    targetRole: str = Form(""),
    service: CareerService = Depends(get_career_service),
):
    filename = file.filename or "resume.pdf"
    file_type = detect_resume_file_type(filename)
    content = await file.read(MAX_RESUME_BYTES + 1)
    try:
        parser_service = ResumeImportService(UnifiedResumeParser())
        result = await run_in_threadpool(
            parser_service.import_file,
            content,
            filename,
            targetRole.strip(),
        )
    except ResumeImportError as exc:
        service.record_import_attempt(
            file_type=file_type,
            status="failed",
            failure_category=exc.category,
        )
        logger.warning(
            "resume_import_failed file_type=%s category=%s reason=%s",
            file_type,
            exc.category,
            exc,
        )
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        await file.close()
    service.save_uploaded_template(result.templateMeta, content if result.fileType == "docx" else None)
    service.record_import_attempt(
        file_type=result.fileType,
        status="completed",
        extraction_method=result.extractionMethod,
        page_count=result.pageCount,
        warning_count=len(result.warnings),
    )
    logger.info(
        "resume_import_completed file_type=%s method=%s pages=%s warnings=%s",
        result.fileType,
        result.extractionMethod,
        result.pageCount,
        len(result.warnings),
    )
    return {"extraction": result.model_dump()}


@router.post("/jobs")
def add_career_job(data: JobCreateRequest, service: CareerService = Depends(get_career_service)):
    return {"job": service.add_job(data.model_dump())}


@router.post("/jobs/parse-jd")
def parse_career_job_jd(
    data: JobJdParseRequest,
    service: CareerService = Depends(get_career_service),
):
    return {"parsed": service.parse_job_jd(data.rawText, data.sourceUrl)}


@router.post("/jobs/import/preview")
def preview_career_jobs(
    data: JobImportRequest,
    service: CareerService = Depends(get_career_service),
):
    return service.preview_job_import(data.jobs)


@router.post("/jobs/import/confirm")
def confirm_career_jobs(
    data: JobImportConfirmRequest,
    service: CareerService = Depends(get_career_service),
):
    return service.confirm_job_import([job.model_dump() for job in data.jobs])


@router.patch("/jobs/{job_id}/status")
def change_career_job_status(
    job_id: int,
    data: JobStatusRequest,
    service: CareerService = Depends(get_career_service),
):
    return {"job": service.change_job_status(job_id, data.applicationStatus)}


@router.put("/jobs/{job_id}")
def update_career_job(
    job_id: int,
    data: JobCreateRequest,
    service: CareerService = Depends(get_career_service),
):
    return {"job": service.edit_job(job_id, data.model_dump())}


@router.delete("/jobs/{job_id}")
def delete_career_job(job_id: int, service: CareerService = Depends(get_career_service)):
    service.remove_job(job_id)
    return {"message": "职位已删除"}


@router.post("/jobs/{job_id}/follow-ups")
def add_job_follow_up(
    job_id: int,
    data: FollowUpCreateRequest,
    service: CareerService = Depends(get_career_service),
):
    return {"followUp": service.add_follow_up(job_id, data.dueAt, data.note)}


@router.patch("/follow-ups/{follow_up_id}/complete")
def finish_job_follow_up(follow_up_id: int, service: CareerService = Depends(get_career_service)):
    return {"followUp": service.finish_follow_up(follow_up_id)}


@router.post("/jobs/{job_id}/prepare")
def prepare_for_career_job(job_id: int, service: CareerService = Depends(get_career_service)):
    return {"jobId": job_id, "preparation": service.prepare_job(job_id)}


@router.post("/jobs/{job_id}/resume-followups")
def generate_resume_followups(job_id: int, service: CareerService = Depends(get_career_service)):
    return service.generate_resume_followups(job_id)


@router.post("/jobs/{job_id}/resume-draft")
def generate_tailored_resume_draft(job_id: int, data: ResumeDraftGenerateRequest | None = Body(default=None), service: CareerService = Depends(get_career_service)):
    return {"jobId": job_id, "draft": service.generate_resume_draft(job_id, data.model_dump() if data else None)}


@router.post("/jobs/{job_id}/interview-questions")
def generate_job_interview_questions(job_id: int, service: CareerService = Depends(get_career_service)):
    result = service.generate_interview_questions(job_id)
    return {"jobId": job_id, **result}


@router.get("/resume-versions")
def list_resume_versions(
    jobId: int | None = None,
    service: CareerService = Depends(get_career_service),
):
    return {"versions": service.list_resume_versions(jobId)}


@router.post("/resume-versions")
def save_resume_version(
    data: ResumeVersionCreateRequest,
    service: CareerService = Depends(get_career_service),
):
    return {"version": service.save_resume_version(data.model_dump())}


@router.put("/resume-versions/{version_id}")
def update_resume_version(
    version_id: int,
    data: ResumeVersionUpdateRequest,
    service: CareerService = Depends(get_career_service),
):
    return {"version": service.edit_resume_version(version_id, data.model_dump())}


@router.delete("/resume-versions/{version_id}")
def delete_resume_version(
    version_id: int,
    service: CareerService = Depends(get_career_service),
):
    service.remove_resume_version(version_id)
    return {"message": "简历版本已删除"}


@router.get("/resume-versions/{version_id}/export/docx")
def export_resume_version_docx(
    version_id: int,
    template: str = "classic",
    service: CareerService = Depends(get_career_service),
):
    docx_bytes, filename = service.export_resume_version_docx(version_id, template=template)
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": build_content_disposition(filename)},
    )


@router.post("/resume/export/docx")
def export_custom_resume_docx(
    data: ResumeExportDocxRequest,
    service: CareerService = Depends(get_career_service),
):
    docx_bytes, filename = service.export_custom_resume_docx(
        title=data.title,
        content=data.content,
        structured_content=data.structuredContent,
        template=data.template,
        citations=data.citations,
    )
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": build_content_disposition(filename)},
    )


@router.get("/action-plan")
def get_career_action_plan(service: CareerService = Depends(get_career_service)):
    return {"plan": service.action_plan()}
