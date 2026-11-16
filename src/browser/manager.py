"""A long-lived, visible browser for the API process.

Why a dedicated thread: Playwright's synchronous API is tied to the thread that started
it, while FastAPI runs each synchronous request on a different thread. So one worker
thread owns the browser (the existing ``BrowserSession``, with its profile checks and
lock), and requests queue work to it and wait for the answer. The web server's event
loop is never blocked, and only one browser ever exists for the profile.

The manager opens pages and nothing else: it never fills in, clicks, uploads, or submits.
"""

from __future__ import annotations

import atexit
import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, replace
from typing import Any, TypeVar

from src.browser.session import (
    BrowserClosedError,
    BrowserLaunchError,
    BrowserNavigationError,
    BrowserSession,
    BrowserSettings,
    is_browser_closed_error,
)

#: How often an idle manager checks that the window is still open. When the user closes
#: it, this is how soon the profile lock is released again.
IDLE_CHECK_SECONDS = 2.0
#: How long a request waits for the browser (starting Chromium is the slow part).
REQUEST_TIMEOUT_SECONDS = 90.0

_STOP = object()
T = TypeVar("T")


@dataclass(frozen=True)
class OpenResult:
    url: str
    #: Set when the browser opened but the page failed to load.
    warning: str | None = None


class BrowserManager:
    """Owns one visible, persistent-profile browser for the lifetime of the process."""

    def __init__(
        self,
        settings_factory: Callable[[], BrowserSettings] = BrowserSettings.from_environment,
        *,
        starter: Callable[[], Any] | None = None,
        idle_check_seconds: float = IDLE_CHECK_SECONDS,
        request_timeout: float = REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        self._settings_factory = settings_factory
        self._starter = starter
        self._idle_check_seconds = idle_check_seconds
        self._request_timeout = request_timeout
        self._guard = threading.Lock()  # protects the thread's creation and shutdown
        self._tasks: queue.Queue[Any] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._registered_atexit = False
        self._session: BrowserSession | None = None  # only ever touched by the worker thread

    # ------------------------------------------------------------------ public API

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def open_url(self, url: str) -> OpenResult:
        """Open ``url`` in a new tab of the visible browser, starting it if needed.

        Safe to call from any thread. Raises the ``Browser*Error`` classes from
        ``src.browser.session`` for setup and launch problems. A page that fails to
        load is not an error: the result carries a ``warning`` and the browser stays open.
        """
        return self._call(lambda: self._open(url))

    def close(self) -> None:
        """Close the browser, release the profile, and stop the worker. Safe to repeat."""
        with self._guard:
            thread, self._thread = self._thread, None
            if thread is None or not thread.is_alive():
                return
            self._tasks.put(_STOP)
        thread.join(timeout=20)

    # ------------------------------------------------------------------ plumbing

    def _call(self, work: Callable[[], T]) -> T:
        future: Future[T] = Future()
        with self._guard:
            self._ensure_thread()
            self._tasks.put((work, future))
        try:
            return future.result(timeout=self._request_timeout)
        except TimeoutError:
            future.cancel()  # skipped if it has not started yet
            raise BrowserLaunchError(
                "The browser did not respond in time. Close any open job-agent browser window "
                "and try again."
            ) from None

    def _ensure_thread(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._worker, name="browser-manager", daemon=True)
        self._thread.start()
        if not self._registered_atexit:
            self._registered_atexit = True
            atexit.register(self.close)  # never leave a browser behind on a normal exit

    def _worker(self) -> None:
        while True:
            try:
                item = self._tasks.get(timeout=self._idle_check_seconds)
            except queue.Empty:
                self._release_if_closed()
                continue
            if item is _STOP:
                break
            work, future = item
            if not future.set_running_or_notify_cancel():
                continue  # the caller gave up while it was queued
            try:
                future.set_result(work())
            except BaseException as exc:  # delivered to the waiting request
                future.set_exception(exc)
        self._discard_session()

    # ------------------------------------------------------------------ worker-thread only

    def _open(self, url: str) -> OpenResult:
        for attempt in (1, 2):
            session = self._ensure_session()
            try:
                session.open_tab(url)
                return OpenResult(url)
            except BrowserNavigationError as exc:
                return OpenResult(url, warning=str(exc))
            except BrowserClosedError:
                # The user closed the window since the last click: forget it (which also
                # frees the profile lock) and start a fresh browser once.
                self._discard_session()
                if attempt == 2:
                    raise BrowserLaunchError(
                        "The browser closed again as it was opening. Please try again."
                    ) from None
        raise AssertionError("unreachable")

    def _ensure_session(self) -> BrowserSession:
        if self._session is None:
            # Always visible: this browser exists so that you can see and use it.
            settings = replace(self._settings_factory(), headless=False)
            session = BrowserSession(settings, starter=self._starter)
            session.start()  # raises Browser*Error and cleans up after itself on failure
            self._session = session
        return self._session

    def _discard_session(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            session.close()

    def _release_if_closed(self) -> None:
        """Idle check: if the user closed the window, free the profile lock again."""
        session = self._session
        if session is None:
            return
        try:
            session.context.cookies()  # a cheap round trip that fails if the browser is gone
        except Exception as exc:
            if is_browser_closed_error(exc):
                self._discard_session()
