"""Tests for the `discover` CLI command.

All HTTP goes to a fake Greenhouse (httpx.MockTransport). The database, preferences and
discovery config are temp files; tests/conftest.py blocks the real ones and real network.
"""

import hashlib
import json
import re
import sqlite3
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from src.main import app
from src.models import ApplicationStatus, JobCreate
from src.profile import ConfigurationError, load_discovery_config
from src.storage import SQLiteStorage
from fake_greenhouse import FakeGreenhouse, detail, entry

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()

PREFERENCES = {
    "job_titles": ["Software Engineer", "Backend Software Engineer", "Platform Engineer"],
    "minimum_salary": 100000,
}


class Env:
    def __init__(self, tmp_path: Path, server: FakeGreenhouse) -> None:
        self.database = tmp_path / "jobs.db"
        self.preferences = tmp_path / "preferences.json"
        self.discovery = tmp_path / "discovery.json"
        self.server = server
        self.sleeps: list[float] = []

    def write_config(self, boards: list[str]) -> None:
        self.discovery.write_text(json.dumps({"greenhouse": {"boards": boards}}), encoding="utf-8")

    def run(self, *args: str):
        return runner.invoke(app, ["discover", *args])

    def jobs(self):
        return SQLiteStorage(self.database).list_jobs()


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Env:
    server = FakeGreenhouse()
    environment = Env(tmp_path, server)
    environment.preferences.write_text(json.dumps(PREFERENCES), encoding="utf-8")
    monkeypatch.setenv("JOB_AGENT_DATABASE", str(environment.database))
    monkeypatch.setenv("JOB_AGENT_PREFERENCES", str(environment.preferences))
    monkeypatch.setenv("JOB_AGENT_DISCOVERY", str(environment.discovery))
    # The CLI builds its own client; hand it one wired to the fake server.
    monkeypatch.setattr("src.main.GreenhouseClient", server.client)
    monkeypatch.setattr("src.discovery.service.time.sleep", environment.sleeps.append)
    return environment


def number_after(output: str, label: str) -> int:
    """The integer on the summary-table line for ``label`` (robust to box-drawing characters)."""
    for line in output.splitlines():
        if label in line:
            numbers = re.findall(r"\d+", line.split(label, 1)[1])
            if numbers:
                return int(numbers[-1])
    raise AssertionError(f"no line with a number for {label!r} in:\n{output}")


# ------------------------------------------------------------------ help and basics


def test_help_lists_the_options() -> None:
    result = runner.invoke(app, ["discover", "--help"])

    assert result.exit_code == 0
    assert "--dry-run" in result.output and "--board" in result.output


def test_discover_appears_in_the_command_list() -> None:
    assert "discover" in runner.invoke(app, ["--help"]).output


# ------------------------------------------------------------------ dry run


def test_dry_run_saves_nothing_and_never_creates_the_database(env: Env) -> None:
    env.server.add_board("acme", [entry(1), entry(2, "Backend Software Engineer", "Remote - US")])
    env.write_config(["acme"])

    result = env.run("--dry-run")

    assert result.exit_code == 0, result.output
    assert "dry run" in result.output.lower() and "nothing was saved" in result.output
    assert number_after(result.output, "Jobs added (not saved)") == 2
    assert "Would be added" in result.output and "Example Corp" in result.output
    assert not env.database.exists()  # not even created
    assert [p.name for p in env.database.parent.glob("*.db*")] == []


