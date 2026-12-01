from __future__ import annotations

import logging
import re
import zipfile
from io import BytesIO
from typing import Protocol

from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from llm_client import call_llm_for_resume_extraction
from schemas import ResumeExtractionResult, ResumeFactBank, ResumeStructuredData
from services.career_rules import extract_skills
from services.resume_facts import structured_to_fact_bank


MAX_PDF_BYTES = 8 * 1024 * 1024
MAX_RESUME_BYTES = MAX_PDF_BYTES
MAX_PDF_PAGES = 20
MAX_LLM_TEXT_CHARS = 30_000
logger = logging.getLogger(__name__)


class ResumeImportError(ValueError):
    def __init__(self, message: str, category: str = "other"):
        super().__init__(message)
        self.category = category


class ResumeParserPort(Protocol):
    def parse(self, content: bytes, filename: str, target_role: str = "") -> ResumeExtractionResult:
        ...


class ResumeImportService:
    def __init__(self, parser: ResumeParserPort):
        self.parser = parser

    def import_file(self, content: bytes, filename: str, target_role: str = "") -> ResumeExtractionResult:
        return self.parser.parse(content, filename, target_role)


def detect_resume_file_type(filename: str) -> str:
    lower = (filename or "").strip().lower()
    if lower.endswith(".pdf"):
        return "pdf"
    if lower.endswith(".docx"):
        return "docx"
    return "unknown"


def _normalize_text(value: str) -> str:
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in value.replace("\x00", "").splitlines()]
    normalized = []
    previous_blank = False
    for line in lines:
        is_blank = not line
        if is_blank and previous_blank:
            continue
        normalized.append(line)
        previous_blank = is_blank
    return "\n".join(normalized).strip()


