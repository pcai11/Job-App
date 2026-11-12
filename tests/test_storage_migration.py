"""Tests for the additive jobs-table migration (source / external_id columns).

All databases here live in pytest temp directories; tests/conftest.py additionally
blocks any attempt to open the real data/jobs.db.
"""

import sqlite3
from pathlib import Path

import pytest

from src.models import (
    ApplicationStatus,
    JobCreate,
    JobUpdate,
    MatchResult,
    RecommendationCategory,
)
from src.storage import DuplicateJobError, SQLiteStorage

# The schema exactly as created before source/external_id existed.
LEGACY_SCHEMA = """
CREATE TABLE jobs (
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
CREATE UNIQUE INDEX idx_jobs_normalized_url
    ON jobs(normalized_url)
    WHERE normalized_url IS NOT NULL AND normalized_url != '';
CREATE INDEX idx_jobs_status ON jobs(status);
CREATE INDEX idx_jobs_company ON jobs(company);

CREATE TABLE matching_results (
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
CREATE INDEX idx_matching_results_job_scored
    ON matching_results(job_id, scored_at DESC);
"""

LEGACY_MATCH = MatchResult(
    job_id=1,
    compatibility_score=7.5,
    recommendation=RecommendationCategory.MATCH,
    matching_skills=["Python"],
    relevant_experience=[],
    strengths=["Legacy strength"],
    qualifications=[],
    missing_qualifications=[],
    potential_concerns=[],
    evidence=[],
    scoring_explanation="Stored before the migration.",
    model="test-model",
    scored_at="2026-01-12T09:00:00+00:00",
)

LEGACY_COLUMNS = (
    "id, company, title, url, normalized_url, location, salary_text, description, "
    "status, application_date, notes, created_at, updated_at"
)


def table_info(path: Path) -> dict[str, sqlite3.Row]:
    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row
        return {row["name"]: row for row in connection.execute("PRAGMA table_info(jobs)")}


def index_names(path: Path) -> set[str]:
    with sqlite3.connect(path) as connection:
        return {row[1] for row in connection.execute("PRAGMA index_list(jobs)")}


