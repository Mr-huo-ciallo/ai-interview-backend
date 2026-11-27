from io import BytesIO

from docx import Document


def register_and_login(client, username):
    password = "secret123"
    assert client.post("/api/auth/register", json={"username": username, "password": password}).status_code == 200
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


def read_docx_text(raw: bytes) -> tuple[str, int]:
    doc = Document(BytesIO(raw))
    text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    return text, len(doc.tables)


def test_export_resume_version_docx_single_column_and_owner_scoped(client):
    owner_headers = register_and_login(client, "export-owner")
    other_headers = register_and_login(client, "export-other")

    facts = {
        "basic": {
            "fullName": "沈知行",
            "email": "szx@example.com",
            "phone": "13800138000",
            "location": "上海",
            "targetRole": "Python 后端工程师",
            "summary": "5年高并发后端服务与数据库治理经验。",
        },
        "skills": ["Python", "FastAPI", "MySQL", "Redis"],
        "education": [
            {"school": "华东理工大学", "degree": "本科", "major": "软件工程", "startDate": "2016", "endDate": "2020"}
        ],
        "experience": [
            {
                "company": "星图数科",
                "title": "高级后端工程师",
                "startDate": "2021-06",
                "endDate": "2026-01",
                "facts": [{"text": "主导支付网关重构，P99 延迟下降 45%"}],
            }
        ],
        "projects": [
            {
                "name": "风控实时规则引擎",
                "role": "负责人",
                "technologies": ["FastAPI", "Redis"],
                "facts": [{"text": "支撑日均 80万 笔交易校验"}],
            }
        ],
        "certifications": ["软考系统架构设计师"],
    }
    saved_resume = client.put(
        "/api/career/resume/facts",
        headers=owner_headers,
        json={"facts": facts, "syncResumeText": True},
    ).json()["resume"]

    created = client.post(
        "/api/career/resume-versions",
        headers=owner_headers,
        json={
            "title": "星图数科 · 后端定制版",
            "content": saved_resume["resumeText"],
            "source": "fact_llm",
            "tailoredMeta": {"structuredContent": saved_resume["facts"]},
        },
    ).json()["version"]

    # Other user cannot export
    assert (
        client.get(
            f"/api/career/resume-versions/{created['id']}/export/docx",
            headers=other_headers,
        ).status_code
        == 404
    )

    # Classic ATS DOCX export: single-column (0 tables) and full content
    resp = client.get(
        f"/api/career/resume-versions/{created['id']}/export/docx?template=classic",
        headers=owner_headers,
    )
    assert resp.status_code == 200
    assert "wordprocessingml.document" in resp.headers["content-type"]
    assert "filename*=UTF-8''" in resp.headers["content-disposition"]
    text, table_count = read_docx_text(resp.content)
    assert table_count == 0
    assert "沈知行" in text
    assert "主导支付网关重构，P99 延迟下降 45%" in text
    assert "风控实时规则引擎" in text
    assert "软考系统架构设计师" in text

    # Manual edit to version content must reflect in exported DOCX
    client.put(
        f"/api/career/resume-versions/{created['id']}",
        headers=owner_headers,
        json={
            "title": "星图数科 · 手动润色版",
            "content": saved_resume["resumeText"] + "\n\n补充优势\n- 熟悉国产化数据库迁移落地",
        },
    )
    edited_resp = client.get(
        f"/api/career/resume-versions/{created['id']}/export/docx?template=compact",
        headers=owner_headers,
    )
    assert edited_resp.status_code == 200
    edited_text, edited_tables = read_docx_text(edited_resp.content)
    assert edited_tables == 0
    assert "熟悉国产化数据库迁移落地" in edited_text


def test_export_custom_resume_docx_from_draft_or_fact_bank(client):
    headers = register_and_login(client, "export-custom")

    empty_resp = client.post("/api/career/resume/export/docx", headers=headers, json={"title": "空简历"})
    assert empty_resp.status_code == 400

    resp = client.post(
        "/api/career/resume/export/docx",
        headers=headers,
        json={
            "title": "前端开发工程师 · ATS 草稿",
            "template": "compact",
            "structuredContent": {
                "basic": {"fullName": "陆川", "targetRole": "前端工程师", "email": "luchuan@example.com"},
                "skills": ["Vue", "TypeScript", "Vite"],
                "projects": [
                    {
                        "name": "低代码可视化平台",
                        "role": "核心前端",
                        "technologies": ["Vue", "TypeScript"],
                        "facts": [{"text": "构建组件渲染引擎，长表单帧率提升至 60fps"}],
                    }
                ],
            },
        },
    )
    assert resp.status_code == 200
    text, table_count = read_docx_text(resp.content)
    assert table_count == 0
    assert "陆川" in text
    assert "长表单帧率提升至 60fps" in text
