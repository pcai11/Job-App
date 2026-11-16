"""Fake Playwright objects for the browser tests. No browser is launched or downloaded.

The fakes record which thread each call happens on (``Trace.threads``) so tests can prove
that all Playwright work stays on one thread, and can simulate a user closing the window.
"""

import threading
from pathlib import Path

from src.browser.session import BrowserSession, BrowserSettings

CLOSED_MESSAGE = "Target page, context or browser has been closed"


class Trace(list):
    """An ordered event log that also remembers the threads the fakes were called on."""

    def __init__(self) -> None:
        super().__init__()
        self.threads: set[int] = set()

    def touch(self) -> None:
        self.threads.add(threading.get_ident())

    def append(self, item: str) -> None:  # type: ignore[override]
        self.touch()
        super().append(item)


class FakePage:
    def __init__(self, context: "FakeContext") -> None:
        self.context = context
        self.url = "about:blank"
        self.visited: list[str] = []
        self.goto_kwargs: list[dict] = []
        self.brought_to_front = 0

    def goto(self, url: str, **kwargs: object) -> None:
        self.context.events.touch()
        self.context.raise_if_closed()
        if self.context.goto_error:
            raise self.context.goto_error
        self.visited.append(url)
        self.goto_kwargs.append(kwargs)
        self.url = url
        self.context.events.append(f"goto {url}")

    def bring_to_front(self) -> None:
        self.context.events.touch()
        self.context.raise_if_closed()
        self.brought_to_front += 1


class FakeContext:
    def __init__(self, events: Trace, with_page: bool = True, goto_error: Exception | None = None,
                 wait_error: Exception | None = None, close_error: Exception | None = None) -> None:  # fmt: skip
        self.events, self.goto_error, self.wait_error, self.close_error = events, goto_error, wait_error, close_error
        self.closed = False
        self.pages = [FakePage(self)] if with_page else []
        self.waited: list[tuple[str, float]] = []

    def raise_if_closed(self) -> None:
        if self.closed:
            raise RuntimeError(CLOSED_MESSAGE)

    def simulate_user_closing_the_window(self) -> None:
        """The browser disappears without the program asking: later calls raise."""
        self.closed = True

    def new_page(self) -> FakePage:
        self.events.touch()
        self.raise_if_closed()
        page = FakePage(self)
        self.pages.append(page)
        self.events.append("new_page")
        return page

    def cookies(self) -> list:
        self.events.touch()
        self.raise_if_closed()
        return []

    def wait_for_event(self, name: str, timeout: float = 30000) -> None:
        self.waited.append((name, timeout))
        if self.wait_error:
            raise self.wait_error

    def close(self) -> None:
        self.events.append("context.close")
        self.closed = True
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
    def __init__(self, events: Trace, **context_options: object) -> None:
        self.events = events
        self.launches: list[dict] = []
        self.launch_error: Exception | None = None
        self.context = FakeContext(events, **context_options)  # type: ignore[arg-type]
        self.chromium = FakeChromium(self)

    def stop(self) -> None:
        self.events.append("playwright.stop")


class Rig:
    """A session wired to a fake Playwright, with an ordered event log.

    By default every start hands back the same fake Playwright. With
    ``fresh_each_start`` each start gets a new one (as a real restart would), kept in
    ``playwrights``; ``playwright`` is always the latest.
    """

    def __init__(self, profile: Path, *, fresh_each_start: bool = False, **context_options: object) -> None:
        self.events = Trace()
        self.context_options = context_options
        self.fresh_each_start = fresh_each_start
        self.playwright = FakePlaywright(self.events, **context_options)
        self.playwrights = [self.playwright]
        self.starts = 0
        self.settings = BrowserSettings(profile_dir=profile)

    def starter(self) -> FakePlaywright:
        self.starts += 1
        self.events.append("start")
        if self.fresh_each_start and self.starts > 1:
            self.playwright = FakePlaywright(self.events, **self.context_options)
            self.playwrights.append(self.playwright)
        return self.playwright

    def session(self, settings: BrowserSettings | None = None) -> BrowserSession:
        return BrowserSession(settings or self.settings, starter=self.starter)
