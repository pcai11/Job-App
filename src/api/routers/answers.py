"""Prepare, review, approve and (optionally) AI-suggest answers for a job's application form.

Nothing here touches the browser. The form's fields come from a read-only inspection the
client already has (``POST /api/jobs/{id}/inspect-application``) and are sent back to
``prepare``; answers are matched to the candidate profile (read-only) and stored per job.
Approving an answer only records the user's decision: no field is filled in, nothing is
uploaded or submitted. A later milestone may use the approved answers (and only those).
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from openai import OpenAIError

from src.answer_generation import AnswerGenerationError
from src.api.deps import AnswerGeneratorProtocol, get_answer_generator, get_job_service, get_storage, profile_path
from src.api.routers.application import _reject_other_websites
from src.application_answers import (
    AnswerUpdate,
    ApplicationAnswer,
    ApplicationReview,
    PrepareAnswersRequest,
    apply_generated,
    apply_update,
    build_proposals,
    check_generation_allowed,
)
from src.browser.session import normalize_start_url
from src.job_service import JobService
from src.profile import load_profile
from src.storage import SQLiteStorage

router = APIRouter(prefix="/api/jobs", tags=["application answers"])


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _review(job_id: int, storage: SQLiteStorage) -> ApplicationReview:
    return ApplicationReview(job_id=job_id, answers=storage.list_application_answers(job_id))


@router.get("/{job_id}/application-answers", response_model=ApplicationReview)
def get_application_answers(
    job_id: int, storage: SQLiteStorage = Depends(get_storage)
) -> ApplicationReview:
    """The saved answers for this job (empty until they have been prepared). No browser involved."""
    return _review(job_id, storage)


@router.post("/{job_id}/application-answers/prepare", response_model=ApplicationReview)
def prepare_application_answers(
    job_id: int,
    body: PrepareAnswersRequest,
    request: Request,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
) -> ApplicationReview:
    """Match the inspected fields to the profile and save the proposals. Approves nothing.

    Safe to repeat after re-inspecting: approved, rejected and edited answers are kept; only
    untouched suggestions are refreshed from the profile, and fields that are no longer on the
    form are kept but marked as such.
    """
    _reject_other_websites(request)
    job = service.get_job(job_id)
    inspection = body.inspection
    if not inspection.fields:
        raise HTTPException(
            status_code=422, detail="The inspection found no form fields, so there is nothing to prepare."
        )
    if not job.url or normalize_start_url(job.url) != inspection.url:
        raise HTTPException(
            status_code=422,
            detail="This inspection is not of this job's application page. Inspect the application again.",
        )
    if not profile_path().is_file():
        raise HTTPException(
            status_code=404, detail="Profile file not found. Run `python -m src.main init-config`."
        )
    profile = load_profile(profile_path())  # read-only: the profile is never written here
    storage.sync_application_answers(job_id, build_proposals(inspection.fields, profile))
    return _review(job_id, storage)


@router.patch("/{job_id}/application-answers/{answer_id}", response_model=ApplicationAnswer)
def update_application_answer(
    job_id: int,
    answer_id: int,
    update: AnswerUpdate,
    request: Request,
    storage: SQLiteStorage = Depends(get_storage),
) -> ApplicationAnswer:
    """Edit an answer and/or approve, reject, or revoke it. Approval is only ever set here, by request."""
    _reject_other_websites(request)
    current = storage.get_application_answer(job_id, answer_id)
    changed = apply_update(
        current, answer=update.answer, status=update.status, now=_now()
    )
    return storage.save_application_answer(changed) if changed is not current else current


@router.post("/{job_id}/application-answers/{answer_id}/generate", response_model=ApplicationAnswer)
def generate_application_answer(
    job_id: int,
    answer_id: int,
    request: Request,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
    generator: AnswerGeneratorProtocol = Depends(get_answer_generator),
) -> ApplicationAnswer:
    """Ask the AI to draft an answer to one free-text question from the profile.

    The draft is stored unapproved and labelled as AI-generated; it is left blank when the
    profile does not support an answer. Self-identification, legal and work-authorization
    questions are refused.
    """
    _reject_other_websites(request)
    job = service.get_job(job_id)
    current = storage.get_application_answer(job_id, answer_id)
    check_generation_allowed(current)  # refuse before spending an AI call
    if not profile_path().is_file():
        raise HTTPException(
            status_code=404, detail="Profile file not found. Run `python -m src.main init-config`."
        )
    profile = load_profile(profile_path())
    try:
        generated = generator.generate(current.field, job, profile)
    except OpenAIError as exc:
        raise AnswerGenerationError(str(exc)) from exc
    return storage.save_application_answer(apply_generated(current, generated, _now()))


@router.delete("/{job_id}/application-answers", status_code=status.HTTP_204_NO_CONTENT)
def clear_application_answers(
    job_id: int, request: Request, storage: SQLiteStorage = Depends(get_storage)
) -> Response:
    """Forget every prepared answer and approval for this job (the profile is untouched)."""
    _reject_other_websites(request)
    storage.clear_application_answers(job_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
