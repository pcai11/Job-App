"""Tests for POST /api/jobs/{id}/inspect-application (read-only form inspection).

The browser manager is a fake, or a real manager over a fake Playwright, so no browser is
launched and the real browser profile is never used.
"""

import inspect
import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fake_playwright import Rig
from src.api import deps
from src.api.app import create_app
from src.api.deps import get_browser_manager
from src.api.routers import application
from src.browser.inspection import ApplicationInspection, FormField, InspectionError, RawFrame, build_inspection
from src.browser.manager import BrowserManager
from src.browser.session import (
    BrowserLaunchError,
    BrowserNotInstalledError,
    BrowserProfileError,
    BrowserProfileInUseError,
    BrowserUnavailableError,
)

JOB_URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"


def sample_inspection(url: str = JOB_URL, **overrides: object) -> ApplicationInspection:
    frame = RawFrame.model_validate(
        {
            "frame_url": url,
            "scope": "selector",
            "matched_selectors": ["#application_form"],
            "elements": [
                {"tag": "input", "type": "text", "id": "first_name", "name": "first_name", "label": "First Name *", "required": True},
                {"tag": "textarea", "id": "question_1", "label": "Why us?"},
                {"tag": "select", "id": "question_2", "label": "Authorized to work? *", "required": True,
                 "options": [{"label": "Yes", "value": "1"}, {"label": "No", "value": "0"}]},
                {"tag": "input", "type": "radio", "name": "q3", "label": "Yes", "choice_value": "1", "question": "Sponsorship?"},
                {"tag": "input", "type": "radio", "name": "q3", "label": "No", "choice_value": "0", "question": "Sponsorship?"},
                {"tag": "input", "type": "file", "id": "resume", "label": "Resume/CV *", "required": True},
            ],
        }
    )  # fmt: skip
    result = build_inspection([frame], requested_url=url, page_url=url, page_title="Apply", opened_new_tab=True)
    return result.model_copy(update=overrides)


class FakeManager:
    def __init__(self) -> None:
        self.inspected: list[str] = []
        self.opened: list[str] = []
        self.error: Exception | None = None
        self.result: ApplicationInspection | None = None
        self.delay = 0.0
        self.closed = 0

    def inspect_url(self, url: str) -> ApplicationInspection:
        time.sleep(self.delay)
        if self.error:
            raise self.error
        self.inspected.append(url)
        return self.result or sample_inspection(url)

    def open_url(self, url: str):
        self.opened.append(url)
        raise AssertionError("inspecting must not use the open endpoint's code path")

    def close(self) -> None:
        self.closed += 1


class Api:
    def __init__(self, client: TestClient, manager: FakeManager) -> None:
        self.client, self.manager = client, manager
        self.database = Path(os.environ["JOB_AGENT_DATABASE"])

    def create_job(self, **overrides: object) -> dict:
        payload = {"company": "Example Co", "title": "Software Engineer", "description": "d", "url": JOB_URL}
        payload.update(overrides)
        response = self.client.post("/api/jobs", json=payload)
        assert response.status_code == 201, response.text
        return response.json()

    def inspect(self, job_id: int, **kwargs: object):
        return self.client.post(f"/api/jobs/{job_id}/inspect-application", **kwargs)

    def set_url_directly(self, job_id: int, url: str | None) -> None:
        with sqlite3.connect(self.database) as connection:
            connection.execute("UPDATE jobs SET url = ? WHERE id = ?", (url, job_id))

    def database_bytes(self) -> bytes:
        return self.database.read_bytes()


@pytest.fixture
def api() -> Api:
    manager = FakeManager()
    app = create_app()
    app.dependency_overrides[get_browser_manager] = lambda: manager
    with TestClient(app, base_url="http://localhost") as client:
        yield Api(client, manager)


# ------------------------------------------------------------------ the response


def test_returns_the_forms_fields_as_structured_json(api: Api) -> None:
    job = api.create_job()

    response = api.inspect(job["id"])

    assert response.status_code == 200, response.text
    body = response.json()
    assert api.manager.inspected == [JOB_URL]
    assert body["read_only"] is True and body["ats"] == "greenhouse" and body["form_found"] is True
    assert body["url"] == body["page_url"] == JOB_URL and body["opened_new_tab"] is True
    assert [(f["label"], f["type"], f["required"], f["category"]) for f in body["fields"]] == [
        ("First Name", "text", True, "standard"),
        ("Why us?", "textarea", False, "custom"),
        ("Authorized to work?", "select", True, "custom"),
        ("Sponsorship?", "radio", False, "custom"),
        ("Resume/CV", "file", True, "standard"),
    ]
    assert body["fields"][2]["options"] == [{"label": "Yes", "value": "1"}, {"label": "No", "value": "0"}]
    assert isinstance(body["notes"], list) and body["inspected_at"]


