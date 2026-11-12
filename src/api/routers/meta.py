"""Health and dashboard overview endpoints."""

from __future__ import annotations

import os
from collections import Counter

from fastapi import APIRouter, Depends

from src.api.schemas import Overview, OverviewJob
from src.api.deps import get_storage
from src.models import ApplicationStatus, RecommendationCategory
from src.storage import SQLiteStorage

router = APIRouter(prefix="/api", tags=["meta"])


@router.get("/health")
def health() -> dict[str, object]:
    return {"status": "ok", "openai_configured": bool(os.environ.get("OPENAI_API_KEY"))}


@router.get("/overview", response_model=Overview)
def overview(storage: SQLiteStorage = Depends(get_storage)) -> Overview:
    jobs = storage.list_jobs()
    scores = storage.get_latest_scores()
    jobs_by_id = {job.id: job for job in jobs}

    def summarize(job_id: int) -> OverviewJob:
        job = jobs_by_id[job_id]
        score = scores.get(job.id)
        return OverviewJob(
            id=job.id,
            company=job.company,
            title=job.title,
            status=job.status,
            latest_score=score[0] if score else None,
            latest_recommendation=score[1] if score else None,
        )

    status_counts = Counter(job.status.value for job in jobs)
    recommendation_counts = Counter(rec.value for _, rec in scores.values())
    ranked = sorted(
        (job for job in jobs if job.id in scores),
        key=lambda job: (-scores[job.id][0], job.id),
    )
    average = (
        round(sum(score for score, _ in scores.values()) / len(scores), 1)
        if scores
        else None
    )
    return Overview(
        total_jobs=len(jobs),
        scored_jobs=len(scores),
        average_score=average,
        status_counts={s.value: status_counts.get(s.value, 0) for s in ApplicationStatus},
        recommendation_counts={
            r.value: recommendation_counts.get(r.value, 0)
            for r in RecommendationCategory
        },
        top_matches=[summarize(job.id) for job in ranked[:5]],
        recent_jobs=[summarize(job.id) for job in jobs[:5]],
    )
