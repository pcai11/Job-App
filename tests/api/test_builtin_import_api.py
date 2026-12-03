"""Built In Boston assisted import: address validation, duplicate detection and manual import.

Nothing here (or in the code under test) may fetch Built In: the tests fail if any HTTP request is attempted.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from src.api.deps import get_browser_manager
from src.discovery.builtin import BuiltInURLError, validate_builtin_url
from test_api import FakeMatcher, client, create_job, matcher  # noqa: F401  (shared fixtures)

URL = "https://builtin.com/job/software-engineer/1234567"
FORM = {"url": URL, "company": "Acme Robotics", "title": "Software Engineer"}


@pytest.fixture(autouse=True)
def no_network_and_no_browser(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    def forbidden(*args: object, **kwargs: object):
        raise AssertionError("the Built In import must never make a web request or use the browser")

    monkeypatch.setattr(httpx.Client, "send", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    client.app.dependency_overrides[get_browser_manager] = forbidden


def check(client: TestClient, url: str):
    return client.post("/api/import/builtin/check", json={"url": url})


def save(client: TestClient, **fields: object):
    return client.post("/api/import/builtin", json={**FORM, **fields})


# ----------------------------------------------------------------------------- address validation


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("https://builtin.com/job/software-engineer/1234567", "https://builtin.com/job/software-engineer/1234567"),
        ("  https://www.builtin.com/job/backend-engineer/99  ", "https://www.builtin.com/job/backend-engineer/99"),
        ("HTTPS://BuiltIn.com/job/x/1?utm_source=a#section", "https://builtin.com/job/x/1?utm_source=a"),
        ("https://builtin.com:443/job/x/1", "https://builtin.com:443/job/x/1"),
    ],
)
def test_valid_built_in_addresses_are_accepted(given: str, expected: str) -> None:
    assert validate_builtin_url(given) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "", "   ", "not a url", "builtin.com/job/x/1", "ftp://builtin.com/job/x/1", "http://builtin.com/job/x/1",  # not https
        "https://example.com/job/x/1", "https://builtin.com.evil.test/job/x/1", "https://evilbuiltin.com/job/x/1",  # other hosts
        "https://notbuiltin.com/job/x/1", "https://builtin.com@evil.test/job/x/1", "https://user:pw@builtin.com/job/x/1",
        "https://builtin.com:8443/job/x/1", "https://builtin.com/jobs/boston", "https://builtin.com/", "https://builtin.com/job",
        "https://builtin.com/company/acme", "https://builtin.com/job/x/1 and more", "https://[::1/job/x",
        "https://builtin.com/job/" + "x" * 2100, "javascript:alert(1)",
    ],
)
def test_anything_else_is_rejected(bad: str) -> None:
    with pytest.raises(BuiltInURLError):
        validate_builtin_url(bad)


# ----------------------------------------------------------------------------- the API


def test_checking_a_new_address_validates_it_and_finds_no_duplicate(client: TestClient) -> None:
    response = check(client, "https://builtin.com/job/software-engineer/1234567#apply")

    assert response.status_code == 200 and response.json() == {"url": URL, "duplicate": None}
    assert client.get("/api/jobs").json() == []  # checking saves nothing


@pytest.mark.parametrize("bad", ["", "https://example.com/job/x/1", "http://builtin.com/job/x/1", "https://builtin.com/jobs/boston"])
def test_invalid_addresses_are_422_for_both_endpoints_and_save_nothing(client: TestClient, bad: str) -> None:
    assert check(client, bad).status_code == 422
    response = save(client, url=bad)

    assert response.status_code == 422 and client.get("/api/jobs").json() == []


def test_a_manual_import_saves_what_the_user_entered_as_a_built_in_job(client: TestClient) -> None:
    response = save(client, location="Boston, MA", workplace_type="hybrid", employment_type="full_time",
                    salary_text="$120,000 - $150,000", description="Build robots.", notes="Met the team at a meetup.")  # fmt: skip

    assert response.status_code == 201, response.text
    job = response.json()
    assert (job["company"], job["title"], job["url"], job["source"]) == ("Acme Robotics", "Software Engineer", URL, "builtin")
    assert (job["location"], job["salary_text"], job["description"], job["status"]) == ("Boston, MA", "$120,000 - $150,000", "Build robots.", "DISCOVERED")
    assert job["external_id"] is None and job["posted_at"] is None and job["created_at"]  # nothing invented; "discovered" is the save time
    for line in ("Imported manually from Built In", "Workplace type: Hybrid.", "Employment type: Full-time.", "Met the team at a meetup."):
        assert line in job["notes"]
    stored = client.get(f"/api/jobs/{job['id']}").json()  # persisted
    assert (stored["url"], stored["source"], stored["notes"]) == (URL, "builtin", job["notes"])
    assert [j["source"] for j in client.get("/api/jobs").json()] == ["builtin"]


def test_every_optional_field_may_be_left_blank_and_stays_blank(client: TestClient) -> None:
    job = save(client, location="", salary_text="", description="", notes="").json()

    assert job["location"] is None and job["salary_text"] is None
    assert job["description"].startswith("No description was entered")  # a saved job needs one; it says what is unknown
    assert job["notes"] == "Imported manually from Built In (builtin.com): the app did not fetch or read the page."


@pytest.mark.parametrize("fields", [{"company": ""}, {"title": ""}, {"workplace_type": "moon"}, {"employment_type": "gig"}, {"extra": "x"}])
def test_bad_details_are_422_and_save_nothing(client: TestClient, fields: dict) -> None:
    assert save(client, **fields).status_code == 422
    assert client.get("/api/jobs").json() == []


def test_an_address_that_is_already_saved_is_reported_and_never_overwritten(client: TestClient) -> None:
    first = save(client, location="Boston, MA").json()
    client.patch(f"/api/jobs/{first['id']}", json={"notes": "my own notes", "title": "My title"})
    client.put(f"/api/jobs/{first['id']}/status", json={"status": "SHORTLISTED"})
    before = client.get(f"/api/jobs/{first['id']}").json()

    for variant in (URL, URL + "/", "https://www.builtin.com/job/software-engineer/1234567".replace("www.", ""), URL + "#different-section"):
        found = check(client, variant).json()
        assert found["duplicate"] == {"id": first["id"], "company": "Acme Robotics", "title": "My title", "status": "SHORTLISTED"}
        again = save(client, url=variant, company="Someone Else", title="Other")
        assert again.status_code == 409 and f"job #{first['id']}" in again.json()["detail"] and "Nothing was changed" in again.json()["detail"]

    assert client.get(f"/api/jobs/{first['id']}").json() == before  # status, notes, edits and timestamps untouched
    assert len(client.get("/api/jobs").json()) == 1


def test_a_job_saved_another_way_with_the_same_address_is_a_duplicate(client: TestClient) -> None:
    existing = create_job(client, url=URL)

    assert check(client, URL).json()["duplicate"]["id"] == existing["id"]
    assert save(client).status_code == 409 and len(client.get("/api/jobs").json()) == 1


def test_a_foreign_website_cannot_trigger_an_import(client: TestClient) -> None:
    headers = {"Origin": "https://evil.example"}

    assert client.post("/api/import/builtin", json=FORM, headers=headers).status_code == 403
    assert client.post("/api/import/builtin/check", json={"url": URL}, headers=headers).status_code == 403
    assert client.get("/api/jobs").json() == []


def test_an_import_is_not_a_discovery_run_and_never_touches_source_health(client: TestClient) -> None:
    save(client)

    health = client.get("/api/discovery/health").json()

    assert [s["source"] for s in health["sources"]] == ["greenhouse", "lever", "ashby"]  # Built In has no API, so no health row
    assert all(s["last_status"] is None and s["last_attempt_at"] is None for s in health["sources"])
    assert "builtin" not in client.get("/api/discovery/health").text
