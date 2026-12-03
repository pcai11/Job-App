"""Tests for POST /api/discovery/run.

Fake Greenhouse over MockTransport (injected with dependency_overrides), temp database,
temp preferences and discovery config. tests/conftest.py blocks the real database,
private config and real network.
"""

import dataclasses
import hashlib
import json
import os
import sqlite3
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from fake_greenhouse import FakeGreenhouse, detail, entry
from src.api.app import create_app
from src.api.deps import get_greenhouse_client
from src.api.routers import discovery as discovery_router
from src.discovery.greenhouse import GreenhouseClient
from src.discovery.service import DiscoverySummary
from src.models import JobCreate
from src.storage import SQLiteStorage

URL = "/api/discovery/run"
PREFERENCES = {
    "job_titles": ["Software Engineer", "Backend Software Engineer", "Platform Engineer"],
    "minimum_salary": 100000,
}
SUMMARY_COUNTERS = [
    "boards_attempted", "boards_succeeded", "jobs_listed", "malformed_listings",
    "prefiltered_out", "duplicates_skipped", "details_fetched", "detail_failures",
    "filtered_after_details", "salary_filtered", "skipped_no_description", "jobs_added",
]  # fmt: skip


class Api:
    def __init__(self, client: TestClient, server: FakeGreenhouse, sleeps: list[float]) -> None:
        self.client = client
        self.server = server
        self.sleeps = sleeps
        self.database = Path(os.environ["JOB_AGENT_DATABASE"])
        self.discovery = Path(os.environ["JOB_AGENT_DISCOVERY"])
        self.preferences = Path(os.environ["JOB_AGENT_PREFERENCES"])

    def write_config(self, boards: list[str]) -> None:
        self.discovery.write_text(json.dumps({"greenhouse": {"boards": boards}}), encoding="utf-8")

    def post(self, body: dict | None = None, **kwargs: object) -> httpx.Response:
        if body is None:
            return self.client.post(URL, **kwargs)  # type: ignore[arg-type]
        return self.client.post(URL, json=body, **kwargs)  # type: ignore[arg-type]

    def saved_jobs(self):
        return SQLiteStorage(self.database).list_jobs()


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Api:
    server = FakeGreenhouse()
    sleeps: list[float] = []
    monkeypatch.setattr("src.discovery.service.time.sleep", sleeps.append)
    app = create_app()
    app.dependency_overrides[get_greenhouse_client] = lambda: server.client()
    with TestClient(app, base_url="http://localhost") as client:
        instance = Api(client, server, sleeps)
        instance.preferences.write_text(json.dumps(PREFERENCES), encoding="utf-8")
        yield instance


