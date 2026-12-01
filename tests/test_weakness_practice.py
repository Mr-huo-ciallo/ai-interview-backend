import json

from db import SessionLocal
from models import HistoryRecordModel, InterviewQuestionModel, UserModel


def login(client, username):
    assert client.post('/api/auth/register', json={'username': username, 'password': 'password'}).status_code == 200
    token = client.post('/api/auth/login', json={'username': username, 'password': 'password'}).json()['accessToken']
    return {'Authorization': f'Bearer {token}'}


def seed(username, role, points, question='旧题', tags='缓存'):
    db = SessionLocal()
    try:
        user = db.query(UserModel).filter_by(username=username).one()
        history = HistoryRecordModel(user_id=user.id, role=role, role_name=role, total_score=40,
                                     answer_count=1, submit_time='2026-01-01',
                                     answers_json=json.dumps([{'question': question, 'tags': tags}], ensure_ascii=False),
                                     feature_matrix_json=json.dumps([{'question': question, 'features': {
                                         'keyPointAssessments': points,
                                         'missingKeyPoints': [p['point'] for p in points if p['status'] == 'missing'],
                                         'keyPointCoverage': 0.2}}], ensure_ascii=False))
        db.add(history)
        db.commit()
        return history.id
    finally:
        db.close()


def questions():
    db = SessionLocal()
    try:
        db.add_all([InterviewQuestionModel(role='python', type='technical', content='旧题', tags='缓存', key_points='缓存', difficulty='medium', sort_order=1),
                    InterviewQuestionModel(role='python', type='technical', content='缓存如何工作？', tags='缓存', key_points='缓存', difficulty='medium', sort_order=2),
                    InterviewQuestionModel(role='python', type='technical', content='其他问题', tags='其他', difficulty='easy', sort_order=3),
                    InterviewQuestionModel(role='java', type='technical', content='缓存问题', difficulty='medium', sort_order=1)])
        db.commit()
    finally:
        db.close()


def test_profile_aggregates_and_filters(client):
    headers = login(client, 'profile-user')
    seed('profile-user', 'python', [{'point': '缓存', 'status': 'missing'}])
    seed('profile-user', 'python', [{'point': '缓存', 'status': 'partial'}])
    seed('profile-user', 'java', [{'point': '缓存', 'status': 'missing'}])
    questions()
    response = client.get('/api/profile/weaknesses?role=python', headers=headers)
    assert response.status_code == 200
    profile = response.json()
    assert profile['totalRecords'] == 2
    assert profile['roleFilter'] == 'python'
    assert profile['topTopics'] == ['缓存']
    item = profile['items'][0]
    assert (item['count'], item['missingCount'], item['partialCount'], item['availableQuestions']) == (2, 1, 1, 2)
    assert client.get('/api/profile/weaknesses', headers=headers).json()['totalRecords'] == 3


def test_targeted_practice_ranking_and_ownership(client):
    headers = login(client, 'practice-user')
    other = login(client, 'practice-other')
    history_id = seed('practice-user', 'python', [{'point': '缓存', 'status': 'missing'}])
    questions()
    response = client.post('/api/interview/targeted-practice', json={'historyId': history_id, 'count': 2}, headers=headers)
    assert response.status_code == 200
    result = response.json()
    assert result['topics'] == ['缓存']
    assert result['role'] == 'python'
    assert result['questions'][0]['content'] == '缓存如何工作？'
    assert result['matchedCount'] == 1
    assert client.post('/api/interview/targeted-practice', json={'historyId': history_id}, headers=other).status_code == 404
    assert client.post('/api/interview/targeted-practice', json={}, headers={}).status_code == 401


def test_career_plan_includes_practice(client, monkeypatch):
    headers = login(client, 'plan-user')
    seed('plan-user', 'python', [{'point': '缓存', 'status': 'missing'}])
    monkeypatch.setattr('services.career.call_llm_for_daily_action_plan', lambda _: {'summary': 'plan', 'actions': []})
    response = client.get('/api/career/action-plan', headers=headers)
    assert response.status_code == 200
    action = response.json()['plan']['actions'][0]
    assert action['actionType'] == 'targeted_practice'
    assert action['priority'] == 'P0'
    assert action['topics'] == ['缓存']
    assert action['role'] == 'python'
