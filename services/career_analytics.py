from collections import Counter, defaultdict

from models import HistoryRecordModel, RealInterviewReviewModel


def build_career_analytics(db, user_id: int, resume: dict | None, enriched_jobs: list[dict]) -> dict:
    statuses = ("saved", "applied", "interviewing", "offer", "rejected")
    counts = Counter(job.get("applicationStatus", "saved") for job in enriched_jobs)
    funnel = {status: counts[status] for status in statuses}
    funnel["total"] = len(enriched_jobs)
    progressed = sum(funnel[status] for status in ("applied", "interviewing", "offer", "rejected"))
    interviewed = funnel["interviewing"] + funnel["offer"]
    funnel.update(
        applyRate=round(progressed / len(enriched_jobs) * 100, 1) if enriched_jobs else 0.0,
        interviewRate=round(interviewed / progressed * 100, 1) if progressed else 0.0,
        offerRate=round(funnel["offer"] / interviewed * 100, 1) if interviewed else 0.0,
    )
    skills = Counter()
    roles = defaultdict(list)
    for job in enriched_jobs:
        match = job["match"]
        skills.update(match["missingSkills"])
        roles[match.get("inferredJobRole") or job.get("role") or "other"].append(match["score"])
    distribution = [
        {"role": role, "count": len(scores), "avgScore": round(sum(scores) / len(scores), 1)}
        for role, scores in roles.items()
    ]
    distribution.sort(key=lambda item: (-item["count"], -item["avgScore"], item["role"]))
    history = db.query(HistoryRecordModel).filter(HistoryRecordModel.user_id == user_id)
    latest = history.order_by(HistoryRecordModel.created_at.desc(), HistoryRecordModel.id.desc()).first()
    return {
        "funnel": funnel,
        "avgMatchScore": round(sum(job["match"]["score"] for job in enriched_jobs) / len(enriched_jobs), 1) if enriched_jobs else 0.0,
        "topMissingSkills": [{"skill": skill, "count": count} for skill, count in sorted(skills.items(), key=lambda item: (-item[1], item[0]))[:10]],
        "roleDistribution": distribution,
        "interviewSummary": {
            "mockCount": history.count(),
            "realReviewCount": db.query(RealInterviewReviewModel).filter(RealInterviewReviewModel.user_id == user_id).count(),
            "latestMockScore": latest.total_score if latest else None,
        },
    }
