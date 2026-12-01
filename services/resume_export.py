from __future__ import annotations

from io import BytesIO
from copy import deepcopy
import re
from urllib.parse import quote

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

from services.resume_facts import fact_bank_to_resume_text, has_fact_bank_content, normalize_fact_bank


ATS_TEMPLATE_SPECS = {
    "classic": {
        "name": "经典单栏 ATS",
        "margin_tb_mm": 17,
        "margin_lr_mm": 19,
        "name_pt": 18,
        "heading_pt": 11.5,
        "body_pt": 10,
        "meta_pt": 9.5,
        "space_after_pt": 3.5,
        "section_before_pt": 10,
        "line_spacing": 1.18,
    },
    "compact": {
        "name": "紧凑单栏 ATS",
        "margin_tb_mm": 12.5,
        "margin_lr_mm": 14.5,
        "name_pt": 16,
        "heading_pt": 10.5,
        "body_pt": 9.2,
        "meta_pt": 8.8,
        "space_after_pt": 2,
        "section_before_pt": 7,
        "line_spacing": 1.1,
    },
}

ATS_TEMPLATE_SPECS["modern_two_col"] = dict(ATS_TEMPLATE_SPECS["classic"], name="现代双栏")

_KNOWN_HEADINGS = {
    "个人简介",
    "自我评价",
    "核心优势",
    "专业技能",
    "技能清单",
    "工作经历",
    "实习经历",
    "工作与实习经历",
    "项目经历",
    "项目经验",
    "教育经历",
    "教育背景",
    "证书与荣誉",
    "获奖情况",
    "Summary",
    "Skills",
    "Experience",
    "Projects",
    "Education",
    "Certifications",
}


def resolve_template_name(template: str | None) -> str:
    key = (template or "classic").strip().lower()
    return key if key in ATS_TEMPLATE_SPECS else "classic"


def build_export_filename(title: str, ext: str = "docx") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "-", (title or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-_")
    if not cleaned:
        cleaned = "ats-resume"
    return f"{cleaned[:80]}.{ext.lstrip('.')}"


def build_content_disposition(filename: str) -> str:
    ascii_fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).strip("_") or "resume.docx"
    if not ascii_fallback.lower().endswith(".docx"):
        ascii_fallback = f"{ascii_fallback}.docx"
    encoded = quote(filename, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


def _parse_plain_text_to_sections(content: str, fallback_title: str = "") -> dict:
    lines = [line.strip() for line in (content or "").replace("\r\n", "\n").splitlines()]
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if not line:
            if current:
                blocks.append(current)
                current = []
        else:
            current.append(line)
    if current:
        blocks.append(current)

    header_name = ""
    target_role = ""
    contacts = ""
    sections: list[dict] = []

    start_idx = 0
    if blocks and blocks[0][0] not in _KNOWN_HEADINGS and not blocks[0][0].startswith(("-", "•", "*")):
        header_block = blocks[0]
        header_name = header_block[0]
        for line in header_block[1:]:
            if line.startswith(("目标岗位：", "目标岗位:")):
                target_role = line.split("：", 1)[-1].split(":", 1)[-1].strip()
            elif "|" in line or "@" in line or re.search(r"1[3-9]\d{9}", line):
                contacts = f"{contacts} | {line}" if contacts else line
            elif not target_role:
                target_role = line
            else:
                contacts = f"{contacts} | {line}" if contacts else line
        start_idx = 1

    if not header_name and fallback_title:
        header_name = fallback_title

    for block in blocks[start_idx:]:
        first = block[0]
        if first in _KNOWN_HEADINGS or (len(first) <= 14 and len(block) > 1 and not first.startswith(("-", "•", "*"))):
            heading = first
            body_lines = block[1:]
        else:
            heading = "简历内容" if not sections else ""
            body_lines = block

        if heading:
            sections.append({"title": heading, "lines": body_lines})
        elif sections:
            sections[-1]["lines"].extend(body_lines)
        else:
            sections.append({"title": "简历内容", "lines": body_lines})

    return {
        "mode": "parsed",
        "headerName": header_name,
        "targetRole": target_role,
        "contacts": contacts,
        "sections": sections,
    }


def build_ats_document_data(
    title: str,
    content: str,
    structured: dict | None = None,
    fallback_facts: dict | None = None,
) -> dict:
    cleaned_content = (content or "").strip()
    candidate_structured = structured if has_fact_bank_content(structured) else None

    # Use structured data directly when content is empty or matches the canonical rendered text
    if candidate_structured is not None:
        normalized = normalize_fact_bank(candidate_structured)
        canonical_text = fact_bank_to_resume_text(normalized).strip()
        if not cleaned_content or cleaned_content == canonical_text:
            return {"mode": "structured", "title": title, "facts": normalized}

    if not cleaned_content and has_fact_bank_content(fallback_facts):
        normalized = normalize_fact_bank(fallback_facts)
        return {"mode": "structured", "title": title, "facts": normalized}

    parsed = _parse_plain_text_to_sections(cleaned_content, fallback_title=title)
    if has_fact_bank_content(fallback_facts):
        basic = normalize_fact_bank(fallback_facts)["basic"]
        if not parsed["contacts"]:
            contacts = " | ".join(v for v in (basic["phone"], basic["email"], basic["location"]) if v)
            if contacts:
                parsed["contacts"] = contacts
        if not parsed["targetRole"] and basic["targetRole"]:
            parsed["targetRole"] = basic["targetRole"]
    return parsed


def _apply_font(run, font_pt: float, bold: bool = False, color: tuple[int, int, int] = (15, 23, 42)):
    run.font.name = "Calibri"
    run.font.size = Pt(font_pt)
    run.bold = bold
    run.font.color.rgb = RGBColor(*color)
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:eastAsia"), "微软雅黑")
    rfonts.set(qn("w:ascii"), "Calibri")
    rfonts.set(qn("w:hAnsi"), "Calibri")


def _add_bottom_border(paragraph, color_hex: str = "334155", size: str = "6"):
    ppr = paragraph._p.get_or_add_pPr()
    pbdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), size)
    bottom.set(qn("w:space"), "3")
    bottom.set(qn("w:color"), color_hex)
    pbdr.append(bottom)
    ppr.append(pbdr)


