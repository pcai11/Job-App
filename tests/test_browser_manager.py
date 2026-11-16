"""Tests for the API process's browser manager (fake Playwright; no real browser)."""

import threading
import time
from pathlib import Path

import pytest

from fake_playwright import CLOSED_MESSAGE, Rig
from src.browser.manager import BrowserManager, OpenResult
from src.browser.session import (
    BrowserLaunchError,
    BrowserNotInstalledError,
    BrowserProfileError,
    BrowserProfileInUseError,
    BrowserSettings,
    ProfileLock,
    lock_path,
)

ROOT = Path(__file__).resolve().parents[1]
URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"


@pytest.fixture
def profile(tmp_path: Path) -> Path:
    return tmp_path / "work" / "browser-profile"


@pytest.fixture
def managers():
    """Creates managers and always shuts them down, so no test leaks a worker thread."""
    created: list[BrowserManager] = []

    def make(rig: Rig, **kwargs: object) -> BrowserManager:
        kwargs.setdefault("idle_check_seconds", 30)  # effectively off unless a test wants it
        manager = BrowserManager(lambda: rig.settings, starter=rig.starter, **kwargs)  # type: ignore[arg-type]
        created.append(manager)
        return manager

    yield make
    for manager in created:
        manager.close()


def lock_is_free(profile: Path) -> bool:
    lock = ProfileLock(lock_path(profile))
    try:
        lock.acquire()
    except BrowserProfileInUseError:
        return False
    lock.release()
    return True


# ------------------------------------------------------------------ starting and reusing the browser


def test_nothing_starts_until_a_page_is_requested(profile: Path, managers) -> None:
    rig = Rig(profile)

    manager = managers(rig)

    assert not manager.running and rig.starts == 0 and not profile.exists()


def test_the_first_request_launches_a_visible_persistent_browser_and_opens_the_page(profile: Path, managers) -> None:
    rig = Rig(profile)

    result = managers(rig).open_url(URL)

    assert result == OpenResult(URL, warning=None)
    (launch,) = rig.playwright.launches
    assert launch == {"user_data_dir": str(profile), "headless": False, "no_viewport": True}
    page = rig.playwright.context.pages[0]
    assert page.visited == [URL] and page.brought_to_front == 1
    assert page.goto_kwargs == [{"wait_until": "commit", "timeout": 15_000}]  # returns once navigation starts


def test_the_browser_is_always_visible_even_if_headless_is_configured(profile: Path, managers) -> None:
    rig = Rig(profile)
    rig.settings = BrowserSettings(profile_dir=profile, headless=True)

    managers(rig).open_url(URL)

    assert rig.playwright.launches[0]["headless"] is False


def test_every_playwright_call_happens_on_one_worker_thread(profile: Path, managers) -> None:
    rig = Rig(profile)
    manager = managers(rig)

    manager.open_url(URL)
    manager.open_url(URL + "&x=2")

    assert len(rig.events.threads) == 1
    assert threading.get_ident() not in rig.events.threads  # never the caller's (request) thread


def test_later_requests_reuse_the_browser_and_open_new_tabs(profile: Path, managers) -> None:
    rig = Rig(profile)
    manager = managers(rig)

    manager.open_url(URL)
    manager.open_url("https://example.com/second")
    manager.open_url("https://example.com/third")

    context = rig.playwright.context
    assert rig.starts == 1 and len(rig.playwright.launches) == 1
    assert [page.visited for page in context.pages] == [[URL], ["https://example.com/second"], ["https://example.com/third"]]
    assert all(page.brought_to_front == 1 for page in context.pages)  # the first tab was never navigated away


def test_a_page_you_are_working_on_is_never_replaced(profile: Path, managers) -> None:
    rig = Rig(profile)
    manager = managers(rig)
    manager.open_url(URL)

    manager.open_url("https://example.com/other")

    assert rig.playwright.context.pages[0].visited == [URL]  # still there, untouched


