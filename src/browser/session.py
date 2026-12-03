"""A visible browser with its own persistent profile, built on Playwright.

This module is infrastructure only. It launches a headed Chromium whose profile lives
in a dedicated project folder, so a login you perform by hand survives closing and
reopening the browser. It does **not** fill forms, upload files, answer questions, or
submit anything, and it never touches your regular Chrome or Edge profile. (Reading a
page's form fields, without changing it, is ``src.browser.inspection``.)

Playwright is imported lazily, so importing this module (and the CLI) works even
when Playwright is not installed.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

DEFAULT_PROFILE_DIR = Path("data/browser-profile")
PROFILE_ENV_VARIABLE = "JOB_AGENT_BROWSER_PROFILE"
INSTALL_BROWSER_COMMAND = "python -m playwright install chromium"


def _now() -> float:
    """The clock used to age inspections (a module function so tests can move it)."""
    return time.monotonic()


class BrowserError(Exception):
    """Base class for browser setup and launch problems."""


class BrowserProfileError(BrowserError):
    """The profile folder is unsafe or unusable."""


class BrowserProfileInUseError(BrowserError):
    """Another browser session is already using this profile."""


class BrowserUnavailableError(BrowserError):
    """The Playwright package is not installed."""


class BrowserNotInstalledError(BrowserError):
    """Playwright is installed but its Chromium download is missing."""


class BrowserLaunchError(BrowserError):
    """The browser failed to start for another reason."""


class BrowserNavigationError(BrowserError):
    """A page could not be loaded. The browser itself is still open."""


class BrowserClosedError(BrowserError):
    """The browser window was closed (usually by the user) while it was in use."""


class InvalidStartURLError(ValueError):
    """The URL to open first is not a plain http(s) address."""


# --------------------------------------------------------------------- profile folder


def configured_profile_dir() -> Path:
    """The profile folder from JOB_AGENT_BROWSER_PROFILE, else data/browser-profile."""
    value = os.environ.get(PROFILE_ENV_VARIABLE, "").strip()
    return Path(value) if value else DEFAULT_PROFILE_DIR


# Where real browsers keep their user data, relative to the usual per-user roots.
_BROWSER_DATA_FOLDERS = [
    ("Google", "Chrome"),
    ("Google", "Chrome Beta"),
    ("Google", "Chrome SxS"),
    ("Microsoft", "Edge"),
    ("Microsoft Edge",),
    ("Chromium",),
    ("BraveSoftware",),
    ("Vivaldi",),
    ("Opera Software",),
    ("google-chrome",),
    ("chromium",),
    ("microsoft-edge",),
]


def _regular_browser_dirs() -> list[Path]:
    """Folders holding your everyday browser profiles, which must never be used."""
    home = Path.home()
    roots = [
        home / "AppData" / "Local",
        home / "AppData" / "Roaming",
        home / ".config",
        home / "Library" / "Application Support",
    ]
    for variable in ("LOCALAPPDATA", "APPDATA"):
        value = os.environ.get(variable)
        if value:
            roots.append(Path(value))
    return [root.joinpath(*folder) for root in roots for folder in _BROWSER_DATA_FOLDERS]


def _normalized(path: Path) -> Path:
    return Path(os.path.normcase(str(path)))


def _overlaps(a: Path, b: Path) -> bool:
    a, b = _normalized(a), _normalized(b)
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def resolve_profile_dir(path: Path | str) -> Path:
    """An absolute, safe profile folder path (relative paths resolve from the cwd).

    Refuses the filesystem root, anything that is, sits inside, or contains a regular
    Chrome/Edge/Chromium/Brave/Vivaldi/Opera data folder, and paths that are files.
    """
    resolved = Path(os.path.expanduser(str(path))).resolve()
    if resolved.parent == resolved:
        raise BrowserProfileError("The browser profile folder cannot be a filesystem root.")
    for protected in _regular_browser_dirs():
        if _overlaps(resolved, protected):
            raise BrowserProfileError(
                f"'{resolved}' is, or is next to, a regular browser profile folder. "
                "Use a dedicated folder such as data/browser-profile instead."
            )
    if resolved.exists() and not resolved.is_dir():
        raise BrowserProfileError(f"The browser profile path '{resolved}' is not a folder.")
    return resolved


def prepare_profile_dir(profile_dir: Path) -> Path:
    """Create the profile folder (and parents) if needed."""
    try:
        profile_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BrowserProfileError(
            f"Cannot create the browser profile folder '{profile_dir}': {exc}"
        ) from exc
    return profile_dir


def lock_path(profile_dir: Path) -> Path:
    """The lock file sits beside the profile folder, never inside the browser's data."""
    return profile_dir.parent / f"{profile_dir.name}.lock"


# --------------------------------------------------------------------- one session per profile