def _add_section_heading(doc: Document, title: str, spec: dict):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(spec["section_before_pt"])
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.keep_with_next = True
    run = p.add_run(title)
    _apply_font(run, spec["heading_pt"], bold=True, color=(15, 23, 42))
    _add_bottom_border(p)
    return p


def _add_body_line(doc: Document, text: str, spec: dict, bold: bool = False, indent_mm: float = 0.0, color=(30, 41, 59)):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(spec["space_after_pt"])
    p.paragraph_format.line_spacing = spec["line_spacing"]
    if indent_mm > 0:
        p.paragraph_format.left_indent = Mm(indent_mm)
    run = p.add_run(text)
    _apply_font(run, spec["body_pt"], bold=bold, color=color)
    return p


def _all_paragraphs(container):
    paragraphs = list(container.paragraphs)
    for table in container.tables:
        seen = set()
        for row in table.rows:
            for cell in row.cells:
                if id(cell._tc) not in seen:
                    seen.add(id(cell._tc))
                    paragraphs.extend(_all_paragraphs(cell))
    return paragraphs


def _original_docx(blob, citations):
    doc = Document(BytesIO(blob))
    matched = {}
    def norm(text):
        return re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE).casefold()
    for citation in citations or []:
        action = citation.get("action")
        old = citation.get("originalText") or ""
        if action not in ("keep", "rewrite", "omit") or not norm(old):
            continue
        paragraph = next((p for p in _all_paragraphs(doc) if norm(old) in norm(p.text)), None)
        if paragraph is None:
            continue
        if action != "omit":
            matched[citation.get("entryId")] = paragraph
        if action == "keep":
            continue
        if action == "omit":
            element = paragraph._element
            element.getparent().remove(element)
        else:
            text = paragraph.text
            replacement = citation.get("rewrittenText") or ""
            text = text.replace(old, replacement) if old in text else replacement
            if paragraph.runs:
                paragraph.runs[0].text = text
                for run in paragraph.runs[1:]:
                    run.text = ""
            else:
                paragraph.add_run(text)
    for citation in citations or []:
        if citation.get("action") != "added" or not citation.get("rewrittenText"):
            continue
        neighbor = matched.get(citation.get("entryId"))
        if neighbor is None:
            title = citation.get("entryTitle", "").split(" · ")[0]
            neighbor = next((p for p in _all_paragraphs(doc) if title and title in p.text), None)
        if neighbor is not None:
            element = deepcopy(neighbor._element)
            neighbor._element.addnext(element)
            from docx.text.paragraph import Paragraph
            new = Paragraph(element, neighbor._parent)
            if new.runs:
                new.runs[0].text = citation["rewrittenText"]
                for run in new.runs[1:]:
                    run.text = ""
            else:
                new.add_run(citation["rewrittenText"])
            matched[citation.get("entryId")] = new
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def _two_column_docx(title, data):
    doc = Document()
    table = doc.add_table(rows=1, cols=2)
    table.autofit = False
    left, right = table.rows[0].cells
    left.width, right.width = Mm(52), Mm(116)
    shading = OxmlElement("w:shd")
    shading.set(qn("w:fill"), "F1F5F9")
    left._tc.get_or_add_tcPr().append(shading)
    facts = data.get("facts") if data["mode"] == "structured" else None
    if facts:
        basic = facts["basic"]
        left.paragraphs[0].add_run(basic["fullName"] or title).bold = True
        for text in [basic["targetRole"], basic["phone"], basic["email"], basic["location"]]:
            if text:
                left.add_paragraph(text)
        for heading, values in (("专业技能", facts["skills"]), ("教育经历", [" ".join(filter(None, [e["school"], e["degree"], e["major"]])) for e in facts["education"]]), ("证书与荣誉", facts["certifications"])):
            if values:
                left.add_paragraph(heading).runs[0].bold = True
                for value in values:
                    left.add_paragraph(value)
        right.paragraphs[0].add_run("个人简介").bold = True
        if basic["summary"]:
            right.add_paragraph(basic["summary"])
        for section, label in (("projects", "项目经历"), ("experience", "工作经历")):
            if facts[section]:
                right.add_paragraph(label).runs[0].bold = True
            for entry in facts[section]:
                right.add_paragraph(" · ".join(filter(None, [entry.get("name") or entry.get("company"), entry.get("role") or entry.get("title")]))).runs[0].bold = True
                for fact in entry["facts"]:
                    right.add_paragraph("• " + fact["text"])
    else:
        left.paragraphs[0].text = data.get("headerName") or title
        for section in data.get("sections", []):
            if section.get("title"):
                right.add_paragraph(section["title"]).runs[0].bold = True
            for line in section.get("lines", []):
                right.add_paragraph(line)
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def render_ats_docx(
    title: str,
    content: str,
    structured: dict | None = None,
    fallback_facts: dict | None = None,
    template: str = "classic",
    source_docx_blob: bytes | None = None,
    citations: list[dict] | None = None,
) -> bytes:
    if template == "original_docx" and source_docx_blob:
        try:
            return _original_docx(source_docx_blob, citations)
        except Exception:
            pass
    template_key = resolve_template_name(template)
    spec = ATS_TEMPLATE_SPECS[template_key]
    data = build_ats_document_data(title, content, structured=structured, fallback_facts=fallback_facts)

    if template_key == "modern_two_col":
        return _two_column_docx(title, data)

    doc = Document()
    for section in doc.sections:
        section.page_width = Mm(210)
        section.page_height = Mm(297)
        section.top_margin = Mm(spec["margin_tb_mm"])
        section.bottom_margin = Mm(spec["margin_tb_mm"])
        section.left_margin = Mm(spec["margin_lr_mm"])
        section.right_margin = Mm(spec["margin_lr_mm"])

    if data["mode"] == "structured":
        facts = data["facts"]
        basic = facts["basic"]

        name_p = doc.add_paragraph()
        name_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        name_p.paragraph_format.space_before = Pt(0)
        name_p.paragraph_format.space_after = Pt(2)
        name_run = name_p.add_run(basic["fullName"] or title or "个人简历")
        _apply_font(name_run, spec["name_pt"], bold=True, color=(15, 23, 42))

        meta_parts = []
        if basic["targetRole"]:
            meta_parts.append(f"目标岗位：{basic['targetRole']}")
        for item in (basic["phone"], basic["email"], basic["location"]):
            if item:
                meta_parts.append(item)
        if meta_parts:
            meta_p = doc.add_paragraph()
            meta_p.paragraph_format.space_before = Pt(0)
            meta_p.paragraph_format.space_after = Pt(4)
            meta_run = meta_p.add_run("  |  ".join(meta_parts))
            _apply_font(meta_run, spec["meta_pt"], bold=False, color=(71, 85, 105))

        if basic["summary"]:
            _add_section_heading(doc, "个人简介", spec)
            _add_body_line(doc, basic["summary"], spec)

        if facts["skills"]:
            _add_section_heading(doc, "专业技能", spec)
            _add_body_line(doc, "、".join(facts["skills"]), spec)

        if facts["experience"]:
            _add_section_heading(doc, "工作经历", spec)
            for exp in facts["experience"]:
                period = " - ".join(v for v in (exp["startDate"], exp["endDate"]) if v)
                headline = "  |  ".join(v for v in (exp["company"], exp["title"], period) if v)
                if headline:
                    _add_body_line(doc, headline, spec, bold=True, color=(15, 23, 42))
                for fact in exp["facts"]:
                    _add_body_line(doc, f"• {fact['text']}", spec, indent_mm=3.5)

        if facts["projects"]:
            _add_section_heading(doc, "项目经历", spec)
            for proj in facts["projects"]:
                period = " - ".join(v for v in (proj["startDate"], proj["endDate"]) if v)
                headline = "  |  ".join(v for v in (proj["name"], proj["role"], period) if v)
                if headline:
                    _add_body_line(doc, headline, spec, bold=True, color=(15, 23, 42))
                if proj["technologies"]:
                    _add_body_line(
                        doc,
                        f"技术栈：{'、'.join(proj['technologies'])}",
                        spec,
                        indent_mm=3.5,
                        color=(71, 85, 105),
                    )
                for fact in proj["facts"]:
                    _add_body_line(doc, f"• {fact['text']}", spec, indent_mm=3.5)

        if facts["education"]:
            _add_section_heading(doc, "教育经历", spec)
            for edu in facts["education"]:
                period = " - ".join(v for v in (edu["startDate"], edu["endDate"]) if v)
                headline = "  |  ".join(v for v in (edu["school"], edu["degree"], edu["major"], period) if v)
                if headline:
                    _add_body_line(doc, headline, spec, bold=True, color=(15, 23, 42))
                for highlight in edu["highlights"]:
                    _add_body_line(doc, f"• {highlight}", spec, indent_mm=3.5)

        if facts["certifications"]:
            _add_section_heading(doc, "证书与荣誉", spec)
            _add_body_line(doc, "、".join(facts["certifications"]), spec)
    else:
        name_p = doc.add_paragraph()
        name_p.paragraph_format.space_before = Pt(0)
        name_p.paragraph_format.space_after = Pt(2)
        name_run = name_p.add_run(data["headerName"] or title or "个人简历")
        _apply_font(name_run, spec["name_pt"], bold=True, color=(15, 23, 42))

        meta_parts = []
        if data["targetRole"]:
            meta_parts.append(f"目标岗位：{data['targetRole']}")
        if data["contacts"]:
            meta_parts.append(data["contacts"])
        if meta_parts:
            meta_p = doc.add_paragraph()
            meta_p.paragraph_format.space_before = Pt(0)
            meta_p.paragraph_format.space_after = Pt(4)
            meta_run = meta_p.add_run("  |  ".join(meta_parts))
            _apply_font(meta_run, spec["meta_pt"], bold=False, color=(71, 85, 105))

        for sec in data["sections"]:
            _add_section_heading(doc, sec["title"], spec)
            for line in sec["lines"]:
                if line.startswith(("- ", "• ", "* ")):
                    _add_body_line(doc, f"• {line[2:].strip()}", spec, indent_mm=3.5)
                elif "|" in line and not line.startswith("技术栈"):
                    _add_body_line(doc, line, spec, bold=True, color=(15, 23, 42))
                else:
                    _add_body_line(doc, line, spec)

    output = BytesIO()
    doc.save(output)
    return output.getvalue()
