"""Offline role classifier and optional, cached Ollama embeddings."""
import hashlib
import json
import math
import re
import threading
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

import httpx

import config

MAX_EMBED_CHARS = 2400
MAX_SEGMENT_EMBED_CHARS = 380
_CACHE_LIMIT = 512
_cache = OrderedDict()
_cache_lock = threading.Lock()


@lru_cache(maxsize=1)
def load_model():
    with (Path(__file__).resolve().parent.parent / 'seed' / 'role_matcher_model.json').open(encoding='utf-8') as stream:
        return json.load(stream)


def softmax(values):
    maximum = max(values)
    exps = [math.exp(value - maximum) for value in values]
    total = sum(exps)
    return [value / total for value in exps]


def cosine_similarity(left, right):
    if len(left) != len(right):
        raise ValueError('embedding dimensions differ')
    denominator = math.sqrt(sum(x * x for x in left) * sum(x * x for x in right))
    return sum(a * b for a, b in zip(left, right)) / denominator if denominator else 0.0


def classify_embedding(embedding):
    model = load_model()
    if len(embedding) != model['embeddingDim']:
        raise ValueError('invalid embedding dimension')
    norm = math.sqrt(sum(value * value for value in embedding))
    vector = [value / norm for value in embedding] if norm else embedding
    logits = [sum(a * b for a, b in zip(row, vector)) + bias for row, bias in zip(model['weights'], model['bias'])]
    linear = softmax(logits)
    centroid = softmax([cosine_similarity(vector, model['centroids'][role]) * model['centroidScale'] for role in model['roles']])
    lw, cw = model['softmaxWeight'], model['centroidWeight']
    return {role: (lw * linear[i] + cw * centroid[i]) / (lw + cw) for i, role in enumerate(model['roles'])}


def clear_embedding_cache():
    with _cache_lock:
        _cache.clear()


def embed_texts(texts):
    """Return all vectors or None; never cache failed or malformed responses."""
    if not config.OLLAMA_EMBEDDING_URL or not texts:
        return None
    model = config.OLLAMA_EMBEDDING_MODEL
    texts = [text[:MAX_EMBED_CHARS] for text in texts]
    keys = [(model, hashlib.sha256(text.encode('utf-8')).hexdigest()) for text in texts]
    found, missing = {}, {}
    with _cache_lock:
        for key, text in zip(keys, texts):
            if key in _cache:
                found[key] = _cache[key]
                _cache.move_to_end(key)
            else:
                missing[key] = text
    if missing:
        try:
            response = httpx.post(config.OLLAMA_EMBEDDING_URL.rstrip('/') + '/api/embed', json={'model': model, 'input': list(missing.values())}, timeout=config.OLLAMA_EMBEDDING_TIMEOUT)
            response.raise_for_status()
            vectors = response.json()['embeddings']
            dimension = load_model()['embeddingDim']
            if len(vectors) != len(missing) or any(not isinstance(v, list) or len(v) != dimension or any(not isinstance(x, (int, float)) or not math.isfinite(x) for x in v) for v in vectors):
                return None
            with _cache_lock:
                for key, vector in zip(missing, vectors):
                    found[key] = vector
                    _cache[key] = vector
                    _cache.move_to_end(key)
                while len(_cache) > _CACHE_LIMIT:
                    _cache.popitem(last=False)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return None
    return [found[key] for key in keys]


def _contains(text, signal):
    signal = signal.lower()
    if signal == '操作系统':
        return bool(re.search(r'(?<!求职)操作系统', text.lower()))
    if re.search(r'[a-z]', signal):
        suffix = r'(?!端)' if signal == 'c' else ''
        return bool(re.search(r'(?<![a-z0-9+#.])' + re.escape(signal) + r'(?![a-z0-9+#.])' + suffix, text.lower()))
    return signal in text.lower()


def resume_text(resume):
    return ' '.join(filter(None, [resume.get('resumeText', ''), resume.get('targetRole', '')])).strip()


