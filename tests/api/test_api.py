import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api import deps
from src.api.app import create_app
from src.api.deps import get_matcher
from src.models import (
    CandidateProfile,
    JobPreferences,
    JobRecord,
    MatchResult,
    RecommendationCategory,
)
from src.profile import ConfigurationError
from src.storage import SQLiteStorage

ROOT = Path(__file__).parents[2]
LOCAL_URL = "http://localhost"


class FakeMatcher:
    def __init__(self, score: float = 8.5) -> None:
        self.score_value = score
        self.calls = 0

    def score(
        self, job: JobRecord, profile: CandidateProfile, preferences: JobPreferences
    ) -> MatchResult:
        self.calls += 1
        return MatchResult(
            job_id=job.id,
            compatibility_score=self.score_value,
            recommendation=RecommendationCategory.STRONG_MATCH,
            matching_skills=["Python"],
            relevant_experience=["Built services."],
            strengths=["Backend work."],
            qualifications=[],
            missing_qualifications=[],
            potential_concerns=[],
            evidence=["Profile evidence."],
            scoring_explanation="Mocked.",
            model="mock",
            scored_at=datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        )


@pytest.fixture
def matcher() -> FakeMatcher:
    return FakeMatcher()


@pytest.fixture
def client(monkeypatch, tmp_path: Path, matcher: FakeMatcher):
    profile = tmp_path / "profile.json"
    preferences = tmp_path / "preferences.json"
    profile.write_text(
        (ROOT / "config" / "profile.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    preferences.write_text(
        (ROOT / "config" / "preferences.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    monkeypatch.setenv("JOB_AGENT_DATABASE", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("JOB_AGENT_PROFILE", str(profile))
    monkeypatch.setenv("JOB_AGENT_PREFERENCES", str(preferences))
    app = create_app()
    app.dependency_overrides[get_matcher] = lambda: matcher
    with TestClient(app, base_url=LOCAL_URL) as test_client:
        yield test_client


def job_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "company": "Example Co",
        "title": "Software Engineer",
        "url": "https://example.com/jobs/1",
        "description": "Python role.",
    }
    payload.update(overrides)
    return payload


def create_job(client: TestClient, **overrides: object) -> dict:
    response = client.post("/api/jobs", json=job_payload(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


def test_health(client: TestClient) -> None:
    assert client.get("/api/health").json()["status"] == "ok"


def test_create_list_and_get_job(client: TestClient) -> None:
    created = create_job(client)

    listed = client.get("/api/jobs").json()
    assert [job["id"] for job in listed] == [created["id"]]
    assert listed[0]["latest_score"] is None

    detail = client.get(f"/api/jobs/{created['id']}").json()
    assert detail["description"] == "Python role."
    assert detail["latest_match"] is None


def test_duplicate_url_returns_conflict(client: TestClient) -> None:
    create_job(client)

    response = client.post(
        "/api/jobs", json=job_payload(url="HTTPS://EXAMPLE.com/jobs/1/")
    )

    assert response.status_code == 409
    assert "already saved" in response.json()["detail"]


@pytest.mark.parametrize(
    "payload",
    [
        {"title": "No company", "description": "x"},
        job_payload(company=""),
        job_payload(url="ftp://example.com/job"),
        job_payload(unexpected="field"),
    ],
)
def test_invalid_job_payload_returns_422(client: TestClient, payload: dict) -> None:
    assert client.post("/api/jobs", json=payload).status_code == 422


def test_missing_job_returns_404(client: TestClient) -> None:
    assert client.get("/api/jobs/999").status_code == 404
    assert client.patch("/api/jobs/999", json={"notes": "x"}).status_code == 404
    assert client.delete("/api/jobs/999").status_code == 404
    assert client.get("/api/jobs/999/matches").status_code == 404
    assert client.post("/api/jobs/999/match").status_code == 404


def test_patch_job_updates_fields_and_rejects_clearing_required(
    client: TestClient,
) -> None:
    job = create_job(client)

    updated = client.patch(
        f"/api/jobs/{job['id']}", json={"location": "Remote", "notes": "Strong fit"}
    )
    assert updated.status_code == 200
    assert updated.json()["location"] == "Remote"
    assert client.get(f"/api/jobs/{job['id']}").json()["notes"] == "Strong fit"

    cleared = client.patch(f"/api/jobs/{job['id']}", json={"company": None})
    assert cleared.status_code == 422


def test_status_update_filter_and_persistence(client: TestClient) -> None:
    job = create_job(client)
    other = create_job(client, url="https://example.com/jobs/2", company="Other")

    response = client.put(
        f"/api/jobs/{job['id']}/status", json={"status": "APPLIED"}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "APPLIED"
    assert response.json()["application_date"] is not None

    applied = client.get("/api/jobs", params={"status": "APPLIED"}).json()
    assert [item["id"] for item in applied] == [job["id"]]
    assert other["id"] not in [item["id"] for item in applied]

    assert client.put(
        f"/api/jobs/{job['id']}/status", json={"status": "NOPE"}
    ).status_code == 422
    assert client.put(
        f"/api/jobs/{job['id']}/status",
        json={"status": "APPLIED", "application_date": "2025-W11-1"},
    ).status_code == 422


def test_search_filters_jobs(client: TestClient) -> None:
    create_job(client, company="Acme", title="Backend Engineer")
    create_job(client, url=None, company="Globex", title="Data Engineer")

    found = client.get("/api/jobs", params={"search": "acme"}).json()

    assert [job["company"] for job in found] == ["Acme"]


def test_delete_job(client: TestClient) -> None:
    job = create_job(client)

    assert client.delete(f"/api/jobs/{job['id']}").status_code == 204
    assert client.get(f"/api/jobs/{job['id']}").status_code == 404


def test_run_match_persists_and_history_is_newest_first(
    client: TestClient, matcher: FakeMatcher
) -> None:
    job = create_job(client)

    first = client.post(f"/api/jobs/{job['id']}/match")
    matcher.score_value = 6.0
    second = client.post(f"/api/jobs/{job['id']}/match")

    assert first.status_code == 201 and second.status_code == 201
    history = client.get(f"/api/jobs/{job['id']}/matches").json()
    assert [item["compatibility_score"] for item in history] == [6.0, 8.5]
    detail = client.get(f"/api/jobs/{job['id']}").json()
    assert detail["latest_match"]["compatibility_score"] == 6.0
    listed = client.get("/api/jobs").json()
    assert listed[0]["latest_score"] == 6.0


def test_match_without_api_key_returns_503(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JOB_AGENT_DATABASE", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("JOB_AGENT_PROFILE", str(ROOT / "config" / "profile.example.json"))
    monkeypatch.setenv(
        "JOB_AGENT_PREFERENCES", str(ROOT / "config" / "preferences.example.json")
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = create_app()
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with TestClient(app, base_url=LOCAL_URL) as client:
        job = client.post("/api/jobs", json=job_payload()).json()
        response = client.post(f"/api/jobs/{job['id']}/match")
    assert response.status_code == 503
    assert "OPENAI_API_KEY" in response.json()["detail"]


def test_match_failure_from_provider_returns_502(
    client: TestClient, matcher: FakeMatcher
) -> None:
    from src.matcher import MatchResponseError

    def boom(*_args: object) -> MatchResult:
        raise MatchResponseError("bad structured output")

    matcher.score = boom  # type: ignore[method-assign]
    job = create_job(client)

    response = client.post(f"/api/jobs/{job['id']}/match")

    assert response.status_code == 502
    assert "bad structured output" in response.json()["detail"]


def test_profile_round_trip_and_validation(client: TestClient, tmp_path: Path) -> None:
    profile = client.get("/api/profile").json()
    profile["technical_skills"] = ["Python"]
    profile["personal"]["full_name"] = "Test Person"

    saved = client.put("/api/profile", json=profile)

    assert saved.status_code == 200
    assert client.get("/api/profile").json()["technical_skills"] == ["Python"]
    assert (tmp_path / "profile.json.bak").is_file()
    assert client.put("/api/profile", json={"bogus": 1}).status_code == 422


def test_preferences_round_trip_and_validation(client: TestClient) -> None:
    preferences = client.get("/api/preferences").json()
    preferences["minimum_salary"] = 120000
    preferences["work_arrangements"] = ["remote"]

    assert client.put("/api/preferences", json=preferences).status_code == 200
    assert client.get("/api/preferences").json()["minimum_salary"] == 120000

    preferences["scoring"]["skills_weight"] = 0.9
    invalid = client.put("/api/preferences", json=preferences)
    assert invalid.status_code == 422
    assert client.get("/api/preferences").json()["minimum_salary"] == 120000

    preferences["scoring"]["skills_weight"] = 0.25
    preferences["work_arrangements"] = ["Remote"]
    assert client.put("/api/preferences", json=preferences).status_code == 422


def test_missing_config_files_return_404(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JOB_AGENT_DATABASE", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("JOB_AGENT_PROFILE", str(tmp_path / "none.json"))
    monkeypatch.setenv("JOB_AGENT_PREFERENCES", str(tmp_path / "none2.json"))
    with TestClient(create_app(), base_url=LOCAL_URL) as client:
        assert client.get("/api/profile").status_code == 404
        assert client.get("/api/preferences").status_code == 404


def test_corrupt_profile_returns_422(client: TestClient, tmp_path: Path) -> None:
    (tmp_path / "profile.json").write_text("{not json", encoding="utf-8")

    response = client.get("/api/profile")

    assert response.status_code == 422
    assert "Invalid configuration" in response.json()["detail"]


def test_overview_uses_real_data(client: TestClient) -> None:
    empty = client.get("/api/overview").json()
    assert empty["total_jobs"] == 0 and empty["average_score"] is None

    first = create_job(client)
    create_job(client, url=None, company="Second")
    client.put(f"/api/jobs/{first['id']}/status", json={"status": "SHORTLISTED"})
    client.post(f"/api/jobs/{first['id']}/match")

    data = client.get("/api/overview").json()
    assert data["total_jobs"] == 2
    assert data["scored_jobs"] == 1
    assert data["average_score"] == 8.5
    assert data["status_counts"]["SHORTLISTED"] == 1
    assert data["status_counts"]["DISCOVERED"] == 1
    assert data["recommendation_counts"]["STRONG_MATCH"] == 1
    assert data["top_matches"][0]["id"] == first["id"]
    assert len(data["recent_jobs"]) == 2


def test_unknown_api_route_is_404(client: TestClient) -> None:
    assert client.get("/api/nope").status_code == 404


def test_configuration_error_type_is_exposed() -> None:
    assert issubclass(ConfigurationError, Exception)


# --- Backend stabilization regression tests ---------------------------------


def test_unexpected_value_error_is_500_not_client_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*_args: object, **_kwargs: object) -> None:
        raise ValueError("internal secret detail")

    monkeypatch.setattr("src.job_service.JobService.list_jobs", explode)

    response = client.get("/api/jobs")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error."}
    assert "internal secret detail" not in response.text


def test_corrupt_stored_row_is_500_not_validation_422(client: TestClient) -> None:
    job = create_job(client)
    with sqlite3.connect(os.environ["JOB_AGENT_DATABASE"]) as connection:
        connection.execute("UPDATE jobs SET company = '' WHERE id = ?", (job["id"],))

    for path in (f"/api/jobs/{job['id']}", "/api/jobs", "/api/overview"):
        response = client.get(path)
        assert response.status_code == 500, path
        assert response.json() == {"detail": "Internal server error."}


def test_internal_error_response_keeps_cors_headers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("src.job_service.JobService.list_jobs", explode)

    response = client.get("/api/jobs", headers={"Origin": "http://localhost:5173"})

    assert response.status_code == 500
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_user_correctable_errors_remain_422(client: TestClient) -> None:
    job = create_job(client)

    bad_date = client.put(
        f"/api/jobs/{job['id']}/status",
        json={"status": "APPLIED", "application_date": "2025-13-45"},
    )
    bad_url = client.patch(f"/api/jobs/{job['id']}", json={"url": "ftp://example.com/x"})

    assert bad_date.status_code == 422
    assert "YYYY-MM-DD" in bad_date.json()["detail"]
    assert bad_url.status_code == 422
    assert "HTTP or HTTPS" in bad_url.json()["detail"]


def test_storage_is_initialized_once_per_database(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    initializations: list[Path] = []
    original = SQLiteStorage.initialize

    def counting(self: SQLiteStorage) -> None:
        initializations.append(self.database_path)
        original(self)

    monkeypatch.setattr(SQLiteStorage, "initialize", counting)
    deps._storage_for.cache_clear()

    create_job(client)
    client.get("/api/jobs")
    client.get("/api/overview")
    client.get("/api/jobs/1")

    assert len(initializations) == 1


def test_storage_cache_is_keyed_by_database_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("JOB_AGENT_DATABASE", str(tmp_path / "a.db"))
    first = deps.get_storage()
    monkeypatch.setenv("JOB_AGENT_DATABASE", str(tmp_path / "b.db"))
    second = deps.get_storage()
    monkeypatch.setenv("JOB_AGENT_DATABASE", str(tmp_path / "a.db"))

    assert first is not second
    assert deps.get_storage() is first
    assert deps.get_job_service(first).storage is first


def test_overview_ranks_and_limits_across_many_jobs(
    client: TestClient, matcher: FakeMatcher
) -> None:
    scores = [5.0, 9.0, 7.0, 9.0, 3.0, 8.0, 6.0, 4.0]
    job_ids = []
    for index, score in enumerate(scores, start=1):
        job_ids.append(
            create_job(client, url=f"https://example.com/jobs/{index}")["id"]
        )
        matcher.score_value = score
        assert client.post(f"/api/jobs/{job_ids[-1]}/match").status_code == 201
    create_job(client, url="https://example.com/jobs/unscored")

    data = client.get("/api/overview").json()

    # Highest score first; equal scores ordered by ascending job id; max five.
    assert [item["id"] for item in data["top_matches"]] == [
        job_ids[1], job_ids[3], job_ids[5], job_ids[2], job_ids[6]
    ]
    assert [item["latest_score"] for item in data["top_matches"]] == [9.0, 9.0, 8.0, 7.0, 6.0]
    # Newest first, including a job that has never been scored.
    assert [item["id"] for item in data["recent_jobs"]] == [9, 8, 7, 6, 5]
    assert data["recent_jobs"][0]["latest_score"] is None
    assert data["total_jobs"] == 9 and data["scored_jobs"] == 8
    assert data["average_score"] == 6.4


def test_rejects_non_local_host_header(client: TestClient) -> None:
    assert client.get("/api/health", headers={"Host": "evil.example"}).status_code == 400
    assert client.get("/api/health", headers={"Host": "localhost:5173"}).status_code == 200
    assert client.get("/api/health", headers={"Host": "127.0.0.1:8000"}).status_code == 200


def test_allowed_hosts_are_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOB_AGENT_ALLOWED_HOSTS", "jobs.internal")
    with TestClient(create_app(), base_url="http://jobs.internal") as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/health", headers={"Host": "localhost"}).status_code == 400