def test_every_field_has_the_documented_shape(api: Api) -> None:
    job = api.create_job()

    field = api.inspect(job["id"]).json()["fields"][0]

    assert set(field) == set(FormField.model_fields)  # nothing extra, nothing missing; no "value" of any kind


def test_a_bare_address_is_inspected_as_https(api: Api) -> None:
    job = api.create_job(url="example.com/careers/42")

    api.inspect(job["id"])

    assert api.manager.inspected == ["https://example.com/careers/42"]


def test_an_empty_form_is_a_normal_200_with_an_explanation(api: Api) -> None:
    job = api.create_job()
    api.manager.result = build_inspection([], requested_url=JOB_URL, page_url=JOB_URL, page_title=None, opened_new_tab=False)

    response = api.inspect(job["id"])

    body = response.json()
    assert response.status_code == 200 and body["form_found"] is False and body["fields"] == []
    assert any("No application form fields were found" in note for note in body["notes"])


def test_inspection_saves_nothing(api: Api) -> None:
    job = api.create_job()
    before_job = api.client.get(f"/api/jobs/{job['id']}").json()
    before_db = api.database_bytes()

    api.inspect(job["id"])

    assert api.client.get(f"/api/jobs/{job['id']}").json() == before_job  # status, dates, notes untouched
    assert api.database_bytes() == before_db  # not even a write to the database file


# ------------------------------------------------------------------ missing, blank and invalid URLs


def test_a_job_without_a_url_is_a_clear_422(api: Api) -> None:
    job = api.create_job(url=None)

    response = api.inspect(job["id"])

    assert response.status_code == 422 and "no application URL" in response.json()["detail"]
    assert api.manager.inspected == []


@pytest.mark.parametrize("stored", ["", "   "])
def test_a_blank_url_is_a_clear_422(api: Api, stored: str) -> None:
    job = api.create_job(url=None)
    api.set_url_directly(job["id"], stored)

    response = api.inspect(job["id"])

    assert response.status_code == 422 and "no application URL" in response.json()["detail"]
    assert api.manager.inspected == []


@pytest.mark.parametrize(
    "stored", ["javascript:alert(1)", "file:///C:/Windows/win.ini", "ftp://example.com/x", "chrome://settings",
               "https://user:secret@example.com/", "data:text/html,<h1>x</h1>"])  # fmt: skip
def test_an_unusable_url_is_a_clear_422_and_never_reaches_the_browser(api: Api, stored: str) -> None:
    job = api.create_job(url=None)
    api.set_url_directly(job["id"], stored)

    response = api.inspect(job["id"])

    assert response.status_code == 422 and "can't be opened" in response.json()["detail"]
    assert api.manager.inspected == []


def test_an_unknown_job_is_a_404_and_a_bad_id_a_422(api: Api) -> None:
    assert api.inspect(9999).status_code == 404
    assert api.client.post("/api/jobs/abc/inspect-application").status_code == 422
    assert api.manager.inspected == []


# ------------------------------------------------------------------ pages and browsers that fail


def test_a_page_that_did_not_load_or_cannot_be_read_is_a_502(api: Api) -> None:
    job = api.create_job()
    api.manager.error = InspectionError("Could not load https://x: net::ERR_NAME_NOT_RESOLVED")

    response = api.inspect(job["id"])

    assert response.status_code == 502 and "ERR_NAME_NOT_RESOLVED" in response.json()["detail"]


@pytest.mark.parametrize(
    "error, status, expected",
    [
        (BrowserProfileInUseError("The browser profile is already in use by another job-agent browser session."), 409, "already in use"),
        (BrowserNotInstalledError("Playwright's Chromium browser is not installed. Run: python -m playwright install chromium"), 503, "playwright install chromium"),
        (BrowserUnavailableError("The Playwright package is not installed."), 503, "Playwright package"),
        (BrowserProfileError("'C:/x' is, or is next to, a regular browser profile folder."), 422, "regular browser profile"),
        (BrowserLaunchError("The browser closed again as it was opening. Please try again."), 500, "closed again"),
    ],
)  # fmt: skip
def test_browser_failures_have_their_own_status_and_message(api: Api, error: Exception, status: int, expected: str) -> None:
    job = api.create_job()
    api.manager.error = error

    response = api.inspect(job["id"])

    assert response.status_code == status and expected in response.json()["detail"]
    assert "Traceback" not in response.text


