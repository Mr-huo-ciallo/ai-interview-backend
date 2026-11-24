from io import BytesIO

from docx import Document

from services.resume_facts import (
    extract_metrics_from_text,
    fact_bank_to_resume_text,
    normalize_fact_bank,
)


def register_and_login(client, username):
    password = "secret123"
    assert client.post("/api/auth/register", json={"username": username, "password": password}).status_code == 200
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


def build_docx_bytes(paragraphs: list[str], table_rows: list[list[str]] | None = None) -> bytes:
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    if table_rows:
        table = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r_idx, row in enumerate(table_rows):
            for c_idx, val in enumerate(row):
                table.cell(r_idx, c_idx).text = val
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_fact_bank_normalization_assigns_stable_ids_and_metrics():
    metrics = extract_metrics_from_text("将接口 P99 延迟从 240ms 降低到 45ms，吞吐提升 35%，支撑 10万 DAU")
    assert "240ms" in metrics
    assert "45ms" in metrics
    assert "35%" in metrics
    assert "10万" in metrics

    normalized = normalize_fact_bank({
        "basic": {"fullName": "  张三 ", "targetRole": "后端开发"},
        "skills": ["Python", "python", "FastAPI", " "],
        "experience": [
            {
                "company": "示例科技",
                "title": "高级后端工程师",
                "startDate": "2023-03",
                "endDate": "2026-01",
                "facts": [
                    {"text": "主导订单系统重构，峰值 QPS 提升 3倍"},
                    {"id": "custom-fact-1", "text": "搭建告警体系，故障恢复时间缩短 50%"},
                ],
            }
        ],
    })
    assert normalized["skills"] == ["Python", "FastAPI"]
    exp = normalized["experience"][0]
    assert exp["id"] == "exp-1"
    assert exp["facts"][0]["id"] == "exp-1-f-1"
    assert "3倍" in exp["facts"][0]["metrics"]
    assert exp["facts"][1]["id"] == "custom-fact-1"
    assert "50%" in exp["facts"][1]["metrics"]

    # Re-normalizing preserves existing IDs
    again = normalize_fact_bank(normalized)
    assert again["experience"][0]["id"] == "exp-1"
    assert again["experience"][0]["facts"][0]["id"] == "exp-1-f-1"
    assert again["experience"][0]["facts"][1]["id"] == "custom-fact-1"

    rendered = fact_bank_to_resume_text(again)
    assert "张三" in rendered
    assert "示例科技" in rendered
    assert "峰值 QPS 提升 3倍" in rendered


