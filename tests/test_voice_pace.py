import pytest
from pydantic import ValidationError

from routers import reports
from schemas import AnswerItem


def login(client, username):
    assert client.post('/api/auth/register', json={'username': username, 'password': 'password123'}).status_code == 200
    response = client.post('/api/auth/login', json={'username': username, 'password': 'password123'})
    assert response.status_code == 200
    return {'Authorization': f"Bearer {response.json()['accessToken']}"}


def test_answer_item_defaults_and_validation():
    item = AnswerItem(question='Q', type='technical', answer='A')
    assert item.answerMode == 'text'
    assert item.durationSeconds == 0
    assert AnswerItem(question='Q', type='technical', answer='A', answerMode=' Voice ').answerMode == 'voice'
    with pytest.raises(ValidationError):
        AnswerItem(question='Q', type='technical', answer='A', answerMode='other')
    with pytest.raises(ValidationError):
        AnswerItem(question='Q', type='technical', answer='A', durationSeconds=-1)


def test_pacing_summary(client, monkeypatch):
    monkeypatch.setattr(reports, 'call_llm_for_profile_summary', lambda _: {})
    headers = login(client, 'pace_user')
    other_headers = login(client, 'other_pace_user')
    base = {'role': 'python', 'roleName': 'Python', 'totalScore': 80, 'answerCount': 1, 'submitTime': 'now'}
    answer = {'question': 'Q', 'type': 'technical', 'answer': 'A'}

    for data, auth in [
        ([{**answer, 'answerMode': 'VOICE', 'durationSeconds': 31}, answer], headers),
        ([{**answer, 'durationSeconds': 60}], headers),
        ([{**answer, 'answerMode': 'voice', 'durationSeconds': 100}], other_headers),
    ]:
        response = client.post('/api/history/add', headers=auth, json={**base, 'answers': data})
        assert response.status_code == 200

    response = client.get('/api/profile/summary', headers=headers)
    assert response.status_code == 200
    assert response.json()['paceStats'] == {
        'trackedAnswerCount': 2,
        'avgDurationSeconds': 46,
        'voiceAnswerCount': 1,
        'totalRecordedAnswers': 3,
        'voiceRatio': 33.3,
    }


def test_empty_history_pacing_summary(client, monkeypatch):
    monkeypatch.setattr(reports, 'call_llm_for_profile_summary', lambda _: {})
    headers = login(client, 'empty_pace_user')
    response = client.get('/api/profile/summary', headers=headers)
    assert response.status_code == 200
    assert response.json()['paceStats'] == {
        'trackedAnswerCount': 0,
        'avgDurationSeconds': 0,
        'voiceAnswerCount': 0,
        'totalRecordedAnswers': 0,
        'voiceRatio': 0.0,
    }
