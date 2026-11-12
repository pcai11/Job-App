"""Tests for the discovery service.

Everything runs against a temporary SQLite database and a fake Greenhouse served by
httpx.MockTransport with synthetic data. No real network, real database, or private
config is used (tests/conftest.py enforces all three).
"""

import html
import json
from pathlib import Path

import httpx
import pytest

from src.discovery.filters import ReviewFlag
from src.discovery.service import DiscoveryService, DiscoverySummary
from src.models import (
    ApplicationStatus,
    JobCreate,
    JobPreferences,
    MatchResult,
    RecommendationCategory,
)
from fake_greenhouse import FakeGreenhouse, detail, entry
from src.storage import DuplicateJobError, KnownJobKeys, SQLiteStorage

PREFS = JobPreferences(
    job_titles=["Software Engineer", "Backend Software Engineer", "Platform Engineer"],
    minimum_salary=100_000,
)

@pytest.fixture
def storage(tmp_path: Path) -> SQLiteStorage:
    return SQLiteStorage(tmp_path / "jobs.db")


@pytest.fixture
def server() -> FakeGreenhouse:
    return FakeGreenhouse()


def service_for(server: FakeGreenhouse, storage: SQLiteStorage, prefs: JobPreferences = PREFS, **kwargs: object) -> DiscoveryService:
    return DiscoveryService(storage, prefs, server.client(), **kwargs)  # type: ignore[arg-type]


def manual_job(url: str | None = "https://example.com/manual/1", title: str = "Software Engineer") -> JobCreate:
    return JobCreate(company="Manual Co", title=title, url=url, description="Added by hand.")


# ------------------------------------------------------------------ success


