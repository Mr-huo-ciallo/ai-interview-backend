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
    prefix = '简' * role_matcher.MAX_EMBED_CHARS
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


def test_recommendation_scores_are_independent_of_classifier_probability(monkeypatch):
    roles = role_matcher.load_model()['roles']
    probabilities = dict(zip(roles, [0.40, 0.20, 0.15, 0.10, 0.09, 0.06]))
    monkeypatch.setattr(role_matcher, 'role_probabilities', lambda *args: (probabilities, {role: [] for role in roles}))
    result = role_matcher.recommend_roles('Java Spring Boot')
    by_role = {item['role']: item for item in result['recommendations']}
    assert by_role['java']['confidence'] == 0.4
    assert by_role['java']['score'] > by_role['frontend']['score']
    assert by_role['frontend']['score'] <= 38


def test_structured_role_scoring_gates_unrelated_core_stack(monkeypatch):
    monkeypatch.setattr(role_matcher.config, 'OLLAMA_EMBEDDING_URL', '')
    resume = {'resumeText': '简介' * 800 + ' Python FastAPI PyTorch LoRA Vue 3 MySQL Docker',
              'facts': {'projects': [{'name': '智能问答', 'description': 'Python FastAPI PyTorch LoRA 大模型'}, {'name': '管理界面', 'description': 'Vue 3 JavaScript 前端'}]}, 'targetRole': ''}
    result = role_matcher.recommend_roles(resume['resumeText'], resume=resume)
    scores = {item['role']: item['score'] for item in result['recommendations']}
    assert result['topRole'] == 'python'
    assert result['recommendations'][1]['role'] == 'frontend'
    assert scores['java'] < 45
    assert max(scores.values()) - min(scores.values()) >= 30
    assert all(set(item['dimensionScores']) == {'semantic', 'skill', 'project'} for item in result['recommendations'])


def test_skill_aliases_and_hierarchy():
    skills = extract_skills('Vue 3 PyTorch LoRA SQLAlchemy Docker Compose K8s')
    assert {'Vue', '深度学习', '大模型', 'Python', 'SQL', 'Docker', 'Kubernetes'} <= set(skills)
    result = score_job_match({'resumeText': 'Vue3 PyTorch LoRA', 'skills': []},
                             {'title': '工程师', 'requiredSkills': 'Vue 深度学习 大模型'}, False)
    assert {'Vue', '深度学习', '大模型'} <= set(result['matchedSkills'])


def test_saved_recommendation_llm_cache_refresh_and_invalidation(client, monkeypatch):
    from services import career
    monkeypatch.setattr(role_matcher.config, 'OLLAMA_EMBEDDING_URL', '')
    monkeypatch.setattr(career.llm_client, 'get_effective_llm_config', lambda: {'base_url': 'http://llm', 'model': 'test', 'api_key': 'key'})
    calls = []
    def enrich(payload):
        calls.append(payload)
        return {'profileSummary': '真实项目概要', 'roles': {'python': {'reason': 'Python 项目', 'evidence': ['Python 项目'], 'gapSummary': '补充实践'}}}
    monkeypatch.setattr(career, 'call_llm_for_role_recommendations', enrich)
    headers = auth(client)
    client.put('/api/career/resume', headers=headers, json={'resumeText': 'Python 项目 FastAPI'})
    first = client.get('/api/career/role-recommendations', headers=headers).json()
    second = client.get('/api/career/role-recommendations', headers=headers).json()
    assert first['analysisSource'] == 'llm' and not first['cached']
    assert second['analysisSource'] == 'llm_cached' and second['cached']
    assert len(calls) == 1
    refreshed = client.post('/api/career/role-recommendations', headers=headers, json={'forceRefresh': True}).json()
    assert not refreshed['cached'] and len(calls) == 2
    client.put('/api/career/resume', headers=headers, json={'resumeText': 'Python Django 新项目'})
    assert not client.get('/api/career/role-recommendations', headers=headers).json()['cached']
    assert len(calls) == 3


def test_recommendation_llm_failure_falls_back(client, monkeypatch):
    from services import career
    monkeypatch.setattr(role_matcher.config, 'OLLAMA_EMBEDDING_URL', '')
    monkeypatch.setattr(career.llm_client, 'get_effective_llm_config', lambda: {'base_url': 'http://llm', 'model': 'test', 'api_key': 'key'})
    def fail(payload):
        raise RuntimeError('unavailable')
    monkeypatch.setattr(career, 'call_llm_for_role_recommendations', fail)
    response = client.post('/api/career/role-recommendations', headers=auth(client), json={'resumeText': 'Python FastAPI'})
    assert response.status_code == 200
    assert response.json()['analysisSource'] == 'rule_fallback'


def test_required_skills_outweigh_optional_skills():
    resume = {'resumeText': 'Python', 'skills': []}
    job = {'title': '开发', 'requiredSkills': 'Python', 'description': '加分项：Java Vue React'}
    result = score_job_match(resume, job, False)
    other = score_job_match({'resumeText': 'Java Vue React', 'skills': []}, job, False)
    assert result['breakdown']['skillScore'] > other['breakdown']['skillScore']


