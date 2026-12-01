from datetime import datetime

import pytest

from db import SessionLocal
from models import HistoryRecordModel, RealInterviewReviewModel, UserModel


@pytest.fixture(autouse=True)
def clear_reviews(client):
    with SessionLocal() as db:
        db.query(RealInterviewReviewModel).delete()
        db.commit()


def login(client, username):
    assert client.post('/api/auth/register', json={'username': username, 'password': 'password'}).status_code == 200
    token = client.post('/api/auth/login', json={'username': username, 'password': 'password'}).json()['accessToken']
    return {'Authorization': f'Bearer {token}'}


def test_empty_analytics_and_authentication(client):
    assert client.get('/api/career/analytics').status_code == 401
    result = client.get('/api/career/analytics', headers=login(client, 'empty')).json()
    assert result == {
        'funnel': {'saved': 0, 'applied': 0, 'interviewing': 0, 'offer': 0, 'rejected': 0,
                   'total': 0, 'applyRate': 0.0, 'interviewRate': 0.0, 'offerRate': 0.0},
        'avgMatchScore': 0.0, 'topMissingSkills': [], 'roleDistribution': [],
        'interviewSummary': {'mockCount': 0, 'realReviewCount': 0, 'latestMockScore': None},
    }


def test_analytics_counts_and_user_isolation(client, monkeypatch):
    owner = login(client, 'analytics-owner')
    other = login(client, 'analytics-other')
    matches = {
        'A': {'score': 50, 'missingSkills': ['SQL', 'Docker'], 'inferredJobRole': 'backend'},
        'B': {'score': 80, 'missingSkills': ['SQL', 'AWS'], 'inferredJobRole': 'backend'},
        'C': {'score': 90, 'missingSkills': ['Docker', 'AWS'], 'inferredJobRole': 'frontend'},
        'D': {'score': 60, 'missingSkills': [], 'inferredJobRole': 'frontend'},
        'E': {'score': 70, 'missingSkills': ['SQL'], 'inferredJobRole': 'backend'},
        'Other': {'score': 0, 'missingSkills': ['Private'], 'inferredJobRole': 'other'},
    }
    monkeypatch.setattr('services.career.score_job_match', lambda resume, job, *args: matches[job['title']])
    for title, status in zip('ABCDE', ('saved', 'applied', 'interviewing', 'offer', 'rejected')):
        response = client.post('/api/career/jobs', headers=owner, json={'title': title, 'company': 'Company'})
        assert response.status_code == 200
        job_id = response.json()['job']['id']
        assert client.patch(f'/api/career/jobs/{job_id}/status', headers=owner, json={'applicationStatus': status}).status_code == 200
    assert client.post('/api/career/jobs', headers=other, json={'title': 'Other', 'company': 'Company'}).status_code == 200
    with SessionLocal() as db:
        owner_id = db.query(UserModel).filter_by(username='analytics-owner').one().id
        other_id = db.query(UserModel).filter_by(username='analytics-other').one().id
        for uid, score, year in [(owner_id, 40, 2024), (owner_id, 85, 2025), (other_id, 99, 2026)]:
            db.add(HistoryRecordModel(user_id=uid, role='python', role_name='Python', total_score=score,
                                      answer_count=0, submit_time='', answers_json='[]', created_at=datetime(year, 1, 1)))
        for uid in (owner_id, owner_id, other_id):
            db.add(RealInterviewReviewModel(user_id=uid, company='Acme', position='Engineer', raw_notes='Notes'))
        db.commit()
    result = client.get('/api/career/analytics', headers=owner).json()
    assert result['funnel'] == {'saved': 1, 'applied': 1, 'interviewing': 1, 'offer': 1, 'rejected': 1,
                                'total': 5, 'applyRate': 80.0, 'interviewRate': 50.0, 'offerRate': 50.0}
    assert result['avgMatchScore'] == 70.0
    assert result['topMissingSkills'] == [{'skill': 'SQL', 'count': 3}, {'skill': 'AWS', 'count': 2}, {'skill': 'Docker', 'count': 2}]
    assert result['roleDistribution'] == [{'role': 'backend', 'count': 3, 'avgScore': 66.7}, {'role': 'frontend', 'count': 2, 'avgScore': 75.0}]
    assert result['interviewSummary'] == {'mockCount': 2, 'realReviewCount': 2, 'latestMockScore': 85}
    other_result = client.get('/api/career/analytics', headers=other).json()
    assert other_result['funnel']['total'] == 1
    assert other_result['topMissingSkills'] == [{'skill': 'Private', 'count': 1}]
    assert other_result['interviewSummary'] == {'mockCount': 1, 'realReviewCount': 1, 'latestMockScore': 99}
