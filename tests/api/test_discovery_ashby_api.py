"""Ashby through the existing discovery endpoint and CLI: fake Ashby (and Greenhouse / Lever) over MockTransport, temp database and config."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from fake_ashby import FakeAshby, posting
from fake_greenhouse import FakeGreenhouse, entry
from fake_lever import FakeLever
from fake_lever import posting as lever_posting
from src.api.app import create_app
from src.api.deps import get_ashby_client, get_greenhouse_client, get_lever_client
from src.main import app as cli_app
from src.storage import SQLiteStorage

PREFERENCES = {"job_titles": ["Software Engineer", "Backend Software Engineer"], "minimum_salary": 100000}


class Env:
    def __init__(self) -> None:
        self.database = Path(os.environ["JOB_AGENT_DATABASE"])
        self.discovery = Path(os.environ["JOB_AGENT_DISCOVERY"])
        self.preferences = Path(os.environ["JOB_AGENT_PREFERENCES"])
        self.ashby, self.lever, self.greenhouse = FakeAshby(), FakeLever(), FakeGreenhouse()

    def config(self, **sources: list[str]) -> None:
        data: dict = {}
        if "boards" in sources:
            data["greenhouse"] = {"boards": sources["boards"]}
        if "sites" in sources:
            data["lever"] = {"sites": sources["sites"]}
        if "ashby" in sources:
            data["ashby"] = {"boards": sources["ashby"]}
        self.discovery.write_text(json.dumps(data), encoding="utf-8")

    def jobs(self):
        return SQLiteStorage(self.database).list_jobs()

    @property
    def other_requests(self) -> list:
        return [*self.lever.requests, *self.greenhouse.requests]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Env:
    environment = Env()
    environment.preferences.write_text(json.dumps(PREFERENCES), encoding="utf-8")
    monkeypatch.setattr("src.discovery.service.time.sleep", lambda _: None)
    monkeypatch.setattr("src.main.GreenhouseClient", environment.greenhouse.client)
    monkeypatch.setattr("src.main.LeverClient", environment.lever.client)
    monkeypatch.setattr("src.main.AshbyClient", environment.ashby.client)
    return environment


@pytest.fixture
def client(env: Env):
    app = create_app()
    app.dependency_overrides[get_greenhouse_client] = lambda: env.greenhouse.client()
    app.dependency_overrides[get_lever_client] = lambda: env.lever.client()
    app.dependency_overrides[get_ashby_client] = lambda: env.ashby.client()
    with TestClient(app, base_url="http://localhost") as test_client:
        yield test_client


def post(client: TestClient, body: dict):
    return client.post("/api/discovery/run", json=body)


# ----------------------------------------------------------------------------- API


def test_ashby_discovery_is_a_dry_run_by_default_and_reports_its_source(env: Env, client: TestClient) -> None:
    env.ashby.add_board("acme", [posting("a"), posting("b", title="Software Engineering Intern")])

    response = post(client, {"source": "ashby", "board": "acme"})

    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["dry_run"], data["sources"], data["boards"]) == (True, ["ashby"], ["acme"])
    assert (data["jobs_listed"], data["prefiltered_out"], data["jobs_added"]) == (2, 1, 1)
    assert data["added"][0]["source"] == "ashby" and data["added"][0]["job_id"] is None
    assert data["per_source"]["ashby"]["jobs_added"] == 1
    assert not env.database.exists()  # a dry run never creates or writes the database
    assert env.ashby.paths == ["/posting-api/job-board/acme"] and env.other_requests == []  # only Ashby was asked


def test_a_real_ashby_run_saves_jobs_that_show_their_source_in_the_jobs_api(env: Env, client: TestClient) -> None:
    env.ashby.add_board("acme", [posting("a")])

    first = post(client, {"source": "ashby", "board": "acme", "dry_run": False}).json()
    again = post(client, {"source": "ashby", "board": "acme", "dry_run": False}).json()

    assert first["jobs_added"] == 1 and (again["jobs_added"], again["duplicates_skipped"]) == (0, 1)
    listed = client.get("/api/jobs").json()
    assert [(j["source"], j["status"], j["company"], j["external_id"]) for j in listed] == [("ashby", "DISCOVERED", "acme", "acme/a")]


def test_ashby_boards_come_from_the_config_when_no_board_is_named(env: Env, client: TestClient) -> None:
    env.config(ashby=["acme", "globex"])
    env.ashby.add_board("acme", [posting("a")])
    env.ashby.add_board("globex", [posting("g", board="globex")])

    data = post(client, {"source": "ashby"}).json()

    assert data["boards"] == ["acme", "globex"] and data["jobs_added"] == 2


def test_all_runs_every_configured_source_and_attributes_each_job(env: Env, client: TestClient) -> None:
    env.config(boards=["gh"], sites=["lv"], ashby=["ab"])
    env.greenhouse.add_board("gh", [entry(1)])
    env.lever.add_site("lv", [lever_posting(5)])
    env.ashby.add_board("ab", [posting("z", board="ab")])

    data = post(client, {"source": "all", "dry_run": False}).json()

    assert data["sources"] == ["greenhouse", "lever", "ashby"]
    assert data["boards"] == ["greenhouse:gh", "lever:lv", "ashby:ab"] and data["jobs_added"] == 3
    assert {k: v["jobs_added"] for k, v in data["per_source"].items()} == {"greenhouse": 1, "lever": 1, "ashby": 1}
    assert sorted(j.source for j in env.jobs()) == ["ashby", "greenhouse", "lever"]


def test_all_with_only_ashby_configured_skips_the_others(env: Env, client: TestClient) -> None:
    env.config(ashby=["acme"])
    env.ashby.add_board("acme", [posting("a")])

    data = post(client, {"source": "all"}).json()

    assert data["sources"] == ["ashby"] and env.other_requests == []


def test_greenhouse_and_lever_stay_independent_of_ashby(env: Env, client: TestClient) -> None:
    env.greenhouse.add_board("gh", [entry(1)])
    env.lever.add_site("lv", [lever_posting(1)])

    assert post(client, {"board": "gh"}).json()["sources"] == ["greenhouse"]
    assert post(client, {"source": "lever", "site": "lv"}).json()["sources"] == ["lever"]
    assert env.ashby.requests == []


@pytest.mark.parametrize(
    ("body", "config", "message"),
    [
        ({"source": "all", "board": "x"}, {"ashby": ["a"]}, "narrow one source"),
        ({"source": "ashby", "site": "x"}, None, "Lever option"),
        ({"source": "lever", "board": "x"}, None, "Greenhouse option"),
        ({"source": "ashby", "board": "bad name"}, None, "not a valid Ashby board name"),
        ({"source": "ashby"}, {"boards": ["a"]}, "No Ashby boards are listed"),
        ({"source": "ashby"}, None, "No discovery configuration"),
    ],
)
def test_bad_requests_and_missing_configuration_are_422_and_nothing_is_fetched(env: Env, client: TestClient, body: dict, config: dict | None, message: str) -> None:
    if config is not None:
        env.config(**config)

    response = post(client, body)

    assert response.status_code == 422 and message in response.text
    assert env.ashby.requests == [] and env.other_requests == [] and not env.database.exists()


def test_a_malformed_ashby_config_is_reported(env: Env, client: TestClient) -> None:
    env.config(ashby=["not a board"])

    response = post(client, {"source": "ashby"})

    assert response.status_code == 422 and "valid Ashby board name" in response.text


def test_board_errors_are_reported_not_fatal(env: Env, client: TestClient) -> None:
    env.ashby.add_board("acme", [posting("a")])

    data = post(client, {"source": "ashby", "board": "nope"}).json()

    assert data["errors"] == ["Board 'nope' was not found; check the board name."] and data["boards_succeeded"] == 0


# ----------------------------------------------------------------------------- CLI

runner = CliRunner()


def test_cli_ashby_dry_run_names_the_source_and_saves_nothing(env: Env) -> None:
    env.config(ashby=["acme"])
    env.ashby.add_board("acme", [posting("a")])

    result = runner.invoke(cli_app, ["discover", "--source", "ashby", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "Ashby boards: 1" in result.output and "nothing was saved" in result.output and "ashby" in result.output
    assert not env.database.exists()


def test_cli_ashby_board_option_needs_no_config_and_saves_by_default(env: Env) -> None:
    env.ashby.add_board("acme", [posting("a")])

    result = runner.invoke(cli_app, ["discover", "--source", "ashby", "--board", "acme"])

    assert result.exit_code == 0, result.output  # the CLI keeps saving unless --dry-run is given
    assert [(j.source, j.external_id) for j in env.jobs()] == [("ashby", "acme/a")]


def test_cli_all_runs_all_three_sources_with_a_per_source_table(env: Env) -> None:
    env.config(boards=["gh"], sites=["lv"], ashby=["ab"])
    env.greenhouse.add_board("gh", [entry(1)])
    env.lever.add_site("lv", [lever_posting(5)])
    env.ashby.add_board("ab", [posting("z", board="ab")])

    result = runner.invoke(cli_app, ["discover", "--source", "all"])

    assert result.exit_code == 0, result.output
    assert "By source" in result.output and sorted(j.source for j in env.jobs()) == ["ashby", "greenhouse", "lever"]


@pytest.mark.parametrize(
    "args",
    [["--source", "all", "--board", "x"], ["--source", "ashby", "--site", "x"], ["--source", "lever", "--board", "x"], ["--source", "ashby", "--board", "bad name"], ["--source", "workday"]],
)
def test_cli_refuses_inconsistent_options(env: Env, args: list[str]) -> None:
    result = runner.invoke(cli_app, ["discover", *args])

    assert result.exit_code == 1 and env.ashby.requests == [] and env.other_requests == []
