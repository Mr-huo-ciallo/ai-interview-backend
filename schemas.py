from typing import Any, List, Optional

from pydantic import BaseModel, Field, field_validator


class RegisterRequest(BaseModel):
    username: str
    password: str


class LoginRequest(BaseModel):
    username: str
    password: str


class FollowUpRequest(BaseModel):
    role: str
    roleName: str
    question: str
    type: str
    answer: str
    difficulty: str = ""
    tags: str = ""
    keyPoints: str = ""
    scoringFocus: str = ""
    followupFocus: str = ""


class AnswerItem(BaseModel):
    question: str
    type: str
    answer: str
    answerMode: str = "text"
    durationSeconds: int = Field(default=0, ge=0)
    followUpQuestion: str = ""
    followUpAnswer: str = ""
    difficulty: str = ""
    tags: str = ""
    keyPoints: str = ""
    scoringFocus: str = ""
    referenceAnswerBasic: str = ""
    referenceAnswerGood: str = ""

    @field_validator("answerMode")
    @classmethod
    def normalize_answer_mode(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"text", "voice"}:
            raise ValueError("answerMode must be text or voice")
        return value


class InterviewSubmitRequest(BaseModel):
    userId: int | None = None
    jobId: int | None = None
    jobTitle: str = ""
    role: str
    roleName: str
    answers: List[AnswerItem]
    submitTime: str


class HistoryRecord(BaseModel):
    userId: int | None = None
    jobId: int | None = None
    jobTitle: str = ""
    role: str
    roleName: str
    totalScore: int
    answerCount: int
    submitTime: str
    answers: List[AnswerItem]
    featureMatrix: Optional[List[dict[str, Any]]] = None
    scoreMeta: Optional[dict[str, Any]] = None


class QuestionCreateRequest(BaseModel):
    role: str
    type: str
    content: str
    sortOrder: int = 1
    difficulty: str = "medium"
    tags: str = ""
    keyPoints: str = ""
    scoringFocus: str = ""
    referenceAnswerBasic: str = ""
    referenceAnswerGood: str = ""
    followupFocus: str = ""
    followupExamples: str = ""


class ResumeFactItem(BaseModel):
    id: str = ""
    text: str = ""
    metrics: list[str] = Field(default_factory=list)


class ResumeFactBasic(BaseModel):
    fullName: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    targetRole: str = ""
    summary: str = ""


class ResumeFactEducation(BaseModel):
    id: str = ""
    school: str = ""
    degree: str = ""
    major: str = ""
    startDate: str = ""
    endDate: str = ""
    highlights: list[str] = Field(default_factory=list)


class ResumeFactExperience(BaseModel):
    id: str = ""
    company: str = ""
    title: str = ""
    startDate: str = ""
    endDate: str = ""
    facts: list[ResumeFactItem] = Field(default_factory=list)


class ResumeFactProject(BaseModel):
    id: str = ""
    name: str = ""
    role: str = ""
    startDate: str = ""
    endDate: str = ""
    technologies: list[str] = Field(default_factory=list)
    facts: list[ResumeFactItem] = Field(default_factory=list)


class ResumeFactBank(BaseModel):
    basic: ResumeFactBasic = Field(default_factory=ResumeFactBasic)
    skills: list[str] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    education: list[ResumeFactEducation] = Field(default_factory=list)
    experience: list[ResumeFactExperience] = Field(default_factory=list)
    projects: list[ResumeFactProject] = Field(default_factory=list)


class RoleRecommendationRequest(BaseModel):
    resumeText: str = ""
    targetRole: str = ""
    forceRefresh: bool = False


class TailorSupplementItem(BaseModel):
    questionId: str = ""
    targetEntryId: str = ""
    question: str = ""
    answer: str = ""


class ResumeDraftGenerateRequest(BaseModel):
    supplements: list[TailorSupplementItem] = Field(default_factory=list)
    omittedFactIds: list[str] = Field(default_factory=list)
    persistSupplements: bool = True


class ResumeProfileRequest(BaseModel):
    resumeText: str = ""
    targetRole: str = ""
    facts: ResumeFactBank | None = None
    templateMeta: dict[str, Any] | None = None


class ResumeFactsUpdateRequest(BaseModel):
    facts: ResumeFactBank
    resumeText: str | None = None
    syncResumeText: bool = True


class ResumeFactsExtractRequest(BaseModel):
    resumeText: str = ""
    targetRole: str = ""


class JobCreateRequest(BaseModel):
    title: str
    company: str
    location: str = ""
    salary: str = ""
    requiredSkills: str = ""
    description: str = ""
    sourceUrl: str = ""


class JobStatusRequest(BaseModel):
    applicationStatus: str


class ResumeVersionCreateRequest(BaseModel):
    jobId: int | None = None
    title: str
    content: str
    source: str = "manual"
    tailoredMeta: dict[str, Any] | None = None


class ResumeVersionUpdateRequest(BaseModel):
    jobId: int | None = None
    title: str
    content: str
    tailoredMeta: dict[str, Any] | None = None


class ResumeExportDocxRequest(BaseModel):
    title: str = "个人简历"
    content: str = ""
    structuredContent: dict[str, Any] | None = None
    template: str = "classic"
    citations: list[dict[str, Any]] | None = None


class FollowUpCreateRequest(BaseModel):
    dueAt: str
    note: str


class ResumeExperience(BaseModel):
    company: str = ""
    title: str = ""
    startDate: str = ""
    endDate: str = ""
    highlights: list[str] = Field(default_factory=list)


class ResumeEducation(BaseModel):
    school: str = ""
    degree: str = ""
    major: str = ""
    startDate: str = ""
    endDate: str = ""


class ResumeProject(BaseModel):
    name: str = ""
    role: str = ""
    technologies: list[str] = Field(default_factory=list)
    highlights: list[str] = Field(default_factory=list)


class ResumeStructuredData(BaseModel):
    fullName: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    summary: str = ""
    targetRole: str = ""
    skills: list[str] = Field(default_factory=list)
    education: list[ResumeEducation] = Field(default_factory=list)
    experience: list[ResumeExperience] = Field(default_factory=list)
    projects: list[ResumeProject] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)


class ResumeExtractionResult(BaseModel):
    templateMeta: dict[str, Any] | None = None
    rawText: str
    structured: ResumeStructuredData
    facts: ResumeFactBank = Field(default_factory=ResumeFactBank)
    fileType: str = "pdf"
    warnings: list[str] = Field(default_factory=list)
    extractionMethod: str
    pageCount: int
    confidence: float


class JobImportRequest(BaseModel):
    jobs: list[dict[str, Any]]


class JobImportConfirmRequest(BaseModel):
    jobs: list[JobCreateRequest]


class LlmConfigUpdateRequest(BaseModel):
    provider: str = "custom"
    apiFormat: str = "openai"
    baseUrl: str
    model: str
    apiKey: str = ""
    enabled: bool = True


class LlmConfigTestRequest(BaseModel):
    provider: str = "custom"
    apiFormat: str = "openai"
    baseUrl: str
    model: str
    apiKey: str = ""


class JobJdParseRequest(BaseModel):
    rawText: str
    sourceUrl: str = ""
