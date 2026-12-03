"""Check whether the open application looks ready for the user's own review. Strictly read-only.

``POST /api/jobs/{id}/validate-application``  read the open application tab again and compare what is on the page with
                                             the approved answers, the resume and the workflow state.

It is a POST only because it reads the live browser page (like inspecting does). It has no body and needs no
confirmation because it can change nothing: it never fills, selects, uploads, removes, clicks, navigates, advances or
submits, and it does not touch answers, their approval, the database or any file. The report holds field labels and
explanations only: never an answer, a file name, a path or file content. ``ready_for_review`` means "ready for YOUR
review", not "ready to submit": the user reads the application and submits it themselves.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from src.api.deps import get_browser_manager, get_job_service, get_storage
from src.api.routers.application import _application_url
from src.api.routers.uploads import _try_resume
from src.browser.manager import BrowserManager
from src.browser.validation import ExpectedResume, ReadinessReport, ValidationTarget, unavailable
from src.job_service import JobService
from src.storage import SQLiteStorage

router = APIRouter(prefix="/api/jobs", tags=["application readiness"])


@router.post("/{job_id}/validate-application", response_model=ReadinessReport)
def validate_application(
    job_id: int,
    request: Request,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
    manager: BrowserManager = Depends(get_browser_manager),
) -> ReadinessReport:
    """Read this job's open application tab and report what is verified, missing, different or unverifiable.

    Uses only the tab this app opened and inspected (within the last 30 minutes). A stale or closed tab, a page that
    moved, or a form that changed is reported as ``cannot_validate`` (inspect again), not as an error. Nothing on the
    page and nothing stored is changed, and nothing is ever submitted.
    """
    url = _application_url(job_id, request, service)
    rows = [a for a in storage.list_application_answers(job_id) if a.on_form]
    if not rows:
        return unavailable(
            "no_answers",
            "No answers have been prepared for this form yet. Inspect the application, then prepare its answers.",
            job_id=job_id,
        )
    targets = [
        ValidationTarget(
            field_key=a.field_key,
            field=a.field,
            expected=a.answer if a.status == "approved" and a.answer.strip() and a.field.type != "file" else None,
            declined=a.status in ("rejected", "excluded"),
        )
        for a in rows
    ]
    file, _ = _try_resume()  # the resume's name and size only; a missing resume just means uploads cannot be compared
    resume = ExpectedResume(name=file.info.name, size=file.info.size) if file is not None else None
    return manager.validate_url(url, targets, {a.field_key for a in rows}, resume, job_id=job_id)
