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
    texts = [text[:700] for text in texts]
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


def recommend_roles(text, target_role='', embedding=None):
    model = load_model()
    probabilities, signals = role_probabilities(text, target_role, embedding)
    recommendations = []
    for role in model['roles']:
        probability = probabilities[role]
        matched = signals[role]
        # A monotonic display scale makes modest six-class probabilities legible
        # without changing the calibrated confidence or the classifier ranking.
        score = max(0, min(100, round(100 * probability ** 0.3)))
        reason = ('识别到相关技能：' + '、'.join(matched[:5]) + '。') if matched else '简历中该岗位的技能信号较少，建议补充真实经历。'
        recommendations.append({'role': role, 'roleName': model['roleNames'][role], 'score': score, 'confidence': round(probability, 4), 'matchedSignals': matched, 'reason': reason})
    recommendations.sort(key=lambda item: item['score'], reverse=True)
    return {'source': 'ollama_embedding' if embedding is not None else 'rule_fallback', 'embeddingModel': config.OLLAMA_EMBEDDING_MODEL, 'topRole': recommendations[0]['role'], 'topRoleName': recommendations[0]['roleName'], 'recommendations': recommendations}
