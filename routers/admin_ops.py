"""Administrative runtime monitoring and LLM usage analytics."""
from time_utils import utc_now_naive
from collections import defaultdict
from datetime import datetime, timedelta
import math
import os
import time

import httpx
from fastapi import APIRouter, Depends, Query
from sqlalchemy import text

import config
from db import get_db
from dependencies import require_admin_user
from llm_client import get_effective_llm_config
from models import LlmCallLog
from services.llm_monitor import FEATURE_LABELS

router = APIRouter(prefix="/api/admin/ops", tags=["admin ops"])


def _health(db):
    start = time.perf_counter()
    try:
        db.execute(text("SELECT 1"))
        ok = True
    except Exception:
        ok = False
    database = {"ok": ok, "latencyMs": round((time.perf_counter() - start) * 1000), "label": "正常" if ok else "异常"}
    base = os.getenv("OLLAMA_BASE_URL") or config.OLLAMA_EMBEDDING_URL
    model = config.OLLAMA_EMBEDDING_MODEL
    start = time.perf_counter()
    ok = False
    if base:
        try:
            response = httpx.get(base.rstrip('/') + '/api/tags', timeout=1.5, follow_redirects=False)
            response.raise_for_status()
            ok = True
        except Exception:
            pass
    embedding = {"ok": ok, "latencyMs": round((time.perf_counter() - start) * 1000), "label": "正常" if ok else "未连接" if base else "未配置", "model": model}
    llm_config = get_effective_llm_config()
    configured = bool(llm_config.get('base_url') and llm_config.get('model') and (llm_config.get('api_key') or llm_config.get('provider') == 'custom'))
    return {"database": database, "embedding": embedding, "llm": {"configured": configured, "model": llm_config.get('model') or '', "label": "已配置" if configured else "未配置"}}


def _rate(logs):
    return round(100 * sum(log.status == 'success' for log in logs) / len(logs), 1) if logs else 0.0


def _cost(logs):
    return round(sum(log.estimated_cost_cny for log in logs), 4)


@router.get('/overview')
def overview(days: int = Query(7, ge=1, le=90), _admin=Depends(require_admin_user), db=Depends(get_db)):
    now = utc_now_naive()
    first = (now - timedelta(days=days - 1)).date()
    start = datetime.combine(first, datetime.min.time())
    end = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
    logs = db.query(LlmCallLog).filter(LlmCallLog.created_at >= start, LlmCallLog.created_at < end).all()
    count = len(logs)
    latencies = sorted(log.latency_ms for log in logs)
    success = sum(log.status == 'success' for log in logs)
    summary = {"totalCalls": count, "successCalls": success, "failedCalls": sum(log.status == 'error' for log in logs), "successRate": _rate(logs), "avgLatencyMs": round(sum(latencies) / count, 1) if count else 0, "p95LatencyMs": latencies[math.ceil(count * .95) - 1] if count else 0, "totalPromptTokens": sum(x.prompt_tokens for x in logs), "totalCompletionTokens": sum(x.completion_tokens for x in logs), "totalTokens": sum(x.total_tokens for x in logs), "estimatedCostCny": _cost(logs)}
    daily = defaultdict(list)
    features = defaultdict(list)
    for log in logs:
        daily[log.created_at.date()].append(log)
        features[log.feature].append(log)
    trend = []
    for offset in range(days):
        day = first + timedelta(days=offset)
        items = daily[day]
        trend.append({"date": day.isoformat(), "totalCalls": len(items), "failedCalls": sum(x.status == 'error' for x in items), "totalTokens": sum(x.total_tokens for x in items), "estimatedCostCny": _cost(items)})
    by_feature = [{"feature": feature, "label": FEATURE_LABELS.get(feature, feature), "calls": len(items), "successRate": _rate(items), "avgLatencyMs": round(sum(x.latency_ms for x in items) / len(items), 1), "totalTokens": sum(x.total_tokens for x in items), "estimatedCostCny": _cost(items)} for feature, items in sorted(features.items(), key=lambda pair: (-len(pair[1]), pair[0]))]
    failures = sorted((x for x in logs if x.status == 'error'), key=lambda x: (x.created_at, x.id), reverse=True)[:20]
    recent = [{"id": x.id, "feature": x.feature, "featureLabel": FEATURE_LABELS.get(x.feature, x.feature), "provider": x.provider, "model": x.model, "errorCategory": x.error_category, "errorMessage": x.error_message, "latencyMs": x.latency_ms, "createdAt": x.created_at.isoformat()} for x in failures]
    return {"windowDays": days, "summary": summary, "dailyTrend": trend, "byFeature": by_feature, "recentFailures": recent, "health": _health(db)}