def test_dry_run_leaves_an_existing_database_byte_identical_and_still_finds_duplicates(
    env: Env,
) -> None:
    """An old-schema database must not even be upgraded by a dry run."""
    connection = sqlite3.connect(env.database)
    connection.executescript(
        """
        CREATE TABLE jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT NOT NULL, title TEXT NOT NULL,
            url TEXT, normalized_url TEXT, location TEXT, salary_text TEXT,
            description TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'DISCOVERED',
            application_date TEXT, notes TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """
    )
    connection.execute(
        "INSERT INTO jobs (company, title, url, normalized_url, description, created_at, updated_at)"
        " VALUES ('Manual Co', 'Software Engineer', 'https://boards.greenhouse.io/x/jobs/1?gh_jid=1',"
        " 'https://boards.greenhouse.io/x/jobs/1?gh_jid=1', 'By hand', 'now', 'now')"
    )
    connection.commit()
    connection.close()
    before = hashlib.sha256(env.database.read_bytes()).hexdigest()
    env.server.add_board("acme", [entry(1), entry(2)])
    env.write_config(["acme"])

    result = env.run("--dry-run")

    assert result.exit_code == 0, result.output
    assert hashlib.sha256(env.database.read_bytes()).hexdigest() == before
    with sqlite3.connect(env.database) as check:
        columns = [row[1] for row in check.execute("PRAGMA table_info(jobs)")]
    assert "source" not in columns  # the schema upgrade was not applied to the real file
    assert number_after(result.output, "Duplicates skipped") == 1  # the hand-added URL was seen
    assert number_after(result.output, "Jobs added (not saved)") == 1
    assert env.server.detail_requests == ["/v1/boards/acme/jobs/2"]


def test_dry_run_is_clearly_labelled_and_names_the_database(env: Env) -> None:
    env.server.add_board("acme", [entry(1)])

    result = env.run("--dry-run", "--board", "acme")

    assert f"Database: {env.database}" in result.output.replace("\n", "")
    assert "read-only snapshot" in result.output
    assert "Run again without --dry-run" in result.output


# ------------------------------------------------------------------ real runs


def test_a_real_run_saves_jobs_for_review(env: Env) -> None:
    env.server.add_board("acme", [entry(1), entry(2, location="Remote")])
    env.write_config(["acme"])

    result = env.run()

    assert result.exit_code == 0, result.output
    assert number_after(result.output, "Jobs added") == 2
    assert "Added for review" in result.output and "location unconfirmed" in result.output
    assert "python -m src.main jobs --status DISCOVERED" in result.output
    saved = env.jobs()
    assert sorted(job.external_id or "" for job in saved) == ["1", "2"]
    assert {job.status for job in saved} == {ApplicationStatus.DISCOVERED}
    assert {job.source for job in saved} == {"greenhouse"}


def test_running_again_adds_nothing_and_fetches_nothing(env: Env) -> None:
    env.server.add_board("acme", [entry(1), entry(2)])
    env.write_config(["acme"])
    env.run()
    env.server.requests.clear()

    result = env.run()

    assert result.exit_code == 0
    assert number_after(result.output, "Jobs added") == 0
    assert number_after(result.output, "Duplicates skipped") == 2
    assert number_after(result.output, "Details fetched") == 0
    assert env.server.detail_requests == []
    assert len(env.jobs()) == 2


def test_the_listing_caveat_is_always_shown(env: Env) -> None:
    env.server.add_board("acme", [entry(1)])

    assert "not verified as currently open" in env.run("--board", "acme").output


# ------------------------------------------------------------------ board selection and config


def test_board_option_checks_only_that_board(env: Env) -> None:
    env.server.add_board("one", [entry(1)])
    env.server.add_board("two", [entry(2)])
    env.write_config(["one", "two"])

    result = env.run("--board", "two")

    assert result.exit_code == 0, result.output
    assert env.server.list_requests == ["/v1/boards/two/jobs"]
    assert "Boards: 1 from --board" in result.output.replace("\n", "")
    assert [job.external_id for job in env.jobs()] == ["2"]


def test_board_option_works_without_any_config_file(env: Env) -> None:
    env.server.add_board("acme", [entry(1)])
    assert not env.discovery.exists()

    result = env.run("--board", "  acme  ")

    assert result.exit_code == 0, result.output
    assert env.server.list_requests == ["/v1/boards/acme/jobs"]


def test_all_configured_boards_are_checked_in_order(env: Env) -> None:
    for token, job_id in (("a", 1), ("b", 2), ("c", 3)):
        env.server.add_board(token, [entry(job_id)])
    env.write_config(["a", "b", "c"])

    result = env.run()

    assert env.server.list_requests == ["/v1/boards/a/jobs", "/v1/boards/b/jobs", "/v1/boards/c/jobs"]
    assert number_after(result.output, "Boards attempted") == 3
    assert number_after(result.output, "Boards succeeded") == 3
    assert f"3 from {env.discovery}" in result.output.replace("\n", "")