def _fallback_structure(raw_text: str, target_role: str) -> ResumeStructuredData:
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    email_match = re.search(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", raw_text, re.IGNORECASE)
    phone_match = re.search(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)", raw_text)
    full_name = ""
    for line in lines[:8]:
        if 2 <= len(line) <= 24 and not re.search(r"[@\d:：/|]", line):
            full_name = line
            break
    return ResumeStructuredData(
        fullName=full_name,
        email=email_match.group(0) if email_match else "",
        phone=phone_match.group(0) if phone_match else "",
        targetRole=target_role,
        skills=extract_skills(raw_text),
    )


def _structure_resume_text(
    raw_text: str,
    target_role: str,
    method_prefix: str,
    warnings: list[str],
) -> tuple[ResumeStructuredData, ResumeFactBank, str, float]:
    structured = _fallback_structure(raw_text, target_role)
    method = f"{method_prefix}+rules"
    confidence = 0.45

    llm_text = raw_text[:MAX_LLM_TEXT_CHARS]
    if len(raw_text) > MAX_LLM_TEXT_CHARS:
        warnings.append("简历文本较长，AI 结构化仅分析前 30000 个字符；完整原文仍保留在预览中。")
    try:
        llm_result = call_llm_for_resume_extraction(
            llm_text,
            ResumeStructuredData.model_json_schema(),
        )
        structured = ResumeStructuredData.model_validate(llm_result)
        if target_role and not structured.targetRole:
            structured.targetRole = target_role
        method = f"{method_prefix}+llm"
        confidence = 0.85
    except Exception:
        logger.warning("简历 AI 结构化失败，已回退到本地规则", exc_info=True)
        warnings.append("AI 结构化暂不可用，当前预览由本地规则生成，请在保存前核对。")

    facts = ResumeFactBank.model_validate(structured_to_fact_bank(structured))
    return structured, facts, method, confidence


def extract_facts_from_resume_text(raw_text: str, target_role: str = "") -> dict:
    cleaned = _normalize_text(raw_text or "")
    if len(cleaned) < 20:
        raise ResumeImportError("简历文本过短，请先补充至少 20 个字后再抽取事实库", category="empty_file")
    warnings: list[str] = []
    structured, facts, method, confidence = _structure_resume_text(cleaned, target_role, "text", warnings)
    return {
        "structured": structured.model_dump(),
        "facts": facts.model_dump(),
        "extractionMethod": method,
        "confidence": confidence,
        "warnings": warnings,
    }


class LocalTextPdfResumeParser:
    def parse(self, content: bytes, filename: str, target_role: str = "") -> ResumeExtractionResult:
        self._validate_file(content, filename)
        raw_text, page_count, warnings = self._extract_text(content)
        structured, facts, method, confidence = _structure_resume_text(
            raw_text,
            target_role,
            "local_text",
            warnings,
        )
        layout = _detect_pdf_layout(content)
        return ResumeExtractionResult(
            templateMeta={"fileType": "pdf", "filename": filename, "layout": layout, "accentColor": "#1e3a5f", "recommendedTemplate": "modern_two_col" if layout == "two_column" else "classic", "hasDocxMaster": False},
            rawText=raw_text,
            structured=structured,
            facts=facts,
            fileType="pdf",
            warnings=warnings,
            extractionMethod=method,
            pageCount=page_count,
            confidence=confidence,
        )

    @staticmethod
    def _validate_file(content: bytes, filename: str):
        if not filename.lower().endswith(".pdf"):
            raise ResumeImportError("仅支持 PDF 格式的简历", category="unsupported_type")
        if not content:
            raise ResumeImportError("PDF 文件为空", category="empty_file")
        if len(content) > MAX_PDF_BYTES:
            raise ResumeImportError("PDF 文件不能超过 8 MB", category="too_large")
        if not content.startswith(b"%PDF-"):
            raise ResumeImportError("文件内容不是有效的 PDF", category="corrupted")

    @staticmethod
    def _extract_text(content: bytes):
        try:
            reader = PdfReader(BytesIO(content))
        except Exception as exc:
            raise ResumeImportError("PDF 无法读取或已经损坏", category="corrupted") from exc

        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception as exc:
                raise ResumeImportError("暂不支持带密码的 PDF", category="encrypted") from exc
            if not unlocked:
                raise ResumeImportError("暂不支持带密码的 PDF", category="encrypted")

        page_count = len(reader.pages)
        if page_count == 0:
            raise ResumeImportError("PDF 不包含可读取页面", category="corrupted")
        if page_count > MAX_PDF_PAGES:
            raise ResumeImportError(f"PDF 页数不能超过 {MAX_PDF_PAGES} 页", category="too_many_pages")

        pages = []
        warnings = []
        empty_pages = 0
        for page_number, page in enumerate(reader.pages, start=1):
            try:
                page_text = page.extract_text(extraction_mode="layout") or ""
            except Exception:
                try:
                    page_text = page.extract_text() or ""
                except Exception:
                    page_text = ""
                    warnings.append(f"第 {page_number} 页解析失败，请核对原文件。")
            page_text = _normalize_text(page_text)
            if page_text:
                pages.append(page_text)
            else:
                empty_pages += 1

        raw_text = "\n\n".join(pages).strip()
        if len(raw_text) < 40:
            raise ResumeImportError(
                "未提取到有效文本；该文件可能是扫描件，当前版本尚未启用 OCR",
                category="scanned_no_text",
            )
        if empty_pages:
            warnings.append(f"有 {empty_pages} 页未提取到文本，请核对预览是否完整。")
        return raw_text, page_count, warnings

    @staticmethod
    def _normalize_text(value: str):
        return _normalize_text(value)

    @staticmethod
    def _fallback_structure(raw_text: str, target_role: str):
        return _fallback_structure(raw_text, target_role)


def _detect_pdf_layout(content: bytes) -> str:
    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted:
            reader.decrypt("")
        page = reader.pages[0]
        width = float(page.mediabox.width)
        left, right = [], []
        def visit(text, cm, tm, font, size):
            if text.strip():
                (left if tm[4] < 0.38 * width else right).append(float(tm[5]))
        page.extract_text(visitor_text=visit)
        bands = []
        for y in sorted(left):
            if any(abs(y - r) <= 18 for r in right) and all(abs(y - b) > 18 for b in bands):
                bands.append(y)
        return "two_column" if len(bands) >= 4 else "single_column"
    except Exception:
        return "single_column"


class LocalDocxResumeParser:
    def parse(self, content: bytes, filename: str, target_role: str = "") -> ResumeExtractionResult:
        self._validate_file(content, filename)
        raw_text, block_count, warnings = self._extract_text(content)
        structured, facts, method, confidence = _structure_resume_text(
            raw_text,
            target_role,
            "docx",
            warnings,
        )
        estimated_pages = max(1, (len(raw_text) + 1799) // 1800)
        doc = Document(BytesIO(content))
        layout = "two_column" if any(len(table.columns) >= 2 for table in doc.tables) else "single_column"
        return ResumeExtractionResult(
            templateMeta={"fileType": "docx", "filename": filename, "layout": layout, "accentColor": "#1e3a5f", "recommendedTemplate": "original_docx", "hasDocxMaster": True},
            rawText=raw_text,
            structured=structured,
            facts=facts,
            fileType="docx",
            warnings=warnings,
            extractionMethod=method,
            pageCount=estimated_pages,
            confidence=confidence,
        )

    @staticmethod
    def _validate_file(content: bytes, filename: str):
        if not filename.lower().endswith(".docx"):
            raise ResumeImportError("仅支持 DOCX 格式的简历", category="unsupported_type")
        if not content:
            raise ResumeImportError("DOCX 文件为空", category="empty_file")
        if len(content) > MAX_RESUME_BYTES:
            raise ResumeImportError("DOCX 文件不能超过 8 MB", category="too_large")
        if not zipfile.is_zipfile(BytesIO(content)):
            raise ResumeImportError("文件内容不是有效的 DOCX 文档", category="corrupted")

    @staticmethod
    def _extract_text(content: bytes):
        try:
            doc = Document(BytesIO(content))
        except Exception as exc:
            raise ResumeImportError("DOCX 无法读取或已经损坏", category="corrupted") from exc

        blocks: list[str] = []
        body = doc.element.body
        for child in body.iterchildren():
            if isinstance(child, CT_P):
                text = _normalize_text(Paragraph(child, doc).text)
                if text:
                    blocks.append(text)
            elif isinstance(child, CT_Tbl):
                table = Table(child, doc)
                for row in table.rows:
                    cell_texts: list[str] = []
                    last_tc = None
                    for cell in row.cells:
                        if cell._tc is last_tc:
                            continue
                        last_tc = cell._tc
                        cell_val = _normalize_text(cell.text)
                        if cell_val:
                            cell_texts.append(cell_val)
                    if cell_texts:
                        blocks.append(" | ".join(cell_texts))

        raw_text = _normalize_text("\n".join(blocks))
        if len(raw_text) < 40:
            raise ResumeImportError(
                "未从 DOCX 中提取到有效文本；请确认简历包含文字而非纯图片",
                category="scanned_no_text",
            )
        return raw_text, len(blocks), []


class UnifiedResumeParser:
    def __init__(
        self,
        pdf_parser: ResumeParserPort | None = None,
        docx_parser: ResumeParserPort | None = None,
    ):
        self.pdf_parser = pdf_parser or LocalTextPdfResumeParser()
        self.docx_parser = docx_parser or LocalDocxResumeParser()

    def parse(self, content: bytes, filename: str, target_role: str = "") -> ResumeExtractionResult:
        file_type = detect_resume_file_type(filename)
        if file_type == "pdf":
            return self.pdf_parser.parse(content, filename, target_role)
        if file_type == "docx":
            return self.docx_parser.parse(content, filename, target_role)
        raise ResumeImportError("仅支持 PDF 或 DOCX 格式的简历", category="unsupported_type")
