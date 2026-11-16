"""Tests for POST /api/jobs/{id}/open-application.

The browser manager is replaced by a fake (or a real manager over a fake Playwright), so no
browser is launched and the real browser profile is never used.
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
from src.browser.manager import BrowserManager, OpenResult
from src.browser.session import (
    BrowserLaunchError,
    BrowserNotInstalledError,
    BrowserProfileError,
    BrowserProfileInUseError,
    BrowserUnavailableError,
)

JOB_URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"


class FakeManager:
    def __init__(self) -> None:
        self.urls: list[str] = []
        self.error: Exception | None = None
        self.warning: str | None = None
        self.delay = 0.0
        self.closed = 0

    def open_url(self, url: str) -> OpenResult:
        time.sleep(self.delay)
        if self.error:
            raise self.error
        self.urls.append(url)
        return OpenResult(url, self.warning)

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

    def open(self, job_id: int, **kwargs: object):
        return self.client.post(f"/api/jobs/{job_id}/open-application", **kwargs)

    def set_url_directly(self, job_id: int, url: str | None) -> None:
        """Bypass API validation, as old or imported data might."""
        with sqlite3.connect(self.database) as connection:
            connection.execute("UPDATE jobs SET url = ? WHERE id = ?", (url, job_id))


@pytest.fixture
def api() -> Api:
    manager = FakeManager()
    app = create_app()
    app.dependency_overrides[get_browser_manager] = lambda: manager
    with TestClient(app, base_url="http://localhost") as client:
        yield Api(client, manager)


# ------------------------------------------------------------------ success


def test_opens_the_jobs_url_in_the_browser(api: Api) -> None:
    job = api.create_job()

    response = api.open(job["id"])

    assert response.status_code == 200, response.text
    assert response.json() == {"url": JOB_URL, "warning": None}
    assert api.manager.urls == [JOB_URL]  # the posting's own URL, query string intact


def test_a_bare_address_is_opened_as_https(api: Api) -> None:
    job = api.create_job(url="example.com/careers/42")

    assert api.open(job["id"]).json()["url"] == "https://example.com/careers/42"
    assert api.manager.urls == ["https://example.com/careers/42"]


def test_opening_changes_nothing_in_the_database(api: Api) -> None:
    job = api.create_job()
    before = api.client.get(f"/api/jobs/{job['id']}").json()

    api.open(job["id"])

    assert api.client.get(f"/api/jobs/{job['id']}").json() == before  # status, dates, notes untouched


def test_a_page_that_fails_to_load_is_a_200_with_a_warning(api: Api) -> None:
    job = api.create_job()
    api.manager.warning = "Could not load https://x: net::ERR_NAME_NOT_RESOLVED"

    response = api.open(job["id"])

    assert response.status_code == 200
    assert "ERR_NAME_NOT_RESOLVED" in response.json()["warning"]


# ------------------------------------------------------------------ missing, blank and invalid URLs


def test_a_job_without_a_url_is_a_clear_422(api: Api) -> None:
    job = api.create_job(url=None)

    response = api.open(job["id"])

    assert response.status_code == 422
    assert "no application URL" in response.json()["detail"]
    assert api.manager.urls == []


@pytest.mark.parametrize("stored", ["", "   "])
def test_a_blank_url_is_a_clear_422(api: Api, stored: str) -> None:
    job = api.create_job(url=None)
    api.set_url_directly(job["id"], stored)

    response = api.open(job["id"])

    assert response.status_code == 422 and "no application URL" in response.json()["detail"]
    assert api.manager.urls == []


@pytest.mark.parametrize(
    "stored",
    ["javascript:alert(1)", "file:///C:/Windows/win.ini", "ftp://example.com/x", "chrome://settings",
     "https://user:secret@example.com/", "http://exa mple.com:notaport", "data:text/html,<h1>x</h1>"],
)  # fmt: skip
def test_an_unusable_url_is_a_clear_422_and_never_reaches_the_browser(api: Api, stored: str) -> None:
    job = api.create_job(url=None)
    api.set_url_directly(job["id"], stored)

    response = api.open(job["id"])

    assert response.status_code == 422
    assert "can't be opened" in response.json()["detail"]
    assert "secret" not in response.json()["detail"] or stored.startswith("https://user")  # message is short, not a dump
    assert api.manager.urls == []


def test_an_unknown_job_is_a_404(api: Api) -> None:
    response = api.open(9999)

    assert response.status_code == 404 and api.manager.urls == []


def test_a_non_numeric_job_id_is_a_422(api: Api) -> None:
    assert api.client.post("/api/jobs/abc/open-application").status_code == 422


# ------------------------------------------------------------------ browser problems


@pytest.mark.parametrize(
    "error, status, expected",
    [
        (BrowserProfileInUseError("The browser profile is already in use by another job-agent browser session."), 409, "already in use"),
        (BrowserNotInstalledError("Playwright's Chromium browser is not installed. Run: python -m playwright install chromium"), 503, "python -m playwright install chromium"),
        (BrowserUnavailableError("The Playwright package is not installed."), 503, "Playwright package"),
        (BrowserProfileError("'C:/x' is, or is next to, a regular browser profile folder."), 422, "regular browser profile folder"),
        (BrowserLaunchError("The browser could not be started (OSError): disk full"), 500, "disk full"),
    ],
)  # fmt: skip
def test_each_browser_failure_has_its_own_status_and_a_useful_message(api: Api, error: Exception, status: int, expected: str) -> None:
    job = api.create_job()
    api.manager.error = error

    response = api.open(job["id"])

    assert response.status_code == status
    assert expected in response.json()["detail"]
    assert "Traceback" not in response.text


def test_an_unexpected_error_is_a_safe_500_that_leaks_nothing(api: Api) -> None:
    job = api.create_job()
    api.manager.error = RuntimeError("secret-token-123 at C:\\private\\path")

    response = api.open(job["id"])

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error."}
    assert "secret-token-123" not in response.text


# ------------------------------------------------------------------ requests from other websites


@pytest.mark.parametrize("origin", ["https://evil.example", "http://localhost:6666", "http://127.0.0.1:8001", "null", "http://localhost.evil.example"])
def test_other_websites_cannot_make_the_server_open_a_browser_window(api: Api, origin: str) -> None:
    job = api.create_job()

    response = api.open(job["id"], headers={"Origin": origin})

    assert response.status_code == 403
    assert api.manager.urls == []


@pytest.mark.parametrize("origin", ["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost", None])
def test_the_dashboard_and_scripts_are_allowed(api: Api, origin: str | None) -> None:
    job = api.create_job()
    headers = {"Origin": origin} if origin else {}

    assert api.open(job["id"], headers=headers).status_code == 200


def test_the_allowed_origins_match_the_cors_configuration() -> None:
    from fastapi.middleware.cors import CORSMiddleware

    app = create_app()
    cors = next(m for m in app.user_middleware if m.cls is CORSMiddleware)

    assert set(cors.kwargs["allow_origins"]) == set(application.FRONTEND_DEV_ORIGINS)


# ------------------------------------------------------------------ concurrency and lifecycle


def test_a_slow_browser_start_does_not_block_other_requests(api: Api) -> None:
    job = api.create_job()
    api.manager.delay = 0.8
    outcome: dict = {}

    def slow_request() -> None:
        started = time.monotonic()
        outcome["status"] = api.open(job["id"]).status_code
        outcome["took"] = time.monotonic() - started

    thread = threading.Thread(target=slow_request)
    thread.start()
    time.sleep(0.2)
    started = time.monotonic()
    health = api.client.get("/api/health")
    health_took = time.monotonic() - started
    thread.join(timeout=10)

    assert health.status_code == 200 and health_took < 0.5  # answered while the slow request was still running
    assert outcome["status"] == 200 and outcome["took"] >= 0.7  # (sleep may return a hair early)


def test_the_route_is_a_plain_function_so_it_runs_in_the_thread_pool() -> None:
    assert not inspect.iscoroutinefunction(application.open_application)


def test_stopping_the_api_closes_the_managed_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = FakeManager()
    monkeypatch.setattr(deps, "_browser_manager", manager)

    with TestClient(create_app(), base_url="http://localhost"):
        assert manager.closed == 0  # still open while the server runs

    assert manager.closed == 1 and deps._browser_manager is None


def test_the_default_manager_is_created_lazily_and_starts_no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deps, "_browser_manager", None)

    manager = get_browser_manager()

    assert isinstance(manager, BrowserManager) and not manager.running
    assert get_browser_manager() is manager  # one per process
    deps.shutdown_browser_manager()
    assert deps._browser_manager is None


def test_end_to_end_through_the_api_with_a_real_manager_over_a_fake_playwright(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "work" / "browser-profile")
    manager = BrowserManager(lambda: rig.settings, starter=rig.starter, idle_check_seconds=30)
    app = create_app()
    app.dependency_overrides[get_browser_manager] = lambda: manager
    with TestClient(app, base_url="http://localhost") as client:
        created = client.post("/api/jobs", json={"company": "C", "title": "T", "description": "d", "url": "example.com/a"})
        first = client.post(f"/api/jobs/{created.json()['id']}/open-application")
        second = client.post(f"/api/jobs/{created.json()['id']}/open-application")
        assert first.status_code == second.status_code == 200
        assert rig.starts == 1  # one browser for both clicks
        assert [p.visited for p in rig.playwright.context.pages] == [["https://example.com/a"], ["https://example.com/a"]]
        assert len(rig.events.threads) == 1 and threading.get_ident() not in rig.events.threads

    manager.close()  # (the app's own shutdown only closes the default manager)
    assert rig.events[-2:] == ["context.close", "playwright.stop"]


def test_the_endpoint_is_documented(api: Api) -> None:
    schema = api.client.get("/openapi.json").json()

    operation = schema["paths"]["/api/jobs/{job_id}/open-application"]["post"]
    assert operation["tags"] == ["browser"]
    assert "OpenApplicationResponse" in schema["components"]["schemas"]
