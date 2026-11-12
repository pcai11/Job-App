"""SQLite persistence for jobs and their matching history."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Generator, NamedTuple
from urllib.parse import urlsplit, urlunsplit

from src.models import (
    ApplicationStatus,
    JobCreate,
    JobRecord,
    JobUpdate,
    MatchResult,
    RecommendationCategory,
)


class JobNotFoundError(Exception):
    """Raised when an operation references a job that does not exist."""


class DuplicateJobError(Exception):
    """Raised when a job URL has already been saved."""


class InvalidJobURLError(ValueError):
    """Raised when a job URL cannot be normalized safely."""


class InvalidApplicationDateError(ValueError):
    """Raised when an application date is not a YYYY-MM-DD calendar date."""


class KnownJobKeys(NamedTuple):
    external_ids: set[str]
    normalized_urls: set[str]


class SQLiteStorage:
    def __init__(self, database_path: Path | str = Path("data/jobs.db")) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def _connection(self) -> Generator[sqlite3.Connection, None, None]:
        connection = sqlite3.connect(self.database_path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    company TEXT NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT,
                    normalized_url TEXT,
                    location TEXT,
                    salary_text TEXT,
                    description TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'DISCOVERED'
                        CHECK (status IN (
                            'DISCOVERED', 'SHORTLISTED', 'PREPARING',
                            'READY_TO_APPLY', 'APPLIED', 'OA', 'INTERVIEW',
                            'REJECTED', 'OFFER', 'WITHDRAWN'
                        )),
                    application_date TEXT,
                    notes TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_normalized_url
                    ON jobs(normalized_url)
                    WHERE normalized_url IS NOT NULL AND normalized_url != '';
                CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
                CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company);

                CREATE TABLE IF NOT EXISTS matching_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    compatibility_score REAL NOT NULL
                        CHECK (compatibility_score >= 1 AND compatibility_score <= 10),
                    recommendation TEXT NOT NULL
                        CHECK (recommendation IN (
                            'STRONG_MATCH', 'MATCH', 'MAYBE', 'POOR_MATCH'
                        )),
                    model TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    scored_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_matching_results_job_scored
                    ON matching_results(job_id, scored_at DESC);
                """
            )
            self._migrate(connection)

    @staticmethod
    def _migrate(connection: sqlite3.Connection) -> None:
        """Apply additive, idempotent schema upgrades to databases from older versions.

        Only adds nullable columns and an index: no existing row, column, or
        constraint is rewritten, so it is safe to run on every start.

        - ``source`` / ``external_id`` identify where an automatically discovered
          job came from (e.g. "greenhouse" and that board's job id), and
          ``posted_at`` is when the source says it was first published (UTC
          ISO-8601). All are NULL for jobs added manually, including every job that
          predates this change.
        """
        existing = {row["name"] for row in connection.execute("PRAGMA table_info(jobs)")}
        for column in ("source", "external_id", "posted_at"):
            if column in existing:
                continue
            try:
                connection.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")
            except sqlite3.OperationalError as exc:
                # The CLI and API can start at the same time; if the other process
                # added the column between our check and this statement, that's fine.
                if "duplicate column name" not in str(exc).lower():
                    raise
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_source_external
                ON jobs(source, external_id)
                WHERE source IS NOT NULL AND external_id IS NOT NULL
            """
        )

    @staticmethod
    def normalize_url(url: str | None) -> str | None:
        if url is None or not url.strip():
            return None

        value = url.strip()
        if "://" not in value:
            value = f"https://{value}"

        try:
            parsed = urlsplit(value)
            hostname = parsed.hostname
            port = parsed.port
        except ValueError as exc:
            raise InvalidJobURLError(f"Invalid job URL '{url}': {exc}") from exc

        if parsed.scheme.lower() not in {"http", "https"} or not hostname:
            raise InvalidJobURLError(
                "Job URL must be a valid HTTP or HTTPS URL with a hostname."
            )
        if parsed.username is not None or parsed.password is not None:
            raise InvalidJobURLError("Job URLs must not contain embedded credentials.")

        scheme = parsed.scheme.lower()
        try:
            host = hostname.rstrip(".").encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise InvalidJobURLError(f"Invalid hostname in job URL '{url}'.") from exc
        if ":" in host:
            host = f"[{host}]"
        if port is not None and not (
            (scheme == "http" and port == 80)
            or (scheme == "https" and port == 443)
        ):
            host = f"{host}:{port}"
        path = parsed.path.rstrip("/")
        return urlunsplit((scheme, host, path, parsed.query, ""))

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def _job_from_row(row: sqlite3.Row) -> JobRecord:
        fields = {
            key: row[key]
            for key in (
                "id",
                "company",
                "title",
                "url",
                "location",
                "salary_text",
                "description",
                "status",
                "application_date",
                "notes",
                "created_at",
                "updated_at",
                "source",
                "external_id",
                "posted_at",
            )
        }
        return JobRecord.model_validate(fields)

    def add_job(
        self,
        job: JobCreate,
        *,
        source: str | None = None,
        external_id: str | None = None,
        posted_at: str | None = None,
    ) -> JobRecord:
        """Save a job. The keyword arguments are set only for discovered jobs."""
        now = self._now()
        normalized_url = self.normalize_url(job.url)
        try:
            with self._connection() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO jobs (
                        company, title, url, normalized_url, location, salary_text,
                        description, notes, source, external_id, posted_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job.company,
                        job.title,
                        job.url,
                        normalized_url,
                        job.location,
                        job.salary_text,
                        job.description,
                        job.notes,
                        source,
                        external_id,
                        posted_at,
                        now,
                        now,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM jobs WHERE id = ?", (cursor.lastrowid,)
                ).fetchone()
        except sqlite3.IntegrityError as exc:
            if normalized_url is not None and "normalized_url" in str(exc):
                raise DuplicateJobError(
                    f"A job with URL '{job.url}' is already saved."
                ) from exc
            if source is not None and "external_id" in str(exc):
                raise DuplicateJobError(
                    f"The {source} job {external_id} is already saved."
                ) from exc
            raise

        if row is None:
            raise RuntimeError("The job was inserted but could not be retrieved.")
        return self._job_from_row(row)

    def get_known_job_keys(self, source: str) -> KnownJobKeys:
        """What discovery needs to skip jobs it already has, in one query.

        ``external_ids`` are the ids saved for ``source``; ``normalized_urls`` covers
        every saved job (manual ones included), so a posting someone added by hand
        is not discovered a second time.
        """
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT source, external_id, normalized_url FROM jobs"
            ).fetchall()
        return KnownJobKeys(
            external_ids={
                row["external_id"]
                for row in rows
                if row["source"] == source and row["external_id"]
            },
            normalized_urls={row["normalized_url"] for row in rows if row["normalized_url"]},
        )

    def get_job(self, job_id: int) -> JobRecord:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        if row is None:
            raise JobNotFoundError(f"Job {job_id} was not found.")
        return self._job_from_row(row)

    def list_jobs(
        self, status: ApplicationStatus | None = None
    ) -> list[JobRecord]:
        query = "SELECT * FROM jobs"
        parameters: tuple[str, ...] = ()
        if status is not None:
            query += " WHERE status = ?"
            parameters = (status.value,)
        query += " ORDER BY created_at DESC, id DESC"
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._job_from_row(row) for row in rows]

    def update_job(self, job_id: int, update: JobUpdate) -> JobRecord:
        fields = update.model_dump(exclude_unset=True)
        if not fields:
            return self.get_job(job_id)

        self.get_job(job_id)
        if "url" in fields:
            fields["normalized_url"] = self.normalize_url(fields["url"])
        fields["updated_at"] = self._now()
        assignments = ", ".join(f"{field} = ?" for field in fields)
        values = (*fields.values(), job_id)

        try:
            with self._connection() as connection:
                connection.execute(
                    f"UPDATE jobs SET {assignments} WHERE id = ?", values
                )
        except sqlite3.IntegrityError as exc:
            if "normalized_url" in str(exc):
                raise DuplicateJobError(
                    "Another saved job already uses that URL."
                ) from exc
            raise
        return self.get_job(job_id)

    def update_status(
        self, job_id: int, status: ApplicationStatus, application_date: str | None = None
    ) -> JobRecord:
        existing_job = self.get_job(job_id)
        if application_date is not None:
            try:
                parsed_date = date.fromisoformat(application_date)
            except ValueError as exc:
                raise InvalidApplicationDateError(
                    "Application date must use YYYY-MM-DD format."
                ) from exc
            if parsed_date.isoformat() != application_date:
                raise InvalidApplicationDateError(
                    "Application date must use YYYY-MM-DD format."
                )
        if (
            status == ApplicationStatus.APPLIED
            and application_date is None
            and existing_job.application_date is None
        ):
            application_date = date.today().isoformat()
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE jobs SET status = ?,
                    application_date = COALESCE(?, application_date),
                    updated_at = ?
                WHERE id = ?
                """,
                (status.value, application_date, self._now(), job_id),
            )
        return self.get_job(job_id)

    def delete_job(self, job_id: int) -> None:
        with self._connection() as connection:
            cursor = connection.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        if cursor.rowcount == 0:
            raise JobNotFoundError(f"Job {job_id} was not found.")

    def save_match_result(self, result: MatchResult) -> None:
        self.get_job(result.job_id)
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO matching_results (
                    job_id, compatibility_score, recommendation, model,
                    result_json, scored_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    result.job_id,
                    result.compatibility_score,
                    result.recommendation.value,
                    result.model,
                    result.model_dump_json(),
                    result.scored_at,
                ),
            )

    def get_latest_match_result(self, job_id: int) -> MatchResult | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT result_json FROM matching_results
                WHERE job_id = ?
                ORDER BY scored_at DESC, id DESC
                LIMIT 1
                """,
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        return MatchResult.model_validate_json(row["result_json"])

    def list_match_results(self, job_id: int) -> list[MatchResult]:
        self.get_job(job_id)
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT result_json FROM matching_results
                WHERE job_id = ?
                ORDER BY scored_at DESC, id DESC
                """,
                (job_id,),
            ).fetchall()
        return [MatchResult.model_validate_json(row["result_json"]) for row in rows]

    def get_latest_scores(self) -> dict[int, tuple[float, RecommendationCategory]]:
        """Return each scored job's most recent score and recommendation."""
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT m.job_id, m.compatibility_score, m.recommendation
                FROM matching_results m
                WHERE m.id = (
                    SELECT m2.id FROM matching_results m2
                    WHERE m2.job_id = m.job_id
                    ORDER BY m2.scored_at DESC, m2.id DESC
                    LIMIT 1
                )
                """
            ).fetchall()
        return {
            row["job_id"]: (
                row["compatibility_score"],
                RecommendationCategory(row["recommendation"]),
            )
            for row in rows
        }