def test_docx_import_extracts_paragraphs_and_tables_and_records_stats(client, monkeypatch):
    headers = register_and_login(client, "docx-owner")
    monkeypatch.setattr(
        "services.resume_import.call_llm_for_resume_extraction",
        lambda _text, _schema: {
            "fullName": "王五",
            "email": "wangwu@example.com",
            "phone": "13900139000",
            "location": "上海",
            "summary": "5年 Python 后端开发经验",
            "targetRole": "Python 后端工程师",
            "skills": ["Python", "FastAPI", "MySQL", "Redis"],
            "education": [
                {"school": "示例大学", "degree": "本科", "major": "计算机科学", "startDate": "2016", "endDate": "2020"}
            ],
            "experience": [
                {
                    "company": "云帆科技",
                    "title": "后端工程师",
                    "startDate": "2021-01",
                    "endDate": "2026-01",
                    "highlights": ["重构结算服务，查询耗时下降 40%"],
                }
            ],
            "projects": [
                {
                    "name": "实时风控平台",
                    "role": "核心开发",
                    "technologies": ["FastAPI", "Redis"],
                    "highlights": ["支撑日均 50万 笔风控校验，可用性 99.95%"],
                }
            ],
            "certifications": ["AWS SAA"],
        },
    )

    docx_bytes = build_docx_bytes(
        [
            "王五 Python 后端工程师 wangwu@example.com 13900139000",
            "拥有 5 年 Python、FastAPI、MySQL、Redis 后端系统设计与高并发治理经验。",
        ],
        table_rows=[
            ["云帆科技", "后端工程师", "2021-01 - 2026-01"],
            ["实时风控平台", "FastAPI / Redis", "日均 50万 笔风控校验，可用性 99.95%"],
        ],
    )
    resp = client.post(
        "/api/career/resume/import",
        headers=headers,
        files={
            "file": (
                "resume.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"targetRole": "Python 后端工程师"},
    )
    assert resp.status_code == 200
    extraction = resp.json()["extraction"]
    assert extraction["fileType"] == "docx"
    assert extraction["extractionMethod"] == "docx+llm"
    assert "云帆科技" in extraction["rawText"]
    assert "实时风控平台" in extraction["rawText"]
    assert extraction["facts"]["basic"]["fullName"] == "王五"
    assert extraction["facts"]["experience"][0]["facts"][0]["id"] == "exp-1-f-1"
    assert "40%" in extraction["facts"]["experience"][0]["facts"][0]["metrics"]
    assert "99.95%" in extraction["facts"]["projects"][0]["facts"][0]["metrics"]

    # Send one invalid docx and one unsupported file to verify failure telemetry
    bad_docx = client.post(
        "/api/career/resume/import",
        headers=headers,
        files={"file": ("broken.docx", b"not a zip", "application/octet-stream")},
    )
    assert bad_docx.status_code == 400
    assert "有效的 DOCX" in bad_docx.json()["detail"]

    bad_txt = client.post(
        "/api/career/resume/import",
        headers=headers,
        files={"file": ("resume.txt", b"plain text", "text/plain")},
    )
    assert bad_txt.status_code == 400
    assert "PDF 或 DOCX" in bad_txt.json()["detail"]

    stats_resp = client.get("/api/career/resume/import-stats", headers=headers)
    assert stats_resp.status_code == 200
    stats = stats_resp.json()["stats"]
    assert stats["totalCount"] == 3
    assert stats["completedCount"] == 1
    assert stats["failedCount"] == 2
    assert stats["byFileType"]["docx"]["completed"] == 1
    assert stats["byFileType"]["docx"]["failed"] == 1
    assert stats["failureCategories"]["corrupted"] == 1
    assert stats["failureCategories"]["unsupported_type"] == 1
    assert stats["ocrThresholdReached"] is False


def test_resume_fact_bank_crud_sync_and_extract(client, monkeypatch):
    headers = register_and_login(client, "facts-owner")

    # Initial empty state
    empty_resp = client.get("/api/career/resume/facts", headers=headers)
    assert empty_resp.status_code == 200
    assert empty_resp.json()["factsSummary"]["hasFacts"] is False

    # Save facts directly with syncResumeText=True
    save_resp = client.put(
        "/api/career/resume/facts",
        headers=headers,
        json={
            "syncResumeText": True,
            "facts": {
                "basic": {
                    "fullName": "赵六",
                    "email": "zhaoliu@example.com",
                    "targetRole": "前端开发工程师",
                    "summary": "专注 Vue3 与工程化性能优化",
                },
                "skills": ["Vue", "TypeScript", "Vite"],
                "projects": [
                    {
                        "name": "中台组件库",
                        "role": "负责人",
                        "technologies": ["Vue", "Vitest"],
                        "facts": [{"text": "首屏加载时间从 2.4s 优化至 0.9s，打包体积减少 38%"}],
                    }
                ],
            },
        },
    )
    assert save_resp.status_code == 200
    saved = save_resp.json()["resume"]
    assert saved["targetRole"] == "前端开发工程师"
    assert "赵六" in saved["resumeText"]
    assert "中台组件库" in saved["resumeText"]
    assert "Vitest" in saved["skills"]
    assert saved["factsSummary"]["projectCount"] == 1
    assert saved["factsSummary"]["metricFactCount"] == 1

    # Legacy PUT /api/career/resume without facts preserves stored facts
    legacy_resp = client.put(
        "/api/career/resume",
        headers=headers,
        json={"resumeText": saved["resumeText"] + "\n补充内容", "targetRole": "前端架构师"},
    )
    assert legacy_resp.status_code == 200
    assert legacy_resp.json()["resume"]["facts"]["basic"]["fullName"] == "赵六"

    # Extract facts preview from saved resume text (LLM fallback path)
    monkeypatch.setattr(
        "services.resume_import.call_llm_for_resume_extraction",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    extract_resp = client.post("/api/career/resume/extract-facts", headers=headers, json={})
    assert extract_resp.status_code == 200
    ext = extract_resp.json()["extraction"]
    assert ext["extractionMethod"] == "text+rules"
    assert ext["facts"]["basic"]["email"] == "zhaoliu@example.com"
    assert ext["warnings"]

    # Dashboard includes facts & factsSummary
    dash = client.get("/api/career/dashboard", headers=headers).json()
    assert dash["resume"]["factsSummary"]["hasFacts"] is True
    assert dash["resume"]["facts"]["projects"][0]["facts"][0]["id"] == "proj-1-f-1"