@pytest.fixture
def legacy_db(tmp_path: Path) -> Path:
    """A database as an older version would have left it, with data in it."""
    path = tmp_path / "legacy.db"
    connection = sqlite3.connect(path)
    connection.executescript(LEGACY_SCHEMA)
    connection.executemany(
        """
        INSERT INTO jobs (company, title, url, normalized_url, location, salary_text,
                          description, status, application_date, notes, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                "Example Co", "Software Engineer", "https://example.com/jobs/1",
                "https://example.com/jobs/1", "Remote", "$120k", "Build services.",
                "APPLIED", "2026-01-15", "Referred by a friend",
                "2026-01-10T09:00:00+00:00", "2026-01-15T09:00:00+00:00",
            ),
            (
                "No URL Inc", "Backend Developer", None, None, None, None,
                "Description only.", "DISCOVERED", None, None,
                "2026-01-11T09:00:00+00:00", "2026-01-11T09:00:00+00:00",
            ),
        ],
    )
    connection.execute(
        """
        INSERT INTO matching_results (job_id, compatibility_score, recommendation, model,
                                      result_json, scored_at)
        VALUES (1, 7.5, 'MATCH', 'test-model', ?, '2026-01-12T09:00:00+00:00')
        """,
        (LEGACY_MATCH.model_dump_json(),),
    )
    connection.commit()
    connection.close()
    return path


def legacy_rows(path: Path) -> list[tuple]:
    with sqlite3.connect(path) as connection:
        return connection.execute(f"SELECT {LEGACY_COLUMNS} FROM jobs ORDER BY id").fetchall()


def test_new_database_has_nullable_source_columns(tmp_path: Path) -> None:
    path = tmp_path / "fresh.db"
    SQLiteStorage(path)

    columns = table_info(path)
    for name in ("source", "external_id", "posted_at"):
        assert columns[name]["type"] == "TEXT"
        assert columns[name]["notnull"] == 0
        assert columns[name]["dflt_value"] is None
    assert "idx_jobs_source_external" in index_names(path)


def test_legacy_database_is_upgraded_without_changing_existing_data(legacy_db: Path) -> None:
    before = legacy_rows(legacy_db)
    assert "source" not in table_info(legacy_db)

    storage = SQLiteStorage(legacy_db)

    columns = table_info(legacy_db)
    assert {"source", "external_id", "posted_at"} <= set(columns)
    assert legacy_rows(legacy_db) == before  # every original value untouched
    with sqlite3.connect(legacy_db) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM jobs WHERE source IS NOT NULL OR external_id IS NOT NULL"
        ).fetchone() == (0,)  # existing jobs are "manual"
        assert connection.execute(
            "SELECT job_id, compatibility_score, recommendation, result_json "
            "FROM matching_results"
        ).fetchall() == [(1, 7.5, "MATCH", LEGACY_MATCH.model_dump_json())]
    # Existing indexes survive and the new one is added.
    assert {"idx_jobs_normalized_url", "idx_jobs_status", "idx_jobs_company"} <= index_names(
        legacy_db
    )
    assert "idx_jobs_source_external" in index_names(legacy_db)

    # Existing behaviour on the migrated data still works.
    jobs = storage.list_jobs()
    assert [(job.company, job.status) for job in jobs] == [
        ("No URL Inc", ApplicationStatus.DISCOVERED),
        ("Example Co", ApplicationStatus.APPLIED),
    ]
    assert storage.get_latest_match_result(1) == LEGACY_MATCH
    assert storage.list_match_results(1) == [LEGACY_MATCH]


def test_existing_workflows_work_after_migration(legacy_db: Path) -> None:
    storage = SQLiteStorage(legacy_db)

    added = storage.add_job(JobCreate(company="New Co", title="Engineer", description="x"))
    storage.update_job(1, JobUpdate(location="Boston, MA"))
    storage.update_status(2, ApplicationStatus.SHORTLISTED)
    storage.delete_job(1)

    assert storage.get_job(added.id).company == "New Co"
    assert storage.get_job(2).status == ApplicationStatus.SHORTLISTED
    with sqlite3.connect(legacy_db) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        # Deleting job 1 cascaded to its match result as before.
        assert connection.execute("SELECT COUNT(*) FROM matching_results").fetchone() == (0,)
        # Manually added jobs have no source.
        assert connection.execute(
            "SELECT source, external_id FROM jobs WHERE id = ?", (added.id,)
        ).fetchone() == (None, None)


def test_migration_is_idempotent(legacy_db: Path) -> None:
    SQLiteStorage(legacy_db)
    after_first = (legacy_rows(legacy_db), set(table_info(legacy_db)), index_names(legacy_db))

    SQLiteStorage(legacy_db)
    SQLiteStorage(legacy_db)

    assert (legacy_rows(legacy_db), set(table_info(legacy_db)), index_names(legacy_db)) == after_first


def test_column_added_by_another_process_is_tolerated(legacy_db: Path) -> None:
    """Simulate the CLI and API starting together: the column appears mid-migration."""
    with sqlite3.connect(legacy_db) as connection:
        connection.row_factory = sqlite3.Row
        real_execute = connection.execute
        calls = {"raced": False}

        class RacingConnection:
            """Delegates to a real connection, but reports a stale PRAGMA table_info."""

            def __getattr__(self, name: str):
                return getattr(connection, name)

            def execute(self, sql: str, *args):
                if sql.startswith("PRAGMA table_info") and not calls["raced"]:
                    calls["raced"] = True
                    real_execute("ALTER TABLE jobs ADD COLUMN source TEXT")  # "other process"
                    return iter([])  # we saw neither column when we looked
                return real_execute(sql, *args)

        SQLiteStorage._migrate(RacingConnection())  # type: ignore[arg-type]

    columns = table_info(legacy_db)
    assert {"source", "external_id", "posted_at"} <= set(columns)


def test_unexpected_migration_errors_are_not_swallowed(legacy_db: Path) -> None:
    class BrokenConnection:
        def execute(self, sql: str, *args):
            if sql.startswith("PRAGMA table_info"):
                return iter([])
            raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        SQLiteStorage._migrate(BrokenConnection())  # type: ignore[arg-type]


def test_source_and_external_id_must_be_unique_together(tmp_path: Path) -> None:
    path = tmp_path / "unique.db"
    SQLiteStorage(path)

    def insert(connection: sqlite3.Connection, source, external_id) -> None:
        connection.execute(
            "INSERT INTO jobs (company, title, description, created_at, updated_at, "
            "source, external_id) VALUES ('C', 'T', 'D', 'now', 'now', ?, ?)",
            (source, external_id),
        )

    with sqlite3.connect(path) as connection:
        insert(connection, "greenhouse", "123")
        insert(connection, "greenhouse", "456")  # different id: fine
        insert(connection, "lever", "123")  # same id, different source: fine
        insert(connection, None, None)  # manual jobs never collide
        insert(connection, None, None)
        insert(connection, "greenhouse", None)  # incomplete identity is not indexed
        insert(connection, "greenhouse", None)
        with pytest.raises(sqlite3.IntegrityError, match="source"):
            insert(connection, "greenhouse", "123")


# --- Persisting discovered jobs -------------------------------------------------


def make_job(url: str | None = "https://example.com/jobs/1", company: str = "Example Co") -> JobCreate:
    return JobCreate(company=company, title="Software Engineer", url=url, description="Role.")


def test_discovered_job_fields_round_trip(tmp_path: Path) -> None:
    storage = SQLiteStorage(tmp_path / "jobs.db")

    saved = storage.add_job(
        make_job(), source="greenhouse", external_id="1001", posted_at="2026-10-01T13:30:00+00:00"
    )

    assert saved.status == ApplicationStatus.DISCOVERED
    assert (saved.source, saved.external_id, saved.posted_at) == (
        "greenhouse", "1001", "2026-10-01T13:30:00+00:00",
    )  # fmt: skip
    assert storage.get_job(saved.id) == saved
    assert storage.list_jobs() == [saved]


def test_manual_jobs_have_no_discovery_fields(tmp_path: Path) -> None:
    storage = SQLiteStorage(tmp_path / "jobs.db")

    manual = storage.add_job(make_job())

    assert (manual.source, manual.external_id, manual.posted_at) == (None, None, None)


def test_duplicate_external_id_is_rejected_whatever_the_url(tmp_path: Path) -> None:
    storage = SQLiteStorage(tmp_path / "jobs.db")
    storage.add_job(make_job("https://a.example/1"), source="greenhouse", external_id="1001")

    with pytest.raises(DuplicateJobError, match="greenhouse job 1001"):
        storage.add_job(make_job("https://b.example/other"), source="greenhouse", external_id="1001")
    with pytest.raises(DuplicateJobError, match="greenhouse job 1001"):
        storage.add_job(make_job(None), source="greenhouse", external_id="1001")

    assert len(storage.list_jobs()) == 1


def test_same_id_from_another_source_is_not_a_duplicate(tmp_path: Path) -> None:
    storage = SQLiteStorage(tmp_path / "jobs.db")
    storage.add_job(make_job("https://a.example/1"), source="greenhouse", external_id="1001")

    storage.add_job(make_job("https://b.example/1"), source="lever", external_id="1001")

    assert len(storage.list_jobs()) == 2


def test_duplicate_url_is_still_rejected_for_discovered_jobs(tmp_path: Path) -> None:
    storage = SQLiteStorage(tmp_path / "jobs.db")
    storage.add_job(make_job("https://example.com/jobs/1"))  # added by hand

    with pytest.raises(DuplicateJobError, match="already saved"):
        storage.add_job(
            make_job("HTTPS://EXAMPLE.com/jobs/1/"), source="greenhouse", external_id="9"
        )

    assert len(storage.list_jobs()) == 1


def test_get_known_job_keys(tmp_path: Path) -> None:
    storage = SQLiteStorage(tmp_path / "jobs.db")
    storage.add_job(make_job("https://example.com/manual"))
    storage.add_job(make_job("https://example.com/gh"), source="greenhouse", external_id="1001")
    storage.add_job(make_job("https://example.com/lv"), source="lever", external_id="abc")
    storage.add_job(make_job(None))

    keys = storage.get_known_job_keys("greenhouse")

    assert keys.external_ids == {"1001"}  # only this source's ids
    assert keys.normalized_urls == {
        "https://example.com/manual", "https://example.com/gh", "https://example.com/lv",
    }  # every job's URL, manual ones included


def test_get_known_job_keys_on_an_empty_database(tmp_path: Path) -> None:
    keys = SQLiteStorage(tmp_path / "jobs.db").get_known_job_keys("greenhouse")

    assert keys.external_ids == set() and keys.normalized_urls == set()


def test_legacy_database_accepts_discovered_jobs_after_upgrade(legacy_db: Path) -> None:
    storage = SQLiteStorage(legacy_db)

    saved = storage.add_job(make_job("https://new.example/1"), source="greenhouse", external_id="5")

    assert saved.id == 3 and saved.source == "greenhouse"
    assert [job.source for job in storage.list_jobs()] == ["greenhouse", None, None]
