"""Job CRUD, status, and match endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from src.api.deps import (
    JobMatcher,
    get_job_service,
    get_matcher,
    get_storage,
    preferences_path,
    profile_path,
)
from src.api.routers.application import _reject_other_websites
from src.api.schemas import JobDetail, JobSummary, MarkAppliedRequest, StatusUpdate
from src.job_service import JobService
from src.models import ApplicationStatus, JobCreate, JobUpdate, MatchResult
from src.profile import load_preferences, load_profile
from src.storage import SQLiteStorage

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("", response_model=list[JobSummary])
def list_jobs(
    status_filter: ApplicationStatus | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None, max_length=200),
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
) -> list[JobSummary]:
    jobs = service.list_jobs(status_filter)
    if search and search.strip():
        needle = search.strip().casefold()
        jobs = [
            job
            for job in jobs
            if needle in " ".join(
                filter(None, (job.company, job.title, job.location, job.notes))
            ).casefold()
        ]
    scores = storage.get_latest_scores()
    summaries: list[JobSummary] = []
    for job in jobs:
        score = scores.get(job.id)
        summaries.append(
            JobSummary(
                **job.model_dump(),
                latest_score=score[0] if score else None,
                latest_recommendation=score[1] if score else None,
            )
        )
    return summaries


@router.post("", response_model=JobDetail, status_code=status.HTTP_201_CREATED)
def create_job(
    job: JobCreate, service: JobService = Depends(get_job_service)
) -> JobDetail:
    return JobDetail(**service.add_job(job).model_dump())


@router.get("/{job_id}", response_model=JobDetail)
def get_job(
    job_id: int,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
) -> JobDetail:
    job = service.get_job(job_id)
    return JobDetail(
        **job.model_dump(), latest_match=storage.get_latest_match_result(job_id)
    )


@router.patch("/{job_id}", response_model=JobDetail)
def update_job(
    job_id: int,
    update: JobUpdate,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
) -> JobDetail:
    job = service.update_job(job_id, update)
    return JobDetail(
        **job.model_dump(), latest_match=storage.get_latest_match_result(job_id)
    )


@router.put("/{job_id}/status", response_model=JobDetail)
def update_status(
    job_id: int,
    body: StatusUpdate,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
) -> JobDetail:
    job = service.update_status(job_id, body.status, body.application_date)
    return JobDetail(
        **job.model_dump(), latest_match=storage.get_latest_match_result(job_id)
    )


@router.post("/{job_id}/mark-applied", response_model=JobDetail)
def mark_applied(
    job_id: int,
    body: MarkAppliedRequest,
    request: Request,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
) -> JobDetail:
    """Record that the user personally submitted this application: status APPLIED and today's date.

    Only the user's explicit confirmation (``confirm: true``) does this: nothing the browser or the final
    review sees ever does. It only writes the job record. It never touches the browser or the employer's page,
    and the app has no way to submit an application. A job already applied to (or further along) is refused
    with 409 and keeps its existing application date.
    """
    _reject_other_websites(request)
    job = service.mark_applied(job_id)
    return JobDetail(
        **job.model_dump(), latest_match=storage.get_latest_match_result(job_id)
    )


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_job(
    job_id: int, service: JobService = Depends(get_job_service)
) -> Response:
    service.delete_job(job_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{job_id}/matches", response_model=list[MatchResult])
def match_history(
    job_id: int, storage: SQLiteStorage = Depends(get_storage)
) -> list[MatchResult]:
    return storage.list_match_results(job_id)


@router.post(
    "/{job_id}/match",
    response_model=MatchResult,
    status_code=status.HTTP_201_CREATED,
)
def run_match(
    job_id: int,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
    matcher: JobMatcher = Depends(get_matcher),
) -> MatchResult:
    job = service.get_job(job_id)
    profile = load_profile(profile_path())
    preferences = load_preferences(preferences_path())
    result = matcher.score(job, profile, preferences)
    if result.job_id != job.id:
        raise HTTPException(
            status_code=502, detail="Matcher returned a result for a different job."
        )
    storage.save_match_result(result)
    return result
