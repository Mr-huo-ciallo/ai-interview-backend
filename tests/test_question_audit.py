from db import SessionLocal
from models import InterviewQuestionModel
from test_question_api import admin_headers, question_payload


def test_admin_endpoints_reject_non_admin(client):
    client.post('/api/auth/register', json={'username': 'ordinary', 'password': 'password123'})
    login = client.post('/api/auth/login', json={'username': 'ordinary', 'password': 'password123'})
    headers = {'Authorization': f"Bearer {login.json()['accessToken']}"}
    assert client.get('/api/admin/questions/audit', headers=headers).status_code == 403
    assert client.post('/api/admin/questions/batch-delete', headers=headers, json={'ids': [1]}).status_code == 403
    assert client.post('/api/admin/questions/import', headers=headers, json={'questions': [question_payload()]}).status_code == 403


def test_audit_counts_and_duplicates(client, monkeypatch):
    headers = admin_headers(client, monkeypatch)
    with SessionLocal() as db:
        db.add_all([
            InterviewQuestionModel(role='python', type='technical', difficulty='easy', content='Hello, 世界！', key_points='  ', reference_answer_basic='answer', followup_focus='follow'),
            InterviewQuestionModel(role='python', type='scenario', difficulty='hard', content=' hello 世界 ', key_points='points', reference_answer_good=' ', followup_examples='example'),
            InterviewQuestionModel(role='java', type='project', difficulty='medium', content='Hello 世界', key_points='points', reference_answer_good='answer'),
        ])
        db.commit()
    response = client.get('/api/admin/questions/audit', headers=headers)
    assert response.status_code == 200
    result = response.json()
    assert result['totalQuestions'] == 3
    assert result['missingSummary'] == {'missingKeyPoints': 1, 'missingReferenceAnswer': 1, 'missingFollowUp': 1}
    assert result['byRole'] == [
        {'role': 'python', 'total': 2, 'byDifficulty': {'easy': 1, 'medium': 0, 'hard': 1}, 'byType': {'technical': 1, 'scenario': 1, 'project': 0}, 'missingKeyPoints': 1, 'missingReferenceAnswer': 1, 'missingFollowUp': 0},
        {'role': 'java', 'total': 1, 'byDifficulty': {'easy': 0, 'medium': 1, 'hard': 0}, 'byType': {'technical': 0, 'scenario': 0, 'project': 1}, 'missingKeyPoints': 0, 'missingReferenceAnswer': 0, 'missingFollowUp': 1},
    ]
    group = result['duplicateGroups'][0]
    assert len(result['duplicateGroups']) == 1
    assert group['role'] == 'python' and group['count'] == 2
    assert [(item['content'], item['type'], item['difficulty']) for item in group['items']] == [('Hello, 世界！', 'technical', 'easy'), (' hello 世界 ', 'scenario', 'hard')]
    assert len({item['id'] for item in group['items']}) == 2


def test_import_and_batch_delete(client, monkeypatch):
    headers = admin_headers(client, monkeypatch)
    payload = {'questions': [question_payload('Hello, World!'), question_payload(' hello world '), question_payload('Another question')]}
    url = '/api/admin/questions/import'
    assert client.post(url, headers=headers, json=payload).json() == {'submitted': 3, 'inserted': 2, 'skipped': 1}
    assert client.post(url, headers=headers, json=payload).json() == {'submitted': 3, 'inserted': 0, 'skipped': 3}
    questions = client.get('/api/admin/questions', headers=headers).json()['questions']
    ids = [question['id'] for question in questions]
    response = client.post('/api/admin/questions/batch-delete', headers=headers, json={'ids': [ids[0], ids[0], 999999]})
    assert response.json() == {'deletedCount': 1}
    assert [question['id'] for question in client.get('/api/admin/questions', headers=headers).json()['questions']] == [ids[1]]
    for endpoint, body in [('/api/admin/questions/batch-delete', {'ids': []}), (url, {'questions': []}), ('/api/admin/questions/batch-delete', {'ids': list(range(201))}), (url, {'questions': [question_payload()] * 201})]:
        assert client.post(endpoint, headers=headers, json=body).status_code == 422
