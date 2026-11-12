"""Tests for the persistent-profile browser infrastructure.

Playwright is replaced by small fakes: no browser is launched or downloaded, no website
is visited, and no real profile folder is used (tests/conftest.py enforces all three).
"""

import subprocess
import sys
from pathlib import Path

import pytest

from src.browser.session import (
    DEFAULT_PROFILE_DIR,
    INSTALL_BROWSER_COMMAND,
    BrowserError,
    BrowserLaunchError,
    BrowserNavigationError,
    BrowserNotInstalledError,
    BrowserProfileError,
    BrowserProfileInUseError,
    BrowserSession,
    BrowserSettings,
    BrowserUnavailableError,
    InvalidStartURLError,
    ProfileLock,
    configured_profile_dir,
    launch_options,
    lock_path,
    normalize_start_url,
    prepare_profile_dir,
    resolve_profile_dir,
)
from src.browser.session import _default_playwright_starter as real_default_starter  # bound before conftest patches it

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ fakes


class FakePage:
    def __init__(self, events: list[str], goto_error: Exception | None = None) -> None:
        self.events, self.goto_error, self.visited = events, goto_error, []

    def goto(self, url: str) -> None:
        if self.goto_error:
            raise self.goto_error
        self.visited.append(url)


class FakeContext:
    def __init__(self, events: list[str], with_page: bool = True, goto_error: Exception | None = None,
                 wait_error: Exception | None = None, close_error: Exception | None = None) -> None:  # fmt: skip
        self.events, self.goto_error, self.wait_error, self.close_error = events, goto_error, wait_error, close_error
        self.pages = [FakePage(events, goto_error)] if with_page else []
        self.waited: list[tuple[str, float]] = []

    def new_page(self) -> FakePage:
        page = FakePage(self.events, self.goto_error)
        self.pages.append(page)
        return page

    def wait_for_event(self, name: str, timeout: float = 30000) -> None:
        self.waited.append((name, timeout))
        if self.wait_error:
            raise self.wait_error

    def close(self) -> None:
        self.events.append("context.close")
        if self.close_error:
            raise self.close_error


class FakeChromium:
    def __init__(self, owner: "FakePlaywright") -> None:
        self.owner = owner

    def launch_persistent_context(self, **kwargs: object) -> FakeContext:
        self.owner.launches.append(kwargs)
        self.owner.events.append("launch")
        if self.owner.launch_error:
            raise self.owner.launch_error
        return self.owner.context


class FakePlaywright:
    def __init__(self, events: list[str], **context_options: object) -> None:
        self.events = events
        self.launches: list[dict] = []
        self.launch_error: Exception | None = None
        self.context = FakeContext(events, **context_options)  # type: ignore[arg-type]
        self.chromium = FakeChromium(self)

    def stop(self) -> None:
        self.events.append("playwright.stop")


class Rig:
    """A session wired to a fake Playwright, with an ordered event log."""

    def __init__(self, profile: Path, **context_options: object) -> None:
        self.events: list[str] = []
        self.playwright = FakePlaywright(self.events, **context_options)
        self.starts = 0
        self.settings = BrowserSettings(profile_dir=profile)

    def starter(self) -> FakePlaywright:
        self.starts += 1
        self.events.append("start")
        return self.playwright

    def session(self, settings: BrowserSettings | None = None) -> BrowserSession:
        return BrowserSession(settings or self.settings, starter=self.starter)


@pytest.fixture
def profile(tmp_path: Path) -> Path:
    return tmp_path / "work" / "browser-profile"


@pytest.fixture
def rig(profile: Path) -> Rig:
    return Rig(profile)


# ------------------------------------------------------------------ configuration


def test_default_profile_is_inside_the_project_data_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JOB_AGENT_BROWSER_PROFILE")

    assert configured_profile_dir() == DEFAULT_PROFILE_DIR == Path("data/browser-profile")


