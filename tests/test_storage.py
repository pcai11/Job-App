from pathlib import Path

import pytest

from src.job_service import JobService
from src.models import ApplicationStatus, JobCreate, JobUpdate
from src.storage import (
    DuplicateJobError,
    InvalidApplicationDateError,
    JobNotFoundError,
    SQLiteStorage,
)


@pytest.fixture
def storage(tmp_path: Path) -> SQLiteStorage:
    return SQLiteStorage(tmp_path / "jobs.db")


def make_job(
    *,
    company: str = "Example Co",
    url: str | None = "https://example.com/jobs/1",
    description: str = "A software engineering role.",
) -> JobCreate:
    return JobCreate(
        company=company,
        title="Software Engineer",
        url=url,
        description=description,
    )


def test_add_and_get_job(storage: SQLiteStorage) -> None:
    created = storage.add_job(make_job())
    loaded = storage.get_job(created.id)

    assert loaded == created
    assert loaded.status == ApplicationStatus.DISCOVERED
    assert loaded.description == "A software engineering role."


def test_duplicate_url_ignores_scheme_case_trailing_slash_and_fragment(
    storage: SQLiteStorage,
) -> None:
    storage.add_job(make_job(url="HTTPS://Example.com/jobs/1/#details"))

    with pytest.raises(DuplicateJobError):
        storage.add_job(make_job(url="https://example.com/jobs/1"))


def test_jobs_without_urls_can_be_added_more_than_once(storage: SQLiteStorage) -> None:
    first = storage.add_job(make_job(url=None))
    second = storage.add_job(make_job(url=None))

    assert first.id != second.id


def test_status_update_sets_application_date(storage: SQLiteStorage) -> None:
    job = storage.add_job(make_job())

    updated = storage.update_status(job.id, ApplicationStatus.APPLIED)

    assert updated.status == ApplicationStatus.APPLIED
    assert updated.application_date is not None


def test_status_update_preserves_existing_application_date(
    storage: SQLiteStorage,
) -> None:
    job = storage.add_job(make_job())
    original_date = "2025-03-10"
    storage.update_status(job.id, ApplicationStatus.APPLIED, original_date)

    updated = storage.update_status(job.id, ApplicationStatus.APPLIED)

    assert updated.application_date == original_date


def test_status_update_rejects_non_calendar_date(storage: SQLiteStorage) -> None:
    job = storage.add_job(make_job())

    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        storage.update_status(job.id, ApplicationStatus.APPLIED, "2025-W11-1")


def test_list_jobs_can_filter_by_status(storage: SQLiteStorage) -> None:
    discovered = storage.add_job(make_job(url=None))
    shortlisted = storage.add_job(make_job(company="Another Co", url=None))
    shortlisted = storage.update_status(
        shortlisted.id, ApplicationStatus.SHORTLISTED
    )

    assert [job.id for job in storage.list_jobs()] == [shortlisted.id, discovered.id]
    assert storage.list_jobs(ApplicationStatus.SHORTLISTED) == [shortlisted]


def test_update_job_recalculates_unique_url(storage: SQLiteStorage) -> None:
    first = storage.add_job(make_job(url="example.com/first"))
    second = storage.add_job(make_job(url="example.com/second", company="Second"))

    with pytest.raises(DuplicateJobError):
        storage.update_job(second.id, JobUpdate(url=first.url))


def test_delete_job_and_missing_job_error(storage: SQLiteStorage) -> None:
    job = storage.add_job(make_job())

    storage.delete_job(job.id)

    with pytest.raises(JobNotFoundError, match=f"Job {job.id} was not found"):
        storage.get_job(job.id)


def test_import_description_reads_text_file(tmp_path: Path) -> None:
    description_file = tmp_path / "description.txt"
    description_file.write_text("  Role details  \n", encoding="utf-8")
    service = JobService(SQLiteStorage(tmp_path / "jobs.db"))

    assert service.import_description(description_file) == "Role details"


def test_empty_description_file_is_reported(tmp_path: Path) -> None:
    description_file = tmp_path / "description.txt"
    description_file.write_text("  \n", encoding="utf-8")
    service = JobService(SQLiteStorage(tmp_path / "jobs.db"))

    with pytest.raises(ValueError, match="is empty"):
        service.import_description(description_file)


def test_invalid_application_date_has_specific_error_type(
    storage: SQLiteStorage,
) -> None:
    job = storage.add_job(make_job())

    with pytest.raises(InvalidApplicationDateError):
        storage.update_status(job.id, ApplicationStatus.APPLIED, "2025-13-45")
    # Remains a ValueError so existing CLI handling is unchanged.
    assert issubclass(InvalidApplicationDateError, ValueError)