def test_live_requests_are_paced_by_about_a_third_of_a_second(env: Env) -> None:
    env.server.add_board("acme", [entry(1), entry(2)])
    env.write_config(["acme"])

    env.run()

    assert env.sleeps == [0.3] * len(env.server.requests) and len(env.sleeps) == 3


def test_missing_config_explains_how_to_create_it(env: Env) -> None:
    result = env.run()

    assert result.exit_code == 1
    assert str(env.discovery) in result.output.replace("\n", "")
    assert "discovery.example.json" in result.output and "--board" in result.output
    assert env.server.requests == []
    assert not env.database.exists()


@pytest.mark.parametrize(
    "content, message",
    [
        ("{not json", "Invalid configuration"),
        ('{"greenhouse": {"boards": "figma"}}', "Invalid configuration"),
        ('{"greenhouse": {"boards": [""]}}', "board tokens cannot be blank"),
        ('{"greenhouse": {"boards": ["ok"], "extra": 1}}', "Invalid configuration"),
        ('{"lever": {"boards": ["x"]}}', "Invalid configuration"),
        ('{"greenhouse": {"boards": []}}', "No Greenhouse boards are listed"),
        ("{}", "No Greenhouse boards are listed"),
    ],
)
def test_bad_config_is_a_clear_error_without_network_use(env: Env, content: str, message: str) -> None:
    env.discovery.write_text(content, encoding="utf-8")

    result = env.run()

    assert result.exit_code == 1
    assert message in result.output
    assert env.server.requests == [] and not env.database.exists()


def test_blank_board_option_is_rejected(env: Env) -> None:
    result = env.run("--board", "   ")

    assert result.exit_code == 1 and "--board needs a Greenhouse board token" in result.output


def test_missing_or_invalid_preferences_are_clear_errors(env: Env) -> None:
    env.write_config(["acme"])
    env.preferences.unlink()
    missing = env.run()
    env.preferences.write_text('{"job_titles": 5}', encoding="utf-8")
    invalid = env.run()

    assert missing.exit_code == 1 and "Cannot read configuration file" in missing.output
    assert invalid.exit_code == 1 and "Invalid configuration" in invalid.output
    assert env.server.requests == []


# ------------------------------------------------------------------ summary output


def test_summary_reports_every_counter_and_the_details(env: Env) -> None:
    jobs = [
        entry(1),  # saved
        entry(2, location="Remote"),  # saved, flagged
        entry(3, "Senior Software Engineer"),  # pre-filtered
        entry(4, location="Berlin, Germany"),  # pre-filtered
        entry(5),  # low salary -> filtered by salary
        entry(6),  # detail fails
        entry(7),  # already saved -> duplicate
    ]
    env.server.add_board(
        "acme",
        jobs,
        {
            1: detail(jobs[0]),
            2: detail(jobs[1]),
            5: detail(jobs[4], "<p>Pay range: $60,000 - $80,000 per year</p>"),
            6: detail(jobs[5]),
            7: detail(jobs[6]),
        },
    )
    env.server.detail_errors["acme/6"] = httpx.Response(500)
    env.server.broken_boards["broken"] = httpx.Response(200, text="not json")
    env.write_config(["acme", "missing-board", "broken", "acme"])
    storage = SQLiteStorage(env.database)
    storage.add_job(
        JobCreate(company="X", title="Software Engineer", description="d", url=jobs[6]["absolute_url"])
    )

    result = env.run()

    out = result.output
    assert result.exit_code == 0, out  # board failures do not make the run fail
    assert number_after(out, "Boards attempted") == 3  # the repeated board is skipped
    assert number_after(out, "Boards succeeded") == 1
    assert number_after(out, "Jobs listed") == 7
    assert number_after(out, "Pre-filtered out") == 2
    assert number_after(out, "Duplicates skipped") == 1
    assert number_after(out, "Details fetched") == 3
    assert number_after(out, "Detail failures") == 1
    assert number_after(out, "Filtered by salary") == 1
    assert number_after(out, "Jobs added") == 2
    assert "senior title 1" in out and "non us location 1" in out
    assert "Errors (3)" in out and "Warnings (1)" in out
    assert "Board 'missing-board' was not found" in out.replace("\n", "")
    assert "Invalid JSON" in out.replace("\n", "") and "acme/6" in out.replace("\n", "")
    assert "listed more than once" in out


