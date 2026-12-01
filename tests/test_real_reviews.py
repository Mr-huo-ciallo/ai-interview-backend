import json

import pytest

import llm_client
from db import SessionLocal
from models import RealInterviewReviewModel
from services.llm_monitor import get_llm_call_context


@pytest.fixture(autouse=True)
def clear_reviews(client):
    with SessionLocal() as db:
        db.query(RealInterviewReviewModel).delete()
        db.commit()


def login(client, username):
    assert client.post('/api/auth/register', json={'username': username, 'password': 'password'}).status_code == 200
    token = client.post('/api/auth/login', json={'username': username, 'password': 'password'}).json()['accessToken']
    return {'Authorization': f'Bearer {token}'}


def create(client, headers, **extra):
    return client.post('/api/career/real-reviews', headers=headers,
                       json={'company': 'Acme', 'position': 'Engineer', 'rawNotes': '如何使用缓存？\n解释事务隔离', **extra})


def test_review_lifecycle_and_isolation(client):
    owner = login(client, 'review-owner')
    other = login(client, 'review-other')
    job = client.post('/api/career/jobs', headers=owner, json={'title': 'Dev', 'company': 'Acme'}).json()['job']
    assert create(client, other, jobId=job['id']).status_code == 404
    assert create(client, owner, company='  ').status_code == 422
    review = create(client, owner, jobId=job['id']).json()['review']
    review_id = review['id']
    path = f'/api/career/real-reviews/{review_id}'
    assert client.get('/api/career/real-reviews', headers=other).json()['reviews'] == []
    assert client.get('/api/career/real-reviews', headers=owner).json()['reviews'][0]['id'] == review_id
    for method, suffix in [('put', ''), ('delete', ''), ('post', '/analyze'), ('post', '/practice')]:
        assert client.request(method.upper(), path + suffix, headers=other, json={} if method == 'put' else None).status_code == 404
    updated = client.put(path, headers=owner, json={'result': 'passed', 'jobId': None}).json()['review']
    assert updated['result'] == 'passed' and updated['jobId'] is None
    assert client.delete(path, headers=owner).json() == {'deleted': True, 'id': review_id}
    assert client.get('/api/career/real-reviews', headers=owner).json()['reviews'] == []


def test_analyze_persists_and_falls_back(client, monkeypatch):
    headers = login(client, 'review-analysis')
    review_id = create(client, headers).json()['review']['id']
    path = f'/api/career/real-reviews/{review_id}/analyze'
    summary = {'overallAssessment': '良好', 'highlights': ['清晰'], 'weaknesses': ['缓存'],
               'nextRoundFocus': ['缓存'], 'qaItems': [{'question': '缓存？', 'myPerformance': 'weak',
               'gapAnalysis': '缺少细节', 'betterAnswer': '使用失效策略', 'tags': '缓存'}]}
    def completion(*args, **kwargs):
        assert kwargs['json_mode'] is True
        assert get_llm_call_context()['feature'] == 'real_interview_review'
        return json.dumps(summary, ensure_ascii=False)
    monkeypatch.setattr(llm_client, '_chat_completion', completion)
    assert client.post(path, headers=headers).json()['review']['summary'] == summary
    with SessionLocal() as db:
        assert json.loads(db.get(RealInterviewReviewModel, review_id).summary_json) == summary
    def fail(*args, **kwargs):
        raise RuntimeError('unconfigured')
    monkeypatch.setattr(llm_client, '_chat_completion', fail)
    fallback = client.post(path, headers=headers).json()['review']['summary']
    assert [item['question'] for item in fallback['qaItems']] == ['如何使用缓存？', '解释事务隔离']


def test_practice_selects_weak_and_partial(client, monkeypatch):
    headers = login(client, 'review-practice')
    review_id = create(client, headers, role='python').json()['review']['id']
    path = f'/api/career/real-reviews/{review_id}'
    assert len(client.post(path + '/practice', headers=headers).json()['questions']) == 2
    items = [{'question': q, 'myPerformance': performance, 'gapAnalysis': '要点', 'betterAnswer': '回答', 'tags': 'Python'}
             for q, performance in [('弱', 'weak'), ('好', 'strong'), ('部分', 'partial')]]
    summary = {'overallAssessment': '', 'highlights': [], 'weaknesses': [], 'nextRoundFocus': [], 'qaItems': items}
    monkeypatch.setattr(llm_client, '_chat_completion', lambda *args, **kwargs: json.dumps(summary))
    client.post(path + '/analyze', headers=headers)
    payload = client.post(path + '/practice', headers=headers).json()
    assert [q['content'] for q in payload['questions']] == ['弱', '部分']
    assert payload['role'] == 'python' and payload['company'] == 'Acme'
    assert set(payload['questions'][0]) == {'id', 'role', 'type', 'difficulty', 'content', 'tags', 'keyPoints',
                                            'referenceAnswerBasic', 'referenceAnswerGood', 'followupExamples', 'sortOrder'}
    assert client.put(path, headers=headers, json={'rawNotes': '新问题？'}).json()['review']['summary'] is None
