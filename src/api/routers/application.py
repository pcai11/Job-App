"""Open a job's application page in the visible, persistent-profile browser."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from src.api.deps import get_browser_manager, get_job_service
from src.api.schemas import OpenApplicationResponse
from src.browser.manager import BrowserManager
from src.browser.session import normalize_start_url
from src.job_service import JobService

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
    _reject_other_websites(request)
    job = service.get_job(job_id)
    if not job.url or not job.url.strip():
        raise HTTPException(
            status_code=422, detail="This job has no application URL. Edit the job to add one."
        )
    url = normalize_start_url(job.url)  # InvalidStartURLError -> 422 via the app's handler
    assert url is not None  # a non-blank URL always normalizes to a string
    result = manager.open_url(url)
    return OpenApplicationResponse(url=result.url, warning=result.warning)