def test_an_unexpected_error_is_a_safe_500_that_leaks_nothing(api: Api) -> None:
    job = api.create_job()
    api.manager.error = RuntimeError("secret-token-123 at C:\\private\\path")

    response = api.inspect(job["id"])

    assert response.status_code == 500 and response.json() == {"detail": "Internal server error."}


# ------------------------------------------------------------------ other websites


@pytest.mark.parametrize("origin", ["https://evil.example", "http://localhost:6666", "null", "http://localhost.evil.example"])
def test_other_websites_cannot_make_the_server_read_the_browser(api: Api, origin: str) -> None:
    job = api.create_job()

    response = api.inspect(job["id"], headers={"Origin": origin})

    assert response.status_code == 403 and api.manager.inspected == []


@pytest.mark.parametrize("origin", ["http://localhost:5173", "http://127.0.0.1:5173", None])
def test_the_dashboard_and_scripts_are_allowed(api: Api, origin: str | None) -> None:
    job = api.create_job()

    assert api.inspect(job["id"], headers={"Origin": origin} if origin else {}).status_code == 200


# ------------------------------------------------------------------ concurrency, wiring, documentation


def test_a_slow_inspection_does_not_block_other_requests(api: Api) -> None:
    job = api.create_job()
    api.manager.delay = 0.8
    outcome: dict = {}

    def slow() -> None:
        started = time.monotonic()
        outcome["status"] = api.inspect(job["id"]).status_code
        outcome["took"] = time.monotonic() - started

    thread = threading.Thread(target=slow)
    thread.start()
    time.sleep(0.2)
    started = time.monotonic()
    health = api.client.get("/api/health")
    health_took = time.monotonic() - started
    thread.join(timeout=10)

    assert health.status_code == 200 and health_took < 0.5
    assert outcome["status"] == 200 and outcome["took"] >= 0.7


def test_the_route_is_a_plain_function_so_it_runs_in_the_thread_pool() -> None:
    assert not inspect.iscoroutinefunction(application.inspect_application)


def test_the_route_never_calls_the_open_or_any_page_action() -> None:
    source = inspect.getsource(application.inspect_application)

    assert "inspect_url" in source and "open_url" not in source


def test_the_endpoint_is_documented(api: Api) -> None:
    schema = api.client.get("/openapi.json").json()

    operation = schema["paths"]["/api/jobs/{job_id}/inspect-application"]["post"]
    assert operation["tags"] == ["browser"]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/ApplicationInspection")
    assert {"ApplicationInspection", "FormField", "FieldOption"} <= set(schema["components"]["schemas"])


def test_end_to_end_through_the_api_with_a_real_manager_over_a_fake_playwright(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "work" / "browser-profile")
    page_script_result = {
        "frame_url": JOB_URL, "title": "t", "scope": "selector", "matched_selectors": ["#application_form"], "truncated": False,
        "elements": [{"tag": "input", "type": "email", "id": "email", "name": "email", "label": "Email *", "required": True}],
    }  # fmt: skip
    rig.playwright.context.sites[JOB_URL] = {"title": "Apply", "main": page_script_result}
    manager = BrowserManager(lambda: rig.settings, starter=rig.starter, idle_check_seconds=30)
    app = create_app()
    app.dependency_overrides[get_browser_manager] = lambda: manager
    try:
        with TestClient(app, base_url="http://localhost") as client:
            job = client.post("/api/jobs", json={"company": "C", "title": "T", "description": "d", "url": JOB_URL}).json()
            opened = client.post(f"/api/jobs/{job['id']}/open-application")
            inspected = client.post(f"/api/jobs/{job['id']}/inspect-application")

            assert opened.status_code == inspected.status_code == 200
            body = inspected.json()
            assert body["opened_new_tab"] is False  # it read the tab "Open Application" had opened
            assert [(f["label"], f["type"], f["required"]) for f in body["fields"]] == [("Email", "email", True)]
            assert rig.starts == 1 and len(rig.playwright.context.pages) == 1
            assert rig.playwright.context.forbidden == []
            assert len(rig.events.threads) == 1 and threading.get_ident() not in rig.events.threads
    finally:
        manager.close()
    assert rig.events[-2:] == ["context.close", "playwright.stop"]


def test_the_default_manager_is_still_lazy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deps, "_browser_manager", None)

    manager = get_browser_manager()

    assert not manager.running
    deps.shutdown_browser_manager()
