"""A long-lived, visible browser for the API process.

Why a dedicated thread: Playwright's synchronous API is tied to the thread that started
it, while FastAPI runs each synchronous request on a different thread. So one worker
thread owns the browser (the existing ``BrowserSession``, with its profile checks and
lock), and requests queue work to it and wait for the answer. The web server's event
loop is never blocked, and only one browser ever exists for the profile.

The manager opens pages and reads them (read-only inspection). The one thing it can write is
assisted autofill (``autofill_url``), which enters approved answers into text fields, standard
dropdowns and radio groups of a tab it opened and inspected, under the rules in
``src.browser.autofill``, and an explicitly confirmed resume upload (``upload_url``) to one standard
file input of that tab, under the rules in ``src.browser.upload``. It never ticks a checkbox or submits. It can also
read the tab again and report whether the application looks ready for the user's own review (``validate_url``, the
read-only ``src.browser.validation``), which changes nothing.

For multi-step applications it also keeps one in-memory ``ApplicationWorkflow`` per application and tab
(``src.browser.workflow``), and can move to the next step (``advance_url``): after the user's explicit
confirmation, it re-reads the page, verifies a single next-step control and hands it to
``src.browser.navigation``, then inspects the new page. It stops at a final review page and never
sends an application in.
"""

from __future__ import annotations

import atexit
import queue
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, replace
from typing import Any, TypeVar

from src.application_answers import form_fingerprint
from src.browser import session as browser_session
from src.browser.autofill import AutofillRefusedError, AutofillResult, AutofillTarget, autofill_page, same_page
from src.browser.inspection import ApplicationInspection, InspectionError, inspect_page
from src.browser.navigation import (
    NavigationRefusedError,
    assess_live_page,
    click_verified,
    verify_next,
    wait_for_change,
)
from src.browser.validation import (
    ExpectedResume,
    ReadinessReport,
    ValidationContext,
    ValidationTarget,
    unavailable,
    validate_page,
)
from src.browser.workflow import (
    PAGE_HAZARDS,
    ApplicationWorkflow,
    WorkflowRefusedError,
    WorkflowStatus,
    not_started,
)
from src.browser.upload import (
    INSPECTION_MAX_AGE_SECONDS,
    UploadFile,
    UploadRefusedError,
    UploadResult,
    UploadTarget,
    upload_to_page,
)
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


