"""Tests for POST /api/jobs/{id}/mark-applied: the user's own confirmation that they submitted an application.

Marking a job as applied only writes the job record. These tests also prove it never reaches for the browser, that it needs the
explicit ``confirm: true``, and that a job already applied to keeps its application date and is never recorded twice.
"""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from src.api.deps import get_browser_manager
from test_api import FakeMatcher, client, create_job, matcher  # noqa: F401  (shared fixtures)


def mark(client: TestClient, job_id: int, body: object = {"confirm": True}, **kw: object):
    return client.post(f"/api/jobs/{job_id}/mark-applied", json=body, **kw)


def job_row(client: TestClient, job_id: int) -> dict:
    return client.get(f"/api/jobs/{job_id}").json()


@pytest.fixture(autouse=True)
def no_browser(client: TestClient):
    """Recording an application must never touch the browser: any use of the manager fails the test."""

    def forbidden():
        raise AssertionError("marking a job as applied must never use the browser")

    client.app.dependency_overrides[get_browser_manager] = forbidden


@pytest.mark.parametrize("body", [{}, {"confirm": False}, {"confirm": "yes"}, {"confirm": True, "status": "APPLIED"}, None])
def test_without_an_explicit_confirmation_nothing_changes(client: TestClient, body: object) -> None:
    job = create_job(client)
    before = job_row(client, job["id"])

    response = client.post(f"/api/jobs/{job['id']}/mark-applied", json=body) if body is not None else client.post(f"/api/jobs/{job['id']}/mark-applied")

    assert response.status_code == 422
    assert job_row(client, job["id"]) == before
    assert before["status"] == "DISCOVERED" and before["application_date"] is None


def test_a_confirmed_request_records_applied_with_todays_date(client: TestClient) -> None:
    job = create_job(client)
    before = date.today().isoformat()

    response = mark(client, job["id"])

    assert response.status_code == 200, response.text
    recorded = response.json()
    assert recorded["status"] == "APPLIED"
    assert recorded["application_date"] in {before, date.today().isoformat()}  # the existing YYYY-MM-DD convention
    assert (recorded["company"], recorded["title"], recorded["url"]) == (job["company"], job["title"], job["url"])  # no copies: the job record
    assert job_row(client, job["id"])["application_date"] == recorded["application_date"]
    assert [j["id"] for j in client.get("/api/jobs", params={"status": "APPLIED"}).json()] == [job["id"]]


def test_an_applied_job_cannot_be_recorded_twice_and_keeps_its_date(client: TestClient) -> None:
    job = create_job(client)
    assert mark(client, job["id"]).status_code == 200
    assert client.put(f"/api/jobs/{job['id']}/status", json={"status": "APPLIED", "application_date": "2025-01-02"}).status_code == 200  # a deliberate correction
    before = job_row(client, job["id"])

    again = mark(client, job["id"])

    assert again.status_code == 409
    assert "already marked as applied on 2025-01-02" in again.json()["detail"]
    assert job_row(client, job["id"]) == before  # status, date and updated_at all untouched
    assert len(client.get("/api/jobs").json()) == 1


@pytest.mark.parametrize("status", ["APPLIED", "OA", "INTERVIEW", "OFFER"])
def test_a_job_that_is_already_applied_or_further_is_refused(client: TestClient, status: str) -> None:
    job = create_job(client)
    client.put(f"/api/jobs/{job['id']}/status", json={"status": status})
    before = job_row(client, job["id"])

    response = mark(client, job["id"])

    assert response.status_code == 409
    assert job_row(client, job["id"]) == before and before["status"] == status


def test_a_job_with_an_application_date_is_never_given_a_new_one(client: TestClient) -> None:
    job = create_job(client)
    client.put(f"/api/jobs/{job['id']}/status", json={"status": "WITHDRAWN", "application_date": "2024-12-31"})

    assert mark(client, job["id"]).status_code == 409
    assert job_row(client, job["id"])["application_date"] == "2024-12-31"
    assert job_row(client, job["id"])["status"] == "WITHDRAWN"


def test_unknown_jobs_and_foreign_websites_are_refused(client: TestClient) -> None:
    job = create_job(client)

    assert mark(client, 9999).status_code == 404
    assert mark(client, job["id"], headers={"Origin": "https://evil.example"}).status_code == 403
    assert job_row(client, job["id"])["status"] == "DISCOVERED"


def test_there_is_no_submit_endpoint_and_the_request_takes_nothing_but_the_confirmation(client: TestClient) -> None:
    schema = client.app.openapi()

    assert [p for p in schema["paths"] if "submit" in p.lower()] == []
    assert set(schema["paths"]["/api/jobs/{job_id}/mark-applied"]) == {"post"}
    request = schema["components"]["schemas"]["MarkAppliedRequest"]
    assert set(request["properties"]) == {"confirm"} and request["properties"]["confirm"]["const"] is True
    assert request["additionalProperties"] is False
