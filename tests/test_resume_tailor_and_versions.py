def register_and_login(client, username):
    password = "secret123"
    assert client.post("/api/auth/register", json={"username": username, "password": password}).status_code == 200
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


def seed_fact_bank_and_job(client, headers):
    save_facts = client.put(
        "/api/career/resume/facts",
        headers=headers,
        json={
            "syncResumeText": True,
            "facts": {
                "basic": {
                    "fullName": "陈曦",
                    "email": "chenxi@example.com",
                    "phone": "13800138000",
                    "location": "杭州",
                    "targetRole": "Python 后端工程师",
                    "summary": "4年 Python 后端与分布式系统开发经验",
                },
                "skills": ["Python", "FastAPI", "MySQL", "Redis", "Docker"],
                "experience": [
                    {
                        "company": "星云科技",
                        "title": "后端工程师",
                        "startDate": "2022-03",
                        "endDate": "2026-01",
                        "facts": [
                            {"text": "负责订单查询接口优化，P99 延迟从 240ms 降至 48ms"},
                            {"text": "使用 Redis 缓存热点商品，数据库负载下降 40%"},
                        ],
                    }
                ],
                "projects": [
                    {
                        "name": "高并发结算网关",
                        "role": "核心开发",
                        "technologies": ["FastAPI", "Redis", "MySQL"],
                        "facts": [
                            {"text": "设计幂等重试与对账机制，支撑日均 20万 笔交易"}
                        ],
                    }
                ],
            },
        },
    )
    assert save_facts.status_code == 200

    job_resp = client.post(
        "/api/career/jobs",
        headers=headers,
        json={
            "title": "高级 Python 后端工程师",
            "company": "极光数据",
            "location": "杭州",
            "requiredSkills": "Python、FastAPI、Redis、MySQL",
            "description": "负责高并发交易与缓存优化。",
        },
    )
    assert job_resp.status_code == 200
    return job_resp.json()["job"]


def test_fact_constrained_tailor_verifies_citations_and_blocks_fabrications(client, monkeypatch):
    headers = register_and_login(client, "tailor-verify")
    job = seed_fact_bank_and_job(client, headers)

    monkeypatch.setattr(
        "services.career.call_llm_for_fact_tailored_resume",
        lambda _payload: {
            "title": "极光数据 · 高级 Python 后端工程师 · 事实定制",
            "summary": "4年 Python/FastAPI 后端经验，擅长 Redis 缓存与高并发交易优化。",
            "selectedSkills": ["Redis", "FastAPI", "Python", "Kubernetes"],
            "rewrites": [
                {
                    "factId": "exp-1-f-1",
                    "rewrittenText": "主导核心订单查询性能治理，将接口 P99 延迟从 240ms 压降至 48ms",
                    "reason": "突出高并发性能治理关键词",
                },
                {
                    "factId": "exp-1-f-2",
                    "rewrittenText": "构建 Redis 缓存架构，数据库负载下降 85% 并节省 300万元",
                    "reason": "夸大了原数据用于测试防编造检测",
                },
                {
                    "factId": "exp-99-f-9",
                    "rewrittenText": "凭空捏造的经历条目",
                    "reason": "无效 factId",
                },
            ],
        },
    )

    resp = client.post(f"/api/career/jobs/{job['id']}/resume-draft", headers=headers)
    assert resp.status_code == 200
    draft = resp.json()["draft"]

    assert draft["source"] == "fact_llm"
    assert draft["usedFactBank"] is True
    assert set(draft["factIdsUsed"]) == {"exp-1-f-1", "exp-1-f-2", "proj-1-f-1"}

    validation = draft["validation"]
    assert validation["verified"] is False
    assert validation["invalidFactIds"] == ["exp-99-f-9"]
    assert validation["unverifiedEntities"] == ["Kubernetes"]
    assert "85%" in validation["unverifiedMetrics"]
    assert "300万元" in validation["unverifiedMetrics"]

    # Fabricated skill must be stripped from assembled resume & structured skills
    assert "Kubernetes" not in draft["structuredContent"]["skills"]
    assert "Kubernetes" not in draft["content"]
    assert "凭空捏造" not in draft["content"]

    citations_by_id = {c["factId"]: c for c in draft["citations"]}
    assert citations_by_id["exp-1-f-1"]["status"] == "verified"
    assert citations_by_id["exp-1-f-1"]["changed"] is True
    assert citations_by_id["exp-1-f-2"]["status"] == "warning"
    assert citations_by_id["exp-1-f-2"]["warnings"]
    assert citations_by_id["proj-1-f-1"]["status"] == "verified"
    assert citations_by_id["proj-1-f-1"]["changed"] is False


