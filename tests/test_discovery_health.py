"""Discovery reliability and source health: failure isolation, per-source / per-board reporting, sanitized errors,
health persistence (real runs only), and the safeguard that absence from a response never changes a saved job.

Everything is mocked (httpx.MockTransport fakes, temp databases): no live provider is ever called.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from pathlib import Path

import httpx
import pytest

from fake_ashby import FakeAshby
from fake_ashby import posting as ashby_posting
from fake_greenhouse import FakeGreenhouse, detail, entry
from fake_lever import FakeLever, posting
from src.discovery.health import CAPABILITIES, SOURCES, build_health, sanitize_message, status_for, overall_status
from src.discovery.models import BoardListing, SourceError
from src.discovery.runner import run_discovery, run_discovery_sources
from src.models import ApplicationStatus, DiscoveryConfig, JobCreate, JobPreferences, JobUpdate
from src.storage import SQLiteStorage

PREFS = JobPreferences(job_titles=["Software Engineer", "Backend Software Engineer"], minimum_salary=100_000)
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")


class CrashingClient:
    """A source whose code breaks in a way nobody planned for (not a SourceError)."""

    source, label, unit, token_name = "lever", "Lever", "site", "site name"

    def __init__(self, message: str = "boom") -> None:
        self.message = message

    def list_jobs(self, board_token: str) -> BoardListing:
        raise RuntimeError(self.message)

    def get_job(self, board_token: str, job_id: int | str):  # pragma: no cover - never reached
        raise SourceError("unreachable")


@pytest.fixture
def database(tmp_path: Path) -> Path:
    return tmp_path / "jobs.db"


@pytest.fixture(autouse=True)
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.discovery.service.time.sleep", lambda _: None)


def three(greenhouse: FakeGreenhouse | None = None, lever: FakeLever | None = None, ashby: FakeAshby | None = None):
    greenhouse, lever, ashby = greenhouse or FakeGreenhouse(), lever or FakeLever(), ashby or FakeAshby()
    return greenhouse, lever, ashby, [(greenhouse.client(), ["gh"]), (lever.client(), ["lv"]), (ashby.client(), ["ab"])]


def health(database: Path) -> dict[tuple[str, str], object]:
    return {(r.source, r.board): r for r in SQLiteStorage(database).list_discovery_health()}


# ----------------------------------------------------------------------------- failure isolation


def test_a_source_that_breaks_unexpectedly_does_not_stop_the_others(database: Path, caplog: pytest.LogCaptureFixture) -> None:
    greenhouse, _, ashby = FakeGreenhouse(), None, FakeAshby()
    greenhouse.add_board("gh", [entry(1)])
    ashby.add_board("ab", [ashby_posting("a", board="ab")])
    secret_path = "C:\\Users\\phill\\secret\\profile.json"

    with caplog.at_level(logging.WARNING):
        summary = run_discovery_sources(
            database, PREFS, [(greenhouse.client(), ["gh"]), (CrashingClient(f"cannot read {secret_path} token=abc123"), ["lv"]), (ashby.client(), ["ab"])], dry_run=False
        )

    assert {n: p.status for n, p in summary.per_source.items()} == {"greenhouse": "success", "lever": "failed", "ashby": "success"}
    assert summary.status == "partial_success" and summary.jobs_added == 2
    assert sorted(j.source for j in SQLiteStorage(database).list_jobs()) == ["ashby", "greenhouse"]  # the others' results are kept
    message = summary.per_source["lever"].error_summary
    assert message.startswith("Lever failed unexpectedly (RuntimeError)") and summary.errors == [message]
    for private in (secret_path, "abc123", "Traceback", "secret"):
        assert private not in message and private not in caplog.text  # sanitized for responses and for the log
    assert "lever failed" in caplog.text  # ... but not silent: it is recorded
    assert summary.per_board == [b for b in summary.per_board if b.source != "lever"]  # a crash has no per-board result to trust


def test_a_single_source_that_breaks_unexpectedly_still_raises_a_clear_error(database: Path) -> None:
    with pytest.raises(RuntimeError, match="boom"):
        run_discovery(database, PREFS, ["lv"], CrashingClient(), dry_run=False)


def test_one_board_failing_leaves_the_other_boards_and_marks_the_source_partial(database: Path) -> None:
    lever = FakeLever()
    lever.add_site("good", [posting(1), posting(2)])
    lever.fail["busy"] = httpx.Response(429, headers={"Retry-After": "9"})

    summary = run_discovery(database, PREFS, ["good", "missing", "busy"], lever.client(), dry_run=False)

    assert [(b.board, b.status) for b in summary.per_board] == [("good", "success"), ("missing", "failed"), ("busy", "failed")]
    assert summary.per_board[0].added == 2 and summary.per_board[1].error_summary == "Site 'missing' was not found; check the site name."
    assert "rate limiting" in summary.per_board[2].error_summary
    breakdown = summary.per_source["lever"]
    assert (breakdown.status, breakdown.boards_attempted, breakdown.boards_succeeded, breakdown.jobs_added) == ("partial_success", 3, 1, 2)
    assert len(SQLiteStorage(database).list_jobs()) == 2


def test_every_source_failing_is_a_failed_run_with_each_reason(database: Path) -> None:
    greenhouse, lever, ashby, plans = three()
    greenhouse.broken_boards["gh"] = httpx.Response(500)
    lever.fail["lv"] = httpx.ConnectError("down")
    ashby.fail["ab"] = httpx.ReadTimeout("slow")

    summary = run_discovery_sources(database, PREFS, [(greenhouse.client(), ["gh"]), (lever.client(), ["lv"]), (ashby.client(), ["ab"])], dry_run=False)

    assert summary.status == "failed" and {p.status for p in summary.per_source.values()} == {"failed"}
    assert summary.jobs_added == 0 and len(summary.errors) == 3 and all(p.error_summary for p in summary.per_source.values())
    assert [h.last_status for h in SQLiteStorage(database).list_discovery_health() if h.board == ""] == ["failed"] * 3


def test_a_source_that_returns_zero_jobs_succeeded_and_is_not_a_failure(database: Path) -> None:
    lever = FakeLever()
    lever.add_site("quiet", [])

    summary = run_discovery(database, PREFS, ["quiet"], lever.client(), dry_run=False)

    breakdown = summary.per_source["lever"]
    assert (breakdown.status, breakdown.retrieved, breakdown.valid, breakdown.errors) == ("success", 0, 0, 0)
    assert summary.status == "success" and summary.per_board[0].status == "success"
    assert health(database)[("lever", "quiet")].last_retrieved == 0  # "returned nothing" is recorded as zero, not as unknown


def test_a_job_that_could_not_be_read_makes_the_board_partial_not_successful(database: Path) -> None:
    greenhouse = FakeGreenhouse()
    greenhouse.add_board("gh", [entry(1), entry(2)], details={1: detail(entry(1))})  # job 2 has no detail: its request fails

    summary = run_discovery(database, PREFS, ["gh"], greenhouse.client(), dry_run=False)

    board = summary.per_board[0]
    assert board.status == "partial_success" and board.added == 1 and "could not be read" in board.error_summary
    assert summary.per_source["greenhouse"].status == "partial_success" and summary.status == "partial_success"


def test_sources_that_are_not_configured_are_skipped_not_failed(database: Path) -> None:
    lever = FakeLever()
    lever.add_site("lv", [posting(1)])

    summary = run_discovery_sources(database, PREFS, [(lever.client(), ["lv"])], dry_run=True, not_configured=["greenhouse", "ashby"])

    assert summary.per_source["greenhouse"].status == "skipped" and summary.per_source["greenhouse"].configured is False
    assert summary.per_source["lever"].status == "success" and summary.status == "success"  # skipped sources do not count against a run


# ----------------------------------------------------------------------------- accurate counts and times


def test_counts_add_up_per_source_and_per_board(database: Path) -> None:
    lever = FakeLever()
    lever.add_site("acme", [posting(1), posting(2, text="Software Engineering Intern"), posting(3, descriptionPlain="Pay is $60,000 - $80,000 per year"),
                            "junk", {"id": "x"}, posting(6)])  # fmt: skip
    SQLiteStorage(database).add_job(JobCreate(company="Mine", title="Software Engineer", description="d", url="https://jobs.lever.co/acme/11111111-2222-3333-4444-000000000006"))

    summary = run_discovery(database, PREFS, ["acme"], lever.client(), dry_run=False)

    board = summary.per_board[0]
    assert (board.retrieved, board.valid, board.malformed) == (6, 4, 2)  # retrieved = valid + malformed
    assert (board.filtered_out, board.added, board.deduplicated) == (2, 1, 1)
    breakdown = summary.per_source["lever"]
    assert (breakdown.retrieved, breakdown.valid, breakdown.malformed, breakdown.filtered_out, breakdown.jobs_added, breakdown.duplicates_skipped) == (6, 4, 2, 2, 1, 1)
    assert breakdown.status == "success"  # malformed entries are dropped and counted, not a failed run


def test_runs_carry_timestamps_and_the_dry_run_flag(database: Path) -> None:
    lever = FakeLever()
    lever.add_site("acme", [posting(1)])

    summary = run_discovery(database, PREFS, ["acme"], lever.client(), dry_run=True)

    assert summary.dry_run is True and ISO.match(summary.started_at) and ISO.match(summary.finished_at)
    assert summary.started_at <= summary.per_source["lever"].started_at <= summary.per_source["lever"].finished_at <= summary.finished_at
    assert ISO.match(summary.per_board[0].started_at) and summary.per_board[0].finished_at >= summary.per_board[0].started_at


# ----------------------------------------------------------------------------- health persistence


def test_a_real_run_records_each_source_and_board_and_keeps_the_last_success(database: Path) -> None:
    lever = FakeLever()
    lever.add_site("acme", [posting(1), posting(2)])
    lever.add_site("other", [posting(5, hostedUrl="https://jobs.lever.co/other/5")])

    run_discovery(database, PREFS, ["acme", "other"], lever.client(), dry_run=False)
    first = health(database)
    assert {k for k in first} == {("lever", ""), ("lever", "acme"), ("lever", "other")}
    whole = first[("lever", "")]
    assert (whole.last_status, whole.last_retrieved, whole.last_error) == ("success", 3, None)
    assert ISO.match(whole.last_attempt_at) and whole.last_success_at == whole.last_attempt_at

    lever.fail["acme"] = httpx.Response(500)  # a later run: one board fails
    run_discovery(database, PREFS, ["acme", "other"], lever.client(), dry_run=False)
    second = health(database)
    assert second[("lever", "")].last_status == "partial_success" and second[("lever", "")].last_success_at == whole.last_success_at
    acme = second[("lever", "acme")]
    assert (acme.last_status, acme.last_retrieved) == ("failed", None) and "HTTP 500" in acme.last_error
    assert acme.last_success_at == first[("lever", "acme")].last_success_at  # the last good run is not forgotten
    assert second[("lever", "other")].last_status == "success"


def test_a_partial_run_is_not_recorded_as_a_successful_one(database: Path) -> None:
    lever = FakeLever()
    lever.add_site("good", [posting(1)])

    run_discovery(database, PREFS, ["good", "missing"], lever.client(), dry_run=False)

    whole = health(database)[("lever", "")]
    assert whole.last_status == "partial_success" and whole.last_success_at is None
    assert health(database)[("lever", "good")].last_success_at is not None


def test_a_dry_run_records_no_health_and_leaves_the_database_file_byte_identical(database: Path) -> None:
    SQLiteStorage(database).add_job(JobCreate(company="Mine", title="Software Engineer", description="d", url="https://example.com/mine"))
    lever = FakeLever()
    lever.add_site("acme", [posting(1)])
    before = hashlib.sha256(database.read_bytes()).hexdigest()

    summary = run_discovery(database, PREFS, ["acme"], lever.client(), dry_run=True)

    assert summary.jobs_added == 1 and summary.per_source["lever"].status == "success"  # reported in the response ...
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before  # ... but nothing is written, health included
    assert SQLiteStorage(database).list_discovery_health() == []


def test_an_existing_database_without_the_health_table_keeps_working(database: Path) -> None:
    connection = sqlite3.connect(database)
    connection.executescript(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT NOT NULL, title TEXT NOT NULL, url TEXT,"
        " normalized_url TEXT, location TEXT, salary_text TEXT, description TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'DISCOVERED',"
        " application_date TEXT, notes TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);"
    )
    connection.execute(
        "INSERT INTO jobs (company, title, description, status, notes, created_at, updated_at)"
        " VALUES ('Old Co', 'Old job', 'd', 'APPLIED', 'kept', 'then', 'then')"
    )
    connection.commit()
    connection.close()
    lever = FakeLever()
    lever.add_site("acme", [posting(1)])

    summary = run_discovery(database, PREFS, ["acme"], lever.client(), dry_run=False)

    assert summary.jobs_added == 1
    old = sqlite3.connect(database).execute("SELECT company, title, status, notes, created_at, updated_at FROM jobs WHERE title = 'Old job'").fetchone()
    assert old == ("Old Co", "Old job", "APPLIED", "kept", "then", "then")  # the existing row is exactly as it was
    assert sqlite3.connect(database).execute("SELECT count(*) FROM discovery_source_health").fetchone()[0] == 2


def test_health_never_stores_job_data_or_private_text(database: Path) -> None:
    lever = FakeLever()
    lever.add_site("acme", [posting(1, descriptionPlain="PRIVATE-DESCRIPTION-TEXT $120,000 - $150,000 per year")])
    lever.fail["broken"] = httpx.Response(500)

    run_discovery(database, PREFS, ["acme", "broken"], lever.client(), dry_run=False)

    dump = "".join(str(row) for row in sqlite3.connect(database).execute("SELECT * FROM discovery_source_health"))
    assert "PRIVATE-DESCRIPTION" not in dump and "Software Engineer" not in dump and "C:\\" not in dump


def test_build_health_lists_only_configured_boards_and_marks_what_was_never_run() -> None:
    config = DiscoveryConfig.model_validate({"greenhouse": {"boards": ["gh"]}, "ashby": {"boards": ["ab", "ab2"]}})

    result = {h.source: h for h in build_health(config, [])}

    assert list(result) == list(SOURCES)
    assert (result["greenhouse"].configured, result["lever"].configured, result["ashby"].configured) == (True, False, True)
    assert [b.board for b in result["ashby"].boards] == ["ab", "ab2"] and result["ashby"].last_attempt_at is None and result["ashby"].boards[0].last_status is None
    assert build_health(None, [])[0].configured is False


# ----------------------------------------------------------------------------- sanitizing


@pytest.mark.parametrize(
    ("raw", "must_not_contain", "must_contain"),
    [
        ("Cannot read C:\\Users\\phill\\config\\profile.json", ["C:\\", "phill", "profile.json"], "<path>"),
        ("failed at D:/data/jobs.db now", ["D:/", "jobs.db"], "<path>"),
        ("open /home/bob/.env failed", ["/home/bob"], "<path>"),
        ("denied for /Users/alex/Documents/resume.pdf", ["alex", "resume.pdf"], "<path>"),
        ("401 with api_key=sk-live-123456789 sent", ["sk-live", "123456789"], "<redacted>"),
        ("Authorization: Bearer abc.DEF-123 rejected", ["abc.DEF"], "<redacted>"),
        ("token: s3cr3t-value", ["s3cr3t"], "<redacted>"),
        ("Traceback (most recent call last):\n  File \"/home/x/a.py\", line 1", ["Traceback", "a.py", "/home"], ""),
        ("first line\nsecond line with detail", ["second line"], "first line"),
    ],
)
def test_messages_never_leak_paths_secrets_or_traces(raw: str, must_not_contain: list[str], must_contain: str) -> None:
    clean = sanitize_message(raw)

    assert all(bad not in clean for bad in must_not_contain) and must_contain in clean and "\n" not in clean


def test_public_addresses_and_normal_messages_are_left_alone_and_long_ones_are_capped() -> None:
    normal = "Not found (HTTP 404): https://api.lever.co/v0/postings/acme"

    assert sanitize_message(normal) == normal
    assert sanitize_message("Site 'x' was not found; check the site name.") == "Site 'x' was not found; check the site name."
    assert len(sanitize_message("x" * 1000)) == 300


@pytest.mark.parametrize(
    ("attempted", "succeeded", "partial", "expected"),
    [(0, 0, False, "skipped"), (3, 0, True, "failed"), (3, 2, False, "partial_success"), (3, 3, True, "partial_success"), (3, 3, False, "success"), (1, 1, False, "success")],
)
def test_status_rules(attempted: int, succeeded: int, partial: bool, expected: str) -> None:
    assert status_for(attempted, succeeded, partial) == expected


def test_overall_status_ignores_skipped_sources() -> None:
    assert overall_status(["success", "skipped"]) == "success" and overall_status(["skipped"]) == "skipped"
    assert overall_status(["failed", "skipped"]) == "failed" and overall_status(["success", "failed"]) == "partial_success"
    assert overall_status(["success", "partial_success"]) == "partial_success"


# ----------------------------------------------------------------------------- stale and closed postings


def test_no_provider_claims_to_expose_closed_postings() -> None:
    """Checked against each provider's documentation: a closed posting only ever disappears, so closure is never inferred."""
    assert set(CAPABILITIES) == set(SOURCES)
    assert all(caps.closed.startswith("not exposed") for caps in CAPABILITIES.values())