def test_successful_discovery_saves_eligible_jobs(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    server.add_board("acme", [entry(1), entry(2, "Backend Software Engineer", "Remote - US")])

    summary = service_for(server, storage).run(["acme"])

    assert (summary.boards_attempted, summary.boards_succeeded) == (1, 1)
    assert (summary.jobs_listed, summary.details_fetched, summary.jobs_added) == (2, 2, 2)
    assert summary.errors == [] and summary.warnings == []
    saved = {job.external_id: job for job in storage.list_jobs()}
    job = saved["1"]
    assert job.status == ApplicationStatus.DISCOVERED
    assert (job.source, job.external_id) == ("greenhouse", "1")
    assert job.company == "Example Corp" and job.title == "Software Engineer"
    assert job.location == "Austin, TX"
    # Source URL and original posting time are preserved exactly.
    assert job.url == "https://boards.greenhouse.io/x/jobs/1?gh_jid=1"
    assert job.posted_at == "2026-10-01T13:30:00+00:00"
    assert job.salary_text == "$140,000 - $185,000 USD"
    assert job.description and "Build things." in job.description and "<" not in job.description
    assert [a.job_id for a in summary.added] == [saved["1"].id, saved["2"].id]


def test_saved_notes_record_provenance_and_do_not_assume_the_job_is_open(
    server: FakeGreenhouse, storage: SQLiteStorage
) -> None:
    server.add_board("acme", [entry(1)])

    service_for(server, storage).run(["acme"])

    notes = storage.list_jobs()[0].notes or ""
    assert "Discovered via Greenhouse (board: acme)." in notes
    assert "Originally posted 2026-10-01." in notes
    assert "Not verified as currently open" in notes
    assert "location unconfirmed" not in notes


def test_ambiguous_location_is_saved_flagged_and_noted(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    server.add_board("acme", [entry(1, location="Remote"), entry(2, location=None)])

    summary = service_for(server, storage).run(["acme"])

    assert summary.jobs_added == 2
    assert all(a.review_flags == (ReviewFlag.LOCATION_UNCONFIRMED,) for a in summary.added)
    notes = {job.external_id: job.notes or "" for job in storage.list_jobs()}
    assert "Review: location unconfirmed (Remote)" in notes["1"]
    assert "Review: location unconfirmed (none listed)" in notes["2"]


def test_missing_company_falls_back_to_the_board_token(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    raw = entry(1)
    del raw["company_name"]
    server.add_board("acme", [raw])

    service_for(server, storage).run(["acme"])

    assert storage.list_jobs()[0].company == "acme"


# ------------------------------------------------------------------ pre-filtering


def test_prefiltered_jobs_never_receive_a_detail_request(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    prefs = PREFS.model_copy(update={"excluded_companies": ["Blocked Inc"]})
    server.add_board(
        "acme",
        [
            entry(1),  # eligible
            entry(2, "Senior Software Engineer"),
            entry(3, "Software Engineering Intern"),
            entry(4, "Data Scientist"),
            entry(5, location="Berlin, Germany"),
            entry(6, company="Blocked, Inc."),
        ],
    )

    summary = service_for(server, storage, prefs).run(["acme"])

    assert summary.jobs_listed == 6 and summary.prefiltered_out == 5
    assert summary.prefilter_reasons == {
        "senior_title": 1, "internship": 1, "title_not_matching": 1,
        "non_us_location": 1, "excluded_company": 1,
    }  # fmt: skip
    assert server.detail_requests == ["/v1/boards/acme/jobs/1"]  # only the survivor
    assert summary.details_fetched == 1 and summary.jobs_added == 1


# ------------------------------------------------------------------ deduplication


def test_job_with_a_known_external_id_is_skipped_without_a_detail_request(
    server: FakeGreenhouse, storage: SQLiteStorage
) -> None:
    storage.add_job(manual_job("https://elsewhere.example/other"), source="greenhouse", external_id="1")
    server.add_board("acme", [entry(1), entry(2)])

    summary = service_for(server, storage).run(["acme"])

    assert summary.duplicates_skipped == 1 and summary.jobs_added == 1
    assert server.detail_requests == ["/v1/boards/acme/jobs/2"]
    assert sorted(job.external_id or "" for job in storage.list_jobs()) == ["1", "2"]


def test_job_with_a_known_url_is_skipped_without_a_detail_request(
    server: FakeGreenhouse, storage: SQLiteStorage
) -> None:
    # Saved by hand earlier; the URL differs only in case and a trailing slash.
    storage.add_job(manual_job("HTTPS://BOARDS.GREENHOUSE.IO/x/jobs/1/?gh_jid=1"))
    server.add_board("acme", [entry(1), entry(2)])

    summary = service_for(server, storage).run(["acme"])

    assert summary.duplicates_skipped == 1 and summary.jobs_added == 1
    assert server.detail_requests == ["/v1/boards/acme/jobs/2"]
    assert len(storage.list_jobs()) == 2
    # The hand-added job was not turned into a discovered one.
    assert [job.source for job in storage.list_jobs() if job.external_id is None] == [None]


def test_the_same_job_on_two_boards_is_saved_once(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    shared = entry(7)
    server.add_board("one", [shared])
    server.add_board("two", [shared])

    summary = service_for(server, storage).run(["one", "two"])

    assert summary.jobs_added == 1 and summary.duplicates_skipped == 1
    assert len(storage.list_jobs()) == 1
    assert len(server.detail_requests) == 1


def test_a_duplicate_that_appears_during_the_run_is_caught_by_the_database(
    server: FakeGreenhouse, storage: SQLiteStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The up-front check can miss a job saved by another process; the unique indexes catch it."""
    storage.add_job(manual_job("https://elsewhere.example/other"), source="greenhouse", external_id="1")
    server.add_board("acme", [entry(1)])
    monkeypatch.setattr(
        SQLiteStorage, "get_known_job_keys", lambda self, source: KnownJobKeys(set(), set())
    )  # the pre-check "misses" the existing row

    summary = service_for(server, storage).run(["acme"])

    assert summary.jobs_added == 0 and summary.duplicates_skipped == 1 and summary.errors == []
    assert len(storage.list_jobs()) == 1  # no second row was created
    with pytest.raises(DuplicateJobError):  # the storage layer itself refuses it too
        storage.add_job(manual_job(None), source="greenhouse", external_id="1")


# ------------------------------------------------------------------ salary


def test_salary_filtering_after_details(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    def pay(low: int, high: int) -> str:
        return f"<p>Pay range: ${low:,} - ${high:,} per year</p>"

    jobs = [entry(1), entry(2), entry(3), entry(4), entry(5)]
    server.add_board(
        "acme",
        jobs,
        {
            1: detail(jobs[0], pay(60_000, 80_000)),  # below the minimum -> dropped
            2: detail(jobs[1], pay(90_000, 120_000)),  # overlaps the minimum -> kept
            3: detail(jobs[2], pay(130_000, 160_000)),  # above -> kept
            4: detail(jobs[3], "<p>We offer competitive pay.</p>"),  # unknown -> kept
            5: detail(jobs[4], "<p>Role.</p>", pay_input_ranges=[
                {"min_cents": 5_000_000, "max_cents": 7_000_000, "currency_type": "USD", "title": "Annual Base Salary Range:"}
            ]),  # structured range below the minimum -> dropped
        },
    )

    summary = service_for(server, storage).run(["acme"])

    assert summary.details_fetched == 5
    assert summary.salary_filtered == 2 and summary.filtered_after_details == 0
    assert summary.jobs_added == 3
    assert sorted(job.external_id or "" for job in storage.list_jobs()) == ["2", "3", "4"]
    assert {job.external_id: job.salary_text for job in storage.list_jobs()}["4"] is None  # unknown stays unknown


def test_non_usd_salaries_are_not_filtered(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    job = entry(1)
    server.add_board("acme", [job], {1: detail(job, "<p>Salary: £40,000 - £50,000</p>")})

    summary = service_for(server, storage).run(["acme"])

    assert summary.salary_filtered == 0 and summary.jobs_added == 1


def test_details_can_change_the_location_verdict(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    """A vague listing location is kept; offices in the detail can clear it as US."""
    job = entry(1, location="Hybrid")
    server.add_board("acme", [job], {1: detail(job, offices=[{"name": "Austin"}])})

    summary = service_for(server, storage).run(["acme"])

    assert summary.jobs_added == 1 and summary.added[0].review_flags == ()


# ------------------------------------------------------------------ failures


def test_invalid_boards_are_reported_and_the_run_continues(
    server: FakeGreenhouse, storage: SQLiteStorage
) -> None:
    server.add_board("good", [entry(1)])
    server.broken_boards["broken"] = httpx.Response(200, text="<html>not json</html>")
    server.broken_boards["down"] = httpx.Response(503)
    server.broken_boards["slow"] = httpx.Response(429)

    summary = service_for(server, storage).run(
        ["missing-board", "bad token!", "broken", "down", "slow", "good", ""]
    )

    assert summary.boards_attempted == 7 and summary.boards_succeeded == 1
    assert summary.jobs_added == 1
    assert len(summary.errors) == 6
    joined = "\n".join(summary.errors)
    assert "Board 'missing-board' was not found" in joined
    assert "Invalid Greenhouse board token" in joined
    assert "Invalid JSON" in joined and "HTTP 503" in joined and "rate limiting" in joined


def test_individual_detail_failures_do_not_stop_the_board(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    server.add_board("acme", [entry(i) for i in range(1, 7)])
    request = httpx.Request("GET", "https://boards-api.greenhouse.io/")
    server.detail_errors["acme/1"] = httpx.ReadTimeout("slow", request=request)
    server.detail_errors["acme/2"] = httpx.Response(500)
    server.detail_errors["acme/3"] = httpx.Response(200, text="not json")
    server.detail_errors["acme/4"] = httpx.Response(200, json={"id": 4})  # no title: unusable
    del server.boards["acme"]["details"][5]  # a 404: the job disappeared after listing

    summary = service_for(server, storage).run(["acme"])

    assert summary.detail_failures == 5 and summary.details_fetched == 1
    assert summary.jobs_added == 1 and [j.external_id for j in storage.list_jobs()] == ["6"]
    assert len(summary.errors) == 5
    assert all(error.startswith("Job acme/") for error in summary.errors)


def test_multiple_boards_continue_after_errors_and_aggregate(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    server.add_board("first", [entry(1), entry(2, "Senior Software Engineer")])
    # "gone" is missing entirely (404); "second" has one failing and one good detail.
    server.add_board("second", [entry(10), entry(11)])
    server.detail_errors["second/10"] = httpx.Response(500)
    server.add_board("third", [entry(20, "Platform Engineer")])

    summary = service_for(server, storage).run(["first", "gone", "second", "third"])

    assert (summary.boards_attempted, summary.boards_succeeded) == (4, 3)
    assert summary.jobs_listed == 5 and summary.prefiltered_out == 1
    assert summary.details_fetched == 3 and summary.detail_failures == 1
    assert summary.jobs_added == 3
    assert len(summary.errors) == 2
    assert sorted(job.external_id or "" for job in storage.list_jobs()) == ["1", "11", "20"]


def test_malformed_listing_entries_are_counted_and_warned(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    server.add_board("acme", [entry(1), {"title": "no id"}, "junk"], details={1: detail(entry(1))})

    summary = service_for(server, storage).run(["acme"])

    assert summary.malformed_listings == 2 and summary.jobs_added == 1
    assert any("2 malformed listing entries" in w for w in summary.warnings)


def test_jobs_without_a_description_are_not_saved(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    job = entry(1)
    server.add_board("acme", [job], {1: {**job, "content": None}})

    summary = service_for(server, storage).run(["acme"])

    assert summary.skipped_no_description == 1 and summary.jobs_added == 0
    assert storage.list_jobs() == []
    assert any("no description" in w for w in summary.warnings)


def test_a_board_listed_twice_is_fetched_once(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    server.add_board("acme", [entry(1)])

    summary = service_for(server, storage).run(["acme", " ACME ", "acme"])

    assert summary.boards_attempted == 1 and len(server.list_requests) == 1
    assert len(summary.warnings) == 2


# ------------------------------------------------------------------ idempotence and safety


def test_repeated_runs_are_idempotent(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    server.add_board(
        "acme",
        [entry(1), entry(2, location="Remote"), entry(3, "Senior Software Engineer"), entry(4, location="Paris, France")],
    )
    service = service_for(server, storage)

    first = service.run(["acme"])
    after_first = [(j.id, j.external_id, j.notes, j.created_at) for j in storage.list_jobs()]
    server.requests.clear()
    second = service.run(["acme"])
    third = service_for(server, storage).run(["acme"])  # a fresh service object too

    assert first.jobs_added == 2
    for later in (second, third):
        assert later.jobs_added == 0 and later.details_fetched == 0 and later.errors == []
        assert later.duplicates_skipped == 2
    assert [(j.id, j.external_id, j.notes, j.created_at) for j in storage.list_jobs()] == after_first
    assert server.detail_requests == []  # nothing already saved is fetched again


def test_existing_manual_jobs_and_match_history_are_unaffected(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    manual = storage.add_job(manual_job("https://example.com/manual/1"))
    no_url = storage.add_job(manual_job(None, "Platform Engineer"))
    storage.update_status(manual.id, ApplicationStatus.APPLIED, "2026-01-15")
    result = MatchResult(
        job_id=manual.id, compatibility_score=7.5, recommendation=RecommendationCategory.MATCH,
        matching_skills=["Python"], relevant_experience=[], strengths=[], qualifications=[],
        missing_qualifications=[], potential_concerns=[], evidence=[], scoring_explanation="kept",
        model="m", scored_at="2026-01-12T09:00:00+00:00",
    )  # fmt: skip
    storage.save_match_result(result)
    before = [storage.get_job(manual.id), storage.get_job(no_url.id)]
    server.add_board("acme", [entry(1), entry(2)])

    service_for(server, storage).run(["acme"])

    assert [storage.get_job(manual.id), storage.get_job(no_url.id)] == before  # untouched
    assert storage.get_latest_match_result(manual.id) == result
    assert storage.list_match_results(manual.id) == [result]
    assert (before[0].source, before[0].external_id, before[0].posted_at) == (None, None, None)
    # Manual jobs still work after discovery has run.
    assert storage.add_job(manual_job("https://example.com/manual/2")).source is None
    storage.delete_job(no_url.id)
    assert sorted(job.source or "manual" for job in storage.list_jobs()) == [
        "greenhouse", "greenhouse", "manual", "manual",
    ]  # fmt: skip


def test_dry_run_fetches_and_reports_but_saves_nothing(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    server.add_board("acme", [entry(1), entry(2, location="Remote")])

    summary = service_for(server, storage).run(["acme"], dry_run=True)

    assert summary.dry_run and summary.jobs_added == 2 and summary.details_fetched == 2
    assert [a.job_id for a in summary.added] == [None, None]
    assert storage.list_jobs() == []
    # A later real run still finds and saves them.
    assert service_for(server, storage).run(["acme"]).jobs_added == 2


def test_dry_run_counts_the_same_job_on_two_boards_once(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    shared = entry(7)
    server.add_board("one", [shared])
    server.add_board("two", [shared])

    summary = service_for(server, storage).run(["one", "two"], dry_run=True)

    assert summary.jobs_added == 1 and summary.duplicates_skipped == 1


def test_requests_are_paced_when_a_delay_is_set(
    server: FakeGreenhouse, storage: SQLiteStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("src.discovery.service.time.sleep", sleeps.append)
    server.add_board("acme", [entry(1), entry(2)])

    service_for(server, storage, delay_seconds=0.25).run(["acme"])

    assert sleeps == [0.25] * len(server.requests) and len(server.requests) == 3  # list + 2 details


def test_no_pacing_by_default(server: FakeGreenhouse, storage: SQLiteStorage, monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("src.discovery.service.time.sleep", sleeps.append)
    server.add_board("acme", [entry(1)])

    service_for(server, storage).run(["acme"])

    assert sleeps == []


def test_an_empty_run_is_harmless(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    summary = service_for(server, storage).run([])

    assert summary == DiscoverySummary()
    assert server.requests == []


def test_the_summary_is_plain_data(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    import dataclasses

    server.add_board("acme", [entry(1)])

    summary = service_for(server, storage).run(["acme"])

    data = dataclasses.asdict(summary)  # what a later API/CLI layer will serialize
    assert data["jobs_added"] == 1
    assert json.dumps(data, default=str)


def test_the_same_id_with_different_urls_is_still_one_job(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    """In-run memory of Greenhouse ids works even when a company's boards use different URLs."""
    server.add_board("one", [entry(7, absolute_url="https://one.example/careers/7")])
    server.add_board("two", [entry(7, absolute_url="https://two.example/jobs/7")])

    summary = service_for(server, storage).run(["one", "two"])

    assert summary.jobs_added == 1 and summary.duplicates_skipped == 1
    assert len(server.detail_requests) == 1  # skipped before any detail request
    assert [job.url for job in storage.list_jobs()] == ["https://one.example/careers/7"]


def test_the_same_url_with_different_ids_is_still_one_job(server: FakeGreenhouse, storage: SQLiteStorage) -> None:
    """In-run memory of URLs works even when the ids differ."""
    server.add_board("one", [entry(7, absolute_url="https://shared.example/careers/role")])
    server.add_board("two", [entry(8, absolute_url="https://shared.example/careers/role/")])

    summary = service_for(server, storage).run(["one", "two"])

    assert summary.jobs_added == 1 and summary.duplicates_skipped == 1
    assert len(server.detail_requests) == 1
    assert [job.external_id for job in storage.list_jobs()] == ["7"]
