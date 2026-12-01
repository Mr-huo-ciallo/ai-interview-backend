"""Context and best-effort persistence for LLM telemetry."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import logging

import httpx
import db
from models import LlmCallLog

logger = logging.getLogger(__name__)
_context = ContextVar("llm_call_context", default={})
FEATURE_LABELS = {"real_interview_review": "真实面试复盘", "interview_report": "面试报告生成", "interview_followup": "面试追问生成", "resume_parse": "简历智能解析", "resume_tailor": "简历定制改写", "resume_tailor_followup": "简历素材追问", "role_recommend": "岗位智能推荐", "job_match": "职位匹配评估", "llm_test": "模型连通测试", "general": "通用调用"}


def set_llm_call_context(**kwargs):
    return _context.set({**_context.get(), **kwargs})


def reset_llm_call_context(token):
    _context.reset(token)


def get_llm_call_context():
    return dict(_context.get())


@contextmanager
def use_llm_context(**kwargs):
    token = set_llm_call_context(**kwargs)
    try:
        yield
    finally:
        reset_llm_call_context(token)


def feature_context(feature):
    def decorate(func):
        @wraps(func)
        def wrapped(*args, **kwargs):
            with use_llm_context(feature=feature):
                return func(*args, **kwargs)
        return wrapped
    return decorate


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 2) if text else 0


def estimate_llm_cost_cny(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    name = model.lower()
    rates = (4, 16) if 'deepseek-reasoner' in name else (1.1, 4.4) if 'gpt-4o-mini' in name else (1.5, 4.5) if 'qwen' in name else (2, 8)
    return round((prompt_tokens * rates[0] + completion_tokens * rates[1]) / 1_000_000, 6)


def classify_llm_error(exc: Exception) -> str:
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 429: return "rate_limit"
        if code in (401, 403): return "auth_error"
        if code >= 500: return "upstream_5xx"
    if isinstance(exc, httpx.RequestError): return "network_error"
    if isinstance(exc, (ValueError, KeyError, IndexError, TypeError)): return "invalid_response"
    if isinstance(exc, RuntimeError): return "config_error"
    return "unknown"


def record_llm_call(**fields):
    session = None
    try:
        session = db.SessionLocal()
        context = get_llm_call_context()
        fields.setdefault("user_id", context.get("user_id"))
        fields.setdefault("feature", context.get("feature") or "general")
        session.add(LlmCallLog(**fields))
        session.commit()
    except Exception:
        logger.warning("Could not record LLM call", exc_info=True)
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                logger.warning("Could not close LLM telemetry session", exc_info=True)