def test_resume_segments_strip_contact_and_keep_structured_projects():
    resume = {'resumeText': 'unused', 'facts': {'projects': [{'name': '搜索项目', 'facts': [{'text': 'Python FastAPI 开发'}]}], 'skills': ['Python'], 'basic': {'email': 'user@example.com', 'phone': '13800138000', 'summary': '软件工程师'}}}
    segments = role_matcher.resume_segments(resume)
    assert any('搜索项目' in part['text'] and part['weight'] == 1.4 for part in segments)
    assert all('user@example.com' not in part['text'] and '13800138000' not in part['text'] for part in segments)
    assert any(part['kind'] == 'profile' and '软件工程师' in part['text'] for part in segments)


def test_unconfigured_llm_is_not_called(client, monkeypatch):
    from services import career
    monkeypatch.setattr(role_matcher.config, 'OLLAMA_EMBEDDING_URL', '')
    monkeypatch.setattr(career.llm_client, 'get_effective_llm_config', lambda: {})
    def unexpected(payload):
        raise AssertionError('unconfigured LLM was called')
    monkeypatch.setattr(career, 'call_llm_for_role_recommendations', unexpected)
    response = client.post('/api/career/role-recommendations', headers=auth(client), json={'resumeText': 'Python FastAPI'})
    assert response.json()['analysisSource'] == 'rule_fallback'


def test_role_specific_infrastructure_and_chips():
    profiles = role_matcher.ROLE_PROFILES
    assert profiles['product_manager']['infraSkills'] == ['SQL']
    assert 'Nginx' not in profiles['qa']['infraSkills']
    items = {item['role']: item for item in role_matcher.recommend_roles('Python FastAPI Docker Nginx SQL')['recommendations']}
    assert 'Docker' not in items['product_manager']['matchedSignals']
    assert 'SQL' not in items['product_manager']['matchedSignals']
    assert 'Nginx' not in items['qa']['supportingSignals']


def test_chinese_substrings_do_not_create_false_skills():
    text = '个人求职操作系统，采集扩展原型'
    assert '操作系统' not in extract_skills(text)
    assert not role_matcher._contains(text, '操作系统')
    assert role_matcher._contains('熟悉 Linux 操作系统', '操作系统')
    result = role_matcher.recommend_roles(text)
    by_role = {item['role']: item for item in result['recommendations']}
    assert '操作系统' not in by_role['cs_basic']['matchedSignals']
    assert not by_role['product_manager']['matchedSignals']


def test_embedding_segments_are_bounded_and_cover_long_raw_resume():
    text = '开头' + '甲' * 2000 + '结尾'
    segments = role_matcher.resume_segments({'resumeText': text})
    assert len(segments) == 4
    assert all(len(segment['text']) <= 380 for segment in segments)
    assert segments[0]['text'].startswith('开头') and segments[-1]['text'].endswith('结尾')
    assert all(len(profile['prototypeText']) <= 90 for profile in role_matcher.ROLE_PROFILES.values())


def test_structured_segments_and_evidence_are_concise():
    facts = {'projects': [{'name': f'项目{i}', 'description': 'Python FastAPI 开发。' + '描述' * 300} for i in range(5)], 'skills': ['Python'], 'basic': {'summary': '软件开发'}}
    segments = role_matcher.resume_segments({'facts': facts})
    assert len(segments) == 4
    assert sum(part['kind'] == 'projects' for part in segments) == 3
    assert all(len(part['text']) <= 380 for part in segments)
    result = role_matcher.recommend_roles('', resume={'facts': facts})
    python = next(item for item in result['recommendations'] if item['role'] == 'python')
    assert python['evidence'][0].startswith('《项目')
    assert all(len(evidence) <= 90 for evidence in python['evidence'])


def test_llm_failure_does_not_cache_and_next_get_retries(client, monkeypatch):
    from services import career
    monkeypatch.setattr(role_matcher.config, 'OLLAMA_EMBEDDING_URL', '')
    monkeypatch.setattr(career.llm_client, 'get_effective_llm_config', lambda: {'base_url': 'http://llm', 'model': 'test', 'api_key': 'key'})
    calls = []
    def enrich(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise TimeoutError('temporary failure')
        return {'profileSummary': 'Python 开发', 'roles': {}}
    monkeypatch.setattr(career, 'call_llm_for_role_recommendations', enrich)
    headers = auth(client)
    client.put('/api/career/resume', headers=headers, json={'resumeText': 'Python FastAPI'})
    first = client.get('/api/career/role-recommendations', headers=headers).json()
    second = client.get('/api/career/role-recommendations', headers=headers).json()
    third = client.get('/api/career/role-recommendations', headers=headers).json()
    assert first['analysisSource'] == 'rule_fallback' and not first['cached']
    assert second['analysisSource'] == 'llm' and not second['cached']
    assert third['analysisSource'] == 'llm_cached' and third['cached']
    assert len(calls) == 2
