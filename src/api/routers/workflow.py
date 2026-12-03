"""Where a multi-step application is, and (on explicit confirmation) moving it to its next step.

``GET  /api/jobs/{id}/application-workflow``           the workflow state of this job's application tab: the current
                                                       step, the steps before it, whether it looks like the final review
                                                       page, and whether moving on is possible. Never starts a browser.
``POST /api/jobs/{id}/application-workflow/advance``   click the ONE verified next-step control of the open application,
                                                       then inspect the new page. Needs ``confirm: true``.

Inspecting a step is the existing ``POST /api/jobs/{id}/inspect-application``; filling and uploading are the existing
``autofill-application`` and ``upload-resume`` endpoints, which now also keep the workflow up to date.

There is deliberately no endpoint that submits an application, and nothing here can: advancing clicks a verified
Next/Continue button of the application's own form and stops at a final review page. ``submitted`` is always false.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request

from src.api.deps import get_browser_manager, get_job_service, get_storage
from src.api.routers.application import _application_url
from src.api.routers.uploads import _eligibility, _file_rows, _try_resume
from src.browser.inspection import ApplicationInspection
from src.browser.manager import BrowserManager
from src.browser.workflow import WorkflowStatus
from src.job_service import JobService
from src.models import StrictModel
from src.storage import SQLiteStorage

router = APIRouter(prefix="/api/jobs", tags=["application workflow"])


class AdvanceRequest(StrictModel):
    """The user's explicit go-ahead to move the application to its next step."""

    #: Must be true: the request is refused unless it says the user confirmed.
    confirm: Literal[True]
    #: The step the user confirmed leaving (``current_step.fingerprint`` of the status they were looking at).
    step_fingerprint: str
    #: The user agreed to move on without filling approved answers or uploading the resume on this step.
    skip_unprocessed: bool = False


class AdvanceResponse(StrictModel):
    advanced: bool
    message: str
    workflow: WorkflowStatus
    #: The new page's form, so the answers for the new step can be prepared. None when it could not be read.
    inspection: ApplicationInspection | None = None
    #: Always false: moving to the next step is not submitting the application.
    submitted: Literal[False] = False


def _waiting(job_id: int, storage: SQLiteStorage) -> tuple[dict[str, str], dict[str, str]]:
    """The approved answers on the form and the resume fields that could take the resume, as ``{field key: label}``."""
    approved = {a.field_key: a.field.label for a in storage.list_approved_answers(job_id)}
    rows = _file_rows(job_id, storage)
    uploads: dict[str, str] = {}
    if rows:
        file, problem = _try_resume()
        info = file.info if file is not None else None
        for row in rows:
            if _eligibility(row, info, problem).eligible:
                uploads[row.field_key] = row.field.label
    return approved, uploads


@router.get("/{job_id}/application-workflow", response_model=WorkflowStatus)
def get_application_workflow(
    job_id: int,
    request: Request,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
    manager: BrowserManager = Depends(get_browser_manager),
) -> WorkflowStatus:
    """The multi-step workflow state of this job's application tab. Reads memory only: opens nothing, clicks nothing."""
    url = _application_url(job_id, request, service)
    approved, uploads = _waiting(job_id, storage)
    return manager.workflow_status(url, approved=approved, uploads=uploads, job_id=job_id)


@router.post("/{job_id}/application-workflow/advance", response_model=AdvanceResponse)
def advance_application(
    job_id: int,
    body: AdvanceRequest,
    request: Request,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
    manager: BrowserManager = Depends(get_browser_manager),
) -> AdvanceResponse:
    """Move the open application one step forward, then inspect the new page.

    Needs ``confirm: true`` and the fingerprint of the step the user confirmed leaving. The current step must have
    been inspected and dealt with (filled / uploaded, or explicitly skipped with ``skip_unprocessed``). Only a single
    verified Next/Continue button of the application's own form is ever clicked; if it cannot be identified
    unambiguously, if the page is a final review page, a CAPTCHA, a sign-in or another website, nothing is clicked
    (409) and the user is asked to take over. Nothing is ever submitted.
    """
    url = _application_url(job_id, request, service)
    approved, uploads = _waiting(job_id, storage)
    outcome = manager.advance_url(
        url,
        step_fingerprint=body.step_fingerprint,
        approved=approved,
        uploads=uploads,
        skip_unprocessed=body.skip_unprocessed,
        job_id=job_id,
    )
    return AdvanceResponse(
        advanced=outcome.advanced, message=outcome.message, workflow=outcome.workflow, inspection=outcome.inspection
    )