@pytest.mark.parametrize("value", ["", "   "])
def test_a_blank_setting_falls_back_to_the_default(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("JOB_AGENT_BROWSER_PROFILE", value)

    assert configured_profile_dir() == DEFAULT_PROFILE_DIR


def test_the_profile_folder_can_be_overridden(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JOB_AGENT_BROWSER_PROFILE", f"  {tmp_path / 'custom'}  ")

    assert configured_profile_dir() == tmp_path / "custom"
    assert BrowserSettings.from_environment() == BrowserSettings(profile_dir=(tmp_path / "custom").resolve())


def test_settings_default_to_a_visible_browser(profile: Path) -> None:
    assert BrowserSettings(profile_dir=profile).headless is False


def test_launch_options_use_bundled_chromium_and_the_dedicated_profile(profile: Path) -> None:
    options = launch_options(BrowserSettings(profile_dir=profile))

    assert options == {"user_data_dir": str(profile), "headless": False, "no_viewport": True}
    assert "channel" not in options  # never an installed Chrome or Edge
    assert launch_options(BrowserSettings(profile_dir=profile, headless=True))["headless"] is True


# ------------------------------------------------------------------ profile path handling


def test_relative_profile_paths_resolve_from_the_working_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)

    resolved = resolve_profile_dir(Path("data/browser-profile"))

    assert resolved == (tmp_path / "data" / "browser-profile").resolve() and resolved.is_absolute()
    assert not resolved.exists()  # resolving never creates anything


def test_the_projects_own_default_profile_location_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)

    assert resolve_profile_dir(DEFAULT_PROFILE_DIR) == (ROOT / "data" / "browser-profile").resolve()


@pytest.fixture
def fake_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home" / "someone"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    return home


@pytest.mark.parametrize(
    "relative",
    [
        "AppData/Local/Google/Chrome/User Data",
        "AppData/Local/Google/Chrome/User Data/Default",
        "AppData/Local/Google/Chrome",
        "AppData/Local/Microsoft/Edge/User Data",
        "AppData/Local/Microsoft/Edge/User Data/Profile 1",
        "AppData/Local/BraveSoftware/Brave-Browser/User Data",
        ".config/google-chrome",
        ".config/google-chrome/Default",
        ".config/chromium",
        ".config/microsoft-edge",
        "Library/Application Support/Google/Chrome",
        "Library/Application Support/Microsoft Edge",
    ],
)
def test_regular_browser_profiles_are_refused(fake_home: Path, relative: str) -> None:
    with pytest.raises(BrowserProfileError, match="regular browser profile folder"):
        resolve_profile_dir(fake_home / relative)


@pytest.mark.parametrize("relative", ["", "AppData", "AppData/Local", ".config", "Library/Application Support"])
def test_folders_that_contain_regular_profiles_are_refused_too(fake_home: Path, relative: str) -> None:
    with pytest.raises(BrowserProfileError, match="regular browser profile folder"):
        resolve_profile_dir(fake_home / relative)


def test_a_dedicated_folder_next_to_other_things_is_fine(fake_home: Path) -> None:
    for relative in ("projects/job-agent/data/browser-profile", "AppData/Local/job-agent/browser-profile", "Documents/profile"):
        assert resolve_profile_dir(fake_home / relative) == (fake_home / relative).resolve()


def test_the_real_home_folder_is_refused() -> None:
    with pytest.raises(BrowserProfileError):
        resolve_profile_dir(Path.home())


def test_the_filesystem_root_is_refused() -> None:
    with pytest.raises(BrowserProfileError, match="filesystem root"):
        resolve_profile_dir(Path(Path.cwd().anchor))


def test_a_file_is_not_a_profile_folder(tmp_path: Path) -> None:
    file = tmp_path / "not-a-folder"
    file.write_text("x", encoding="utf-8")

    with pytest.raises(BrowserProfileError, match="not a folder"):
        resolve_profile_dir(file)


