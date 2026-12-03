"""Manually assisted import of a Built In job: the user pastes a posting address and enters the details themselves.

Nothing here fetches or parses Built In (it has no public API and restricts automated access). The job is saved with
the existing persistence layer, source ``builtin``, the posting address preserved, and only the fields the user gave.

``POST /api/import/builtin/check``  validate the address and say whether the job is already saved (never writes).
``POST /api/import/builtin``        save it. An address that is already saved is refused (409): nothing is overwritten.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import field_validator

from src.api.deps import get_storage
from src.api.routers.application import _reject_other_websites
from src.api.schemas import JobDetail
from src.discovery.builtin import SOURCE, BuiltInURLError, validate_builtin_url
from src.models import JobCreate, StrictModel
from src.storage import DuplicateJobError, SQLiteStorage

router = APIRouter(prefix="/api/import/builtin", tags=["built in import"])

WORKPLACE = {"onsite": "On-site", "hybrid": "Hybrid", "remote": "Remote"}
EMPLOYMENT = {"full_time": "Full-time", "part_time": "Part-time", "contract": "Contract", "temporary": "Temporary", "internship": "Internship"}
#: Stands in for a description the user did not give (a saved job needs one). It says what is unknown, not what the job is.
NO_DESCRIPTION = "No description was entered. Open the original Built In posting for the details."


class BuiltInURLRequest(StrictModel):
    url: str


class ExistingJob(StrictModel):
    id: int
    company: str
    title: str
    status: str


class BuiltInCheck(StrictModel):
    #: The validated posting address.
    url: str
    #: The job already saved for this address, if any.
    duplicate: ExistingJob | None = None


class BuiltInImport(StrictModel):
    url: str
    company: str
    title: str
    location: str | None = None
    workplace_type: Literal["onsite", "hybrid", "remote"] | None = None
    employment_type: Literal["full_time", "part_time", "contract", "temporary", "internship"] | None = None
    salary_text: str | None = None
    description: str | None = None
    notes: str | None = None

    @field_validator("company", "title")
    @classmethod
    def required(cls, value: str) -> str:
        if not value:
            raise ValueError("cannot be blank")
        return value


def _clean(url: str) -> str:
    try:
        return validate_builtin_url(url)
    except BuiltInURLError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _existing(storage: SQLiteStorage, url: str) -> ExistingJob | None:
    job = storage.find_job_by_url(url)
    return None if job is None else ExistingJob(id=job.id, company=job.company, title=job.title, status=job.status.value)


@router.post("/check", response_model=BuiltInCheck)
def check(body: BuiltInURLRequest, request: Request, storage: SQLiteStorage = Depends(get_storage)) -> BuiltInCheck:
    """Validate the pasted address (no request is made to it) and report an already saved job for it."""
    _reject_other_websites(request)
    url = _clean(body.url)
    return BuiltInCheck(url=url, duplicate=_existing(storage, url))


@router.post("", response_model=JobDetail, status_code=201)
def import_job(body: BuiltInImport, request: Request, storage: SQLiteStorage = Depends(get_storage)) -> JobDetail:
    """Save the job the user described. Only what they entered is stored; blank stays blank."""
    _reject_other_websites(request)
    url = _clean(body.url)
    lines = ["Imported manually from Built In (builtin.com): the app did not fetch or read the page."]
    if body.workplace_type:
        lines.append(f"Workplace type: {WORKPLACE[body.workplace_type]}.")
    if body.employment_type:
        lines.append(f"Employment type: {EMPLOYMENT[body.employment_type]}.")
    if body.notes:
        lines.append(body.notes)
    job = JobCreate(
        company=body.company,
        title=body.title,
        url=url,
        location=body.location or None,
        salary_text=body.salary_text or None,
        description=body.description or NO_DESCRIPTION,
        notes="\n".join(lines),
    )
    try:
        saved = storage.add_job(job, source=SOURCE)
    except DuplicateJobError:
        existing = _existing(storage, url)
        where = f" (job #{existing.id}: {existing.title} at {existing.company})" if existing else ""
        raise HTTPException(status_code=409, detail=f"This Built In job is already saved{where}. Nothing was changed.") from None
    return JobDetail(**saved.model_dump(), latest_match=None)
