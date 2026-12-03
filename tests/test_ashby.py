"""Tests for the Ashby integration: the public job-posting client, its normalization, and discovery through the service.

Everything is mocked (httpx.MockTransport, synthetic postings, temp database): no real Ashby call is ever made.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from fake_ashby import FakeAshby, compensation, posting, salary_component
from fake_greenhouse import FakeGreenhouse, entry
from fake_lever import FakeLever
from fake_lever import posting as lever_posting
from src.discovery.ashby import AshbyClient, AshbyError, AshbyNotFoundError, parse_job
from src.discovery.filters import LocationVerdict, ReviewFlag
from src.discovery.runner import MissingDiscoveryConfigError, resolve_ashby_boards, run_discovery, run_discovery_sources
from src.discovery.service import DiscoveryService
from src.models import ApplicationStatus, DiscoveryConfig, JobCreate, JobPreferences, JobUpdate
from src.profile import ConfigurationError
from src.storage import SQLiteStorage

PREFS = JobPreferences(job_titles=["Software Engineer", "Backend Software Engineer"], minimum_salary=100_000)


@pytest.fixture
def server() -> FakeAshby:
    return FakeAshby()


@pytest.fixture
def storage(tmp_path: Path) -> SQLiteStorage:
    return SQLiteStorage(tmp_path / "jobs.db")


def run(server: FakeAshby, storage: SQLiteStorage, boards: list[str], **kw: object):
    return DiscoveryService(storage, PREFS, server.client()).run(boards, **kw)  # type: ignore[arg-type]


# ----------------------------------------------------------------------------- the API client


def test_a_board_is_one_documented_request_and_postings_are_normalized(server: FakeAshby) -> None:
    server.add_board("acme", [posting("backend-1", secondaryLocations=[{"location": "San Francisco, CA", "address": {}}, {"location": "Houston, TX"}])])
    client = server.client()

    listing = client.list_jobs("acme")
    job = client.get_job("acme", "acme/backend-1")

    request = server.requests[0]
    assert len(server.requests) == 1 and request.method == "GET"  # no pagination, and get_job made no request
    assert request.url.path == "/posting-api/job-board/acme" and request.url.params["includeCompensation"] == "true"
    assert request.headers["user-agent"].startswith("local-job-agent") and "authorization" not in request.headers
    assert [(j.external_id, j.title) for j in listing.jobs] == [("acme/backend-1", "Software Engineer")]
    assert (job.source, job.board_token, job.company) == ("ashby", "acme", None)  # Ashby does not name the company
    assert job.url == "https://jobs.ashbyhq.com/acme/backend-1"  # the posting's own address, preserved
    assert (job.location, job.offices) == ("Houston, TX", ("San Francisco, CA",))
    assert (job.workplace_type, job.employment_type) == ("hybrid", "Full-time")
    assert job.posted_at == "2026-10-01T09:30:00+00:00"
    assert "Build backend services" in job.description


def test_a_derived_id_carries_the_board_so_two_companies_can_never_collide(server: FakeAshby) -> None:
    server.add_board("acme", [posting("same-slug", board="acme")])
    server.add_board("globex", [posting("same-slug", board="globex")])

    assert [server.client().list_jobs(b).jobs[0].external_id for b in ("acme", "globex")] == ["acme/same-slug", "globex/same-slug"]


def test_the_stable_id_is_an_id_field_when_present_else_the_postings_own_address(server: FakeAshby) -> None:
    server.add_board("acme", [
        posting("slug-a"),
        posting("slug-b", id="uuid-0001"),
        posting("slug-c", jobUrl="https://jobs.ashbyhq.com/acme/slug-c/"),  # a trailing slash is the same posting
    ])  # fmt: skip

    ids = [j.external_id for j in server.client().list_jobs("acme").jobs]
    again = [j.external_id for j in server.client().list_jobs("acme").jobs]

    assert ids == ["acme/slug-a", "uuid-0001", "acme/slug-c"] and again == ids


def test_an_empty_board_is_not_an_error(server: FakeAshby) -> None:
    server.add_board("quiet", [])

    listing = server.client().list_jobs("quiet")

    assert listing.jobs == () and listing.skipped == 0


@pytest.mark.parametrize(
    ("response", "message", "not_found"),
    [
        (httpx.Response(404, json={"success": False}), "Not found", True),
        (httpx.Response(429, headers={"Retry-After": "30"}), "rate limiting.*Retry after 30s", False),
        (httpx.Response(500), "Unexpected HTTP 500", False),
        (httpx.Response(200, content=b"<html>not json</html>"), "Invalid JSON", False),
        (httpx.Response(200, json=[{"title": "a list is not what is documented"}]), "unexpected response", False),
        (httpx.Response(200, json={"apiVersion": "1"}), "unexpected response", False),
        (httpx.Response(200, json={"jobs": "none"}), "unexpected response", False),
        (httpx.ReadTimeout("slow"), "timed out", False),
        (httpx.ConnectError("down"), "Network error", False),
    ],
)
def test_failures_become_a_clear_ashby_error(server: FakeAshby, response: httpx.Response | Exception, message: str, not_found: bool) -> None:
    server.fail["acme"] = response

    with pytest.raises(AshbyError, match=message) as caught:
        server.client().list_jobs("acme")

    assert isinstance(caught.value, AshbyNotFoundError) is not_found


@pytest.mark.parametrize("name", ["", "  ", "a b", "../x", "acme/jobs", "ac?me", "-acme"])
def test_an_invalid_board_name_is_refused_before_any_request(server: FakeAshby, name: str) -> None:
    with pytest.raises(AshbyError, match="Invalid Ashby board name"):
        server.client().list_jobs(name)

    assert server.requests == []


def test_a_posting_that_was_never_listed_cannot_be_fetched_and_costs_no_request(server: FakeAshby) -> None:
    with pytest.raises(AshbyError, match="not in the list"):
        server.client().get_job("acme", "x")

    assert server.requests == []


def test_malformed_postings_are_skipped_and_counted_without_losing_the_valid_ones(server: FakeAshby) -> None:
    server.add_board("acme", [posting("a"), "junk", {"jobUrl": "https://jobs.ashbyhq.com/acme/x"}, {"title": "No url or id"},
                              posting("c", title=""), {"id": 5, "title": "Numeric id", "jobUrl": "ftp://x"}, posting("b")])  # fmt: skip

    listing = server.client().list_jobs("acme")

    assert [j.external_id for j in listing.jobs] == ["acme/a", "acme/b"] and listing.skipped == 5


def test_unlisted_postings_and_repeated_ids_are_not_published_jobs(server: FakeAshby) -> None:
    server.add_board("acme", [posting("a"), posting("hidden", isListed=False), posting("a"), posting("c")])

    listing = server.client().list_jobs("acme")

    assert [j.external_id for j in listing.jobs] == ["acme/a", "acme/c"] and listing.skipped == 0


def test_missing_optional_fields_stay_unknown() -> None:
    job = parse_job("acme", {"title": "Backend Software Engineer", "jobUrl": "https://jobs.ashbyhq.com/acme/abc"})

    assert (job.location, job.offices, job.salary, job.salary_text, job.posted_at) == (None, (), None, None, None)
    assert (job.workplace_type, job.employment_type, job.description) == (None, None, None)
    assert job.location_verdict is LocationVerdict.AMBIGUOUS and job.review_flags == (ReviewFlag.LOCATION_UNCONFIRMED,)


@pytest.mark.parametrize(
    ("comp", "expected"),
    [
        (compensation(salary_component()), (120000.0, 150000.0, "USD")),
        (compensation(salary_component(90000, 110000, "eur")), (90000.0, 110000.0, "EUR")),
        (compensation(salary_component(100000, None)), (100000.0, None, "USD")),
        (compensation(salary_component(), salary_component(130000, 170000)), (120000.0, 170000.0, "USD")),  # tiers combine
        (compensation(salary_component(90000, 99000, "GBP"), salary_component(120000, 150000)), (120000.0, 150000.0, "USD")),  # USD wins
        (compensation(salary_component(kind="EquityPercentage", low=0.1, high=0.5)), None),
        (compensation(salary_component(kind="Bonus")), None),
        (compensation(salary_component(60, 80, interval="1 HOUR")), None),  # never converted into a guess
        (compensation(salary_component(interval="NONE")), None),  # no stated interval
        (compensation(salary_component(currency=None)), None),  # no currency
        (compensation(salary_component(150000, 120000)), None),  # reversed
        (compensation(salary_component(5, 9)), None),  # implausible
        (compensation(), None),
        ({"compensationTiers": [{"components": [salary_component()]}]}, (120000.0, 150000.0, "USD")),  # tiers when no summary components
    ],
)
def test_only_an_explicit_annual_salary_component_is_used(comp: dict, expected: tuple | None) -> None:
    job = parse_job("acme", posting(compensation=comp, descriptionPlain="Pay: $200,000 - $300,000 per year"))

    got = (job.salary.minimum, job.salary.maximum, job.salary.currency) if job.salary else None
    assert got == expected
    assert job.salary_source == ("compensation" if expected else None)  # a stated compensation block is never overridden by text


def test_without_a_compensation_block_an_explicit_range_in_the_text_is_used() -> None:
    job = parse_job("acme", posting())  # the description says "$120,000 - $150,000 USD per year"
    assert (job.salary.minimum, job.salary.maximum, job.salary_source) == (120000.0, 150000.0, "description")

    none = parse_job("acme", posting(descriptionPlain="Great team. Competitive pay."))
    assert none.salary is None and none.salary_text is None  # not fabricated


def test_a_top_level_compensation_block_is_not_attributed_to_a_posting(server: FakeAshby) -> None:
    server.boards["acme"] = {"apiVersion": "1", "jobs": [posting(descriptionPlain="No pay stated.")], "compensation": compensation(salary_component())}

    job = (lambda c: (c.list_jobs("acme"), c.get_job("acme", "acme/backend-1"))[1])(server.client())

    assert job.salary is None


@pytest.mark.parametrize(
    ("fields", "location", "offices", "verdict"),
    [
        ({"location": "Austin, TX"}, "Austin, TX", (), LocationVerdict.US),
        ({"location": "Remote"}, "Remote", (), LocationVerdict.AMBIGUOUS),  # remote does not mean remote in the US
        ({"location": "Toronto, Canada"}, "Toronto, Canada", (), LocationVerdict.NON_US),
        ({"location": "Berlin, Germany", "secondaryLocations": [{"location": "Austin, TX"}]}, "Berlin, Germany", ("Austin, TX",), LocationVerdict.US),
        ({"location": None, "address": {"postalAddress": {"addressLocality": "Austin", "addressRegion": "TX", "addressCountry": "USA"}}}, "Austin, TX, USA", (), LocationVerdict.US),
        ({"location": None}, None, (), LocationVerdict.AMBIGUOUS),
    ],
)
def test_locations_are_mapped_conservatively(fields: dict, location: str | None, offices: tuple, verdict: LocationVerdict) -> None:
    raw = posting(isRemote=True, workplaceType="Remote", **{k: v for k, v in fields.items() if v is not None})
    if fields.get("location", 1) is None:
        raw.pop("location", None)

    job = parse_job("acme", raw)

    assert (job.location, job.offices, job.location_verdict) == (location, offices, verdict)
    assert job.workplace_type == "remote"  # recorded as stated; isRemote / workplace never decide eligibility


@pytest.mark.parametrize(("stated", "expected"), [("OnSite", "onsite"), ("Remote", "remote"), ("Hybrid", "hybrid"), ("Moonbase", None), ("", None), (3, None)])
def test_workplace_type_is_kept_only_when_stated(stated: object, expected: str | None) -> None:
    assert parse_job("acme", posting(workplaceType=stated)).workplace_type == expected


@pytest.mark.parametrize(("stated", "expected"), [("FullTime", "Full-time"), ("PartTime", "Part-time"), ("Intern", "Intern"), ("Contract", "Contract"), ("Temporary", "Temporary"), ("Gig", None)])
def test_employment_type_is_kept_only_when_stated(stated: str, expected: str | None) -> None:
    assert parse_job("acme", posting(employmentType=stated)).employment_type == expected


@pytest.mark.parametrize("published", [None, "yesterday", "2026-10-01T09:30:00", True, 12345])
def test_an_unusable_publication_date_stays_unknown(published: object) -> None:
    assert parse_job("acme", posting(publishedAt=published)).posted_at is None


def test_a_missing_plain_description_falls_back_to_the_html_one() -> None:
    job = parse_job("acme", posting(descriptionPlain=None, descriptionHtml="<p>Hello</p><ul><li>Python</li></ul>"))

    assert job.description == "Hello\n\n- Python"


# ----------------------------------------------------------------------------- through the discovery service


def test_discovery_saves_ashby_jobs_with_their_source_id_and_address(server: FakeAshby, storage: SQLiteStorage) -> None:
    server.add_board("acme", [posting("a1", compensation=compensation(salary_component())), posting("b2", title="Backend Software Engineer", location="Remote")])

    summary = run(server, storage, ["acme"])

    assert (summary.boards_attempted, summary.boards_succeeded, summary.jobs_listed, summary.jobs_added) == (1, 1, 2, 2)
    assert summary.errors == [] and {a.source for a in summary.added} == {"ashby"}
    saved = {job.external_id: job for job in storage.list_jobs()}
    job = saved["acme/a1"]
    assert (job.source, job.company, job.status) == ("ashby", "acme", ApplicationStatus.DISCOVERED)
    assert job.url == "https://jobs.ashbyhq.com/acme/a1" and job.salary_text == "$120,000 - $150,000 USD"
    assert "Discovered via Ashby (board: acme)." in job.notes and "Workplace type listed: hybrid." in job.notes
    assert "Employment type listed: Full-time." in job.notes and "location unconfirmed" in saved["acme/b2"].notes
    assert len(server.requests) == 1  # one request for the whole board: no per-job calls


def test_the_existing_filters_apply_unchanged(server: FakeAshby, storage: SQLiteStorage) -> None:
    server.add_board("acme", [
        posting("p1"),
        posting("p2", title="Software Engineering Intern"),
        posting("p3", title="Staff Software Engineer"),
        posting("p4", location="London, United Kingdom"),
        posting("p5", compensation=compensation(salary_component(60000, 80000))),
        posting("p6", descriptionPlain="Build things. Pay is competitive."),  # no salary stated: still reviewable
        posting("p7", location="Remote"),  # ambiguous location: kept and flagged
    ])  # fmt: skip

    summary = run(server, storage, ["acme"])

    saved = {job.external_id: job for job in storage.list_jobs()}
    assert sorted(saved) == ["acme/p1", "acme/p6", "acme/p7"]
    assert summary.prefiltered_out == 3 and summary.salary_filtered == 1 and summary.jobs_added == 3
    assert saved["acme/p6"].salary_text is None


def test_repeated_discovery_adds_nothing_and_never_touches_what_the_user_changed(server: FakeAshby, storage: SQLiteStorage) -> None:
    server.add_board("acme", [posting("a"), posting("b")])
    run(server, storage, ["acme"])
    first = storage.list_jobs()[0]
    storage.update_status(first.id, ApplicationStatus.INTERVIEW, "2026-01-02")
    storage.update_job(first.id, JobUpdate(notes="my own notes", title="Renamed by me"))
    before = [j.model_dump() for j in storage.list_jobs()]
    server.boards["acme"]["jobs"][0]["title"] = "Software Engineer II"  # the posting changed upstream

    again = run(server, storage, ["acme"])

    assert (again.jobs_added, again.duplicates_skipped) == (0, 2)
    assert [j.model_dump() for j in storage.list_jobs()] == before  # status, date, notes, title: all as the user left them


def test_a_job_already_saved_by_hand_with_the_same_address_is_skipped(server: FakeAshby, storage: SQLiteStorage) -> None:
    storage.add_job(JobCreate(company="Acme", title="Software Engineer", description="mine", url="https://jobs.ashbyhq.com/acme/a/"))
    server.add_board("acme", [posting("a")])

    summary = run(server, storage, ["acme"])

    assert (summary.jobs_added, summary.duplicates_skipped) == (0, 1) and len(storage.list_jobs()) == 1


def test_different_companies_with_similar_postings_are_never_merged(server: FakeAshby, storage: SQLiteStorage) -> None:
    server.add_board("acme", [posting("same-slug", board="acme")])
    server.add_board("globex", [posting("same-slug", board="globex")])  # same title, location, description and slug

    summary = run(server, storage, ["acme", "globex"])

    assert summary.jobs_added == 2 and sorted(j.company for j in storage.list_jobs()) == ["acme", "globex"]


def test_failures_do_not_stop_the_run(server: FakeAshby, storage: SQLiteStorage) -> None:
    server.add_board("acme", [posting("a")])
    server.add_board("busy", [posting("b", board="busy")])
    server.fail["busy"] = httpx.Response(429)

    summary = run(server, storage, ["acme", "missing", "ACME", "busy"])

    assert server.paths.count("/posting-api/job-board/acme") == 1 and summary.jobs_added == 1
    assert "Board 'missing' was not found; check the board name." in summary.errors
    assert any("Board 'busy'" in e and "rate limiting" in e for e in summary.errors)
    assert any("listed more than once" in w for w in summary.warnings)


def test_a_dry_run_agrees_with_a_real_run_and_leaves_the_database_file_byte_identical(server: FakeAshby, tmp_path: Path) -> None:
    database = tmp_path / "jobs.db"
    SQLiteStorage(database).add_job(JobCreate(company="Mine", title="Software Engineer", description="d", url="https://example.com/mine"))
    server.add_board("acme", [posting("a"), posting("b"), posting("c", title="Software Engineering Intern")])
    before = hashlib.sha256(database.read_bytes()).hexdigest()

    preview = run_discovery(database, PREFS, ["acme"], server.client(), dry_run=True)

    assert (preview.dry_run, preview.jobs_added) == (True, 2) and [a.job_id for a in preview.added] == [None, None]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before and len(SQLiteStorage(database).list_jobs()) == 1
    real = run_discovery(database, PREFS, ["acme"], server.client(), dry_run=False)
    assert real.jobs_added == preview.jobs_added and len(SQLiteStorage(database).list_jobs()) == 3


# ----------------------------------------------------------------------------- several sources


@pytest.mark.parametrize("dry_run", [True, False])
def test_the_same_posting_on_all_three_sources_is_counted_once(tmp_path: Path, dry_run: bool) -> None:
    shared = "https://careers.example.com/jobs/42"
    greenhouse, lever, ashby = FakeGreenhouse(), FakeLever(), FakeAshby()
    greenhouse.add_board("acme", [entry(1, absolute_url=shared)])
    lever.add_site("acme", [lever_posting(1, hostedUrl=shared)])
    ashby.add_board("acme", [posting("a", jobUrl=shared)])

    summary = run_discovery_sources(
        tmp_path / "jobs.db", PREFS, [(greenhouse.client(), ["acme"]), (lever.client(), ["acme"]), (ashby.client(), ["acme"])], dry_run=dry_run
    )

    assert summary.jobs_added == 1 and summary.duplicates_skipped == 2
    assert {n: p.jobs_added for n, p in summary.per_source.items()} == {"greenhouse": 1, "lever": 0, "ashby": 0}


def test_running_every_source_keeps_existing_jobs_and_attributes_each_new_one(tmp_path: Path) -> None:
    greenhouse, lever, ashby = FakeGreenhouse(), FakeLever(), FakeAshby()
    greenhouse.add_board("acme", [entry(1)])
    lever.add_site("globex", [lever_posting(9)])
    ashby.add_board("initech", [posting("z", board="initech")])
    database = tmp_path / "jobs.db"
    SQLiteStorage(database).add_job(JobCreate(company="Kept", title="Existing", description="d"))

    summary = run_discovery_sources(
        database, PREFS, [(greenhouse.client(), ["acme"]), (lever.client(), ["globex"]), (ashby.client(), ["initech"])], dry_run=False
    )

    assert sorted(j.source or "manual" for j in SQLiteStorage(database).list_jobs()) == ["ashby", "greenhouse", "lever", "manual"]
    assert set(summary.per_source) == {"greenhouse", "lever", "ashby"} and {a.source for a in summary.added} == {"greenhouse", "lever", "ashby"}


# ----------------------------------------------------------------------------- configuration


def test_the_discovery_config_accepts_ashby_boards_and_old_configs_still_load() -> None:
    config = DiscoveryConfig.model_validate({"greenhouse": {"boards": ["figma"]}, "ashby": {"boards": ["Ashby", "acme-inc", "a.b_c"]}})

    assert config.ashby.boards == ["Ashby", "acme-inc", "a.b_c"] and config.lever.sites == []
    assert DiscoveryConfig.model_validate({"greenhouse": {"boards": ["figma"]}}).ashby.boards == []
    assert DiscoveryConfig.model_validate({"lever": {"sites": ["acme"]}}).greenhouse.boards == []


@pytest.mark.parametrize("boards", [[""], ["a b"], ["https://jobs.ashbyhq.com/acme"], ["acme/"], ["-x"], "acme", [7]])
def test_malformed_ashby_boards_are_rejected(boards: object) -> None:
    with pytest.raises(ValidationError):
        DiscoveryConfig.model_validate({"ashby": {"boards": boards}})


def test_resolving_boards_from_an_option_or_the_config(tmp_path: Path) -> None:
    config = tmp_path / "discovery.json"

    assert resolve_ashby_boards(" Acme ", config) == (["Acme"], "--board")  # needs no config file
    with pytest.raises(ConfigurationError, match="not a valid Ashby board name"):
        resolve_ashby_boards("bad name", config)
    with pytest.raises(MissingDiscoveryConfigError):
        resolve_ashby_boards(None, config)
    config.write_text(json.dumps({"greenhouse": {"boards": ["figma"]}}), encoding="utf-8")
    with pytest.raises(ConfigurationError, match="No Ashby boards are listed"):
        resolve_ashby_boards(None, config)
    config.write_text(json.dumps({"ashby": {"boards": ["acme", "globex"]}}), encoding="utf-8")
    assert resolve_ashby_boards(None, config) == (["acme", "globex"], str(config))
