import math

import httpx
import pytest

from services import role_matcher
from services.career_rules import extract_skills, score_job_match


def auth(client):
    client.post('/api/auth/register', json={'username': 'matcher', 'password': 'password'})
    token = client.post('/api/auth/login', json={'username': 'matcher', 'password': 'password'}).json()['accessToken']
    return {'Authorization': f'Bearer {token}'}


def test_model_and_probability_math():
    model = role_matcher.load_model()
    assert len(model['roles']) == 6
    assert role_matcher.softmax([1000, 1000]) == pytest.approx([0.5, 0.5])
    assert role_matcher.cosine_similarity([1, 0], [1, 1]) == pytest.approx(1 / math.sqrt(2))
    probs = role_matcher.classify_embedding([1.0] + [0.0] * (model['embeddingDim'] - 1))
    assert sum(probs.values()) == pytest.approx(1)
    vector = [1.0] + [0.0] * (model['embeddingDim'] - 1)
    expected = role_matcher.softmax([row[0] + bias for row, bias in zip(model['weights'], model['bias'])])
    assert list(probs.values()) == pytest.approx(expected)
    assert role_matcher.cosine_similarity(vector, model['centroids'][model['roles'][0]]) == pytest.approx(model['centroids'][model['roles'][0]][0] / math.sqrt(sum(x*x for x in model['centroids'][model['roles'][0]])))
    result = role_matcher.recommend_roles('Java Spring Boot MySQL', embedding=None)
    assert len(result['recommendations']) == 6
    assert [r['score'] for r in result['recommendations']] == sorted((r['score'] for r in result['recommendations']), reverse=True)
    assert result['topRole'] == result['recommendations'][0]['role']


def test_recommendations_without_saved_resume_and_inline(client, monkeypatch):
    monkeypatch.setattr(role_matcher.config, 'OLLAMA_EMBEDDING_URL', '')
    headers = auth(client)
    response = client.get('/api/career/role-recommendations', headers=headers)
    assert response.status_code == 400
    assert response.json()['detail'] == '请先保存简历后再获取岗位推荐'
    response = client.post('/api/career/role-recommendations', headers=headers, json={'resumeText': 'Java Spring Boot MySQL'})
    assert response.status_code == 200
    assert response.json()['source'] == 'rule_fallback'
    assert response.json()['topRole'] == 'java'
    assert client.get('/api/career/role-recommendations', headers=headers).status_code == 400


@pytest.mark.parametrize('failure', ['timeout', 'server'])
def test_embedding_failure_falls_back(client, monkeypatch, failure):
    monkeypatch.setattr(role_matcher.config, 'OLLAMA_EMBEDDING_URL', 'http://ollama')
    role_matcher.clear_embedding_cache()
    def post(*args, **kwargs):
        if failure == 'timeout':
            raise httpx.TimeoutException('timeout')
        return httpx.Response(500, request=httpx.Request('POST', 'http://ollama/api/embed'))
    monkeypatch.setattr(role_matcher.httpx, 'post', post)
    response = client.post('/api/career/role-recommendations', headers=auth(client), json={'resumeText': 'Python FastAPI'})
    assert response.status_code == 200
    assert response.json()['source'] == 'rule_fallback'


def test_embedding_endpoints_and_dashboard_batch(client, monkeypatch):
    monkeypatch.setattr(role_matcher.config, 'OLLAMA_EMBEDDING_URL', 'http://ollama')
    role_matcher.clear_embedding_cache()
    requests = []
    def post(url, json, timeout):
        requests.append((url, json))
        return httpx.Response(200, json={'embeddings': [[1.0] + [0.0] * 1023 for _ in json['input']]}, request=httpx.Request('POST', url))
    monkeypatch.setattr(role_matcher.httpx, 'post', post)
    headers = auth(client)
    client.put('/api/career/resume', headers=headers, json={'resumeText': 'Java Spring Boot', 'targetRole': 'Java'})
    client.post('/api/career/jobs', headers=headers, json={'title': 'Java 开发', 'company': '公司', 'requiredSkills': 'Java MySQL'})
    role_matcher.clear_embedding_cache()
    requests.clear()
    response = client.get('/api/career/dashboard', headers=headers)
    assert response.status_code == 200
    assert len(requests) == 1 and len(requests[0][1]['input']) == 2
    match = response.json()['jobs'][0]['match']
    assert match['source'] == 'hybrid_embedding'
    assert all(0 <= value <= 100 for value in match['breakdown'].values())
    client.get('/api/career/dashboard', headers=headers)
    assert len(requests) == 1
    assert client.get('/api/career/role-recommendations', headers=headers).json()['source'] == 'ollama_embedding'
    assert client.post('/api/career/role-recommendations', headers=headers, json={'resumeText': 'Python Django'}).json()['source'] == 'ollama_embedding'
    direct = score_job_match({'resumeText': 'Java Spring Boot', 'targetRole': 'Java', 'skills': ['Java', 'Spring Boot']}, {'title': 'Java 开发', 'requiredSkills': 'Java MySQL'})
    assert direct['source'] == 'hybrid_embedding'
    assert set(('score', 'matchedSkills', 'missingSkills', 'requiredSkills', 'reason')) <= direct.keys()
    assert score_job_match(None, {'title': 'Java'})['inferredResumeRole'] is None