def job_text(job):
    return ' '.join(filter(None, [job.get('title', ''), job.get('requiredSkills', ''), job.get('description', '')])).strip()


def role_probabilities(text, target_role='', embedding=None):
    model = load_model()
    combined = ' '.join(filter(None, [text, target_role]))
    signals = {role: [skill for skill in model['roleSkillLexicon'][role] if _contains(combined, skill)] for role in model['roles']}
    if embedding is not None:
        probabilities = classify_embedding(embedding)
    else:
        # Count distinct skill evidence, with a small prior for explicit role names.
        evidence = [len(signals[role]) + (2 if _contains(target_role, model['roleNames'][role]) or target_role.lower() == role else 0) for role in model['roles']]
        probabilities = dict(zip(model['roles'], softmax([min(value, 8) * 0.7 for value in evidence])))
    return probabilities, signals


# Core skills distinguish specialties; infrastructure alone is never sufficient.
ROLE_PROFILES = {
    "ai_engineer": {
        "coreSkills": ["大模型", "LLM", "Agent", "RAG", "Prompt", "Tool Calling", "Function Calling", "LoRA", "PyTorch", "Transformers", "向量检索", "Embedding", "模型评测", "LangChain", "vLLM", "SFT", "微调", "MCP", "Rerank", "幻觉"],
        "ecosystemSkills": ["Python", "FastAPI", "Redis", "Docker", "CUDA", "评测集", "知识库", "工作流", "多智能体", "推理优化"],
        "infraSkills": [],
        "prototypeText": "AI 大模型应用开发工程师：构建 RAG 知识库与 Agent，设计 Prompt、工具调用、模型微调评测和推理部署。",
    },
    "java": {
        "coreSkills": ["Java", "Spring Boot", "Spring"],
        "ecosystemSkills": ["MyBatis", "Maven", "JVM"],
        "infraSkills": ["MySQL", "Redis", "Docker", "Kubernetes", "Git", "Linux", "Nginx", "SQL"],
        "prototypeText": "Java 后端开发：Java Spring Boot Spring MyBatis JVM 微服务 MySQL Redis Docker",
    },
    "frontend": {
        "coreSkills": ["Vue", "React", "JavaScript", "TypeScript", "HTML", "CSS"],
        "ecosystemSkills": ["Node.js", "Webpack", "前端", "Vite", "ECharts", "Tauri"],
        "infraSkills": ["Git", "Docker", "Nginx", "RESTful", "API"],
        "prototypeText": "Web 前端开发：Vue React JavaScript TypeScript HTML CSS Vite ECharts 前端工程化",
    },
    "python": {
        "coreSkills": ["Python", "FastAPI", "Django", "Flask", "大模型", "深度学习", "机器学习"],
        "ecosystemSkills": ["PyTorch", "LoRA", "Transformers", "Celery", "数据分析", "SQLAlchemy", "Ollama"],
        "infraSkills": ["MySQL", "Redis", "Docker", "Docker Compose", "Git", "Linux", "SQL", "SQLite"],
        "prototypeText": "Python 与 AI 开发：Python FastAPI Django PyTorch 大模型 Transformers LoRA 深度学习",
    },
    "qa": {
        "coreSkills": ["自动化测试", "测试", "Playwright", "Selenium"],
        "ecosystemSkills": ["pytest", "接口测试", "性能测试"],
        "infraSkills": ["MySQL", "Linux", "Git", "Docker", "SQL"],
        "prototypeText": "软件测试 QA：自动化测试 接口测试 性能测试 Playwright Selenium pytest 测试用例",
    },
    "product_manager": {
        "coreSkills": ["产品设计", "产品经理", "需求分析", "用户研究"],
        "ecosystemSkills": ["原型设计", "PRD", "Axure", "Figma", "数据分析", "产品规划"],
        "infraSkills": ["SQL"],
        "prototypeText": "产品经理：产品设计 需求分析 用户研究 原型设计 PRD Axure Figma 产品规划 数据分析",
    },
    "cs_basic": {
        "coreSkills": ["算法", "数据结构", "操作系统", "计算机网络"],
        "ecosystemSkills": ["C", "C++", "软件工程"],
        "infraSkills": ["MySQL", "Redis", "Linux", "Git", "Docker", "SQL"],
        "prototypeText": "计算机基础与软件工程：算法 数据结构 操作系统 计算机网络 C C++ Linux 数据库",
    },
}
INFRA_SKILLS = ["MySQL", "Redis", "Docker", "Docker Compose", "Kubernetes", "Git", "Linux", "Nginx", "SQL", "SQLite", "RESTful", "API"]