def _lock_file(handle: Any) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_file(handle: Any) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class ProfileLock:
    """An operating-system lock, so only one session can use a profile at a time.

    The OS releases it automatically if the process dies, so a crash cannot leave a
    profile permanently locked.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: Any = None

    def acquire(self) -> None:
        if self._handle is not None:
            raise BrowserProfileInUseError("This session already holds the browser profile.")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.path, "a+b")  # noqa: SIM115 - kept open while locked
        except OSError as exc:
            raise BrowserProfileError(f"Cannot create the profile lock '{self.path}': {exc}") from exc
        try:
            _lock_file(handle)
        except OSError:
            handle.close()
            raise BrowserProfileInUseError(
                "The browser profile is already in use by another job-agent browser session "
                "(for example one opened from the dashboard). Close that browser window first."
            ) from None
        self._handle = handle

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            _unlock_file(handle)
        finally:
            handle.close()


# --------------------------------------------------------------------- settings and URL


@dataclass(frozen=True)
class BrowserSettings:
    profile_dir: Path
    #: The browser is visible by default. Headless exists only for tooling and tests.
    headless: bool = False

    @classmethod
    def from_environment(cls) -> BrowserSettings:
        return cls(profile_dir=resolve_profile_dir(configured_profile_dir()))


def launch_options(settings: BrowserSettings) -> dict[str, Any]:
    """Arguments for Playwright's launch_persistent_context.

    No ``channel`` is passed, so Playwright's own bundled Chromium is used and an
    installed Chrome or Edge is never launched. ``no_viewport`` lets the window use
    its natural size.
    """
    return {
        "user_data_dir": str(settings.profile_dir),
        "headless": settings.headless,
        "no_viewport": True,
    }


def normalize_start_url(value: str | None) -> str | None:
    """A cleaned http(s) URL to open first, or None. Anything else is rejected."""
    if value is None or not value.strip():
        return None
    text = value.strip()
    candidate = text if "://" in text else f"https://{text}"
    try:
        parts = urlsplit(candidate)
        parts.port  # noqa: B018 - raises ValueError for an invalid port
    except ValueError:
        raise InvalidStartURLError(f"'{value}' is not a valid web address.") from None
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise InvalidStartURLError("Only http:// and https:// addresses can be opened.")
    if parts.username is not None or parts.password is not None:
        raise InvalidStartURLError("Web addresses must not contain a username or password.")
    return candidate


# --------------------------------------------------------------------- the session


def _default_playwright_starter() -> Any:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowserUnavailableError(
            "The Playwright package is not installed. Install the project dependencies "
            f'(python -m pip install -e ".[dev]"), then the browser ({INSTALL_BROWSER_COMMAND}).'
        ) from exc
    return sync_playwright().start()


def _translate_launch_error(exc: Exception) -> BrowserError:
    text = str(exc)
    lowered = text.lower()
    if "executable doesn't exist" in lowered or "playwright install" in lowered:
        return BrowserNotInstalledError(
            "Playwright's Chromium browser is not installed. Run: " + INSTALL_BROWSER_COMMAND
        )
    if "processsingleton" in lowered or "already in use" in lowered:
        return BrowserProfileInUseError(
            "The browser profile is already open in another browser window. Close it first."
        )
    first_line = text.strip().splitlines()[0] if text.strip() else "no details"
    return BrowserLaunchError(f"The browser could not be started ({type(exc).__name__}): {first_line}")


def is_browser_closed_error(exc: BaseException) -> bool:
    """True when Playwright says the browser/context/page is gone.

    Deliberately narrow: a page load that fails with e.g. ``ERR_CONNECTION_CLOSED`` is a
    network problem, not a closed browser.
    """
    return type(exc).__name__ == "TargetClosedError" or "has been closed" in str(exc)


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else type(exc).__name__


class BrowserSession:
    """A persistent-profile browser for the lifetime of a ``with`` block.

    Only one session can hold a given profile at a time; a second one raises
    ``BrowserProfileInUseError``. Everything is released on exit, even after errors.
    """

    def __init__(
        self,
        settings: BrowserSettings,
        *,
        starter: Callable[[], Any] | None = None,
    ) -> None:
        self.settings = settings
        self._starter = starter or _default_playwright_starter
        self._lock = ProfileLock(lock_path(settings.profile_dir))
        self._playwright: Any = None
        self._context: Any = None
        #: Tabs this session opened, by the address they were opened for. Read-only
        #: inspection looks at these and only these, never at a tab you opened yourself.
        self._opened_tabs: dict[str, Any] = {}
        #: For each of those tabs that was inspected: the tab and the address it showed then.
        #: Assisted autofill only acts on a tab that was inspected and has not moved since.
        self._inspected: dict[str, tuple[Any, str]] = {}
        #: When each of those inspections happened (``_now`` time), so a write can refuse a stale one.
        self._inspected_at: dict[str, float] = {}

    @property
    def context(self) -> Any:
        if self._context is None:
            raise BrowserError("The browser has not been started.")
        return self._context

    def __enter__(self) -> BrowserSession:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def start(self) -> None:
        if self._context is not None or self._playwright is not None:
            raise BrowserError("The browser session is already started.")
        prepare_profile_dir(self.settings.profile_dir)
        self._lock.acquire()
        try:
            self._playwright = self._starter()
            try:
                self._context = self._playwright.chromium.launch_persistent_context(
                    **launch_options(self.settings)
                )
            except BrowserError:
                raise
            except Exception as exc:
                raise _translate_launch_error(exc) from exc
        except BaseException:
            self.close()
            raise

    def open(self, url: str | None = None) -> Any:
        """The first tab, navigated to ``url`` if given. A failed load leaves the browser open."""
        context = self.context
        page = context.pages[0] if context.pages else context.new_page()
        if url:
            try:
                page.goto(url)
            except Exception as exc:
                first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
                raise BrowserNavigationError(f"Could not load {url}: {first_line}") from exc
        return page

    def open_tab(self, url: str, *, timeout_ms: float = 15_000) -> Any:
        """Open ``url`` in a tab and bring the window forward.

        A blank tab (such as the one a fresh browser starts with) is reused; otherwise a
        new tab is opened, so a page you are working on is never replaced. Returns as
        soon as the navigation has started, so a slow site does not delay the caller.

        Raises ``BrowserClosedError`` if the browser was closed, and
        ``BrowserNavigationError`` if the page could not be loaded (the browser stays open).
        """
        context = self.context
        try:
            page = next((p for p in context.pages if p.url == "about:blank"), None) or context.new_page()
            try:
                page.goto(url, wait_until="commit", timeout=timeout_ms)
            except Exception as exc:
                if is_browser_closed_error(exc):
                    raise
                raise BrowserNavigationError(f"Could not load {url}: {_first_line(exc)}") from exc
            try:
                page.bring_to_front()
            except Exception:
                pass  # raising the window is a nicety; the page is already open
            self._opened_tabs[url] = page
            self._inspected.pop(url, None)  # a freshly opened page has not been inspected
            self._inspected_at.pop(url, None)
            return page
        except BrowserNavigationError:
            raise
        except Exception as exc:
            if is_browser_closed_error(exc):
                raise BrowserClosedError("The browser window was closed.") from exc
            raise

    def tab_for(self, url: str) -> Any | None:
        """The tab this session opened for ``url`` and that is still open, else None.

        Tabs you opened yourself are never returned, so nothing but the intended
        application page can be inspected.
        """
        page = self._opened_tabs.get(url)
        if page is None:
            return None
        try:
            if page.is_closed():
                self._opened_tabs.pop(url, None)
                return None
        except Exception as exc:
            if is_browser_closed_error(exc):
                raise BrowserClosedError("The browser window was closed.") from exc
            raise
        return page

    def mark_inspected(self, url: str, page_url: str) -> None:
        """Record that the tab opened for ``url`` was inspected while showing ``page_url``."""
        page = self._opened_tabs.get(url)
        if page is not None:
            self._inspected[url] = (page, page_url)
            self._inspected_at[url] = _now()

    def inspected_page_url(self, url: str) -> str | None:
        """The address the tab for ``url`` showed when it was inspected, if it still is that tab.

        None when the tab was never inspected, was replaced by a newer one, or was closed.
        """
        entry = self._inspected.get(url)
        if entry is None or self.tab_for(url) is not entry[0]:
            return None
        return entry[1]

    def forget_inspection(self, url: str) -> None:
        """Drop the inspection of the tab for ``url``: nothing is filled or uploaded there until it is inspected again."""
        self._inspected.pop(url, None)
        self._inspected_at.pop(url, None)

    def inspection_age(self, url: str) -> float | None:
        """Seconds since the tab for ``url`` was inspected, or None if it has no valid inspection."""
        if self.inspected_page_url(url) is None:
            return None
        inspected_at = self._inspected_at.get(url)
        return None if inspected_at is None else max(0.0, _now() - inspected_at)

    def wait_until_closed(self) -> None:
        """Block until the user closes the browser."""
        try:
            self.context.wait_for_event("close", timeout=0)
        except Exception as exc:
            if "closed" not in str(exc).lower():
                raise  # an already-closed browser is the normal way to finish

    def close(self) -> None:
        """Close the browser, stop Playwright, and release the profile. Safe to repeat."""
        context, self._context = self._context, None
        playwright, self._playwright = self._playwright, None
        self._opened_tabs.clear()
        self._inspected.clear()
        self._inspected_at.clear()
        try:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass  # already closed by the user
            if playwright is not None:
                try:
                    playwright.stop()
                except Exception:
                    pass
        finally:
            self._lock.release()
