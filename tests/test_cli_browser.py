"""Tests for the `open-browser` CLI command (the browser itself is faked)."""

import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from src.browser.session import (
    BrowserNavigationError,
    BrowserNotInstalledError,
    BrowserProfileInUseError,
)
from src.main import app

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()


class FakeSession:
    """Stands in for BrowserSession and records how the CLI drives it."""

    instances: list["FakeSession"] = []
    enter_error: Exception | None = None
    open_error: Exception | None = None
    wait_error: BaseException | None = None

    def __init__(self, settings) -> None:
        self.settings = settings
        self.opened: list[str | None] = []
        self.waited = False
        self.exited = False
        FakeSession.instances.append(self)

    def __enter__(self) -> "FakeSession":
        if FakeSession.enter_error:
            raise FakeSession.enter_error
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.exited = True

    def open(self, url: str | None = None) -> None:
        self.opened.append(url)
        if FakeSession.open_error:
            raise FakeSession.open_error

    def wait_until_closed(self) -> None:
        self.waited = True
        if FakeSession.wait_error:
            raise FakeSession.wait_error


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> type[FakeSession]:
    FakeSession.instances = []
    FakeSession.enter_error = FakeSession.open_error = FakeSession.wait_error = None
    monkeypatch.setattr("src.main.BrowserSession", FakeSession)
    return FakeSession


def flat(output: str) -> str:
    return output.replace("\n", "")


def test_help_describes_the_command() -> None:
    result = runner.invoke(app, ["open-browser", "--help"])

    assert result.exit_code == 0
    assert "url" in result.output.lower() and "persistent profile" in result.output
    assert "open-browser" in runner.invoke(app, ["--help"]).output


def test_launching_opens_the_dedicated_profile_and_waits_for_the_user(fake, tmp_path: Path) -> None:
    result = runner.invoke(app, ["open-browser"])

    assert result.exit_code == 0, result.output
    (session,) = fake.instances
    assert session.settings.profile_dir == (tmp_path / "browser-profile").resolve()  # from JOB_AGENT_BROWSER_PROFILE
    assert session.settings.headless is False  # a visible browser
    assert session.opened == [None] and session.waited and session.exited
    out = flat(result.output)
    assert f"Browser profile: {session.settings.profile_dir}" in out
    assert "Log in to any site yourself" in out and "Nothing is filled in or submitted for you" in out
    assert "Browser closed. Your session is saved in the profile." in out


def test_a_url_is_opened_first(fake) -> None:
    result = runner.invoke(app, ["open-browser", "  linkedin.com/login "])

    assert result.exit_code == 0, result.output
    assert fake.instances[0].opened == ["https://linkedin.com/login"]


@pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///C:/x", "ftp://example.com", "https://u:p@example.com", "chrome://settings"])
def test_unsafe_addresses_are_rejected_before_any_browser_starts(fake, url: str) -> None:
    result = runner.invoke(app, ["open-browser", url])

    assert result.exit_code == 1
    assert "address" in result.output.lower()  # a clear message, not a traceback
    assert "Traceback" not in result.output
    assert fake.instances == []


def test_a_regular_browser_profile_setting_is_refused(
    fake, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("JOB_AGENT_BROWSER_PROFILE", str(home / "AppData/Local/Google/Chrome/User Data"))

    result = runner.invoke(app, ["open-browser"])

    assert result.exit_code == 1
    assert "regular browser profile folder" in flat(result.output)
    assert fake.instances == []
    assert not (home / "AppData").exists()  # nothing was created there


def test_a_profile_already_in_use_is_a_clean_error(fake) -> None:
    fake.enter_error = BrowserProfileInUseError("The browser profile is already in use by another session.")

    result = runner.invoke(app, ["open-browser"])

    assert result.exit_code == 1
    assert "already in use" in result.output and "Traceback" not in result.output
    assert "Browser closed" not in result.output


def test_missing_chromium_tells_you_the_install_command(fake) -> None:
    fake.enter_error = BrowserNotInstalledError("Playwright's Chromium browser is not installed. Run: python -m playwright install chromium")

    result = runner.invoke(app, ["open-browser"])

    assert result.exit_code == 1
    assert "python -m playwright install chromium" in flat(result.output)


def test_a_page_that_will_not_load_is_a_warning_and_the_browser_stays_open(fake) -> None:
    fake.open_error = BrowserNavigationError("Could not load https://nope.invalid: ERR_NAME_NOT_RESOLVED")

    result = runner.invoke(app, ["open-browser", "https://nope.invalid"])

    assert result.exit_code == 0, result.output
    assert "Warning: Could not load https://nope.invalid" in flat(result.output)
    assert fake.instances[0].waited  # still waiting for the user, who can navigate by hand


def test_ctrl_c_closes_the_browser_cleanly(fake) -> None:
    fake.wait_error = KeyboardInterrupt()

    result = runner.invoke(app, ["open-browser"])

    assert result.exit_code == 0, result.output
    assert "Closing the browser" in result.output
    assert fake.instances[0].exited  # the session was still shut down


def test_error_text_is_not_parsed_as_markup(fake) -> None:
    fake.open_error = BrowserNavigationError("Could not load [bold]x[/bold]")

    result = runner.invoke(app, ["open-browser", "example.com"])

    assert "[bold]x[/bold]" in flat(result.output)


def test_nothing_in_the_command_fills_in_forms_or_submits_anything() -> None:
    import src.browser.session as module

    source = Path(module.__file__).read_text(encoding="utf-8")
    for forbidden in (".fill(", ".click(", ".type(", "set_input_files", ".press(", ".submit"):
        assert forbidden not in source


def test_importing_the_cli_still_works_without_playwright_installed() -> None:
    code = "import sys; sys.modules['playwright'] = None; sys.modules['playwright.sync_api'] = None; import src.main; print('ok')"
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