def clean_text(value):
    text = str(value or '')
    text = re.sub(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', ' ', text)
    text = re.sub(r'(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)', ' ', text)
    text = re.sub(r'https?://\S+', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def _fact_text(value):
    if isinstance(value, dict):
        return ' '.join(_fact_text(v) for k, v in value.items() if k.lower() not in {'email', 'phone', 'fullname', 'location', 'id', 'factid', 'startdate', 'enddate', 'source'})
    if isinstance(value, list):
        return ' '.join(_fact_text(item) for item in value)
    return clean_text(value)


def _snippet(text, limit):
    """Prefer a complete first sentence and avoid leaving a clipped word where possible."""
    text = clean_text(text)
    first = re.split(r'(?<=[。！？!?；;])\s*', text, maxsplit=1)[0]
    if len(first) <= limit:
        return first
    shortened = first[:max(0, limit - 1)].rstrip()
    return shortened + '…'


def _experience_segment(item, kind):
    if not isinstance(item, dict):
        text = clean_text(_fact_text(item))
        return {'text': text[:MAX_SEGMENT_EMBED_CHARS], 'weight': 1.4, 'kind': kind,
                'evidence': _snippet(text, 90)}
    title = clean_text(item.get('name') or item.get('title') or item.get('company') or '')
    highlights = item.get('facts') or item.get('highlights') or []
    if isinstance(highlights, str):
        highlights = [highlights]
    descriptions = [clean_text(_fact_text(value)) for value in highlights]
    descriptions = [value for value in descriptions if value]
    summary = clean_text(item.get('summary') or item.get('description') or '')
    parts = [title, summary] + descriptions + [clean_text(_fact_text(item.get('technologies') or []))]
    text = '；'.join(part for part in parts if part)[:MAX_SEGMENT_EMBED_CHARS]
    evidence_summary = summary or (descriptions[0] if descriptions else '')
    prefix = f'《{title}》：' if title else ''
    evidence = prefix + _snippet(evidence_summary, max(0, 90 - len(prefix))) if evidence_summary else (f'《{title}》' if title else '')
    return {'text': text, 'weight': 1.4, 'kind': kind, 'evidence': evidence[:90]}


def resume_segments(resume):
    facts = resume.get('facts') or {}
    basic = facts.get('basic') or {}
    has_facts = facts and (any(facts.get(k) for k in ('projects', 'experience', 'experiences', 'skills', 'education', 'summary')) or basic.get('summary') or basic.get('targetRole'))
    if has_facts:
        candidates = []
        for kind in ('projects', 'experience', 'experiences'):
            for item in facts.get(kind) or []:
                segment = _experience_segment(item, kind)
                if segment['text']:
                    candidates.append(segment)
        # Prioritize concrete, skill-rich entries while retaining the original order on ties.
        from services.career_rules import extract_skills
        ranked = sorted(enumerate(candidates), key=lambda pair: (-len(extract_skills(pair[1]['text'])), -min(len(pair[1]['text']), 380), pair[0]))[:3]
        segments = [segment for _, segment in sorted(ranked)]
        profile_text = clean_text(' '.join(filter(None, [
            _fact_text(facts.get('skills') or []),
            resume.get('targetRole') or basic.get('targetRole', ''),
            basic.get('summary', ''), _fact_text(facts.get('summary') or ''),
            _fact_text(facts.get('education') or []),
        ])))
        if profile_text:
            segments.append({'text': profile_text[:MAX_SEGMENT_EMBED_CHARS], 'weight': 1.0, 'kind': 'profile'})
        return segments
    text = clean_text(resume_text(resume))
    if not text:
        return []
    count = min(4, max(1, math.ceil(len(text) / MAX_SEGMENT_EMBED_CHARS)))
    end = max(0, len(text) - MAX_SEGMENT_EMBED_CHARS)
    starts = [round(i * end / (count - 1)) for i in range(count)] if count > 1 else [0]
    return [{'text': text[start:start + MAX_SEGMENT_EMBED_CHARS], 'weight': 1.0, 'kind': 'text'} for start in starts]


def weighted_resume_vector(segments, vectors):
    if not segments or not vectors:
        return None
    combined = [sum(segment['weight'] * vector[i] for segment, vector in zip(segments, vectors)) for i in range(len(vectors[0]))]
    norm = math.sqrt(sum(x*x for x in combined))
    return [x / norm for x in combined] if norm else combined


def embed_resume_profile(resume):
    segments = resume_segments(resume)
    vectors = embed_texts([item['text'] for item in segments]) if segments else None
    return {'segments': segments, 'vectors': vectors or [], 'vector': weighted_resume_vector(segments, vectors)}


def recommend_roles(text, target_role='', embedding=None, resume=None, profile=None, prototype_vectors=None):
    from services.career_rules import extract_skills
    model = load_model()
    resume = resume or {'resumeText': text, 'targetRole': target_role}
    segments = profile['segments'] if profile else resume_segments(resume)
    segment_vectors = profile.get('vectors', []) if profile else []
    probabilities, _ = role_probabilities(text, target_role, embedding)
    skills = set(extract_skills(' '.join([text, target_role, _fact_text(resume.get('facts') or {}), ' '.join(resume.get('skills') or [])])))
    recommendations = []
    for role in model['roles']:
        p = ROLE_PROFILES[role]
        core = [s for s in p['coreSkills'] if s in skills]
        ecosystem = [s for s in p['ecosystemSkills'] if s in skills]
        infra = [s for s in p['infraSkills'] if s in skills]
        missing = [s for s in p['coreSkills'] if s not in skills][:3]
        strength = min(1.0, len(core) / 2)
        skill = min(100, round(strength * 75 + min(len(ecosystem) * 7, 18) + min(len(infra) * 2, 7)))
        evidence = []
        for segment in segments:
            if segment['kind'] in ('projects', 'experience', 'experiences', 'text') and any(s in extract_skills(segment['text']) for s in core + ecosystem):
                snippet = segment.get('evidence') or _snippet(segment['text'], 90)
                if snippet:
                    evidence.append(snippet)
        project = min(100, round(strength * 55 + min(len(evidence), 2) * 15 + min(len(ecosystem) * 5, 15)))
        relative = max(0, min(100, (probabilities[role] - 1/6) * 120))
        semantic = min(100, round(strength * 70 + relative * .3))
        if embedding is not None and prototype_vectors and role in prototype_vectors:
            proto = prototype_vectors[role]
            cosine = cosine_similarity(embedding, proto)
            best = max([cosine_similarity(v, proto) for segment, v in zip(segments, segment_vectors) if segment['kind'] in ('projects', 'experience', 'experiences', 'text')] or [cosine])
            similarity = max(0, min(100, ((0.6 * cosine + 0.4 * best) - .3) / .55 * 100))
            semantic = round(.55 * similarity + .25 * relative + .2 * strength * 100)
        score = round(.25 * semantic + .5 * skill + .25 * project)
        role_aliases = {'java': ['Java'], 'frontend': ['前端', 'frontend'], 'python': ['Python'], 'qa': ['测试', 'QA'], 'product_manager': ['产品经理', '产品'], 'cs_basic': ['计算机基础']}
        requested = _contains(target_role, model['roleNames'][role]) or target_role.lower() == role or any(_contains(target_role, s) for s in p['coreSkills'] + role_aliases[role])
        if not core and not requested and role != 'cs_basic':
            score = min(score, 38)
        reason = ('识别到核心技能：' + '、'.join(core[:5]) + '。') if core else '简历中该岗位的核心技能证据较少。'
        recommendations.append({'role': role, 'roleName': model['roleNames'][role], 'score': score, 'confidence': round(probabilities[role], 4), 'matchedSignals': core + ecosystem + (infra if core or ecosystem else []), 'coreSignals': core, 'supportingSignals': ecosystem + infra, 'missingCoreSignals': missing, 'reason': reason, 'evidence': evidence[:3], 'gapSummary': ('可补充真实的 ' + '、'.join(missing) + ' 相关经历。') if missing else '已覆盖主要核心技能。', 'dimensionScores': {'semantic': semantic, 'skill': skill, 'project': project}})
    # The trained six-class model remains unchanged; AI uses independent evidence.
    p = ROLE_PROFILES['ai_engineer']
    all_text = ' '.join([text, target_role, _fact_text(resume.get('facts') or {}), ' '.join(resume.get('skills') or [])])
    core = [term for term in p['coreSkills'] if _contains(all_text, term)]
    secondary = [term for term in p['ecosystemSkills'] if _contains(all_text, term)]
    evidence = [segment.get('evidence') or _snippet(segment['text'], 90) for segment in segments
                if segment['kind'] in ('projects', 'experience', 'experiences', 'text')
                and any(_contains(segment['text'], term) for term in core)]
    strength = min(1.0, len(core) / 4)
    skill = round(85 * strength + min(15, 3 * len(secondary))) if core else 0
    project = round(min(100, 65 * strength + min(35, len(evidence) * 35)))
    semantic = round(strength * 100)
    if embedding is not None:
        proto = (prototype_vectors or {}).get('ai_engineer')
        if proto is None:
            vectors = embed_texts([p['prototypeText']])
            proto = vectors[0] if vectors else None
        if proto is not None and len(proto) == len(embedding):
            cosine = cosine_similarity(embedding, proto)
            semantic = round(max(0, min(100, (cosine - .3) / .55 * 100)))
    score = round(.2 * semantic + .55 * skill + .25 * project)
    if not core:
        score = 0
    elif not evidence:
        score = min(score, 55)
    missing = [term for term in p['coreSkills'] if term not in core][:3]
    recommendations.append({'role': 'ai_engineer', 'roleName': 'AI / 大模型应用开发', 'score': score,
        'confidence': round(score / 100, 4), 'matchedSignals': core + secondary if core else [],
        'coreSignals': core, 'supportingSignals': secondary, 'missingCoreSignals': missing,
        'reason': '识别到核心技能：' + '、'.join(core[:5]) + '。' if core else '简历中该岗位的核心技能证据较少。',
        'evidence': evidence[:3], 'gapSummary': '可补充真实的 ' + '、'.join(missing) + ' 相关经历。' if missing else '已覆盖主要核心技能。',
        'dimensionScores': {'semantic': semantic, 'skill': skill, 'project': project}})
    recommendations.sort(key=lambda item: item['score'], reverse=True)
    return {'source': 'ollama_embedding' if embedding is not None else 'rule_fallback', 'embeddingModel': config.OLLAMA_EMBEDDING_MODEL, 'profileSummary': '识别到技能：' + '、'.join(sorted(skills)[:10]) if skills else '简历中可识别的技能信号较少。', 'topRole': recommendations[0]['role'], 'topRoleName': recommendations[0]['roleName'], 'recommendations': recommendations}
