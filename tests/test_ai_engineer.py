from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from db import Base
from models import InterviewQuestionModel
from scoring.matrix import build_feature_matrix
from scripts.seed_ai_engineer_questions import import_questions
from services.role_matcher import recommend_roles
from services.career_rules import score_job_match


def test_role_ranking_and_inference():
    ai = recommend_roles('负责大模型 RAG 知识库项目，使用 Agent、Prompt、Embedding、向量检索、Rerank 和 LangChain，Python FastAPI 部署。')
    assert ai['topRole'] == 'ai_engineer'
    assert len(ai['recommendations']) == 7
    assert [r['score'] for r in ai['recommendations']] == sorted((r['score'] for r in ai['recommendations']), reverse=True)
    other = recommend_roles('Java Spring Boot MySQL Redis 后端项目，Vue JavaScript 前端开发')
    assert 'ai_engineer' not in [r['role'] for r in other['recommendations'][:2]]
    assert score_job_match(None, {'title': '大模型应用开发工程师'}, False)['inferredJobRole'] == 'ai_engineer'


def test_scoring_regression():
    item = {'question': '如何优化 RAG 检索并评估效果？', 'type': 'technical', 'difficulty': 'medium',
            'keyPoints': '分块；向量检索；重排；评测集', 'scoringFocus': '召回率；幻觉'}
    answers = [
        '首先按语义分块并设置重叠，使用 embedding 向量检索召回候选，再用重排模型提高相关性。其次构建评测集，验证召回率与幻觉风险；在项目中对比延迟和效果，权衡成本并持续优化。',
        '使用分块和向量检索，从知识库召回文档，再通过重排提高相关性。',
        '我喜欢写网页，不知道。',
    ]
    scores = [build_feature_matrix('ai_engineer', [{**item, 'answer': answer}])['questionRows'][0]['dimensionScores'] for answer in answers]
    assert scores[0]['tech'] > scores[1]['tech'] > scores[2]['tech']
    assert scores[0]['match'] > scores[1]['match'] > scores[2]['match']
    assert scores[0]['tech'] >= 50 and scores[2]['tech'] < 30


def test_import_is_idempotent():
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    question = {'role': 'ai_engineer', 'type': 'technical', 'difficulty': 'medium', 'content': '如何评测 RAG？',
                'tags': 'RAG', 'keyPoints': '召回率', 'referenceAnswer': '评估召回率。', 'followUp': '如何构建评测集？', 'sortOrder': 1}
    with Session(engine) as session:
        assert import_questions(session, [question], True)['inserted'] == 1
        assert import_questions(session, [question], True)['inserted'] == 0
        assert session.query(InterviewQuestionModel).count() == 1
        assert session.query(InterviewQuestionModel).one().reference_answer_good == question['referenceAnswer']
    engine.dispose()


def test_question_and_report_endpoints(client, monkeypatch):
    response = client.get('/api/questions', params={'role': 'ai_engineer'})
    assert response.status_code == 200 and response.json()['questions'] == []
    monkeypatch.setattr('routers.reports.call_llm_for_keypoint_judgement', lambda request: (_ for _ in ()).throw(RuntimeError('offline')))
    monkeypatch.setattr('routers.reports.call_llm_for_feedback', lambda payload: (_ for _ in ()).throw(RuntimeError('offline')))
    response = client.post('/api/report/generate', json={'role': 'ai_engineer', 'roleName': 'AI / 大模型应用开发', 'submitTime': '2026-12-02', 'answers': [{'question': 'RAG？', 'type': 'technical', 'answer': '检索知识库，评测召回率。', 'keyPoints': '检索'}]})
    assert response.status_code == 200 and response.json()['role'] == 'ai_engineer'
