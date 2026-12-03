"""Application-level job workflows."""

from pathlib import Path

from src.models import ApplicationStatus, JobCreate, JobRecord, JobUpdate
from src.storage import SQLiteStorage


class JobService:
    def __init__(self, storage: SQLiteStorage) -> None:
        self.storage = storage

    def add_job(self, job: JobCreate) -> JobRecord:
        return self.storage.add_job(job)

    def import_description(self, path: Path) -> str:
        try:
            description = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ValueError(f"Cannot read job description file '{path}': {exc}") from exc
        if not description:
            raise ValueError(f"Job description file '{path}' is empty.")
        return description

    def list_jobs(
        self, status: ApplicationStatus | None = None
    ) -> list[JobRecord]:
        return self.storage.list_jobs(status)

    def get_job(self, job_id: int) -> JobRecord:
        return self.storage.get_job(job_id)

    def update_job(self, job_id: int, update: JobUpdate) -> JobRecord:
        return self.storage.update_job(job_id, update)

    def mark_applied(self, job_id: int) -> JobRecord:
        return self.storage.mark_applied(job_id)

    def update_status(
        self, job_id: int, status: ApplicationStatus, application_date: str | None = None
    ) -> JobRecord:
        return self.storage.update_status(job_id, status, application_date)

    def delete_job(self, job_id: int) -> None:
        self.storage.delete_job(job_id)
