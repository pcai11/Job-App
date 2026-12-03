"""Lever through the existing discovery endpoint and CLI: a fake Lever (and Greenhouse) over MockTransport, temp database and config."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from fake_greenhouse import FakeGreenhouse, entry
from fake_lever import FakeLever, posting
from src.api.app import create_app
from src.api.deps import get_greenhouse_client, get_lever_client
from src.main import app as cli_app
from src.storage import SQLiteStorage

PREFERENCES = {"job_titles": ["Software Engineer", "Backend Software Engineer"], "minimum_salary": 100000}


class Env:
    def __init__(self) -> None:
        self.database = Path(os.environ["JOB_AGENT_DATABASE"])
        self.discovery = Path(os.environ["JOB_AGENT_DISCOVERY"])
        self.preferences = Path(os.environ["JOB_AGENT_PREFERENCES"])
        self.lever, self.greenhouse = FakeLever(), FakeGreenhouse()

    def config(self, boards: list[str] | None = None, sites: list[str] | None = None) -> None:
        data: dict = {}
        if boards is not None:
            data["greenhouse"] = {"boards": boards}
        if sites is not None:
            data["lever"] = {"sites": sites}
        self.discovery.write_text(json.dumps(data), encoding="utf-8")

    def jobs(self):
        return SQLiteStorage(self.database).list_jobs()


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Env:
    environment = Env()
    environment.preferences.write_text(json.dumps(PREFERENCES), encoding="utf-8")
    monkeypatch.setattr("src.discovery.service.time.sleep", lambda _: None)
    monkeypatch.setattr("src.main.GreenhouseClient", environment.greenhouse.client)
    monkeypatch.setattr("src.main.LeverClient", environment.lever.client)
    return environment


@pytest.fixture
def client(env: Env):
    app = create_app()
    app.dependency_overrides[get_greenhouse_client] = lambda: env.greenhouse.client()
    app.dependency_overrides[get_lever_client] = lambda: env.lever.client()
    with TestClient(app, base_url="http://localhost") as test_client:
        yield test_client


def post(client: TestClient, body: dict):
    return client.post("/api/discovery/run", json=body)


# ----------------------------------------------------------------------------- API


def test_lever_discovery_is_a_dry_run_by_default_and_reports_its_source(env: Env, client: TestClient) -> None:
    env.lever.add_site("acme", [posting(1), posting(2, text="Software Engineering Intern")])

    response = post(client, {"source": "lever", "site": "acme"})

    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["dry_run"], data["sources"], data["boards"]) == (True, ["lever"], ["acme"])
    assert (data["jobs_listed"], data["prefiltered_out"], data["jobs_added"]) == (2, 1, 1)
    assert data["added"][0]["source"] == "lever" and data["added"][0]["job_id"] is None
    counts = {k: v for k, v in data["per_source"]["lever"].items() if k in ("boards_attempted", "boards_succeeded", "jobs_listed", "filtered_out", "duplicates_skipped", "jobs_added", "errors")}
    assert counts == {"boards_attempted": 1, "boards_succeeded": 1, "jobs_listed": 2, "filtered_out": 1, "duplicates_skipped": 0, "jobs_added": 1, "errors": 0}
    assert not env.database.exists()  # a dry run never creates or writes the database
    assert env.lever.paths == ["/v0/postings/acme"] and env.greenhouse.requests == []  # only Lever was asked


def test_a_real_lever_run_saves_jobs_that_show_their_source_in_the_jobs_api(env: Env, client: TestClient) -> None:
    env.lever.add_site("acme", [posting(1)])

    data = post(client, {"source": "lever", "site": "acme", "dry_run": False}).json()
    again = post(client, {"source": "lever", "site": "acme", "dry_run": False}).json()

    assert data["jobs_added"] == 1 and (again["jobs_added"], again["duplicates_skipped"]) == (0, 1)
    listed = client.get("/api/jobs").json()
    assert [(j["source"], j["status"], j["company"]) for j in listed] == [("lever", "DISCOVERED", "acme")]
    assert listed[0]["external_id"] == "11111111-2222-3333-4444-000000000001"


def test_lever_sites_come_from_the_config_when_no_site_is_named(env: Env, client: TestClient) -> None:
    env.config(sites=["acme", "globex"])
    env.lever.add_site("acme", [posting(1)])
    env.lever.add_site("globex", [posting(2)])

    data = post(client, {"source": "lever"}).json()

    assert data["boards"] == ["acme", "globex"] and data["jobs_added"] == 2


def test_all_runs_every_configured_source_and_attributes_each_job(env: Env, client: TestClient) -> None:
    env.config(boards=["gh"], sites=["acme"])
    env.greenhouse.add_board("gh", [entry(1)])
    env.lever.add_site("acme", [posting(5)])

    data = post(client, {"source": "all", "dry_run": False}).json()

    assert data["jobs_added"] == 2 and {a["source"] for a in data["added"]} == {"greenhouse", "lever"}
    assert data["sources"] == ["greenhouse", "lever"] and data["boards"] == ["greenhouse:gh", "lever:acme"]
    assert {k: v["jobs_added"] for k, v in data["per_source"].items() if v["configured"]} == {"greenhouse": 1, "lever": 1}
    assert data["per_source"]["ashby"]["status"] == "skipped" and data["per_source"]["ashby"]["configured"] is False
    assert sorted(j.source for j in env.jobs()) == ["greenhouse", "lever"]


def test_all_with_only_lever_configured_skips_greenhouse(env: Env, client: TestClient) -> None:
    env.config(sites=["acme"])
    env.lever.add_site("acme", [posting(1)])

    data = post(client, {"source": "all"}).json()

    assert data["sources"] == ["lever"] and env.greenhouse.requests == []


def test_greenhouse_stays_the_default_source(env: Env, client: TestClient) -> None:
    env.greenhouse.add_board("gh", [entry(1)])

    data = post(client, {"board": "gh"}).json()

    assert data["sources"] == ["greenhouse"] and env.lever.requests == []


@pytest.mark.parametrize(
    ("body", "config", "message"),
    [
        ({"source": "all", "board": "x"}, {"boards": ["a"]}, "narrow one source"),
        ({"source": "lever", "board": "x"}, None, "Greenhouse option"),
        ({"source": "greenhouse", "site": "x"}, None, "Lever option"),
        ({"source": "lever", "site": "bad name"}, None, "not a valid Lever site name"),
        ({"source": "lever"}, {"boards": ["a"]}, "No Lever sites are listed"),
        ({"source": "lever"}, None, "No discovery configuration"),
        ({"source": "all"}, {"boards": []}, "No Greenhouse boards, Lever sites or Ashby boards"),
    ],
)
def test_bad_requests_and_missing_configuration_are_422_and_nothing_is_fetched(env: Env, client: TestClient, body: dict, config: dict | None, message: str) -> None:
    if config is not None:
        env.config(**config)

    response = post(client, body)

    assert response.status_code == 422 and message in response.text
    assert env.lever.requests == [] and env.greenhouse.requests == [] and not env.database.exists()


def test_a_malformed_lever_config_is_reported(env: Env, client: TestClient) -> None:
    env.config(sites=["not a site"])

    response = post(client, {"source": "lever"})

    assert response.status_code == 422 and "valid Lever site name" in response.text


def test_site_errors_are_reported_not_fatal(env: Env, client: TestClient) -> None:
    env.lever.add_site("acme", [posting(1)])

    data = post(client, {"source": "lever", "site": "nope"}).json()

    assert data["errors"] == ["Site 'nope' was not found; check the site name."] and data["boards_succeeded"] == 0


# ----------------------------------------------------------------------------- CLI

runner = CliRunner()


def test_cli_lever_dry_run_lists_the_source_and_saves_nothing(env: Env) -> None:
    env.config(sites=["acme"])
    env.lever.add_site("acme", [posting(1)])

    result = runner.invoke(cli_app, ["discover", "--source", "lever", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "Lever sites: 1" in result.output and "Discovery dry run: nothing was saved" in result.output
    assert "lever" in result.output and not env.database.exists()


def test_cli_all_runs_both_sources_with_a_per_source_table(env: Env) -> None:
    env.config(boards=["gh"], sites=["acme"])
    env.greenhouse.add_board("gh", [entry(1)])
    env.lever.add_site("acme", [posting(5)])

    result = runner.invoke(cli_app, ["discover", "--source", "all"])

    assert result.exit_code == 0, result.output
    assert "By source" in result.output and sorted(j.source for j in env.jobs()) == ["greenhouse", "lever"]


@pytest.mark.parametrize(
    "args",
    [["--source", "ashby"], ["--source", "all", "--site", "x"], ["--source", "lever", "--board", "x"], ["--site", "x"], ["--source", "lever", "--site", "bad name"]],
)
def test_cli_refuses_inconsistent_options(env: Env, args: list[str]) -> None:
    result = runner.invoke(cli_app, ["discover", *args])

    assert result.exit_code == 1 and env.lever.requests == [] and env.greenhouse.requests == []