@pytest.mark.parametrize("later", ["absent", "empty", "board_down", "partial"])
def test_absence_from_a_response_never_changes_a_saved_job(database: Path, later: str) -> None:
    lever = FakeLever()
    lever.add_site("acme", [posting(1), posting(2)])
    run_discovery(database, PREFS, ["acme"], lever.client(), dry_run=False)
    storage = SQLiteStorage(database)
    manual = storage.add_job(JobCreate(company="Mine", title="Hand added", description="d", url="https://example.com/manual"))
    first = storage.list_jobs()[0]
    storage.update_status(first.id, ApplicationStatus.INTERVIEW, "2026-01-02")
    storage.update_job(first.id, JobUpdate(notes="my notes"))
    before = [j.model_dump() for j in storage.list_jobs()]

    if later == "absent":
        lever.sites["acme"] = [lever.sites["acme"][1]]  # one posting left the list
    elif later == "empty":
        lever.sites["acme"] = []
    elif later == "board_down":
        lever.fail["acme"] = httpx.Response(500)
    else:
        lever.sites["acme"] = ["junk", lever.sites["acme"][1]]
    summary = run_discovery(database, PREFS, ["acme"], lever.client(), dry_run=False)

    after = [j.model_dump() for j in SQLiteStorage(database).list_jobs()]
    assert after == before and manual.id in {j["id"] for j in after}  # nothing deleted, closed, withdrawn or rewritten
    assert all(j["status"] != "WITHDRAWN" for j in after) and summary.jobs_added == 0


def test_a_failed_or_partial_run_is_never_treated_as_a_complete_listing(database: Path) -> None:
    lever = FakeLever()
    lever.add_site("acme", [posting(1)])
    run_discovery(database, PREFS, ["acme"], lever.client(), dry_run=False)
    lever.fail["acme"] = httpx.Response(429)

    summary = run_discovery(database, PREFS, ["acme"], lever.client(), dry_run=False)

    assert summary.per_source["lever"].status == "failed" and summary.jobs_listed == 0
    assert health(database)[("lever", "acme")].last_success_at is not None  # the earlier good run is still the "last successful" one
    assert [j.status for j in SQLiteStorage(database).list_jobs()] == [ApplicationStatus.DISCOVERED]