def test_concurrent_requests_from_many_threads_share_one_browser(profile: Path, managers) -> None:
    rig = Rig(profile)
    manager = managers(rig)
    urls = [f"https://example.com/job/{n}" for n in range(8)]
    results: list[OpenResult] = []

    threads = [threading.Thread(target=lambda u=u: results.append(manager.open_url(u))) for u in urls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(r.url for r in results) == sorted(urls)
    assert rig.starts == 1 and len(rig.events.threads) == 1
    assert sorted(v for page in rig.playwright.context.pages for v in page.visited) == sorted(urls)


# ------------------------------------------------------------------ the user closes the window


def test_after_the_user_closes_the_window_the_next_request_starts_a_fresh_browser(profile: Path, managers) -> None:
    rig = Rig(profile, fresh_each_start=True)
    manager = managers(rig)
    manager.open_url(URL)
    first = rig.playwright
    first.context.simulate_user_closing_the_window()

    result = manager.open_url("https://example.com/again")

    assert result.warning is None and rig.starts == 2
    second = rig.playwright
    assert second is not first and second.context.pages[0].visited == ["https://example.com/again"]
    assert rig.events.count("playwright.stop") == 1  # the old browser's driver was shut down properly


def test_a_browser_that_keeps_closing_is_reported_instead_of_looping(profile: Path, managers) -> None:
    rig = Rig(profile, fresh_each_start=True, goto_error=RuntimeError(CLOSED_MESSAGE))
    manager = managers(rig)

    with pytest.raises(BrowserLaunchError, match="closed again"):
        manager.open_url(URL)

    assert rig.starts == 2 and lock_is_free(profile)  # one retry, then a clear error and no stuck lock


def test_an_idle_manager_frees_the_profile_when_the_window_is_closed(profile: Path, managers) -> None:
    rig = Rig(profile)
    manager = managers(rig, idle_check_seconds=0.05)
    manager.open_url(URL)
    assert not lock_is_free(profile)  # held while the browser is open

    rig.playwright.context.simulate_user_closing_the_window()

    deadline = time.monotonic() + 5
    while not lock_is_free(profile) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert lock_is_free(profile)  # `open-browser` can be used again without stopping the API
    assert "playwright.stop" in rig.events


def test_an_idle_check_leaves_an_open_browser_alone(profile: Path, managers) -> None:
    rig = Rig(profile)
    manager = managers(rig, idle_check_seconds=0.02)
    manager.open_url(URL)

    time.sleep(0.3)  # many idle checks

    assert "context.close" not in rig.events and not lock_is_free(profile)
    assert manager.open_url("https://example.com/still-works").warning is None and rig.starts == 1


# ------------------------------------------------------------------ pages that fail to load


def test_a_page_that_fails_to_load_is_a_warning_and_the_browser_stays_open(profile: Path, managers) -> None:
    rig = Rig(profile, goto_error=RuntimeError("net::ERR_NAME_NOT_RESOLVED at https://nope.invalid\n  Call log:\n   - x"))
    manager = managers(rig)

    result = manager.open_url("https://nope.invalid")

    assert result.url == "https://nope.invalid"
    assert result.warning and "ERR_NAME_NOT_RESOLVED" in result.warning and "Call log" not in result.warning
    assert "context.close" not in rig.events and rig.starts == 1  # still open, not restarted


def test_a_dropped_connection_is_not_mistaken_for_a_closed_browser(profile: Path, managers) -> None:
    rig = Rig(profile, goto_error=RuntimeError("net::ERR_CONNECTION_CLOSED at https://example.com/"))
    manager = managers(rig)

    result = manager.open_url("https://example.com/")

    assert result.warning and rig.starts == 1 and "context.close" not in rig.events


# ------------------------------------------------------------------ launch failures


def test_missing_chromium_is_reported_and_the_manager_recovers(profile: Path, managers) -> None:
    rig = Rig(profile, fresh_each_start=True)
    rig.playwright.launch_error = RuntimeError("Executable doesn't exist at C:\\x\\chrome.exe\nplaywright install")
    manager = managers(rig)

    with pytest.raises(BrowserNotInstalledError, match="python -m playwright install chromium"):
        manager.open_url(URL)
    assert lock_is_free(profile) and manager.running  # failed cleanly; the worker is still healthy

    assert manager.open_url(URL).warning is None  # once it is installed, the next click just works


def test_a_profile_held_by_another_session_is_reported_without_starting_playwright(profile: Path, managers) -> None:
    rig = Rig(profile)
    other = ProfileLock(lock_path(profile))
    other.acquire()  # e.g. `python -m src.main open-browser` is running
    manager = managers(rig)
    try:
        with pytest.raises(BrowserProfileInUseError, match="already in use"):
            manager.open_url(URL)
    finally:
        other.release()

    assert rig.starts == 0
    assert manager.open_url(URL).warning is None  # fine once the other session is closed


def test_an_unsafe_profile_folder_is_refused_before_anything_starts(profile: Path) -> None:
    def refuse() -> BrowserSettings:
        raise BrowserProfileError("'C:/Users/x/AppData/Local/Google/Chrome/User Data' is a regular browser profile folder.")

    rig = Rig(profile)
    manager = BrowserManager(refuse, starter=rig.starter, idle_check_seconds=30)
    try:
        with pytest.raises(BrowserProfileError, match="regular browser profile"):
            manager.open_url(URL)
    finally:
        manager.close()

    assert rig.starts == 0


def test_other_launch_failures_surface_as_short_launch_errors(profile: Path, managers) -> None:
    rig = Rig(profile)
    rig.playwright.launch_error = OSError("boom\n   at long.stack.trace")
    manager = managers(rig)

    with pytest.raises(BrowserLaunchError) as excinfo:
        manager.open_url(URL)

    assert "boom" in str(excinfo.value) and "stack.trace" not in str(excinfo.value)


def test_a_slow_start_times_out_with_a_clear_message(profile: Path, managers) -> None:
    rig = Rig(profile)
    release = threading.Event()
    original = rig.starter

    def slow_starter():
        release.wait(10)
        return original()

    manager = BrowserManager(lambda: rig.settings, starter=slow_starter, request_timeout=0.2, idle_check_seconds=30)
    try:
        with pytest.raises(BrowserLaunchError, match="did not respond in time"):
            manager.open_url(URL)
    finally:
        release.set()
        manager.close()


def test_the_test_suite_cannot_start_a_real_browser_through_the_manager(profile: Path) -> None:
    manager = BrowserManager(lambda: BrowserSettings(profile_dir=profile), idle_check_seconds=30)  # no fake starter
    try:
        with pytest.raises(AssertionError, match="real browser"):
            manager.open_url(URL)
        assert manager.running and lock_is_free(profile)  # and the failed attempt left nothing locked
    finally:
        manager.close()


# ------------------------------------------------------------------ shutdown


def test_close_shuts_everything_down_in_order_and_is_repeatable(profile: Path, managers) -> None:
    rig = Rig(profile)
    manager = managers(rig)
    manager.open_url(URL)

    manager.close()
    manager.close()

    assert rig.events[-2:] == ["context.close", "playwright.stop"]
    assert not manager.running and lock_is_free(profile)


def test_closing_a_manager_that_never_started_does_nothing(profile: Path, managers) -> None:
    rig = Rig(profile)

    managers(rig).close()

    assert rig.starts == 0


def test_a_closed_manager_can_be_used_again(profile: Path, managers) -> None:
    rig = Rig(profile, fresh_each_start=True)
    manager = managers(rig)
    manager.open_url(URL)
    manager.close()

    result = manager.open_url("https://example.com/after")

    assert result.warning is None and manager.running and rig.starts == 2


def test_the_manager_only_opens_pages(profile: Path) -> None:
    source = (ROOT / "src" / "browser" / "manager.py").read_text(encoding="utf-8")

    for forbidden in (".fill(", ".click(", ".type(", "set_input_files", ".press(", ".submit"):
        assert forbidden not in source
