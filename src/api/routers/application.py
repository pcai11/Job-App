"""Open a job's application page in the visible browser, read its form fields, and (on request) fill approved answers."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from src.api.deps import get_browser_manager, get_job_service, get_storage
from src.api.schemas import OpenApplicationResponse
from src.browser.autofill import AutofillRequest, AutofillResult, AutofillTarget
from src.browser.inspection import ApplicationInspection
from src.browser.manager import BrowserManager
from src.browser.session import normalize_start_url
from src.job_service import JobService
from src.storage import SQLiteStorage

router = APIRouter(prefix="/api/jobs", tags=["browser"])

# The same local origins the CORS middleware allows (tests keep the two in step).
FRONTEND_DEV_ORIGINS = frozenset({"http://localhost:5173", "http://127.0.0.1:5173"})


def _reject_other_websites(request: Request) -> None:
    """This request opens a window on your desktop, so a web page you happen to visit
    must not be able to trigger it. Browsers send ``Origin`` on cross-site POSTs (even
    "simple" ones that skip the CORS preflight), so a foreign origin is refused. Requests
    without one (scripts, curl) are fine; the Host-header check covers DNS rebinding.
    """
    origin = request.headers.get("origin")
    if origin is None:
        return
    own = f"{request.url.scheme}://{request.headers.get('host', '')}"
    if origin not in FRONTEND_DEV_ORIGINS and origin != own:
        raise HTTPException(status_code=403, detail="Requests from other websites are not allowed.")


def _application_url(job_id: int, request: Request, service: JobService) -> str:
    """The job's application address, validated. Shared by every endpoint that touches the browser."""
    _reject_other_websites(request)
    job = service.get_job(job_id)
    if not job.url or not job.url.strip():
        raise HTTPException(
            status_code=422, detail="This job has no application URL. Edit the job to add one."
        )
    url = normalize_start_url(job.url)  # InvalidStartURLError -> 422 via the app's handler
    assert url is not None  # a non-blank URL always normalizes to a string
    return url


@router.post("/{job_id}/open-application", response_model=OpenApplicationResponse)
def open_application(
    job_id: int,
    request: Request,
    service: JobService = Depends(get_job_service),
    manager: BrowserManager = Depends(get_browser_manager),
) -> OpenApplicationResponse:
    """Open the job's URL in a new tab of the visible browser. Nothing is filled in or submitted.

    A missing, blank or unusable URL is a 422. Setup problems map to distinct statuses
    in the app's error handlers (409 profile in use, 503 browser not installed, 422
    unsafe profile folder, 500 launch failure). The call is synchronous and runs in the
    web server's thread pool, so it does not block other requests.
    """
    result = manager.open_url(_application_url(job_id, request, service))
    return OpenApplicationResponse(url=result.url, warning=result.warning)


@router.post("/{job_id}/inspect-application", response_model=ApplicationInspection)
def inspect_application(
    job_id: int,
    request: Request,
    service: JobService = Depends(get_job_service),
    manager: BrowserManager = Depends(get_browser_manager),
) -> ApplicationInspection:
    """Read the application form on the job's page and return its fields. Strictly read-only.

    Uses the tab Open Application opened for this job (opening the page if there is none)
    and never looks at any other tab. Nothing is filled in, uploaded, clicked or submitted,
    and nothing is saved: the result is returned directly. An empty form is a normal 200;
    a page that did not load or could not be read is a 502.
    """
    return manager.inspect_url(_application_url(job_id, request, service))


@router.post("/{job_id}/autofill-application", response_model=AutofillResult)
def autofill_application(
    job_id: int,
    body: AutofillRequest,
    request: Request,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
    manager: BrowserManager = Depends(get_browser_manager),
) -> AutofillResult:
    """Enter the job's *approved* answers into the open application form, then stop.

    The answers come only from ``list_approved_answers`` (what the user approved in the review
    card). Only the tab this app opened and inspected is used, never a new or other tab, and
    nothing is filled if the page or the form has changed since it was inspected (409). Only
    text, email, phone, URL and long-text fields, standard dropdowns and radio groups are
    filled (a choice only when the answer exactly names one available choice); text or a choice
    that is already there is kept unless the field's key is in ``overwrite_keys``. Nothing is
    uploaded or submitted, no checkbox is touched, and the result never contains the answers.
    """
    url = _application_url(job_id, request, service)
    approved = {a.field_key: a for a in storage.list_approved_answers(job_id)}  # the only source
    wanted = body.only_keys if body.only_keys is not None else list(approved)
    unknown = [key for key in [*wanted, *body.overwrite_keys] if key not in approved]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail="Some of those fields do not have an approved answer. Approve the answers first.",
        )
    if not wanted:
        raise HTTPException(status_code=409, detail="There are no approved answers to fill. Approve answers first.")
    targets = [
        AutofillTarget(
            answer_id=approved[key].id,
            field_key=key,
            field=approved[key].field,
            text=approved[key].answer,
            eeo=approved[key].eeo,
            sensitive=approved[key].sensitive,
            overwrite=key in body.overwrite_keys,
        )
        for key in dict.fromkeys(wanted)  # de-duplicated, in the order given
    ]
    expected_keys = {a.field_key for a in storage.list_application_answers(job_id) if a.on_form}
    return manager.autofill_url(url, targets, expected_keys)
