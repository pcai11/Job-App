"""Source health and run reporting through the API and CLI (fakes over MockTransport, temp database and config)."""

from __future__ import annotations

import json

import httpx
import pytest
from typer.testing import CliRunner

from fake_ashby import posting as ashby_posting
from fake_greenhouse import entry
from fake_lever import posting
from src.api.deps import get_lever_client
from src.main import app as cli_app
from test_discovery_ashby_api import Env, client, env, post  # noqa: F401  (shared fixtures)

runner = CliRunner()
HEALTH = "/api/discovery/health"


def by_source(data: dict) -> dict[str, dict]:
    return {s["source"]: s for s in data["sources"]}


# ----------------------------------------------------------------------------- health endpoint


def test_health_before_any_run_shows_configuration_only_and_fetches_nothing(env: Env, client) -> None:
    env.config(boards=["gh"], ashby=["ab", "ab2"])

    response = client.get(HEALTH)

    assert response.status_code == 200, response.text
    sources = by_source(response.json())
    assert list(sources) == ["greenhouse", "lever", "ashby"]
    assert [(n, s["configured"]) for n, s in sources.items()] == [("greenhouse", True), ("lever", False), ("ashby", True)]
    assert [b["board"] for b in sources["ashby"]["boards"]] == ["ab", "ab2"]
    assert sources["greenhouse"]["last_attempt_at"] is None and sources["greenhouse"]["last_status"] is None
    assert sources["lever"]["closed"].startswith("not exposed")  # what each provider can and cannot tell us is stated
    assert env.ashby.requests == [] and env.other_requests == []


def test_health_without_a_config_file_says_nothing_is_configured(env: Env, client) -> None:
    data = client.get(HEALTH).json()

    assert not any(s["configured"] for s in data["sources"]) and data["config_error"] is None


def test_a_malformed_config_is_reported_without_a_path(env: Env, client) -> None:
    env.discovery.write_text(json.dumps({"lever": {"sites": ["not a site"]}}), encoding="utf-8")

    data = client.get(HEALTH).json()

    assert data["config_error"] and str(env.discovery) not in json.dumps(data) and "not a site" not in json.dumps(data)
    assert not any(s["configured"] for s in data["sources"])


def test_a_real_run_updates_health_and_a_dry_run_does_not(env: Env, client) -> None:
    env.config(sites=["acme"], ashby=["ab"])
    env.lever.add_site("acme", [posting(1), posting(2)])
    env.ashby.add_board("ab", [ashby_posting("a", board="ab")])

    assert post(client, {"source": "all", "dry_run": True}).json()["dry_run"] is True
    assert all(s["last_attempt_at"] is None for s in client.get(HEALTH).json()["sources"])  # a dry run is not recorded

    run = post(client, {"source": "all", "dry_run": False}).json()
    data = client.get(HEALTH).json()
    sources = by_source(data)
    assert (sources["lever"]["last_status"], sources["lever"]["last_retrieved"], sources["ashby"]["last_retrieved"]) == ("success", 2, 1)
    assert sources["lever"]["last_attempt_at"] == sources["lever"]["last_success_at"] and sources["lever"]["last_error"] is None
    assert sources["greenhouse"]["last_attempt_at"] is None  # not configured, never run
    assert sources["lever"]["boards"][0]["board"] == "acme" and sources["lever"]["boards"][0]["last_status"] == "success"
    assert run["status"] == "success"

    env.lever.add_site("acme", [])  # a later dry run sees different data: health must not move
    post(client, {"source": "lever", "dry_run": True})
    assert client.get(HEALTH).json() == data


def test_a_later_failure_is_shown_without_losing_the_last_success(env: Env, client) -> None:
    env.config(sites=["acme"])
    env.lever.add_site("acme", [posting(1)])
    post(client, {"source": "lever", "dry_run": False})
    first = by_source(client.get(HEALTH).json())["lever"]

    env.lever.fail["acme"] = httpx.Response(429, headers={"Retry-After": "5"})
    run = post(client, {"source": "lever", "dry_run": False})
    later = by_source(client.get(HEALTH).json())["lever"]

    assert run.status_code == 200 and run.json()["status"] == "failed"  # a clear result, not a server error
    assert later["last_status"] == "failed" and "rate limiting" in later["last_error"]
    assert later["last_success_at"] == first["last_success_at"] and later["last_retrieved"] is None


# ----------------------------------------------------------------------------- run response


