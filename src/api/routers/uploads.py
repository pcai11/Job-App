"""Review the resume that could be uploaded to the open application, and (on explicit request) upload it.

``GET  /api/jobs/{id}/upload-plan``   what would be offered: the resume's name and size and each file
                                      field of the inspected form with whether it can receive it. Reads
                                      the profile, the resume file and the saved answers; no browser.
``POST /api/jobs/{id}/upload-resume`` attach the resume to ONE named field of the open application tab.

Approving an answer is never approval to upload: this is a separate request the user confirms for each
field, naming the file they reviewed. The resume is the profile's ``master_resume`` only, validated by
``src.documents``; the browser page can neither choose nor see a path, and no response from here
contains one. Nothing is submitted, clicked or navigated.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from src.api.deps import allowed_document_dirs, get_browser_manager, get_job_service, get_storage, profile_path
from src.api.routers.application import _application_url, _reject_other_websites
from src.application_answers import ApplicationAnswer
from src.browser.manager import BrowserManager
from src.browser.upload import (
    UploadFile,
    UploadRequest,
    UploadResult,
    UploadTarget,
    accept_allows,
    classify_upload,
    describe_accept,
)
from src.documents import MAX_RESUME_BYTES, RESUME_TYPES, ResumeError, ResumeFile, ResumeInfo, load_resume
from src.job_service import JobService
from src.models import StrictModel
from src.profile import ConfigurationError, load_profile
from src.storage import SQLiteStorage

router = APIRouter(prefix="/api/jobs", tags=["resume upload"])

#: Resume problems that mean "fix your files or profile" (409) rather than "that file is not acceptable" (422).
_STATE_PROBLEMS = frozenset({"not_configured", "not_found", "profile_unavailable"})


class ResumeProblem(StrictModel):
    code: str
    #: Safe to show: it never contains a path.
    message: str


class UploadFieldInfo(StrictModel):
    answer_id: int
    field_key: str
    label: str
    document: str
    required: bool
    multiple: bool
    #: The field's accepted file types as the page lists them (None: any).
    accept: str | None
    eligible: bool
    code: str | None = None
    reason: str | None = None


class UploadPlan(StrictModel):
    """What the Upload card shows. Never contains a local path."""

    resume: ResumeInfo | None
    resume_problem: ResumeProblem | None
    max_resume_bytes: int
    allowed_extensions: list[str]
    fields: list[UploadFieldInfo]
    #: Always false: attaching a file is not submitting the application.
    submitted: bool = False


def _problem_status(code: str) -> int:
    if code == "too_large":
        return 413
    return 409 if code in _STATE_PROBLEMS else 422


def _try_resume() -> tuple[ResumeFile | None, ResumeProblem | None]:
    """The validated resume, or the reason there is none (a message with no path in it)."""
    try:
        profile = load_profile(profile_path())
    except ConfigurationError:
        return None, ResumeProblem(
            code="profile_unavailable", message="Your profile could not be read, so the resume location is unknown."
        )
    try:
        return load_resume(profile.master_resume, allowed_document_dirs()), None
    except ResumeError as exc:
        return None, ResumeProblem(code=exc.code, message=exc.message)


def _load_resume() -> ResumeFile:
    resume, problem = _try_resume()
    if resume is None:
        assert problem is not None
        raise HTTPException(status_code=_problem_status(problem.code), detail=problem.message)
    return resume


def _eligibility(row: ApplicationAnswer, resume: ResumeInfo | None, problem: ResumeProblem | None) -> UploadFieldInfo:
    field = row.field
    kind = classify_upload(field)
    code: str | None = None
    reason: str | None = None
    if not row.on_form:
        code, reason = "off_form", "This field was not on the form the last time it was inspected."
    elif kind == "cover_letter":
        code, reason = "not_resume_field", "This looks like a cover-letter field. Only your resume can be uploaded, so it is skipped."
    elif kind != "resume":
        code, reason = "not_resume_field", "This field does not clearly ask for a resume. Only resume fields can receive your resume, so it is skipped."
    elif problem is not None or resume is None:
        code, reason = "resume_unavailable", problem.message if problem else "No resume is available."
    elif not accept_allows(field.accept, resume.name, resume.mime_type):
        code = "accept_mismatch"
        reason = f"This field accepts only {describe_accept(field.accept)}, which does not include your resume ({resume.name.rsplit('.', 1)[-1].upper()})."
    return UploadFieldInfo(
        answer_id=row.id,
        field_key=row.field_key,
        label=field.label,
        document=kind,
        required=field.required,
        multiple=field.multiple,
        accept=describe_accept(field.accept),
        eligible=code is None,
        code=code,
        reason=reason,
    )


def _file_rows(job_id: int, storage: SQLiteStorage) -> list[ApplicationAnswer]:
    return [a for a in storage.list_application_answers(job_id) if a.field.type == "file"]


@router.get("/{job_id}/upload-plan", response_model=UploadPlan)
def get_upload_plan(
    job_id: int,
    request: Request,
    storage: SQLiteStorage = Depends(get_storage),
) -> UploadPlan:
    """The resume that would be uploaded and the inspected form's file fields. Reads files; opens nothing."""
    _reject_other_websites(request)
    rows = _file_rows(job_id, storage)  # 404 for an unknown job
    file, problem = _try_resume()
    resume = file.info if file is not None else None
    return UploadPlan(
        resume=resume,
        resume_problem=problem,
        max_resume_bytes=MAX_RESUME_BYTES,
        allowed_extensions=sorted(RESUME_TYPES),
        fields=[_eligibility(row, resume, problem) for row in rows],
    )


@router.post("/{job_id}/upload-resume", response_model=UploadResult)
def upload_resume(
    job_id: int,
    body: UploadRequest,
    request: Request,
    service: JobService = Depends(get_job_service),
    storage: SQLiteStorage = Depends(get_storage),
    manager: BrowserManager = Depends(get_browser_manager),
) -> UploadResult:
    """Attach the profile's resume to ONE file field of this job's open application tab, then stop.

    Needs ``confirm: true`` and the name, size and SHA-256 of the file the user reviewed; a file that
    changed since is refused (409). The field must be one of this job's inspected file fields, must ask
    for a resume, and must accept the resume's type; a field that already holds a file is kept unless
    ``replace_existing``. Only the tab this app opened and inspected (within the last 30 minutes) is
    used, and nothing is uploaded if the page or form changed (409). The result has no path or content.
    """
    url = _application_url(job_id, request, service)
    row = next((a for a in _file_rows(job_id, storage) if a.field_key == body.field_key), None)
    if row is None:
        raise HTTPException(status_code=422, detail="That is not an upload field of this job's application.")
    resume = _load_resume()
    info = resume.info
    if (body.file_name, body.file_size, body.file_sha256) != (info.name, info.size, info.sha256):
        raise HTTPException(
            status_code=409, detail="The resume file has changed since you reviewed it. Review it again before uploading."
        )
    field = _eligibility(row, info, None)
    if not field.eligible:
        raise HTTPException(status_code=422, detail=field.reason or "This field cannot receive the resume.")
    expected_keys = {a.field_key for a in storage.list_application_answers(job_id) if a.on_form}
    return manager.upload_url(
        url,
        UploadTarget(field_key=row.field_key, field=row.field, replace_existing=body.replace_existing),
        UploadFile(name=info.name, mime_type=info.mime_type, content=resume.content),
        expected_keys,
    )