def test_the_profile_folder_is_created_automatically(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "browser-profile"

    assert prepare_profile_dir(target) == target and target.is_dir()
    assert prepare_profile_dir(target) == target  # idempotent, existing contents untouched


def test_an_uncreatable_profile_folder_is_a_clear_error(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")

    with pytest.raises(BrowserProfileError, match="Cannot create the browser profile folder"):
        prepare_profile_dir(blocker / "browser-profile")


def test_the_lock_file_sits_beside_the_profile_not_inside_it(profile: Path) -> None:
    assert lock_path(profile) == profile.parent / "browser-profile.lock"
    assert profile not in lock_path(profile).parents


# ------------------------------------------------------------------ start URL


@pytest.mark.parametrize(
    "value, expected",
    [
        ("https://www.example.com/login", "https://www.example.com/login"),
        ("http://example.com", "http://example.com"),
        ("  example.com/jobs?id=3  ", "https://example.com/jobs?id=3"),
        ("localhost:8080/x", "https://localhost:8080/x"),
        (None, None),
        ("", None),
        ("   ", None),
    ],
)
def test_start_urls_are_cleaned(value: str | None, expected: str | None) -> None:
    assert normalize_start_url(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "javascript:alert(1)", "file:///C:/Windows/win.ini", "chrome://settings", "about:blank",
        "data:text/html,<h1>x</h1>", "ftp://example.com/x", "mailto:a@example.com",
        "https://user:secret@example.com/", "https://", "http://exa mple.com:notaport",
    ],
)  # fmt: skip
def test_only_plain_web_addresses_can_be_opened(value: str) -> None:
    with pytest.raises(InvalidStartURLError):
        normalize_start_url(value)


# ------------------------------------------------------------------ the profile lock


def test_a_second_lock_on_the_same_profile_is_refused_until_released(profile: Path) -> None:
    first, second = ProfileLock(lock_path(profile)), ProfileLock(lock_path(profile))

    first.acquire()
    with pytest.raises(BrowserProfileInUseError, match="already in use"):
        second.acquire()
    first.release()
    second.acquire()  # free again
    second.release()


def test_one_lock_object_cannot_acquire_twice_and_release_is_idempotent(profile: Path) -> None:
    lock = ProfileLock(lock_path(profile))
    lock.acquire()

    with pytest.raises(BrowserProfileInUseError):
        lock.acquire()
    lock.release()
    lock.release()


def test_locks_for_different_profiles_are_independent(tmp_path: Path) -> None:
    one, two = ProfileLock(tmp_path / "one.lock"), ProfileLock(tmp_path / "two.lock")

    one.acquire()
    two.acquire()
    one.release()
    two.release()


def test_the_lock_is_enforced_across_processes_and_freed_when_the_holder_exits(profile: Path) -> None:
    code = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from pathlib import Path\n"
        "from src.browser.session import ProfileLock\n"
        "lock = ProfileLock(Path(sys.argv[2])); lock.acquire()\n"
        "print('READY', flush=True); sys.stdin.read()\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", code, str(ROOT), str(lock_path(profile))],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "READY"
        mine = ProfileLock(lock_path(profile))
        with pytest.raises(BrowserProfileInUseError):
            mine.acquire()
    finally:
        assert holder.stdin is not None
        holder.stdin.close()
        holder.wait(timeout=20)

    mine.acquire()  # the OS released the dead process's lock
    mine.release()


# ------------------------------------------------------------------ session lifecycle


def test_start_launches_a_persistent_context_on_the_dedicated_profile(rig: Rig, profile: Path) -> None:
    with rig.session():
        assert profile.is_dir()  # created automatically
        assert lock_path(profile).exists()
        (launch,) = rig.playwright.launches
        assert launch == {"user_data_dir": str(profile), "headless": False, "no_viewport": True}


def test_shutdown_closes_the_browser_then_playwright_and_frees_the_profile(rig: Rig) -> None:
    with rig.session():
        assert rig.events == ["start", "launch"]

    assert rig.events == ["start", "launch", "context.close", "playwright.stop"]
    with rig.session():  # the profile can be used again
        pass


def test_a_second_session_on_the_same_profile_is_refused_without_starting_anything(rig: Rig) -> None:
    other = Rig(rig.settings.profile_dir)
    with rig.session():
        with pytest.raises(BrowserProfileInUseError):
            other.session().start()

    assert other.starts == 0  # Playwright was never started for the second session
    assert rig.events[-2:] == ["context.close", "playwright.stop"]  # the first was unaffected


def test_errors_inside_the_with_block_still_clean_up(rig: Rig) -> None:
    with pytest.raises(RuntimeError, match="boom"):
        with rig.session():
            raise RuntimeError("boom")

    assert rig.events[-2:] == ["context.close", "playwright.stop"]
    with rig.session():
        pass


def test_close_is_idempotent_and_tolerates_an_already_closed_browser(profile: Path) -> None:
    rig = Rig(profile, close_error=RuntimeError("Target closed"))
    session = rig.session()
    session.start()

    session.close()
    session.close()

    assert rig.events.count("context.close") == 1 and rig.events.count("playwright.stop") == 1


def test_a_session_cannot_be_started_twice_or_used_before_starting(rig: Rig) -> None:
    session = rig.session()
    with pytest.raises(BrowserError, match="not been started"):
        session.context
    with session:
        with pytest.raises(BrowserError, match="already started"):
            session.start()


def test_headless_is_only_used_when_asked_for(profile: Path) -> None:
    rig = Rig(profile)
    with rig.session(BrowserSettings(profile_dir=profile, headless=True)):
        pass

    assert rig.playwright.launches[0]["headless"] is True


# ------------------------------------------------------------------ launch failures


def test_missing_chromium_is_reported_with_the_install_command(rig: Rig) -> None:
    rig.playwright.launch_error = RuntimeError(
        "BrowserType.launch_persistent_context: Executable doesn't exist at C:\\x\\chrome.exe\n"
        "Looks like Playwright was just installed. Please run: playwright install"
    )

    with pytest.raises(BrowserNotInstalledError) as excinfo:
        rig.session().start()

    assert INSTALL_BROWSER_COMMAND == "python -m playwright install chromium"
    assert INSTALL_BROWSER_COMMAND in str(excinfo.value)
    assert rig.events[-1] == "playwright.stop"
    lock = ProfileLock(lock_path(rig.settings.profile_dir))
    lock.acquire()  # the failed start did not leave the profile locked
    lock.release()