def test_error_text_is_never_parsed_as_markup(env: Env) -> None:
    result = env.run("--board", "[bold red]x[/]")

    assert "[bold red]x[/]" in result.output.replace("\n", "")  # printed literally


# ------------------------------------------------------------------ error handling and exit codes


def test_one_failing_board_does_not_stop_the_others(env: Env) -> None:
    env.server.broken_boards["down"] = httpx.Response(503)
    env.server.add_board("good", [entry(1)])
    env.write_config(["down", "good"])

    result = env.run()

    assert result.exit_code == 0, result.output
    assert number_after(result.output, "Jobs added") == 1
    assert "Errors (1)" in result.output
    assert [job.external_id for job in env.jobs()] == ["1"]


def test_exit_code_is_1_when_no_board_could_be_checked_but_the_summary_is_still_shown(env: Env) -> None:
    env.server.broken_boards["down"] = httpx.Response(503)
    env.write_config(["down", "missing-board"])

    result = env.run()

    assert result.exit_code == 1
    assert number_after(result.output, "Boards attempted") == 2
    assert number_after(result.output, "Boards succeeded") == 0
    assert "Errors (2)" in result.output


def test_an_empty_but_successful_run_exits_0(env: Env) -> None:
    env.server.add_board("acme", [entry(1, "Senior Software Engineer")])

    result = env.run("--board", "acme")

    assert result.exit_code == 0 and number_after(result.output, "Jobs added") == 0


def test_unexpected_failures_exit_1_with_a_message_not_a_traceback(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.write_config(["acme"])

    def explode(self, boards, dry_run=False):
        raise RuntimeError("boom")

    monkeypatch.setattr("src.discovery.service.DiscoveryService.run", explode)

    result = env.run()

    assert result.exit_code == 1
    assert "Discovery failed unexpectedly (RuntimeError): boom" in result.output
    assert "Traceback" not in result.output


def test_an_unusable_database_is_a_clean_failure(env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    folder = tmp_path / "a-directory.db"
    folder.mkdir()
    monkeypatch.setenv("JOB_AGENT_DATABASE", str(folder))
    env.server.add_board("acme", [entry(1)])

    result = env.run("--board", "acme")

    assert result.exit_code == 1
    assert "Discovery failed unexpectedly (OperationalError)" in result.output
    assert "Traceback" not in result.output


# ------------------------------------------------------------------ config files and conventions


def test_the_starter_list_is_a_valid_config_of_plausible_tokens() -> None:
    config = load_discovery_config(ROOT / "config" / "discovery.example.json")

    boards = config.greenhouse.boards
    assert 15 <= len(boards) <= 20
    assert len(set(boards)) == len(boards)
    assert all(re.fullmatch(r"[a-z0-9][a-z0-9._-]*", board) for board in boards)


def test_discovery_config_loader(tmp_path: Path) -> None:
    path = tmp_path / "discovery.json"
    path.write_text('{"greenhouse": {"boards": ["  figma ", "stripe"]}}', encoding="utf-8")

    assert load_discovery_config(path).greenhouse.boards == ["figma", "stripe"]  # whitespace trimmed
    path.write_text("{}", encoding="utf-8")
    assert load_discovery_config(path).greenhouse.boards == []
    with pytest.raises(ConfigurationError, match="Cannot read configuration file"):
        load_discovery_config(tmp_path / "missing.json")


def test_private_discovery_config_is_gitignored_and_documented() -> None:
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert "config/discovery.json" in ignored
    assert "config/discovery.example.json" not in ignored  # the template stays shareable
    assert "JOB_AGENT_DISCOVERY=config/discovery.json" in env_example
