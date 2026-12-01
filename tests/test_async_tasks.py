import json
import time
import uuid

import httpx
import pytest

import db
from models import AsyncJob, JobPostModel
from services.task_queue import task_queue


PAYLOAD = {"role": "java", "roleName": "Java", "answers": [], "submitTime": "now"}


def login(client, name):
    client.post("/api/auth/register", json={"username": name, "password": "password123"})
    response = client.post("/api/auth/login", json={"username": name, "password": "password123"})
    return {"Authorization": "Bearer " + response.json()["accessToken"]}


def wait_for(client, headers, task_id, status):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}", headers=headers)
        result = response.json()
        if result["status"] == status:
            return result
        time.sleep(0.01)
    pytest.fail(f"Task did not reach {status}: {result}")


@pytest.fixture(autouse=True)
def setup_queue(monkeypatch):
    monkeypatch.setattr(task_queue, "backoff_base_seconds", 0)
    with db.SessionLocal.begin() as session:
        session.query(AsyncJob).delete()


def submit(client, headers):
    response = client.post("/api/tasks/report-generate", headers=headers, json=PAYLOAD)
    assert response.status_code == 200
    return response.json()["taskId"]


def test_report_success(client, monkeypatch):
    headers = login(client, "task_success")
    monkeypatch.setattr("routers.reports.run_generate_report", lambda data, user, session, cb: {"score": 88})
    task = wait_for(client, headers, submit(client, headers), "succeeded")
    assert task["result"] == {"score": 88}
    assert task["attempt"] == 1 and task["progress"] == 100
    assert client.get("/api/tasks", headers=headers).json()["tasks"][0]["taskId"] == task["taskId"]


def test_transient_retry(client, monkeypatch):
    headers = login(client, "task_transient")
    calls = []
    def generate(*args):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ReadTimeout("timeout")
        return {"ok": True}
    monkeypatch.setattr("routers.reports.run_generate_report", generate)
    task = wait_for(client, headers, submit(client, headers), "succeeded")
    assert task["attempt"] == 2 and len(calls) == 2


def test_exhaustion_and_manual_retry(client, monkeypatch):
    headers = login(client, "task_retry")
    def fail(*args):
        raise TimeoutError("temporary failure")
    monkeypatch.setattr("routers.reports.run_generate_report", fail)
    task_id = submit(client, headers)
    failed = wait_for(client, headers, task_id, "failed")
    assert failed["attempt"] == 3 and failed["errorMessage"] == "temporary failure"
    monkeypatch.setattr("routers.reports.run_generate_report", lambda *args: {"ok": True})
    assert client.post(f"/api/tasks/{task_id}/retry", headers=headers).status_code == 200
    succeeded = wait_for(client, headers, task_id, "succeeded")
    assert succeeded["attempt"] == 1 and succeeded["errorMessage"] is None
    assert client.post(f"/api/tasks/{task_id}/retry", headers=headers).status_code == 400


def test_nontransient_and_ownership(client, monkeypatch):
    owner = login(client, "task_owner")
    other = login(client, "task_other")
    def fail(*args):
        raise ValueError("invalid")
    monkeypatch.setattr("routers.reports.run_generate_report", fail)
    task_id = submit(client, owner)
    assert wait_for(client, owner, task_id, "failed")["attempt"] == 1
    assert client.get(f"/api/tasks/{task_id}", headers=other).status_code == 404
    assert client.post(f"/api/tasks/{task_id}/retry", headers=other).status_code == 404


def test_recover_running(client, monkeypatch):
    headers = login(client, "task_recovery")
    monkeypatch.setattr("routers.reports.run_generate_report", lambda *args: {"recovered": True})
    from auth_utils import decode_access_token
    user_id = int(decode_access_token(headers["Authorization"].split()[1])["sub"])
    task_id = str(uuid.uuid4())
    with db.SessionLocal.begin() as session:
        session.add(AsyncJob(id=task_id, user_id=user_id, job_type="report_generate", status="running", payload_json=json.dumps(PAYLOAD)))
    task_queue.recover_stale_running_jobs()
    assert wait_for(client, headers, task_id, "succeeded")["result"] == {"recovered": True}


def test_resume_draft_ownership_and_success(client, monkeypatch):
    owner = login(client, "task_resume_owner")
    other = login(client, "task_resume_other")
    from auth_utils import decode_access_token
    user_id = int(decode_access_token(owner["Authorization"].split()[1])["sub"])
    with db.SessionLocal.begin() as session:
        job = JobPostModel(user_id=user_id, title="Engineer", company="Company")
        session.add(job)
        session.flush()
        job_id = job.id
    monkeypatch.setattr("services.task_queue.CareerService.generate_resume_draft", lambda self, job_id, request: {"content": "draft"})
    assert client.post("/api/tasks/resume-draft", headers=other, json={"jobId": job_id}).status_code == 404
    response = client.post("/api/tasks/resume-draft", headers=owner, json={"jobId": job_id})
    assert response.status_code == 200
    result = wait_for(client, owner, response.json()["taskId"], "succeeded")
    assert result["result"] == {"jobId": job_id, "draft": {"content": "draft"}}


def test_cancel_pending_and_filter(client, monkeypatch):
    owner = login(client, "task_cancel_owner")
    other = login(client, "task_cancel_other")
    monkeypatch.setattr(task_queue, "enqueue", lambda task_id: None)
    task_id = submit(client, owner)
    pending_id = submit(client, owner)
    assert client.post(f"/api/tasks/{task_id}/cancel", headers=other).status_code == 404
    response = client.post(f"/api/tasks/{task_id}/cancel", headers=owner)
    assert response.status_code == 200
    task = response.json()
    assert task["status"] == "cancelled" and task["stageLabel"] == "已取消"
    assert task["finishedAt"] == task["updatedAt"]
    assert client.post(f"/api/tasks/{task_id}/cancel", headers=owner).status_code == 400
    filtered = client.get("/api/tasks", params={"status": "cancelled"}, headers=owner).json()["tasks"]
    assert [item["taskId"] for item in filtered] == [task_id]
    task_queue._run(task_id)
    assert client.get(f"/api/tasks/{task_id}", headers=owner).json()["status"] == "cancelled"
    assert client.get(f"/api/tasks/{pending_id}", headers=owner).json()["status"] == "pending"


@pytest.mark.parametrize("status", ["running", "succeeded", "failed"])
def test_cancel_non_pending(client, monkeypatch, status):
    headers = login(client, f"task_cancel_{status}")
    monkeypatch.setattr(task_queue, "enqueue", lambda task_id: None)
    task_id = submit(client, headers)
    with db.SessionLocal.begin() as session:
        session.get(AsyncJob, task_id).status = status
    response = client.post(f"/api/tasks/{task_id}/cancel", headers=headers)
    assert response.status_code == 400
    assert response.json()["detail"] == "仅排队中的任务可以取消"
