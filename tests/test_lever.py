"""Tests for the Lever integration: the Postings API client, its normalization, and discovery through the service.

Everything is mocked (httpx.MockTransport, synthetic postings, temp database): no real Lever call is ever made.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from fake_greenhouse import FakeGreenhouse, detail, entry
from fake_lever import FakeLever, posting
from src.discovery.filters import LocationVerdict, ReviewFlag
from src.discovery.lever import LeverClient, LeverError, LeverNotFoundError, parse_job
from src.discovery.runner import MissingDiscoveryConfigError, resolve_sites, run_discovery, run_discovery_sources
from src.discovery.service import DiscoveryService
from src.models import ApplicationStatus, DiscoveryConfig, JobCreate, JobPreferences, JobUpdate
from src.profile import ConfigurationError
from src.storage import SQLiteStorage

PREFS = JobPreferences(job_titles=["Software Engineer", "Backend Software Engineer"], minimum_salary=100_000)


@pytest.fixture
def server() -> FakeLever:
    return FakeLever()


@pytest.fixture
def storage(tmp_path: Path) -> SQLiteStorage:
    return SQLiteStorage(tmp_path / "jobs.db")


def run(server: FakeLever, storage: SQLiteStorage, sites: list[str], **kw: object):
    return DiscoveryService(storage, PREFS, server.client()).run(sites, **kw)  # type: ignore[arg-type]


# ----------------------------------------------------------------------------- the API client


def test_postings_are_fetched_and_normalized_from_the_public_api(server: FakeLever) -> None:
    server.add_site("acme", [posting(7, categories={"location": "Austin, TX", "allLocations": ["Austin, TX", "Remote, US"], "commitment": "Full-time"})])

    client = server.client()
    listing = client.list_jobs("acme")
    found = client.get_job("acme", "11111111-2222-3333-4444-000000000007")

    assert server.paths == ["/v0/postings/acme"]  # one request; get_job made none
    assert server.requests[0].url.params["mode"] == "json" and server.requests[0].headers["user-agent"].startswith("local-job-agent")
    assert [(j.external_id, j.title) for j in listing.jobs] == [("11111111-2222-3333-4444-000000000007", "Software Engineer")]
    assert (found.source, found.board_token, found.company) == ("lever", "acme", None)  # Lever does not name the company
    assert found.external_id == "11111111-2222-3333-4444-000000000007"
    assert found.url == "https://jobs.lever.co/acme/11111111-2222-3333-4444-000000000007"  # the posting's own address, preserved
    assert (found.location, found.offices) == ("Austin, TX", ("Remote, US",))
    assert (found.workplace_type, found.employment_type) == ("hybrid", "Full-time")
    assert found.posted_at == "2025-10-09T08:53:20+00:00"  # createdAt is milliseconds since the epoch
    assert "Build backend services" in found.description and "Requirements\n- Python\n- SQL" in found.description
    assert found.description.endswith("We are an equal opportunity employer.")


def test_a_posting_that_was_never_listed_cannot_be_fetched_and_costs_no_request(server: FakeLever) -> None:
    with pytest.raises(LeverError, match="not in the list"):
        server.client().get_job("acme", "x")

    assert server.requests == []


def test_an_empty_site_is_not_an_error(server: FakeLever) -> None:
    server.add_site("quiet", [])

    listing = server.client().list_jobs("quiet")

    assert listing.jobs == () and listing.skipped == 0


def test_pagination_reads_every_page_and_stops_on_a_short_one(server: FakeLever) -> None:
    server.add_site("big", [posting(n) for n in range(1, 6)])

    listing = server.client(page_size=2).list_jobs("big")

    assert len(listing.jobs) == 5 and server.skips == [0, 2, 4]
    assert [r.url.params["limit"] for r in server.requests] == ["2", "2", "2"]


def test_an_api_that_ignores_paging_is_read_once_without_looping_or_duplicates(server: FakeLever) -> None:
    server.add_site("big", [posting(n) for n in range(1, 4)])
    server.ignore_paging = True

    listing = server.client(page_size=2).list_jobs("big")

    assert len(listing.jobs) == 3 and len(server.requests) == 2  # the second page added nothing new


@pytest.mark.parametrize(
    ("response", "message", "not_found"),
    [
        (httpx.Response(404, json={"ok": False}), "Not found", True),
        (httpx.Response(429, headers={"Retry-After": "30"}), "rate limiting.*Retry after 30s", False),
        (httpx.Response(500), "Unexpected HTTP 500", False),
        (httpx.Response(200, content=b"<html>not json</html>"), "Invalid JSON", False),
        (httpx.Response(200, json={"ok": False, "error": "nope"}), "unexpected response", False),
        (httpx.Response(200, json="a string"), "unexpected response", False),
        (httpx.ReadTimeout("slow"), "timed out", False),
        (httpx.ConnectError("down"), "Network error", False),
    ],
)
def test_failures_become_a_clear_lever_error(server: FakeLever, response: httpx.Response | Exception, message: str, not_found: bool) -> None:
    server.fail["acme"] = response

    with pytest.raises(LeverError, match=message) as caught:
        server.client().list_jobs("acme")

    assert isinstance(caught.value, LeverNotFoundError) is not_found


@pytest.mark.parametrize("name", ["", "  ", "a b", "../x", "acme/jobs", "ac?me", "-acme"])
def test_an_invalid_site_name_is_refused_before_any_request(server: FakeLever, name: str) -> None:
    with pytest.raises(LeverError, match="Invalid Lever site name"):
        server.client().list_jobs(name)

    assert server.requests == []


def test_malformed_postings_are_skipped_and_counted(server: FakeLever) -> None:
    server.add_site("acme", [posting(1), "junk", {"id": "x"}, {"text": "No id"}, posting(2, text=""), {"id": 5, "text": "Numeric id"}, posting(3)])

    listing = server.client().list_jobs("acme")

    assert [j.title for j in listing.jobs] == ["Software Engineer", "Software Engineer"] and listing.skipped == 5


def test_missing_optional_fields_stay_unknown() -> None:
    job = parse_job("acme", {"id": "abc-123", "text": "Backend Software Engineer"})

    assert (job.location, job.offices, job.salary, job.salary_text, job.posted_at, job.url) == (None, (), None, None, None, None)
    assert (job.workplace_type, job.employment_type, job.description) == (None, None, None)
    assert job.location_verdict is LocationVerdict.AMBIGUOUS and job.review_flags == (ReviewFlag.LOCATION_UNCONFIRMED,)


@pytest.mark.parametrize(
    ("salary_range", "expected"),
    [
        ({"min": 120000, "max": 150000, "currency": "usd", "interval": "per-year-salary"}, (120000.0, 150000.0, "USD")),
        ({"min": 90000, "max": 110000, "currency": "USD"}, (90000.0, 110000.0, "USD")),  # no interval stated: taken as given
        ({"min": 60, "max": 80, "currency": "USD", "interval": "per-hour-wage"}, None),  # never converted into a guess
        ({"min": 5000, "max": 9000, "currency": "USD", "interval": "per-month-salary"}, None),
        ({"min": 150000, "max": 120000, "currency": "USD", "interval": "per-year-salary"}, None),  # reversed
        ({"min": 5, "max": 9, "currency": "USD", "interval": "per-year-salary"}, None),  # implausible
        ({"min": True, "max": "lots"}, None),
    ],
)
def test_only_an_explicit_annual_salary_range_is_used(salary_range: dict, expected: tuple | None) -> None:
    job = parse_job("acme", posting(salaryRange=salary_range, descriptionPlain="Pay: $200,000 - $300,000 per year"))

    got = (job.salary.minimum, job.salary.maximum, job.salary.currency) if job.salary else None
    assert got == expected
    assert job.salary_source == ("salaryRange" if expected else None)  # a stated range is never overridden by description text


def test_without_a_salary_range_an_explicit_range_in_the_text_is_used() -> None:
    job = parse_job("acme", posting())  # the description says "$120,000 - $150,000 USD per year"
    assert (job.salary.minimum, job.salary.maximum, job.salary_source) == (120000.0, 150000.0, "description")
    assert job.salary_text == "$120,000 - $150,000 USD"

    none = parse_job("acme", posting(descriptionPlain="Great team. Competitive pay."))
    assert none.salary is None and none.salary_text is None  # not fabricated


@pytest.mark.parametrize(
    ("categories", "location", "offices", "verdict"),
    [
        ({"location": "Austin, TX"}, "Austin, TX", (), LocationVerdict.US),
        ({"location": "Remote"}, "Remote", (), LocationVerdict.AMBIGUOUS),  # remote does not mean remote in the US
        ({"allLocations": ["Berlin, Germany", "Austin, TX"]}, "Berlin, Germany", ("Austin, TX",), LocationVerdict.US),
        ({"location": "Toronto, Canada"}, "Toronto, Canada", (), LocationVerdict.NON_US),
        ({}, None, (), LocationVerdict.AMBIGUOUS),
    ],
)
def test_locations_are_mapped_conservatively(categories: dict, location: str | None, offices: tuple, verdict: LocationVerdict) -> None:
    job = parse_job("acme", posting(categories=categories, workplaceType="remote"))

    assert (job.location, job.offices, job.location_verdict) == (location, offices, verdict)
    assert job.workplace_type == "remote"  # recorded as stated, never used to decide the location


@pytest.mark.parametrize(("stated", "expected"), [("remote", "remote"), ("On-Site", "onsite"), ("hybrid", "hybrid"), ("unspecified", None), ("", None), (7, None)])
def test_workplace_type_is_kept_only_when_stated(stated: object, expected: str | None) -> None:
    assert parse_job("acme", posting(workplaceType=stated)).workplace_type == expected


@pytest.mark.parametrize("created", [None, "yesterday", True, 1e30, float("nan"), -1e30])
def test_an_unusable_publication_date_stays_unknown(created: object) -> None:
    assert parse_job("acme", posting(createdAt=created)).posted_at is None


# ----------------------------------------------------------------------------- through the discovery service


def test_discovery_saves_lever_jobs_with_their_source_id_and_address(server: FakeLever, storage: SQLiteStorage) -> None:
    server.add_site("acme", [posting(1), posting(2, text="Backend Software Engineer", location="Remote, US")])

    summary = run(server, storage, ["acme"])

    assert (summary.boards_attempted, summary.boards_succeeded, summary.jobs_listed, summary.jobs_added) == (1, 1, 2, 2)
    assert summary.errors == [] and {a.source for a in summary.added} == {"lever"}
    saved = {job.title: job for job in storage.list_jobs()}
    job = saved["Software Engineer"]
    assert (job.source, job.company, job.status) == ("lever", "acme", ApplicationStatus.DISCOVERED)
    assert job.external_id == "11111111-2222-3333-4444-000000000001"
    assert job.url == "https://jobs.lever.co/acme/11111111-2222-3333-4444-000000000001"
    assert job.salary_text == "$120,000 - $150,000 USD" and job.location == "San Francisco, CA"
    assert "Discovered via Lever (site: acme)." in job.notes and "Workplace type listed: hybrid." in job.notes
    assert "Employment type listed: Full-time." in job.notes and "Not verified as currently open" in job.notes
    assert len(server.requests) == 1  # one request for the whole site: no per-job detail calls


def test_the_existing_filters_apply_unchanged(server: FakeLever, storage: SQLiteStorage) -> None:
    server.add_site("acme", [
        posting(1),
        posting(2, text="Software Engineering Intern"),
        posting(3, text="Staff Software Engineer"),
        posting(4, location="London, United Kingdom"),
        posting(5, descriptionPlain="Pay is $60,000 - $80,000 per year"),
        posting(6, descriptionPlain="Build things. Pay is competitive."),  # no salary stated: still reviewable
        posting(7, location="Remote"),  # ambiguous location: kept and flagged
    ])  # fmt: skip

    summary = run(server, storage, ["acme"])

    saved = {job.external_id[-1]: job for job in storage.list_jobs()}
    assert sorted(saved) == ["1", "6", "7"]
    assert summary.prefiltered_out == 3 and summary.salary_filtered == 1 and summary.jobs_added == 3
    assert saved["6"].salary_text is None
    assert "location unconfirmed" in saved["7"].notes
    assert [flag.value for a in summary.added if a.job_id == saved["7"].id for flag in a.review_flags] == ["location_unconfirmed"]


def test_repeated_discovery_adds_nothing_and_never_touches_what_the_user_changed(server: FakeLever, storage: SQLiteStorage) -> None:
    server.add_site("acme", [posting(1), posting(2)])
    run(server, storage, ["acme"])
    first = storage.list_jobs()[0]
    storage.update_status(first.id, ApplicationStatus.INTERVIEW, "2026-01-02")
    storage.update_job(first.id, JobUpdate(notes="my own notes", title="Renamed by me"))
    before = [j.model_dump() for j in storage.list_jobs()]
    server.sites["acme"][0]["text"] = "Software Engineer II"  # the posting changed upstream

    again = run(server, storage, ["acme"])

    assert (again.jobs_added, again.duplicates_skipped) == (0, 2)
    assert [j.model_dump() for j in storage.list_jobs()] == before  # status, date, notes, title: all exactly as the user left them


def test_a_job_already_saved_by_hand_with_the_same_address_is_skipped(server: FakeLever, storage: SQLiteStorage) -> None:
    storage.add_job(JobCreate(company="Acme", title="Software Engineer", description="mine", url="https://jobs.lever.co/acme/11111111-2222-3333-4444-000000000001/"))
    server.add_site("acme", [posting(1)])

    summary = run(server, storage, ["acme"])

    assert (summary.jobs_added, summary.duplicates_skipped) == (0, 1) and len(storage.list_jobs()) == 1


def test_different_companies_with_similar_postings_are_never_merged(server: FakeLever, storage: SQLiteStorage) -> None:
    server.add_site("acme", [posting(1)])
    server.add_site("globex", [posting(2, hostedUrl="https://jobs.lever.co/globex/zzz")])  # same title, location, description

    summary = run(server, storage, ["acme", "globex"])

    assert summary.jobs_added == 2 and sorted(j.company for j in storage.list_jobs()) == ["acme", "globex"]


def test_a_site_listed_twice_is_fetched_once_and_failures_do_not_stop_the_run(server: FakeLever, storage: SQLiteStorage) -> None:
    server.add_site("acme", [posting(1)])
    server.add_site("busy", [posting(3)])
    server.fail["busy"] = httpx.Response(429)

    summary = run(server, storage, ["acme", "missing", "ACME", "busy"])

    assert server.paths.count("/v0/postings/acme") == 1 and summary.jobs_added == 1
    assert "Site 'missing' was not found; check the site name." in summary.errors
    assert any("Site 'busy'" in e and "rate limiting" in e for e in summary.errors)
    assert any("listed more than once" in w for w in summary.warnings)
    assert (summary.boards_attempted, summary.boards_succeeded) == (3, 1)


def test_a_dry_run_saves_nothing_and_leaves_the_database_file_byte_identical(server: FakeLever, tmp_path: Path) -> None:
    database = tmp_path / "jobs.db"
    SQLiteStorage(database).add_job(JobCreate(company="Mine", title="Software Engineer", description="d", url="https://example.com/mine"))
    server.add_site("acme", [posting(1), posting(2)])
    before = hashlib.sha256(database.read_bytes()).hexdigest()

    summary = run_discovery(database, PREFS, ["acme"], server.client(), dry_run=True)

    assert (summary.dry_run, summary.jobs_added) == (True, 2) and [a.job_id for a in summary.added] == [None, None]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before and len(SQLiteStorage(database).list_jobs()) == 1


# ----------------------------------------------------------------------------- several sources


def test_running_both_sources_reports_each_and_keeps_greenhouse_jobs(tmp_path: Path) -> None:
    lever, greenhouse = FakeLever(), FakeGreenhouse()
    greenhouse.add_board("acme", [entry(1)])
    lever.add_site("globex", [posting(9)])
    database = tmp_path / "jobs.db"
    SQLiteStorage(database).add_job(JobCreate(company="Kept", title="Existing", description="d"))

    summary = run_discovery_sources(database, PREFS, [(greenhouse.client(), ["acme"]), (lever.client(), ["globex"])], dry_run=False)

    saved = SQLiteStorage(database).list_jobs()
    assert sorted(j.source or "manual" for j in saved) == ["greenhouse", "lever", "manual"]
    assert set(summary.per_source) == {"greenhouse", "lever"} and summary.jobs_added == 2
    assert [(n, p.jobs_listed, p.jobs_added) for n, p in sorted(summary.per_source.items())] == [("greenhouse", 1, 1), ("lever", 1, 1)]
    assert {a.source for a in summary.added} == {"greenhouse", "lever"}


@pytest.mark.parametrize("dry_run", [True, False])
def test_the_same_posting_found_by_both_sources_is_counted_once(tmp_path: Path, dry_run: bool) -> None:
    shared = "https://careers.example.com/jobs/42"
    lever, greenhouse = FakeLever(), FakeGreenhouse()
    greenhouse.add_board("acme", [entry(1, absolute_url=shared)])
    lever.add_site("acme", [posting(1, hostedUrl=shared)])

    summary = run_discovery_sources(tmp_path / "jobs.db", PREFS, [(greenhouse.client(), ["acme"]), (lever.client(), ["acme"])], dry_run=dry_run)

    assert summary.jobs_added == 1 and summary.duplicates_skipped == 1
    assert [p.jobs_added for _, p in sorted(summary.per_source.items())] == [1, 0]


# ----------------------------------------------------------------------------- configuration


def test_the_discovery_config_accepts_lever_sites_and_leaves_greenhouse_alone() -> None:
    config = DiscoveryConfig.model_validate({"greenhouse": {"boards": ["figma"]}, "lever": {"sites": ["acme", "globex-inc", "a.b_c"]}})

    assert config.greenhouse.boards == ["figma"] and config.lever.sites == ["acme", "globex-inc", "a.b_c"]
    assert DiscoveryConfig.model_validate({"greenhouse": {"boards": ["figma"]}}).lever.sites == []  # an old config still loads


@pytest.mark.parametrize("sites", [[""], ["a b"], ["https://jobs.lever.co/acme"], ["acme/"], ["-x"], "acme", [7]])
def test_malformed_lever_sites_are_rejected(sites: object) -> None:
    with pytest.raises(ValidationError):
        DiscoveryConfig.model_validate({"lever": {"sites": sites}})


def test_resolving_sites_from_an_option_or_the_config(tmp_path: Path) -> None:
    config = tmp_path / "discovery.json"

    assert resolve_sites(" acme ", config) == (["acme"], "--site")  # needs no config file
    with pytest.raises(ConfigurationError, match="not a valid Lever site name"):
        resolve_sites("bad name", config)
    with pytest.raises(MissingDiscoveryConfigError):
        resolve_sites(None, config)
    config.write_text(json.dumps({"greenhouse": {"boards": ["figma"]}}), encoding="utf-8")
    with pytest.raises(ConfigurationError, match="No Lever sites are listed"):
        resolve_sites(None, config)
    config.write_text(json.dumps({"lever": {"sites": ["acme", "globex"]}}), encoding="utf-8")
    assert resolve_sites(None, config) == (["acme", "globex"], str(config))