@dataclass(frozen=True)
class AdvanceOutcome:
    """What moving to the next step did. ``inspection`` is the new page's form, when it could be read."""

    advanced: bool
    message: str
    workflow: WorkflowStatus
    inspection: ApplicationInspection | None = None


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
        #: One workflow per application address, for the tab this manager opened. Worker thread only.
        self._workflows: dict[str, ApplicationWorkflow] = {}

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

    def inspect_url(self, url: str, *, job_id: int | None = None) -> ApplicationInspection:
        """Read the form fields of the application page for ``url``, changing nothing.

        Uses the tab this browser already opened for ``url``; if there is none (or it was
        closed) the page is opened first. Tabs you opened yourself are never read. Safe to
        call from any thread. Raises the ``Browser*Error`` classes, and ``InspectionError``
        when the page did not load or could not be read.

        Every inspection also updates the application's multi-step workflow (which step this is, whether it
        looks like the final review page, whether there is a verified next-step control).
        """
        return self._call(lambda: self._inspect(url, job_id))

    def workflow_status(
        self,
        url: str,
        *,
        approved: Mapping[str, str] | None = None,
        uploads: Mapping[str, str] | None = None,
        job_id: int | None = None,
    ) -> WorkflowStatus:
        """Where the application for ``url`` is. Never starts a browser or opens a page.

        Checks that the tab is still the one the workflow belongs to and still shows what was inspected, and
        marks the workflow as needing a new inspection when not. ``approved`` / ``uploads`` map field keys to
        labels (approved answers on the form, resume fields that could take the resume); they are only used to
        report what is still waiting. Safe to call from any thread.
        """
        if not self.running:
            return not_started(url, job_id)  # no browser thread, so no workflow either
        return self._call(lambda: self._workflow_status(url, approved or {}, uploads or {}, job_id))

    def advance_url(
        self,
        url: str,
        *,
        step_fingerprint: str,
        approved: Mapping[str, str],
        uploads: Mapping[str, str],
        skip_unprocessed: bool,
        job_id: int | None = None,
    ) -> AdvanceOutcome:
        """Move the application tab for ``url`` one step forward, after the user's explicit confirmation.

        ``step_fingerprint`` is the step the user confirmed leaving; the move is refused if the tab is not on
        it. Never starts a browser or opens a page. It re-reads the page first and clicks only a single,
        verified next-step control of the application's own form; it never moves on from a final review page, a
        CAPTCHA, a sign-in or an unexpected website, and never submits. The new page is inspected before this
        returns. Raises ``WorkflowRefusedError`` (before clicking anything) when it is not safe. Safe to call
        from any thread.
        """
        return self._call(
            lambda: self._advance(url, step_fingerprint, approved, uploads, skip_unprocessed, job_id)
        )

    def autofill_url(self, url: str, targets: list[AutofillTarget], expected_keys: set[str]) -> AutofillResult:
        """Enter the approved ``targets`` into the application tab for ``url``, then stop.

        Never starts a browser and never opens a page: it acts only on the tab this manager
        opened for ``url`` and inspected, and only while that tab still shows the inspected
        page. Raises ``AutofillRefusedError`` when that is not the case (or the form changed),
        before anything is entered. Safe to call from any thread.
        """
        return self._call(lambda: self._autofill(url, targets, expected_keys))

    def upload_url(
        self, url: str, target: UploadTarget, file: UploadFile, expected_keys: set[str]
    ) -> UploadResult:
        """Attach ``file`` to the one file input ``target`` of the application tab for ``url``.

        Like ``autofill_url`` it never starts a browser, never opens a page, and acts only on the
        tab this manager opened and inspected for ``url`` while that tab still shows the inspected
        page. It also refuses an inspection older than 30 minutes. Raises ``UploadRefusedError``
        (a kind of ``AutofillRefusedError``) before anything is uploaded when it is not safe.
        Safe to call from any thread.
        """
        return self._call(lambda: self._upload(url, target, file, expected_keys))

    def validate_url(
        self,
        url: str,
        targets: list[ValidationTarget],
        expected_keys: set[str],
        resume: ExpectedResume | None,
        *,
        job_id: int | None = None,
    ) -> ReadinessReport:
        """Read the application tab for ``url`` again and report whether it looks ready for the user's own review.

        Strictly read-only (``src.browser.validation``): nothing is filled, selected, uploaded, clicked, navigated or
        submitted. Like a write it never starts a browser or opens a page and uses only the tab this manager opened
        and inspected, under the same expiry rules (a page that moved, a tab that was closed or an inspection older
        than 30 minutes). Those, and a changed form, come back as a ``cannot_validate`` report rather than an error.
        Safe to call from any thread.
        """
        return self._call(lambda: self._validate(url, targets, expected_keys, resume, job_id))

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

    def _inspect(self, url: str, job_id: int | None = None) -> ApplicationInspection:
        for attempt in (1, 2):
            session = self._ensure_session()
            try:
                page = session.tab_for(url)
                opened = page is None
                if page is None:
                    page = session.open_tab(url)
                result = inspect_page(page, requested_url=url, opened_new_tab=opened)
                session.mark_inspected(url, result.page_url)
                self._observe(url, page, result, job_id)
                return result
            except BrowserNavigationError as exc:
                raise InspectionError(str(exc)) from exc
            except BrowserClosedError:
                self._discard_session()  # as in _open: forget the closed window, retry once
                if attempt == 2:
                    raise BrowserLaunchError(
                        "The browser closed again as it was opening. Please try again."
                    ) from None
        raise AssertionError("unreachable")

    def _inspected_tab(self, url: str, did_not: str, refuse: type[AutofillRefusedError]) -> tuple[Any, str]:
        """The tab this manager opened and inspected for ``url``, and the address it showed then.

        Deliberately not ``_ensure_session``: a write never starts a browser or opens a page.
        ``did_not`` finishes "nothing was ..." in the messages. Raises ``refuse`` otherwise.
        """
        session = self._session
        if session is None:
            raise refuse("No application browser window is open. Use Open Application, then Inspect Application.")
        try:
            page = session.tab_for(url)
            if page is None:
                self._release_if_closed()  # tell "the window was closed" from "that tab was closed"
                if self._session is None:
                    raise refuse(f"The browser window was closed, so nothing was {did_not}. Open the application again.")
                raise refuse(
                    "The application tab opened by this app is not open any more. Use Open Application, "
                    "then Inspect Application."
                )
            inspected_page_url = session.inspected_page_url(url)
            if inspected_page_url is None:
                raise refuse("This application tab has not been inspected. Use Inspect Application first.")
            return page, inspected_page_url
        except BrowserClosedError:
            self._discard_session()  # forget the closed window (and free the profile lock)
            raise refuse(f"The browser window was closed, so nothing was {did_not}. Open the application again.") from None

    def _autofill(self, url: str, targets: list[AutofillTarget], expected_keys: set[str]) -> AutofillResult:
        page, inspected_page_url = self._inspected_tab(url, "filled", AutofillRefusedError)
        workflow = self._workflow_for_action(url, page, "filled")
        try:
            result = autofill_page(
                page,
                requested_url=url,
                inspected_page_url=inspected_page_url,
                targets=targets,
                expected_keys=expected_keys,
                form_check=self._form_check(workflow, "filled"),
            )
            workflow.record_autofill(result)
            return result
        except BrowserClosedError:
            self._discard_session()  # forget the closed window (and free the profile lock)
            raise AutofillRefusedError(
                "The browser window was closed, so nothing was filled. Open the application again."
            ) from None

    def _upload(self, url: str, target: UploadTarget, file: UploadFile, expected_keys: set[str]) -> UploadResult:
        page, inspected_page_url = self._inspected_tab(url, "uploaded", UploadRefusedError)
        workflow = self._workflow_for_action(url, page, "uploaded")
        workflow.check_resume_upload(target.field_key, target.replace_existing)  # never a second resume without an explicit confirmation
        session = self._session
        age = session.inspection_age(url) if session is not None else None
        if age is None or age > INSPECTION_MAX_AGE_SECONDS:
            raise UploadRefusedError(
                "The inspection of this application is more than 30 minutes old, so nothing was uploaded. "
                "Use Inspect Application again."
            )
        try:
            result = upload_to_page(
                page,
                requested_url=url,
                inspected_page_url=inspected_page_url,
                target=target,
                file=file,
                expected_keys=expected_keys,
                form_check=self._form_check(workflow, "uploaded"),
            )
            workflow.record_upload(result)
            return result
        except BrowserClosedError:
            self._discard_session()
            raise UploadRefusedError(
                "The browser window was closed, so nothing was uploaded. Open the application again."
            ) from None

    def _validate(
        self,
        url: str,
        targets: list[ValidationTarget],
        expected_keys: set[str],
        resume: ExpectedResume | None,
        job_id: int | None,
    ) -> ReadinessReport:
        session = self._session
        if session is None:
            return unavailable("browser_closed", "No application browser window is open. Use Open Application, then Inspect Application.", job_id=job_id)
        workflow = self._workflows.get(url)
        if workflow is None:
            return unavailable("not_inspected", "This application has not been inspected yet. Use Inspect Application first.", job_id=job_id)
        page = self._refresh_workflow(url, workflow)  # the same tab / page / 30-minute rules as filling and uploading
        step = workflow.current
        context = ValidationContext(
            filled=set(step.filled) if step else set(),
            handled=set(step.handled) if step else set(),
            uploads=dict(step.uploads) if step else {},
            step_index=step.index if step else None,
            step_label=step.label if step else None,
        )
        if page is None or not workflow.valid or step is None:
            return unavailable(workflow.reason or "inspect_needed", workflow.message, job_id=job_id, context=context)
        if workflow.status == "manual_intervention" and workflow.reason in PAGE_HAZARDS:
            return unavailable(workflow.reason, workflow.message, job_id=job_id, context=context)
        inspected_page_url = session.inspected_page_url(url)
        if inspected_page_url is None:
            return unavailable("not_inspected", "This application tab has not been inspected. Use Inspect Application first.", job_id=job_id, context=context)
        if workflow.status == "awaiting_review":
            context.notes.append("This looks like the final review page. Read it through carefully yourself.")
        try:
            return validate_page(
                page,
                requested_url=url,
                inspected_page_url=inspected_page_url,
                targets=targets,
                expected_keys=expected_keys,
                resume=resume,
                context=context,
                job_id=job_id,
                form_check=self._form_check(workflow, "checked"),
            )
        except BrowserClosedError:
            self._discard_session()
            return unavailable("browser_closed", "The browser window was closed. Open the application again, then inspect it.", job_id=job_id, context=context)
        except InspectionError as exc:
            return unavailable("unreadable", f"{exc} Check the browser window, then inspect again.", job_id=job_id, context=context)

    # ------------------------------------------------------------------ multi-step workflow (worker thread only)

    def _observe(self, url: str, page: Any, inspection: ApplicationInspection, job_id: int | None) -> ApplicationWorkflow:
        """Record a fresh inspection of ``page`` in the application's workflow, starting a new one for a new tab."""
        workflow = self._workflows.get(url)
        if workflow is None or workflow.tab is not page or (
            job_id is not None and workflow.job_id is not None and workflow.job_id != job_id
        ):
            workflow = ApplicationWorkflow(url, page, job_id=job_id)  # a different tab is a different application form
            self._workflows[url] = workflow
        elif job_id is not None and workflow.job_id is None:
            workflow.job_id = job_id
        assessment, _ = assess_live_page(page, inspection)
        workflow.observe(inspection, assessment, now=browser_session._now())
        return workflow

    def _workflow_for_action(self, url: str, page: Any, did_not: str) -> ApplicationWorkflow:
        """The workflow a fill or upload belongs to. Refuses when the page is not in a state to be written to."""
        workflow = self._workflows.get(url)
        if workflow is None or workflow.tab is not page:
            raise WorkflowRefusedError(
                "inspect_needed", f"This application tab has not been inspected, so nothing was {did_not}. Use Inspect Application first."
            )
        workflow.require_actions_allowed(did_not)
        return workflow

    @staticmethod
    def _form_check(workflow: ApplicationWorkflow, did_not: str) -> Callable[[ApplicationInspection], None]:
        """Refuse unless the form that is on the page right now is the step the workflow inspected."""

        def check(inspection: ApplicationInspection) -> None:
            if form_fingerprint(inspection.fields) != workflow.fingerprint:
                raise WorkflowRefusedError(
                    "form_changed",
                    f"The form on this step is not the one that was inspected, so nothing was {did_not}. "
                    "Inspect the application again and refresh the answers.",
                )

        return check

    def _refresh_workflow(self, url: str, workflow: ApplicationWorkflow) -> Any | None:
        """Mark the workflow as needing a new inspection if its tab is gone, changed, moved or stale.

        Returns the tab when the workflow's inspection is still good, else None.
        """
        session = self._session
        if session is None:
            workflow.invalidate("browser_closed", "The browser window was closed. Open the application again, then inspect it.")
            return None
        try:
            page = session.tab_for(url)
            if page is None:
                self._release_if_closed()  # tell "the window was closed" from "that tab was closed"
                if self._session is not None:
                    workflow.invalidate("tab_closed", "The application tab was closed. Open the application again, then inspect it.")
                return None
            if page is not workflow.tab:
                workflow.invalidate("tab_changed", "The application is open in a different tab now. Inspect it again.")
                return None
            if not workflow.valid:
                return page
            inspected = session.inspected_page_url(url)
            if inspected is None:
                workflow.invalidate("not_inspected", "This application tab has not been inspected. Inspect it first.")
                return None
            if not same_page(page.url, inspected):
                workflow.invalidate("page_moved", "The page has moved on since it was inspected. Inspect the application again.")
                return None
            age = session.inspection_age(url)
            if age is None or age > INSPECTION_MAX_AGE_SECONDS:
                workflow.invalidate("stale", "The inspection is more than 30 minutes old. Inspect the application again.")
                return None
            return page
        except BrowserClosedError:
            self._discard_session()  # forgets the closed window and invalidates every workflow
            return None
        except Exception as exc:
            if is_browser_closed_error(exc):
                self._discard_session()
                return None
            raise

    def _workflow_status(
        self, url: str, approved: Mapping[str, str], uploads: Mapping[str, str], job_id: int | None
    ) -> WorkflowStatus:
        workflow = self._workflows.get(url)
        if workflow is None:
            return not_started(url, job_id)
        self._refresh_workflow(url, workflow)
        return workflow.snapshot(approved=approved, uploads=uploads, job_id=job_id)

    def _advance(
        self,
        url: str,
        step_fingerprint: str,
        approved: Mapping[str, str],
        uploads: Mapping[str, str],
        skip: bool,
        job_id: int | None,
    ) -> AdvanceOutcome:
        workflow = self._workflows.get(url)
        if self._session is None or workflow is None:
            raise WorkflowRefusedError("inspect_needed", "No inspected application tab is open, so nothing was clicked. Use Open Application, then Inspect Application.")
        page = self._refresh_workflow(url, workflow)
        if page is None or not workflow.valid:
            raise WorkflowRefusedError(workflow.reason or "inspect_needed", f"{workflow.message} Nothing was clicked.")
        session = self._session
        assert session is not None

        # 1. the step the user confirmed is the step the tab is on, and it has been dealt with
        if workflow.fingerprint != step_fingerprint:
            raise WorkflowRefusedError("step_changed", "The application is not on the step you confirmed, so nothing was clicked. Review the current step and confirm again.")
        leaving = workflow.check_ready(approved=approved, uploads=uploads, skip=skip)

        # 2. read the page again: moving on is judged on what is there now, not on what was there earlier
        try:
            inspection = inspect_page(page, requested_url=url, opened_new_tab=False)
            session.mark_inspected(url, inspection.page_url)
            self._observe(url, page, inspection, job_id)
            workflow = self._workflows[url]
            if workflow.fingerprint != step_fingerprint:
                raise WorkflowRefusedError("step_changed", "The form changed while it was being re-read, so nothing was clicked. Review the step and confirm again.")
            if workflow.status == "awaiting_review":
                raise WorkflowRefusedError("final_review", workflow.message + " Nothing was clicked.")
            if workflow.status != "in_progress":
                raise WorkflowRefusedError(workflow.reason or "blocked", f"{workflow.message} Nothing was clicked.")
            assessment = workflow.assessment
            if assessment.next_status != "verified":
                reason = assessment.next_reason or "The next step could not be identified."
                if assessment.next_status == "captcha":
                    raise WorkflowRefusedError("captcha", reason + " Nothing was clicked.")
                code = "ambiguous_next_control" if assessment.next_status == "ambiguous" else "no_next_control"
                message = f"{reason} The app will not guess: advance in the browser yourself, then inspect again."
                workflow.stop_for_manual(code, message)
                raise WorkflowRefusedError(code, message + " Nothing was clicked.")
            blockers = workflow.advance_blockers()
            if blockers:
                raise WorkflowRefusedError("cannot_advance", blockers[0] + " Nothing was clicked.")
            fresh, frames = assess_live_page(page, inspection)
            if (fresh.next_status, fresh.next_frame, fresh.next_control) != ("verified", assessment.next_frame, assessment.next_control):
                raise WorkflowRefusedError("step_changed", "The page's buttons changed while they were being read, so nothing was clicked. Inspect again.")
            before_url, before_fingerprint, before_tabs = page.url, workflow.fingerprint, len(page.context.pages)
            target = verify_next(frames, fresh)  # reads the control once more; clicks nothing
        except NavigationRefusedError:
            raise
        except BrowserClosedError:
            self._discard_session()
            raise WorkflowRefusedError("browser_closed", "The browser window was closed, so nothing was clicked. Open the application again.") from None

        # 3. the one click. From here on the page is changing, so nothing may be filled until it is inspected.
        workflow.begin_transition(leaving)
        session.forget_inspection(url)
        try:
            click_verified(target)
            wait_for_change(page, url, before_url, before_fingerprint)
            popup = len(page.context.pages) > before_tabs
        except BrowserClosedError:
            self._discard_session()
            raise WorkflowRefusedError("browser_closed", "The browser window was closed while moving on. Open the application again.") from None
        except Exception as exc:
            if is_browser_closed_error(exc):
                self._discard_session()
                raise WorkflowRefusedError("browser_closed", "The browser window was closed while moving on. Open the application again.") from None
            workflow.failed_transition(
                "click_failed",
                "The Next button could not be clicked, or the page did not respond. Check the browser window, then inspect again.",
            )
            return AdvanceOutcome(False, workflow.message, workflow.snapshot(approved=approved, uploads=uploads, job_id=job_id))

        # 4. look at where the click led, before reading anything on a page that may belong to someone else
        if not workflow.url_related(page.url):
            workflow.failed_transition(
                "external_redirect",
                "Moving on took the application tab to a different website. Nothing was read or filled there. "
                "Go back to the application in the browser, then inspect again.",
            )
            return AdvanceOutcome(False, workflow.message, workflow.snapshot(approved=approved, uploads=uploads, job_id=job_id))

        # 5. inspect the new page, so every later fill or upload starts from a fresh reading
        try:
            new_inspection = inspect_page(page, requested_url=url, opened_new_tab=False)
        except BrowserClosedError:
            self._discard_session()
            raise WorkflowRefusedError("browser_closed", "The browser window was closed while moving on. Open the application again.") from None
        except InspectionError as exc:
            workflow.failed_transition("click_failed", f"The next page could not be read: {exc} Check the browser window, then inspect again.")
            return AdvanceOutcome(False, workflow.message, workflow.snapshot(approved=approved, uploads=uploads, job_id=job_id))
        session.mark_inspected(url, new_inspection.page_url)
        new_assessment, _ = assess_live_page(page, new_inspection)
        workflow.observe(new_inspection, new_assessment, now=browser_session._now(), advanced_from=before_fingerprint)
        if popup:
            workflow.stop_for_manual(
                "unexpected_popup",
                "Moving on opened another browser tab. The app did not read it. Close it yourself, then inspect again.",
            )
        advanced = workflow.fingerprint != before_fingerprint and workflow.reason != "repeated_step"
        snapshot = workflow.snapshot(approved=approved, uploads=uploads, job_id=job_id)
        if workflow.status == "awaiting_review":
            message = "Reached what looks like the final review page. The app stopped here: the application has NOT been submitted."
        elif advanced and workflow.status == "in_progress":
            message = f"Moved to step {snapshot.current_step.index if snapshot.current_step else '?'} and inspected it. Prepare its answers before filling."
        elif workflow.status == "in_progress":
            message = (
                "The page stayed on the same step after Next. A required field may be missing, or the page may be "
                "showing an error. Check the browser window."
            )
        else:
            message = workflow.message
        return AdvanceOutcome(advanced, message, snapshot, new_inspection)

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
        for workflow in self._workflows.values():
            workflow.invalidate("browser_closed", "The browser window was closed. Open the application again, then inspect it.")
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
