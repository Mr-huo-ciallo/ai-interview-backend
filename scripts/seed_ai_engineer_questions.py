"""Generate, preview, and insert AI engineer interview questions."""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db import SessionLocal
from models import InterviewQuestionModel
import llm_client

DATA_PATH = ROOT / 'seed' / 'ai_engineer_questions.json'
TOPICS = (
    'Prompt 工程与结构化输出', 'RAG 检索增强、分块与重排',
    'Agent / Workflow、Tool Calling 与 MCP', 'LoRA / SFT 微调、对齐与蒸馏',
    '模型评测、幻觉防线与安全治理', '推理部署、KV Cache、量化与延迟优化',
)
FIELDS = ('role', 'type', 'difficulty', 'content', 'tags', 'keyPoints', 'referenceAnswer', 'followUp', 'sortOrder')


def normalize(content):
    return re.sub(r'\s+', '', content).casefold()


def validate(questions, expected_count=None):
    if not isinstance(questions, list) or (expected_count is not None and len(questions) != expected_count):
        raise ValueError(f'Expected {expected_count} questions')
    seen = set()
    for i, q in enumerate(questions, 1):
        if not isinstance(q, dict) or any(field not in q for field in FIELDS):
            raise ValueError(f'Question {i} is missing required fields')
        if q['role'] != 'ai_engineer' or q['type'] not in {'technical', 'scenario', 'project'} or q['difficulty'] not in {'easy', 'medium', 'hard'}:
            raise ValueError(f'Question {i} has invalid role, type or difficulty')
        if any(not isinstance(q[field], str) or not q[field].strip() for field in ('content', 'tags', 'keyPoints', 'referenceAnswer', 'followUp')):
            raise ValueError(f'Question {i} has empty or invalid text fields')
        if type(q['sortOrder']) is not int or q['sortOrder'] < 1:
            raise ValueError(f'Question {i} has invalid sortOrder')
        key = normalize(q['content'])
        if key in seen:
            raise ValueError(f'Question {i} duplicates another question')
        seen.add(key)
    return questions


def _coerce_question(q, idx):
    if not isinstance(q, dict):
        return q
    out = dict(q)
    out['role'] = 'ai_engineer'
    out['sortOrder'] = idx
    for field, sep in (('tags', ','), ('keyPoints', '；'), ('followUp', '；'), ('content', '\n'), ('referenceAnswer', '\n')):
        val = out.get(field)
        if isinstance(val, list):
            out[field] = sep.join(str(x).strip() for x in val if str(x).strip())
        elif val is not None and not isinstance(val, str):
            out[field] = str(val)
    return out


def generate():
    questions = []
    for topic_idx, topic in enumerate(TOPICS):
        prompt = (f'为 AI / 大模型应用开发面试生成主题“{topic}”的 10 道不同中文题目。'
                  '混合 easy、medium、hard 难度及 technical、scenario、project 类型，覆盖原理、场景和真实项目取舍。'
                  '返回 JSON 对象，questions 为数组；每项包含 role（固定 ai_engineer）、type、difficulty、content、'
                  'tags（逗号分隔字符串）、keyPoints（分号分隔字符串）、referenceAnswer（字符串）、followUp（分号分隔字符串）和正整数 sortOrder。'
                  '参考答案需准确、具体，关键点与追问应有区分度。')
        batch = None
        last_err = None
        for _attempt in range(3):
            try:
                raw = llm_client._chat_completion('你是资深大模型应用开发面试官，只返回 JSON。', prompt, 0.6, timeout=180, json_mode=True)
                data = json.loads(raw)
                cand = data.get('questions') if isinstance(data, dict) else None
                if not isinstance(cand, list):
                    raise ValueError('questions is not a list')
                cand = [_coerce_question(item, topic_idx * 10 + i + 1) for i, item in enumerate(cand[:10])]
                validate(cand, 10)
                batch = cand
                break
            except Exception as exc:
                last_err = exc
        if batch is None:
            raise ValueError(f'Topic {topic} failed after 3 attempts: {last_err}')
        questions.extend(batch)
    for index, question in enumerate(questions, 1):
        question['sortOrder'] = index
    validate(questions, 60)
    if {q['type'] for q in questions} != {'technical', 'scenario', 'project'} or {q['difficulty'] for q in questions} != {'easy', 'medium', 'hard'}:
        raise ValueError('Generated questions must cover all types and difficulties')
    DATA_PATH.write_text(json.dumps(questions, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return questions


def import_questions(db, questions, apply=False):
    validate(questions)
    existing = {normalize(content) for (content,) in db.query(InterviewQuestionModel.content).filter_by(role='ai_engineer').all()}
    missing = [q for q in questions if normalize(q['content']) not in existing]
    if apply:
        for q in missing:
            db.add(InterviewQuestionModel(role=q['role'], type=q['type'], difficulty=q['difficulty'],
                content=q['content'], sort_order=q['sortOrder'], tags=q['tags'], key_points=q['keyPoints'],
                reference_answer_good=q['referenceAnswer'], followup_examples=q['followUp']))
        db.flush()
    return {'json': len(questions), 'db': len(existing), 'missing': len(missing), 'inserted': len(missing) if apply else 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--generate', action='store_true')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    questions = generate() if args.generate else validate(json.loads(DATA_PATH.read_text(encoding='utf-8')), 60)
    if args.generate and not args.apply:
        print(f'Generated {len(questions)} questions in {DATA_PATH}')
        return
    with SessionLocal.begin() as db:
        result = import_questions(db, questions, args.apply)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