def test_a_profile_already_open_in_chromium_is_reported_as_in_use(rig: Rig) -> None:
    rig.playwright.launch_error = RuntimeError("Failed to create a ProcessSingleton for your profile directory")

    with pytest.raises(BrowserProfileInUseError, match="already open"):
        rig.session().start()


def test_other_launch_failures_are_short_and_name_the_error_type(rig: Rig) -> None:
    rig.playwright.launch_error = OSError("disk exploded\n   at some.very.long.stack.trace (file.js:1:2)")

    with pytest.raises(BrowserLaunchError) as excinfo:
        rig.session().start()

    assert "OSError" in str(excinfo.value) and "disk exploded" in str(excinfo.value)
    assert "stack.trace" not in str(excinfo.value)


def test_a_failed_launch_releases_playwright_and_the_profile(rig: Rig) -> None:
    rig.playwright.launch_error = RuntimeError("nope")

    with pytest.raises(BrowserLaunchError):
        rig.session().start()

    assert rig.events == ["start", "launch", "playwright.stop"]
    rig.playwright.launch_error = None
    with rig.session():  # not stuck behind a stale lock
        pass


def test_a_missing_playwright_package_gives_install_instructions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)  # makes the import fail

    with pytest.raises(BrowserUnavailableError) as excinfo:
        real_default_starter()

    assert "pip install" in str(excinfo.value) and INSTALL_BROWSER_COMMAND in str(excinfo.value)


def test_the_test_suite_cannot_start_a_real_browser(profile: Path) -> None:
    session = BrowserSession(BrowserSettings(profile_dir=profile))  # no fake injected

    with pytest.raises(AssertionError, match="real browser"):
        session.start()

    lock = ProfileLock(lock_path(profile))
    lock.acquire()  # and the failed start did not leave the profile locked
    lock.release()


def test_the_projects_real_browser_profile_cannot_be_used_by_tests() -> None:
    real = ROOT / "data" / "browser-profile"
    rig = Rig(real)

    with pytest.raises(AssertionError, match="real browser profile"):
        rig.session().start()

    assert not real.exists()


# ------------------------------------------------------------------ opening pages


def test_open_reuses_the_first_tab_and_navigates(rig: Rig) -> None:
    with rig.session() as session:
        page = session.open("https://example.com/login")

        assert page is rig.playwright.context.pages[0] and len(rig.playwright.context.pages) == 1
        assert page.visited == ["https://example.com/login"]


def test_open_without_a_url_just_returns_the_page(rig: Rig) -> None:
    with rig.session() as session:
        assert session.open().visited == []


def test_open_creates_a_tab_when_there_is_none(profile: Path) -> None:
    rig = Rig(profile, with_page=False)
    with rig.session() as session:
        session.open("https://example.com")

        assert len(rig.playwright.context.pages) == 1


def test_a_page_that_fails_to_load_is_a_warning_and_the_browser_stays_open(profile: Path) -> None:
    rig = Rig(profile, goto_error=RuntimeError("net::ERR_NAME_NOT_RESOLVED at https://x\n  Call log:\n   - navigating"))
    with rig.session() as session:
        with pytest.raises(BrowserNavigationError) as excinfo:
            session.open("https://x")

        assert "ERR_NAME_NOT_RESOLVED" in str(excinfo.value) and "Call log" not in str(excinfo.value)
        assert "context.close" not in rig.events  # still open: the user can navigate themselves


def test_wait_until_closed_blocks_on_the_close_event_without_a_timeout(rig: Rig) -> None:
    with rig.session() as session:
        session.wait_until_closed()

        assert rig.playwright.context.waited == [("close", 0)]


def test_a_browser_closed_by_the_user_is_a_normal_finish(profile: Path) -> None:
    rig = Rig(profile, wait_error=RuntimeError("Target page, context or browser has been closed"))
    with rig.session() as session:
        session.wait_until_closed()  # does not raise


def test_unexpected_wait_errors_are_not_hidden(profile: Path) -> None:
    rig = Rig(profile, wait_error=RuntimeError("something else broke"))
    with rig.session() as session:
        with pytest.raises(RuntimeError, match="something else broke"):
            session.wait_until_closed()


# ------------------------------------------------------------------ importing does not need Playwright


def test_importing_the_cli_does_not_import_playwright() -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import sys; import src.main; print('playwright' in sys.modules)"],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )  # fmt: skip

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"
