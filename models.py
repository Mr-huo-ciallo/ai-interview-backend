from time_utils import utc_now_naive
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, LargeBinary, Float

from sqlalchemy.dialects import mysql

from db import Base


class UserModel(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("username", name="uq_users_username"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(50), nullable=False)
    password_hash = Column(String(255), nullable=False)
    is_admin = Column(Boolean, nullable=False, default=False, server_default="0")
    created_at = Column(DateTime, default=datetime.now)


class HistoryRecordModel(Base):
    __tablename__ = "history_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL", name="fk_history_records_user_id"),
        nullable=True,
        index=True,
    )
    job_id = Column(
        Integer,
        ForeignKey("job_posts.id", ondelete="SET NULL", name="fk_history_records_job_id"),
        nullable=True,
        index=True,
    )
    job_title = Column(String(200), nullable=True)
    role = Column(String(50), nullable=False)
    role_name = Column(String(100), nullable=False)
    total_score = Column(Integer, nullable=False)
    answer_count = Column(Integer, nullable=False)
    submit_time = Column(String(100), nullable=False)
    answers_json = Column(Text, nullable=False)
    feature_matrix_json = Column(Text, nullable=True)
    score_meta_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.now)


class InterviewQuestionModel(Base):
    __tablename__ = "interview_questions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    role = Column(String(50), nullable=False)
    type = Column(String(50), nullable=False)
    content = Column(Text, nullable=False)
    sort_order = Column(Integer, nullable=False, default=1, server_default="1")

    difficulty = Column(String(20), nullable=False, default="medium", server_default="medium")
    tags = Column(Text, nullable=True)
    key_points = Column(Text, nullable=True)
    scoring_focus = Column(Text, nullable=True)
    reference_answer_basic = Column(Text, nullable=True)
    reference_answer_good = Column(Text, nullable=True)
    followup_focus = Column(Text, nullable=True)
    followup_examples = Column(Text, nullable=True)


class ResumeProfileModel(Base):
    __tablename__ = "resume_profiles"
    __table_args__ = (UniqueConstraint("user_id", name="uq_resume_profiles_user_id"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE", name="fk_resume_profiles_user_id"),
        nullable=False,
    )
    resume_text = Column(Text, nullable=False)
    skills_json = Column(Text, nullable=False, default="[]")
    facts_json = Column(Text, nullable=True)
    source_template_meta_json = Column(Text, nullable=True)
    source_docx_blob = Column(LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=True)
    role_recommendation_cache_json = Column(Text, nullable=True)
    target_role = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class JobPostModel(Base):
    __tablename__ = "job_posts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE", name="fk_job_posts_user_id"),
        nullable=False,
        index=True,
    )
    title = Column(String(150), nullable=False)
    company = Column(String(150), nullable=False)
    location = Column(String(100), nullable=True)
    salary = Column(String(100), nullable=True)
    required_skills = Column(Text, nullable=True)
    description = Column(Text, nullable=True)
    source_url = Column(String(500), nullable=True)
    application_status = Column(String(30), nullable=False, default="saved", server_default="saved")
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class ResumeVersionModel(Base):
    __tablename__ = "resume_versions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE", name="fk_resume_versions_user_id"),
        nullable=False,
        index=True,
    )
    job_id = Column(
        Integer,
        ForeignKey("job_posts.id", ondelete="SET NULL", name="fk_resume_versions_job_id"),
        nullable=True,
        index=True,
    )
    title = Column(String(200), nullable=False)
    content = Column(Text, nullable=False)
    source = Column(String(30), nullable=False, default="manual", server_default="manual")
    tailored_meta_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class JobFollowUpModel(Base):
    __tablename__ = "job_follow_ups"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE", name="fk_job_follow_ups_user_id"),
        nullable=False,
        index=True,
    )
    job_id = Column(
        Integer,
        ForeignKey("job_posts.id", ondelete="CASCADE", name="fk_job_follow_ups_job_id"),
        nullable=False,
        index=True,
    )
    due_at = Column(String(40), nullable=False, index=True)
    note = Column(Text, nullable=False)
    completed = Column(Boolean, nullable=False, default=False, server_default="0")
    created_at = Column(DateTime, default=datetime.now)


class UserLlmConfigModel(Base):
    __tablename__ = "user_llm_configs"
    __table_args__ = (UniqueConstraint("user_id", name="uq_user_llm_configs_user_id"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE", name="fk_user_llm_configs_user_id"),
        nullable=False,
    )
    provider = Column(String(50), nullable=False, default="custom", server_default="custom")
    api_format = Column(String(20), nullable=False, default="openai", server_default="openai")
    base_url = Column(String(500), nullable=False)
    model = Column(String(150), nullable=False)
    api_key_encrypted = Column(Text, nullable=False, default="")
    enabled = Column(Boolean, nullable=False, default=True, server_default="1")
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class ResumeImportLogModel(Base):
    __tablename__ = "resume_import_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE", name="fk_resume_import_logs_user_id"),
        nullable=False,
        index=True,
    )
    file_type = Column(String(20), nullable=False)
    status = Column(String(20), nullable=False)
    extraction_method = Column(String(50), nullable=True)
    failure_category = Column(String(50), nullable=True)
    page_count = Column(Integer, nullable=False, default=0, server_default="0")
    warning_count = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime, default=datetime.now)


class LlmCallLog(Base):
    __tablename__ = "llm_call_logs"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=True, index=True)
    feature = Column(String(64), nullable=False, default="general", index=True)
    provider = Column(String(64), nullable=False, default="system")
    model = Column(String(128), nullable=False, default="")
    status = Column(String(16), nullable=False, default="success", index=True)
    error_category = Column(String(64), nullable=True)
    error_message = Column(String(500), nullable=True)
    latency_ms = Column(Integer, nullable=False, default=0)
    prompt_tokens = Column(Integer, nullable=False, default=0)
    completion_tokens = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)
    token_estimated = Column(Boolean, nullable=False, default=False)
    estimated_cost_cny = Column(Float, nullable=False, default=0.0)
    created_at = Column(DateTime, nullable=False, default=utc_now_naive, index=True)


class AsyncJob(Base):
    __tablename__ = "async_jobs"

    id = Column(String(36), primary_key=True)
    user_id = Column(Integer, nullable=False, index=True)
    job_type = Column(String(64), nullable=False, index=True)
    status = Column(String(24), nullable=False, default="pending", index=True)
    progress = Column(Integer, nullable=False, default=0)
    stage_label = Column(String(128), nullable=False, default="等待处理中")
    attempt = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=3)
    payload_json = Column(Text, nullable=False)
    result_json = Column(Text, nullable=True)
    error_message = Column(String(500), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utc_now_naive, index=True)
    updated_at = Column(DateTime, nullable=False, default=utc_now_naive)
    finished_at = Column(DateTime, nullable=True)


class RealInterviewReviewModel(Base):
    __tablename__ = "real_interview_reviews"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=False, index=True)
    job_id = Column(Integer, ForeignKey("job_posts.id", ondelete="SET NULL", name="fk_real_interview_reviews_job_id"), nullable=True, index=True)
    company = Column(String(120), nullable=False)
    position = Column(String(120), nullable=False)
    role = Column(String(64), nullable=False, default="python")
    interview_round = Column(String(64), nullable=False, default="一面")
    interview_date = Column(String(32), nullable=False, default="")
    result = Column(String(32), nullable=False, default="pending")
    raw_notes = Column(Text, nullable=False)
    summary_json = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utc_now_naive, index=True)
    updated_at = Column(DateTime, nullable=False, default=utc_now_naive)
