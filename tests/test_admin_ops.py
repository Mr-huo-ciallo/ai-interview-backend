from time_utils import utc_now_naive
from datetime import timedelta

import httpx
import pytest

import db
import llm_client
from models import LlmCallLog, UserModel
from services.llm_monitor import use_llm_context


@pytest.fixture(autouse=True)
def clear_logs():
    with db.SessionLocal.begin() as session:
        session.query(LlmCallLog).delete()
    yield


@pytest.fixture
def llm_config(monkeypatch):
    monkeypatch.setattr(llm_client, 'get_effective_llm_config', lambda: {'provider': 'deepseek', 'api_format': 'openai', 'base_url': 'https://example.com', 'api_key': 'key', 'model': 'deepseek-chat'})


def mock_response(monkeypatch, data=None, error=None):
    class Client:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def post(self, *args, **kwargs):
            if error:
                raise error
            return httpx.Response(200, json=data, request=httpx.Request('POST', 'https://example.com'))
    monkeypatch.setattr(llm_client.httpx, 'Client', Client)


def last_log():
    with db.SessionLocal() as session:
        return session.query(LlmCallLog).order_by(LlmCallLog.id.desc()).first()


def test_completion_usage(llm_config, monkeypatch):
    mock_response(monkeypatch, {'choices': [{'message': {'content': 'hello'}}], 'usage': {'prompt_tokens': 1000, 'completion_tokens': 500, 'total_tokens': 1500}})
    with use_llm_context(user_id=42, feature='resume_parse'):
        assert llm_client._chat_completion('system', 'user', 0) == 'hello'
    log = last_log()
    assert (log.user_id, log.feature, log.total_tokens, log.token_estimated, log.estimated_cost_cny) == (42, 'resume_parse', 1500, False, .006)


def test_completion_estimates_tokens(llm_config, monkeypatch):
    mock_response(monkeypatch, {'choices': [{'message': {'content': 'hello'}}]})
    assert llm_client._chat_completion('system', 'user', 0) == 'hello'
    log = last_log()
    assert (log.prompt_tokens, log.completion_tokens, log.total_tokens, log.token_estimated) == (5, 2, 7, True)


def test_completion_failure_preserves_exception(llm_config, monkeypatch):
    error = httpx.ReadTimeout('timed out')
    mock_response(monkeypatch, error=error)
    with pytest.raises(httpx.ReadTimeout) as caught:
        llm_client._chat_completion('system', 'user', 0)
    assert caught.value is error
    assert last_log().error_category == 'timeout'


def test_logging_failure_does_not_break_completion(llm_config, monkeypatch):
    mock_response(monkeypatch, {'choices': [{'message': {'content': 'ok'}}]})
    def fail():
        raise RuntimeError('db unavailable')
    monkeypatch.setattr(db, 'SessionLocal', fail)
    assert llm_client._chat_completion('system', 'user', 0) == 'ok'


def login(client, username):
    client.post('/api/auth/register', json={'username': username, 'password': 'password123'})
    token = client.post('/api/auth/login', json={'username': username, 'password': 'password123'}).json()['accessToken']
    return {'Authorization': 'Bearer ' + token}


def test_admin_access(client):
    assert client.get('/api/admin/ops/overview').status_code == 401
    headers = login(client, 'ops_normal')
    assert client.get('/api/admin/ops/overview', headers=headers).status_code == 403


def test_admin_overview(client, monkeypatch):
    headers = login(client, 'ops_admin')
    with db.SessionLocal.begin() as session:
        session.query(UserModel).filter_by(username='ops_admin').one().is_admin = True
        for i in range(20):
            session.add(LlmCallLog(feature='resume_parse' if i < 15 else 'general', provider='system', model='test', status='error' if i == 19 else 'success', latency_ms=(i + 1) * 10, prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=.001, created_at=utc_now_naive() - timedelta(days=1)))
    monkeypatch.setattr('routers.admin_ops.httpx.get', lambda *a, **k: httpx.Response(200, request=httpx.Request('GET', 'http://localhost')))
    monkeypatch.setenv('OLLAMA_BASE_URL', 'http://localhost')
    response = client.get('/api/admin/ops/overview?days=7', headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert data['summary'] == {'totalCalls': 20, 'successCalls': 19, 'failedCalls': 1, 'successRate': 95.0, 'avgLatencyMs': 105.0, 'p95LatencyMs': 190, 'totalPromptTokens': 200, 'totalCompletionTokens': 100, 'totalTokens': 300, 'estimatedCostCny': .02}
    assert len(data['dailyTrend']) == 7 and data['dailyTrend'][-2]['totalCalls'] == 20
    assert data['byFeature'][0]['feature'] == 'resume_parse' and data['byFeature'][0]['calls'] == 15
    assert len(data['recentFailures']) == 1 and data['recentFailures'][0]['latencyMs'] == 200
    assert data['health']['database']['ok'] and data['health']['embedding']['ok']
    assert 'configured' in data['health']['llm']