LEGACY_SCHEMA = """
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT NOT NULL, title TEXT NOT NULL,
    url TEXT, normalized_url TEXT, location TEXT, salary_text TEXT,
    description TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'DISCOVERED',
    application_date TEXT, notes TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""


def make_legacy_database(path: Path, manual_url: str) -> None:
    connection = sqlite3.connect(path)
    connection.executescript(LEGACY_SCHEMA)
    connection.execute(
        "INSERT INTO jobs (company, title, url, normalized_url, description, created_at, updated_at)"
        " VALUES ('Manual Co', 'Software Engineer', ?, ?, 'By hand', 'now', 'now')",
        (manual_url, manual_url),
    )
    connection.commit()
    connection.close()


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ------------------------------------------------------------------ dry run is the default


@pytest.mark.parametrize("kwargs", [{}, {"body": {}}, {"body": {"board": "acme"}}, {"body": {"dry_run": True}}])
def test_a_request_without_dry_run_is_a_dry_run(api: Api, kwargs: dict) -> None:
    api.server.add_board("acme", [entry(1), entry(2)])
    api.write_config(["acme"])
    body = kwargs.get("body")

    response = api.post(body)

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["dry_run"] is True
    assert data["jobs_added"] == 2 and [job["job_id"] for job in data["added"]] == [None, None]
    assert not api.database.exists()  # nothing was saved, not even a database file


def test_explicit_dry_run_false_saves_the_jobs(api: Api) -> None:
    api.server.add_board("acme", [entry(1), entry(2, location="Remote")])
    api.write_config(["acme"])

    response = api.post({"dry_run": False})

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["dry_run"] is False and data["jobs_added"] == 2
    ids = [job["job_id"] for job in data["added"]]
    assert all(isinstance(job_id, int) for job_id in ids)
    saved = {job.id: job for job in api.saved_jobs()}
    assert set(saved) == set(ids)
    assert {job.source for job in saved.values()} == {"greenhouse"}


def test_saved_jobs_appear_in_the_existing_jobs_api_for_review(api: Api) -> None:
    api.server.add_board("acme", [entry(1)])
    job_id = api.post({"dry_run": False, "board": "acme"}).json()["added"][0]["job_id"]

    listed = api.client.get("/api/jobs").json()
    detail_json = api.client.get(f"/api/jobs/{job_id}").json()
    shortlisted = api.client.put(f"/api/jobs/{job_id}/status", json={"status": "SHORTLISTED"})
    dismissed = api.client.put(f"/api/jobs/{job_id}/status", json={"status": "WITHDRAWN"})

    assert [job["id"] for job in listed] == [job_id]
    assert listed[0]["status"] == "DISCOVERED" and listed[0]["source"] == "greenhouse"
    assert detail_json["external_id"] == "1" and detail_json["posted_at"] == "2026-10-01T13:30:00+00:00"
    assert detail_json["url"] == "https://boards.greenhouse.io/x/jobs/1?gh_jid=1"
    assert shortlisted.status_code == 200 and dismissed.json()["status"] == "WITHDRAWN"


def test_a_second_real_run_adds_nothing(api: Api) -> None:
    api.server.add_board("acme", [entry(1), entry(2)])
    first = api.post({"dry_run": False, "board": "acme"}).json()
    api.server.requests.clear()

    second = api.post({"dry_run": False, "board": "acme"}).json()

    assert first["jobs_added"] == 2
    assert second["jobs_added"] == 0 and second["duplicates_skipped"] == 2
    assert api.server.detail_requests == []
    assert len(api.saved_jobs()) == 2


# ------------------------------------------------------------------ board selection


def test_a_single_board_can_be_requested(api: Api) -> None:
    api.server.add_board("one", [entry(1)])
    api.server.add_board("two", [entry(2)])
    api.write_config(["one", "two"])

    data = api.post({"board": "  two  "}).json()  # whitespace is trimmed

    assert data["boards"] == ["two"] and data["boards_attempted"] == 1
    assert api.server.list_requests == ["/v1/boards/two/jobs"]


def test_a_single_board_needs_no_discovery_config_file(api: Api) -> None:
    api.server.add_board("acme", [entry(1)])
    assert not api.discovery.exists()

    response = api.post({"board": "acme"})

    assert response.status_code == 200 and response.json()["jobs_added"] == 1


def test_configured_boards_are_used_when_no_board_is_given(api: Api) -> None:
    for token, job_id in (("a", 1), ("b", 2), ("c", 3)):
        api.server.add_board(token, [entry(job_id)])
    api.write_config(["a", "b", "c"])

    data = api.post({"dry_run": True}).json()

    assert data["boards"] == ["a", "b", "c"]
    assert api.server.list_requests == ["/v1/boards/a/jobs", "/v1/boards/b/jobs", "/v1/boards/c/jobs"]
    assert data["boards_attempted"] == 3 and data["boards_succeeded"] == 3


def test_requests_are_paced_at_the_cli_interval(api: Api) -> None:
    api.server.add_board("acme", [entry(1), entry(2)])

    api.post({"board": "acme"})

    assert api.sleeps == [0.3] * len(api.server.requests) and len(api.sleeps) == 3


# ------------------------------------------------------------------ response contract


def test_response_carries_every_counter_and_the_details(api: Api) -> None:
    jobs = [
        entry(1),  # added
        entry(2, location="Remote"),  # added, flagged
        entry(3, "Senior Software Engineer"),  # pre-filtered
        entry(4, location="Berlin, Germany"),  # pre-filtered
        entry(5),  # low salary
        entry(6),  # detail fails
        entry(7),  # already saved
    ]
    api.server.add_board(
        "acme",
        jobs,
        {
            1: detail(jobs[0]), 2: detail(jobs[1]),
            5: detail(jobs[4], "<p>Pay range: $60,000 - $80,000 per year</p>"),
            6: detail(jobs[5]), 7: detail(jobs[6]),
        },
    )  # fmt: skip
    api.server.detail_errors["acme/6"] = httpx.Response(500)
    api.server.broken_boards["broken"] = httpx.Response(200, text="not json")
    api.write_config(["acme", "missing-board", "broken", "acme"])
    SQLiteStorage(api.database).add_job(
        JobCreate(company="X", title="Software Engineer", description="d", url=jobs[6]["absolute_url"])
    )

    response = api.post({"dry_run": False})

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["boards"] == ["acme", "missing-board", "broken", "acme"]
    assert {key: data[key] for key in SUMMARY_COUNTERS} == {
        "boards_attempted": 3, "boards_succeeded": 1, "jobs_listed": 7, "malformed_listings": 0,
        "prefiltered_out": 2, "duplicates_skipped": 1, "details_fetched": 3, "detail_failures": 1,
        "filtered_after_details": 0, "salary_filtered": 1, "skipped_no_description": 0, "jobs_added": 2,
    }  # fmt: skip
    assert data["prefilter_reasons"] == {"senior_title": 1, "non_us_location": 1}
    assert len(data["errors"]) == 3 and len(data["warnings"]) == 1
    assert any("Board 'missing-board' was not found" in error for error in data["errors"])
    assert any("acme/6" in error for error in data["errors"])
    assert "listed more than once" in data["warnings"][0]
    by_title = {job["title"]: job for job in data["added"]}
    assert set(by_title["Software Engineer"]) == {"job_id", "company", "title", "url", "review_flags", "source"}
    assert [job["review_flags"] for job in data["added"]] == [[], ["location_unconfirmed"]]


def test_response_fields_mirror_the_service_summary(api: Api) -> None:
    api.server.add_board("acme", [entry(1)])

    data = api.post({"board": "acme"}).json()

    summary_fields = {field.name for field in dataclasses.fields(DiscoverySummary)}
    assert set(data) == summary_fields | {"boards", "sources"}  # nothing dropped, nothing invented


def test_response_has_no_descriptions_or_secrets(api: Api) -> None:
    api.server.add_board("acme", [entry(1)])
    os.environ["OPENAI_API_KEY"] = "sk-test-secret-value"  # conftest restores the environment
    try:
        text = api.post({"dry_run": False, "board": "acme"}).text
    finally:
        del os.environ["OPENAI_API_KEY"]

    assert "Build things." not in text  # the job description is not returned
    assert '"description"' not in text and "sk-test-secret-value" not in text  # no such field


def test_the_endpoint_is_documented_with_a_safe_default(api: Api) -> None:
    schema = api.client.get("/openapi.json").json()

    operation = schema["paths"]["/api/discovery/run"]["post"]
    assert operation["tags"] == ["discovery"]
    request_schema = schema["components"]["schemas"]["DiscoveryRunRequest"]
    assert request_schema["properties"]["dry_run"]["default"] is True
    assert "board" not in request_schema.get("required", [])  # optional
    assert "DiscoveryRunResponse" in schema["components"]["schemas"]


# ------------------------------------------------------------------ configuration errors


def test_missing_discovery_config_is_a_clear_422(api: Api) -> None:
    response = api.post({"dry_run": False})

    assert response.status_code == 422
    assert "No discovery configuration found" in response.json()["detail"]
    assert "discovery.example.json" in response.json()["detail"]
    assert api.server.requests == [] and not api.database.exists()


@pytest.mark.parametrize(
    "content, message",
    [
        ("{not json", "Invalid configuration"),
        ('{"greenhouse": {"boards": "figma"}}', "Invalid configuration"),
        ('{"greenhouse": {"boards": [""]}}', "board tokens cannot be blank"),
        ('{"greenhouse": {"boards": []}}', "No Greenhouse boards are listed"),
        ("{}", "No Greenhouse boards are listed"),
    ],
)
def test_bad_discovery_config_is_a_clear_422(api: Api, content: str, message: str) -> None:
    api.discovery.write_text(content, encoding="utf-8")

    response = api.post()

    assert response.status_code == 422 and message in response.json()["detail"]
    assert api.server.requests == []


def test_missing_or_invalid_preferences_are_a_clear_422(api: Api) -> None:
    api.write_config(["acme"])
    api.preferences.unlink()
    missing = api.post()
    api.preferences.write_text('{"job_titles": 5}', encoding="utf-8")
    invalid = api.post()

    assert missing.status_code == 422 and "Cannot read configuration file" in missing.json()["detail"]
    assert invalid.status_code == 422 and "Invalid configuration" in invalid.json()["detail"]
    assert api.server.requests == []


@pytest.mark.parametrize(
    "body",
    [{"board": "   "}, {"board": ""}, {"dry_run": "maybe"}, {"dry_run": None}, {"extra": 1}, {"board": 5}, []],
)
def test_invalid_request_bodies_are_422(api: Api, body: object) -> None:
    api.write_config(["acme"])

    response = api.client.post(URL, json=body)

    assert response.status_code == 422
    assert api.server.requests == [] and not api.database.exists()


def test_a_non_json_body_is_422(api: Api) -> None:
    api.write_config(["acme"])

    response = api.client.post(URL, content=b"not json", headers={"Content-Type": "application/json"})

    assert response.status_code == 422 and api.server.requests == []


# ------------------------------------------------------------------ partial failures


def test_partial_board_failures_are_reported_not_fatal(api: Api) -> None:
    api.server.add_board("good", [entry(1)])
    api.server.broken_boards["down"] = httpx.Response(503)
    api.write_config(["down", "missing-board", "good"])

    response = api.post({"dry_run": False})

    assert response.status_code == 200
    data = response.json()
    assert data["boards_attempted"] == 3 and data["boards_succeeded"] == 1
    assert data["jobs_added"] == 1 and len(data["errors"]) == 2
    assert [job.external_id for job in api.saved_jobs()] == ["1"]


def test_even_when_every_board_fails_the_response_is_a_200_summary(api: Api) -> None:
    api.server.broken_boards["down"] = httpx.Response(503)
    api.write_config(["down", "missing-board"])

    response = api.post()

    assert response.status_code == 200
    data = response.json()
    assert data["boards_succeeded"] == 0 and len(data["errors"]) == 2 and data["jobs_added"] == 0


def test_individual_job_failures_are_reported_and_the_rest_are_saved(api: Api) -> None:
    api.server.add_board("acme", [entry(1), entry(2), entry(3)])
    api.server.detail_errors["acme/2"] = httpx.ReadTimeout("slow", request=httpx.Request("GET", "https://x"))

    data = api.post({"dry_run": False, "board": "acme"}).json()

    assert data["detail_failures"] == 1 and data["jobs_added"] == 2
    assert [error for error in data["errors"] if "acme/2" in error]


# ------------------------------------------------------------------ unexpected errors


def test_unexpected_errors_are_a_safe_500(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    api.write_config(["acme"])

    def explode(self, boards, dry_run=False):
        raise RuntimeError("secret-token-123 leaked from /etc/private/path")

    monkeypatch.setattr("src.discovery.service.DiscoveryService.run", explode)

    response = api.post()

    assert response.status_code == 500
    assert response.json() == {"detail": "Discovery failed unexpectedly. See the server log for details."}
    for leaked in ("secret-token-123", "/etc/private", "Traceback", "RuntimeError"):
        assert leaked not in response.text


def test_an_unusable_database_is_a_safe_500(api: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "a-directory.db"
    folder.mkdir()
    monkeypatch.setenv("JOB_AGENT_DATABASE", str(folder))
    api.server.add_board("acme", [entry(1)])

    response = api.post({"dry_run": False, "board": "acme"})

    assert response.status_code == 500
    assert response.json()["detail"].startswith("Discovery failed unexpectedly")
    assert str(folder) not in response.text


def test_a_failed_run_releases_the_lock_for_the_next_one(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    api.server.add_board("acme", [entry(1)])
    original = discovery_router.run_discovery
    calls = {"n": 0}

    def flaky(*args: object, **kwargs: object):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(discovery_router, "run_discovery", flaky)

    assert api.post({"board": "acme"}).status_code == 500
    assert api.post({"board": "acme"}).status_code == 200


def test_only_one_run_at_a_time(api: Api) -> None:
    api.server.add_board("acme", [entry(1)])

    assert discovery_router._run_lock.acquire(blocking=False)  # a run "in progress"
    try:
        busy = api.post({"board": "acme"})
    finally:
        discovery_router._run_lock.release()

    assert busy.status_code == 409 and "already in progress" in busy.json()["detail"]
    assert api.server.requests == []
    assert api.post({"board": "acme"}).status_code == 200  # free again


# ------------------------------------------------------------------ the dry run never touches the database


def test_dry_run_leaves_an_old_database_byte_identical_and_still_detects_duplicates(api: Api) -> None:
    make_legacy_database(api.database, "https://boards.greenhouse.io/x/jobs/1?gh_jid=1")
    before = sha256(api.database)
    api.server.add_board("acme", [entry(1), entry(2)])

    response = api.post({"board": "acme"})  # default: dry run

    data = response.json()
    assert response.status_code == 200 and data["dry_run"] is True
    assert sha256(api.database) == before
    with sqlite3.connect(api.database) as check:
        assert "source" not in [row[1] for row in check.execute("PRAGMA table_info(jobs)")]
    assert data["duplicates_skipped"] == 1 and data["jobs_added"] == 1
    assert api.server.detail_requests == ["/v1/boards/acme/jobs/2"]


def test_dry_run_never_creates_a_database(api: Api) -> None:
    api.server.add_board("acme", [entry(1)])

    api.post({"board": "acme", "dry_run": True})
    api.post({"board": "acme"})

    assert not api.database.exists()
    assert list(api.database.parent.glob("*.db*")) == []


def test_dry_run_leaves_a_current_database_untouched_too(api: Api) -> None:
    SQLiteStorage(api.database).add_job(
        JobCreate(company="Manual", title="Software Engineer", description="d", url="https://example.com/m")
    )
    before = sha256(api.database)
    api.server.add_board("acme", [entry(1), entry(2)])

    api.post({"board": "acme"})

    assert sha256(api.database) == before


def test_a_real_run_may_upgrade_and_write_the_database(api: Api) -> None:
    make_legacy_database(api.database, "https://example.com/manual")
    api.server.add_board("acme", [entry(1)])

    response = api.post({"board": "acme", "dry_run": False})

    assert response.status_code == 200 and response.json()["jobs_added"] == 1
    with sqlite3.connect(api.database) as check:
        columns = [row[1] for row in check.execute("PRAGMA table_info(jobs)")]
    assert {"source", "external_id", "posted_at"} <= set(columns)
    assert len(api.saved_jobs()) == 2  # the manual job is still there


# ------------------------------------------------------------------ plumbing


def test_the_default_client_dependency_is_closed_after_use() -> None:
    generator = get_greenhouse_client()

    client = next(generator)

    assert isinstance(client, GreenhouseClient) and not client._client.is_closed
    generator.close()
    assert client._client.is_closed


def test_existing_endpoints_still_work_after_discovery(api: Api) -> None:
    api.server.add_board("acme", [entry(1)])
    api.post({"dry_run": False, "board": "acme"})

    assert api.client.get("/api/health").json()["status"] == "ok"
    assert api.client.get("/api/overview").json()["total_jobs"] == 1
    manual = api.client.post("/api/jobs", json={"company": "C", "title": "T", "description": "d"})
    assert manual.status_code == 201 and manual.json()["source"] is None


def test_a_real_run_cannot_be_triggered_by_a_cross_site_simple_request(api: Api) -> None:
    """Browsers send text/plain and form posts without a CORS preflight, so those must not run anything."""
    api.server.add_board("acme", [entry(1)])
    api.write_config(["acme"])

    plain = api.client.post(URL, content=b'{"dry_run": false}', headers={"Content-Type": "text/plain"})
    form = api.client.post(URL, data={"dry_run": "false"})

    assert plain.status_code == 422 and form.status_code == 422
    assert api.server.requests == [] and not api.database.exists()