def test_fact_tailor_falls_back_to_fact_rule_when_llm_fails(client, monkeypatch):
    headers = register_and_login(client, "tailor-fallback")
    job = seed_fact_bank_and_job(client, headers)

    monkeypatch.setattr(
        "services.career.call_llm_for_fact_tailored_resume",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("LLM offline")),
    )

    resp = client.post(f"/api/career/jobs/{job['id']}/resume-draft", headers=headers)
    assert resp.status_code == 200
    draft = resp.json()["draft"]
    assert draft["source"] == "fact_rule"
    assert draft["usedFactBank"] is True
    assert draft["validation"]["verified"] is True
    assert len(draft["citations"]) == 3
    # Matched skills ordered ahead of unmatched Docker
    assert draft["structuredContent"]["skills"][-1] == "Docker"


def test_resume_versions_crud_filtering_and_ownership(client, monkeypatch):
    owner_headers = register_and_login(client, "version-owner")
    other_headers = register_and_login(client, "version-other")
    job = seed_fact_bank_and_job(client, owner_headers)

    monkeypatch.setattr(
        "services.career.call_llm_for_fact_tailored_resume",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("use rule")),
    )
    draft = client.post(f"/api/career/jobs/{job['id']}/resume-draft", headers=owner_headers).json()["draft"]

    # Create job-linked version with tailoredMeta
    created = client.post(
        "/api/career/resume-versions",
        headers=owner_headers,
        json={
            "jobId": job["id"],
            "title": draft["title"],
            "content": draft["content"],
            "source": draft["source"],
            "tailoredMeta": {
                "baselineText": draft["baselineText"],
                "factIdsUsed": draft["factIdsUsed"],
                "citations": draft["citations"],
                "validation": draft["validation"],
                "structuredContent": draft["structuredContent"],
            },
        },
    )
    assert created.status_code == 200
    v1 = created.json()["version"]
    assert v1["jobId"] == job["id"]
    assert v1["company"] == "极光数据"
    assert v1["tailoredMeta"]["factIdsUsed"] == draft["factIdsUsed"]

    # Create a second unlinked manual version
    v2 = client.post(
        "/api/career/resume-versions",
        headers=owner_headers,
        json={"title": "通用备份版本", "content": "通用版本内容", "source": "manual"},
    ).json()["version"]

    # List all vs filtered by jobId
    all_versions = client.get("/api/career/resume-versions", headers=owner_headers).json()["versions"]
    assert len(all_versions) == 2
    job_versions = client.get(f"/api/career/resume-versions?jobId={job['id']}", headers=owner_headers).json()["versions"]
    assert [item["id"] for item in job_versions] == [v1["id"]]

    # Other user cannot edit or delete
    assert (
        client.put(
            f"/api/career/resume-versions/{v1['id']}",
            headers=other_headers,
            json={"title": "hacked", "content": "hacked"},
        ).status_code
        == 404
    )
    assert client.delete(f"/api/career/resume-versions/{v1['id']}", headers=other_headers).status_code == 404

    # Owner can edit & delete
    updated = client.put(
        f"/api/career/resume-versions/{v1['id']}",
        headers=owner_headers,
        json={
            "jobId": job["id"],
            "title": "极光数据 · 最终投递版",
            "content": v1["content"] + "\n补充投递说明",
        },
    )
    assert updated.status_code == 200
    assert updated.json()["version"]["title"] == "极光数据 · 最终投递版"
    assert updated.json()["version"]["tailoredMeta"]["factIdsUsed"] == draft["factIdsUsed"]

    deleted = client.delete(f"/api/career/resume-versions/{v2['id']}", headers=owner_headers)
    assert deleted.status_code == 200
    remaining = client.get("/api/career/resume-versions", headers=owner_headers).json()["versions"]
    assert [item["id"] for item in remaining] == [v1["id"]]