def test_the_run_response_reports_status_times_boards_and_distinguishes_zero_from_failure(env: Env, client) -> None:
    env.config(sites=["quiet", "down"])
    env.lever.add_site("quiet", [])
    env.lever.fail["down"] = httpx.Response(500)

    data = post(client, {"source": "lever"}).json()

    assert data["dry_run"] is True and data["status"] == "partial_success"
    assert data["started_at"] <= data["finished_at"]
    boards = {b["board"]: b for b in data["per_board"]}
    assert (boards["quiet"]["status"], boards["quiet"]["retrieved"], boards["quiet"]["error_summary"]) == ("success", 0, None)
    assert boards["down"]["status"] == "failed" and "HTTP 500" in boards["down"]["error_summary"]
    lever = data["per_source"]["lever"]
    assert (lever["status"], lever["configured"], lever["retrieved"], lever["valid"], lever["malformed"]) == ("partial_success", True, 0, 0, 0)


def test_one_source_failing_in_all_is_a_200_that_keeps_the_others(env: Env, client) -> None:
    env.config(boards=["gh"], sites=["lv"], ashby=["ab"])
    env.greenhouse.add_board("gh", [entry(1)])
    env.lever.fail["lv"] = httpx.Response(500)
    env.ashby.add_board("ab", [ashby_posting("a", board="ab")])

    response = post(client, {"source": "all", "dry_run": False})

    data = response.json()
    assert response.status_code == 200 and data["status"] == "partial_success" and data["jobs_added"] == 2
    assert {n: p["status"] for n, p in data["per_source"].items()} == {"greenhouse": "success", "lever": "failed", "ashby": "success"}
    assert len(data["errors"]) == 1 and "HTTP 500" in data["errors"][0]


def test_an_unexpected_source_crash_is_reported_without_paths_or_traces(env: Env, client) -> None:
    from test_discovery_health import CrashingClient

    env.config(boards=["gh"], sites=["lv"])
    env.greenhouse.add_board("gh", [entry(1)])
    client.app.dependency_overrides[get_lever_client] = lambda: CrashingClient("cannot open C:\\Users\\phill\\.env token=abc123\nTraceback ...")

    response = post(client, {"source": "all", "dry_run": False})

    text = response.text
    assert response.status_code == 200 and response.json()["per_source"]["lever"]["status"] == "failed"
    assert response.json()["per_source"]["greenhouse"]["status"] == "success" and response.json()["jobs_added"] == 1
    for private in ("C:\\\\Users", "phill", "abc123", "Traceback", ".env"):
        assert private not in text, private
    assert "RuntimeError" in text  # the kind of failure is shown, nothing more


def test_a_single_source_that_cannot_run_is_a_clear_error(env: Env, client) -> None:
    env.config(sites=["lv"])
    env.lever.fail["lv"] = httpx.ConnectError("down")

    response = post(client, {"source": "lever"})

    assert response.status_code == 200 and response.json()["status"] == "failed" and response.json()["errors"]
    assert "Network error" in response.json()["errors"][0]


# ----------------------------------------------------------------------------- CLI exit codes


def test_cli_exits_nonzero_when_a_requested_source_fails_but_still_shows_the_others(env: Env) -> None:
    env.config(boards=["gh"], sites=["lv"])
    env.greenhouse.add_board("gh", [entry(1)])
    env.lever.fail["lv"] = httpx.Response(500)

    result = runner.invoke(cli_app, ["discover", "--source", "all"], terminal_width=160)

    assert result.exit_code == 1, result.output
    assert "FAILED" in result.output and "success" in result.output and "not configured" in result.output  # ashby has nothing configured
    assert [j.source for j in env.jobs()] == ["greenhouse"]  # the successful source was saved


def test_cli_exits_zero_for_a_partial_run_and_says_which_board_failed(env: Env) -> None:
    env.config(sites=["good", "missing"])
    env.lever.add_site("good", [posting(1)])

    result = runner.invoke(cli_app, ["discover", "--source", "lever"], terminal_width=160)

    assert result.exit_code == 0, result.output
    assert "partial success" in result.output and "lever/missing" in result.output and "was not found" in result.output
    assert [j.source for j in env.jobs()] == ["lever"]


def test_cli_dry_run_changes_nothing_and_a_zero_job_source_is_a_success(env: Env) -> None:
    env.config(sites=["quiet"])
    env.lever.add_site("quiet", [])

    result = runner.invoke(cli_app, ["discover", "--source", "lever", "--dry-run"], terminal_width=160)

    assert result.exit_code == 0, result.output
    assert not env.database.exists()
    assert "FAILED" not in result.output and "Jobs listed" in result.output


def test_cli_exits_nonzero_when_the_only_requested_source_fails(env: Env) -> None:
    env.config(ashby=["ab"])
    env.ashby.fail["ab"] = httpx.ReadTimeout("slow")

    result = runner.invoke(cli_app, ["discover", "--source", "ashby"], terminal_width=160)

    assert result.exit_code == 1 and "FAILED" in result.output and "timed out" in result.output