def test_embedding_truncates_before_sending_and_cache_key(monkeypatch):
    monkeypatch.setattr(role_matcher.config, 'OLLAMA_EMBEDDING_URL', 'http://ollama')
    role_matcher.clear_embedding_cache()
    calls = []

    def post(url, json, timeout):
        calls.append(json['input'])
        return httpx.Response(200, json={'embeddings': [[1.0] * 1024 for _ in json['input']]}, request=httpx.Request('POST', url))

    monkeypatch.setattr(role_matcher.httpx, 'post', post)
    prefix = '简' * 700
    vectors = role_matcher.embed_texts([prefix + '甲', prefix + '乙'])
    assert calls == [[prefix]]
    assert vectors[0] == vectors[1]
    role_matcher.embed_texts([prefix + '丙'])
    assert len(calls) == 1


def test_role_alignment_awards_partial_credit(monkeypatch):
    roles = role_matcher.load_model()['roles']
    distributions = {
        'resume': [0.55, 0.02, 0.02, 0.04, 0.02, 0.35],
        'same': [0.60, 0.02, 0.02, 0.04, 0.02, 0.30],
        'related': [0.35, 0.02, 0.02, 0.04, 0.02, 0.55],
        'unrelated': [0.02, 0.85, 0.02, 0.04, 0.02, 0.05],
    }
    def probabilities(text, target_role='', embedding=None):
        return dict(zip(roles, distributions[text])), {}
    monkeypatch.setattr(role_matcher, 'role_probabilities', probabilities)
    resume = {'resumeText': 'resume', 'skills': []}
    def alignment(title):
        return score_job_match(resume, {'title': title}, embedding_context=False)['breakdown']['roleAlignmentScore']
    assert alignment('same') >= 90
    assert 40 <= alignment('related') <= 90
    assert alignment('unrelated') < alignment('related')


@pytest.mark.parametrize('cosine, expected', [(0.0, 0), (0.30, 0), (0.575, 50), (0.85, 100), (1.0, 100)])
def test_semantic_score_calibration(cosine, expected):
    resume_vector = [1.0, 0.0] + [0.0] * 1022
    job_vector = [cosine, math.sqrt(1 - cosine ** 2)] + [0.0] * 1022
    result = score_job_match({'resumeText': 'Java', 'skills': ['Java']}, {'title': 'Java'}, [resume_vector, job_vector])
    assert result['breakdown']['semanticScore'] == expected
    assert '语义相似度' in result['reason']


def test_fallback_uses_resume_text_skills_and_role_overlap():
    resume = {'resumeText': '使用 Django、Celery 和 Python 开发系统', 'skills': ['Python']}
    result = score_job_match(resume, {'title': 'Python 开发', 'requiredSkills': 'Django Celery'}, embedding_context=False)
    assert {'Django', 'Celery'} <= set(result['matchedSkills'])
    assert result['breakdown']['semanticScore'] > 0
    assert result['source'] == 'rule_fallback'
    assert '岗位方向规则' in result['reason']


def test_c_skill_does_not_match_consumer_market():
    assert 'C' not in extract_skills('负责 C端 产品和 C端用户增长')
    assert not role_matcher._contains('负责 C端 产品', 'C')
    for text in ('C/C++', 'C语言', '精通 C'):
        assert 'C' in extract_skills(text)
        assert role_matcher._contains(text, 'C')


def test_recommendation_display_score_preserves_confidence_and_ranking(monkeypatch):
    roles = role_matcher.load_model()['roles']
    probabilities = dict(zip(roles, [0.40, 0.20, 0.15, 0.10, 0.09, 0.06]))
    monkeypatch.setattr(role_matcher, 'role_probabilities', lambda *args: (probabilities, {role: [] for role in roles}))
    result = role_matcher.recommend_roles('Java Spring Boot')
    recommendations = result['recommendations']
    assert recommendations[0]['score'] > 65
    assert recommendations[0]['confidence'] == 0.4
    assert [item['role'] for item in recommendations] == roles
    assert [item['score'] for item in recommendations] == sorted((item['score'] for item in recommendations), reverse=True)
