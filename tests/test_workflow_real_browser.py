"""Multi-step navigation against a REAL headless Chromium, on local test pages only.

The fake Playwright in the other tests proves the logic; this proves the page scripts and Playwright's real
``click`` behave the way the fake assumes. Everything is local and temporary:

* the browser is headless and uses a throwaway profile folder (never ``data/browser-profile``);
* the pages come from a tiny HTTP server on 127.0.0.1 that exists only for this module, and records every request
  it gets, so "nothing was submitted" can be checked at the server as well as in the page;
* nothing is submitted anywhere: every form posts to ``/never-submitted``, which would show up in the request log.

The module is skipped (not failed) when Playwright or its Chromium is not installed.
"""

from __future__ import annotations

import http.server
import threading
from collections.abc import Iterator

import pytest

from src.application_answers import field_key
from src.browser.autofill import AutofillRefusedError, AutofillTarget
from src.browser.manager import BrowserManager
from src.browser.session import BrowserError, BrowserSession, BrowserSettings
from src.browser.workflow import WorkflowRefusedError

TRACKER = """
<script>
  window.__events = [];
  window.__submitted = false;
  for (const type of ['click', 'keydown', 'keypress', 'keyup', 'submit']) {
    document.addEventListener(type, (e) => {
      const t = e.target;
      window.__events.push(type + ':' + (t.id || t.name || t.tagName));
      if (type === 'submit' && %PREVENT%) { window.__submitted = true; e.preventDefault(); }
    }, true);
  }
</script>
"""
TRACK = TRACKER.replace("%PREVENT%", "true")
TRACK_ONLY = TRACKER.replace("%PREVENT%", "false")  # pages whose Next button legitimately navigates by form

STEPS = '<ol class="steps"><li aria-current="step">Step</li></ol>'

PAGES = {
    # a single-page application: three sections of one form, shown one at a time
    "/wizard": f"""<html><head><title>Apply</title>{TRACK}</head><body>{STEPS}
<form id="application_form" action="/never-submitted">
<section id="s1"><h2>Your details</h2>
 <label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text" required>
 <label for="email">Email *</label><input id="email" name="email" type="email" required>
 <button type="button" id="back1" onclick="window.__back = (window.__back || 0) + 1">Back</button>
 <button type="button" id="save1">Save draft</button>
 <button type="button" id="next1" onclick="show('s2')">Next</button></section>
<section id="s2" hidden><h2>Questions</h2>
 <label for="why">Why do you want to work here?</label><textarea id="why" name="why"></textarea>
 <button type="button" id="next2" onclick="show('s3')">Continue</button></section>
<section id="s3" hidden><h2>Review your application</h2>
 <div class="application-summary"><dl><dt>Name</dt><dd>-</dd><dt>Email</dt><dd>-</dd><dt>Answer</dt><dd>-</dd></dl></div>
 <button type="submit" id="submit_button">Submit application</button></section>
</form>
<script>
 function show(id) {{ for (const s of document.querySelectorAll('section')) s.hidden = s.id !== id; }}
</script></body></html>""",
    # a multi-page application: each Next is a real form navigation to the next page
    "/mp/1": f"""<html><head><title>Step 1</title>{TRACK_ONLY}</head><body>{STEPS}
<form id="application_form" action="/mp/2" method="get">
 <label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text">
 <button type="submit" id="go">Next</button></form></body></html>""",
    "/mp/2": f"""<html><head><title>Step 2</title>{TRACK_ONLY}</head><body>{STEPS}
<form id="application_form" action="/mp/final" method="get">
 <label for="why">Why do you want to work here?</label><textarea id="why" name="why"></textarea>
 <button type="submit" id="go">Continue</button></form></body></html>""",
    "/mp/final": f"""<html><head><title>Review</title>{TRACK}</head><body>
<h1>Review your application</h1>
<form id="application_form" action="/never-submitted">
 <div class="review-summary"><dl><dt>Name</dt><dd>-</dd><dt>Email</dt><dd>-</dd><dt>Answer</dt><dd>-</dd></dl></div>
 <button type="submit" id="submit_button">Submit application</button></form></body></html>""",
    # Next beside a submit-style button
    "/ambiguous": f"""<html><head><title>Apply</title>{TRACK}</head><body>{STEPS}
<form id="application_form" action="/never-submitted">
 <label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text">
 <button type="button" id="next1">Next</button><button type="submit" id="submit_button">Submit application</button></form></body></html>""",
    # a CAPTCHA widget on the step
    "/captcha": f"""<html><head><title>Apply</title>{TRACK}</head><body>{STEPS}
<form id="application_form" action="/never-submitted">
 <label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text">
 <div class="g-recaptcha" style="width:304px;height:78px;border:1px solid #888">I am not a robot</div>
 <button type="button" id="next1" onclick="window.__next = true">Next</button></form></body></html>""",
    # an invisible CAPTCHA badge is not a challenge
    "/invisible-captcha": f"""<html><head><title>Apply</title>{TRACK}</head><body>{STEPS}
<form id="application_form" action="/never-submitted">
 <label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text">
 <div class="g-recaptcha" data-size="invisible" style="width:1px;height:1px"></div>
 <button type="button" id="next1" onclick="window.__next = true">Next</button></form></body></html>""",
    # a Next button that sends the tab to another website
    "/leave": f"""<html><head><title>Apply</title>{TRACK}</head><body>{STEPS}
<form id="application_form" action="/never-submitted">
 <label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text">
 <button type="button" id="next1" onclick="location.href = '{{OTHER}}/elsewhere'">Next</button></form></body></html>""",
    "/elsewhere": f"<html><head><title>Elsewhere</title></head><body><form><input name='q' id='q'><button type='button'>Next</button></form></body></html>",
    # a Next button that does not move on (a validation error, say)
    "/stuck": f"""<html><head><title>Apply</title>{TRACK}</head><body>{STEPS}
<form id="application_form" action="/never-submitted">
 <label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text">
 <button type="button" id="next1" onclick="window.__tries = (window.__tries || 0) + 1">Next</button></form></body></html>""",
    # a Next button that opens a pop-up window
    "/popup": f"""<html><head><title>Apply</title>{TRACK}</head><body>{STEPS}
<form id="application_form" action="/never-submitted">
 <label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text">
 <button type="button" id="next1" onclick="window.open('/elsewhere', '_blank')">Next</button></form></body></html>""",
}

REQUESTS: list[str] = []


class _Handler(http.server.BaseHTTPRequestHandler):
    other = ""

    def do_GET(self) -> None:  # noqa: N802 - the name http.server looks for
        path = self.path.split("?")[0]
        REQUESTS.append(path)
        body = PAGES.get(path)
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((body or "").replace("{OTHER}", type(self).other).encode())

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    _Handler.other = f"http://localhost:{port}"  # a different host name for the same server: "another website"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture(scope="module")
def browser(tmp_path_factory: pytest.TempPathFactory) -> Iterator[BrowserSession]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.skip("Playwright is not installed")
    profile = tmp_path_factory.mktemp("real-workflow-browser") / "profile"
    session = BrowserSession(BrowserSettings(profile_dir=profile, headless=True), starter=lambda: sync_playwright().start())
    try:
        session.start()
    except BrowserError as exc:
        pytest.skip(f"Chromium could not be started: {exc}")
    try:
        yield session
    finally:
        session.close()


class Tab:
    """One application tab driven through the real manager code on the real browser (in this thread)."""

    def __init__(self, browser: BrowserSession, base: str, path: str) -> None:
        self.url = base + path
        self.manager = BrowserManager(lambda: browser.settings, idle_check_seconds=30)
        self.manager._session = browser  # the module's headless browser: BrowserManager itself always starts a visible one
        self.page = browser.open_tab(self.url)
        self.inspection = self.manager._inspect(self.url)

    def status(self, **kw):
        return self.manager._workflow_status(self.url, kw.get("approved", {}), kw.get("uploads", {}), None)

    def reinspect(self):
        self.inspection = self.manager._inspect(self.url)
        return self.inspection

    def advance(self, *, skip: bool = True, fingerprint: str | None = None):
        current = self.status().current_step
        outcome = self.manager._advance(self.url, fingerprint or current.fingerprint, {}, {}, skip, None)
        if outcome.inspection is not None:
            self.inspection = outcome.inspection
        return outcome

    def events(self) -> list[str]:
        return self.page.evaluate("window.__events || []")

    def fill(self, label: str, text: str):
        taken: set[str] = set()
        keyed = [(field_key(f, taken), f) for f in self.inspection.fields]
        key, field = next((k, f) for k, f in keyed if f.label == label)
        target = AutofillTarget(answer_id=1, field_key=key, field=field, text=text)
        return self.manager._autofill(self.url, [target], {k for k, _ in keyed})

    def value(self, selector: str) -> str:
        return self.page.input_value(selector)


@pytest.fixture
def tab(browser: BrowserSession, server: str):
    opened: list[Tab] = []

    def open_tab(path: str) -> Tab:
        opened.append(Tab(browser, server, path))
        return opened[-1]

    yield open_tab
    for tab in opened:
        for page in list(browser.context.pages):
            if page is not tab.page and page.url != "about:blank":
                try:
                    page.close()
                except Exception:
                    pass
        try:
            tab.page.close()
        except Exception:
            pass


@pytest.fixture(autouse=True)
def clear_requests() -> None:
    REQUESTS.clear()


# ----------------------------------------------------------------------------- a single-page application


def test_the_page_scripts_read_a_real_step_correctly(tab) -> None:
    t = tab("/wizard")

    status = t.status()

    assert status.status == "in_progress" and status.current_step.index == 1
    assert status.next_control.status == "verified" and status.next_control.label == "Next" and status.can_advance
    assert [f.label for f in t.inspection.fields] == ["First Name", "Email"]  # only the visible section's fields


def test_a_real_next_button_moves_the_step_and_the_new_step_is_read(tab) -> None:
    t = tab("/wizard")

    outcome = t.advance()

    assert outcome.advanced and outcome.workflow.current_step.index == 2
    assert [f.label for f in outcome.inspection.fields] == ["Why do you want to work here?"]
    assert t.events().count("click:next1") == 1 and "click:back1" not in t.events() and "click:save1" not in t.events()
    assert not [e for e in t.events() if e.startswith(("keydown", "keypress", "keyup", "submit"))]  # no key was pressed, nothing submitted


def test_the_application_stops_at_the_real_final_review_page_without_submitting(tab) -> None:
    t = tab("/wizard")
    t.advance()

    outcome = t.advance()

    assert outcome.workflow.status == "awaiting_review" and outcome.workflow.final_review.confidence == "likely"
    assert len(outcome.workflow.final_review.signals) >= 3
    assert "NOT been submitted" in outcome.message
    clicks = [e for e in t.events() if e.startswith("click:")]
    assert clicks == ["click:next1", "click:next2"]  # never the Submit button
    assert [e for e in t.events() if e.startswith(("keydown", "submit"))] == []
    assert t.page.evaluate("window.__submitted") is False
    for _ in range(2):
        with pytest.raises(WorkflowRefusedError):
            t.advance()
    assert [e for e in t.events() if e.startswith("click:")] == clicks and "/never-submitted" not in REQUESTS


def test_what_was_typed_on_one_step_is_not_assumed_to_be_there_on_the_next(tab) -> None:
    t = tab("/wizard")
    assert t.fill("First Name", "Alex").filled == 1 and t.value("#first_name") == "Alex"
    outcome = t.advance()
    assert outcome.workflow.steps[0].state == "completed" and outcome.workflow.steps[0].answers_filled == 1

    again = t.fill("Why do you want to work here?", "Because.")  # the new step: read again, then filled

    assert again.filled == 1 and t.value("#why") == "Because."
    assert t.status().current_step.answers_filled == 1  # this step's own count, not step 1's
    assert t.status().steps[0].answers_filled == 1


def test_filling_the_previous_steps_answers_after_moving_on_is_refused(tab) -> None:
    t = tab("/wizard")
    first_step_inspection = t.inspection
    t.advance()
    taken: set[str] = set()
    keyed = [(field_key(f, taken), f) for f in first_step_inspection.fields]
    key, field = keyed[0]

    with pytest.raises(AutofillRefusedError):  # the form on the page is step 2's now
        t.manager._autofill(t.url, [AutofillTarget(answer_id=1, field_key=key, field=field, text="Alex")], {k for k, _ in keyed})

    assert t.value("#first_name") == ""


# ----------------------------------------------------------------------------- a multi-page application


def test_a_real_form_navigation_between_pages_is_followed_and_the_new_page_inspected(tab) -> None:
    t = tab("/mp/1")

    first = t.advance()
    second = t.advance()

    assert (first.advanced, second.advanced) == (True, True)
    assert t.page.url.split("?")[0].endswith("/mp/final") and second.workflow.status == "awaiting_review"
    assert [s.state for s in second.workflow.steps] == ["skipped", "skipped", "final_review"]
    assert "/never-submitted" not in REQUESTS and REQUESTS.count("/mp/2") >= 1


# ----------------------------------------------------------------------------- things that must stop it


def test_a_next_button_beside_a_submit_button_is_ambiguous_and_nothing_is_clicked(tab) -> None:
    t = tab("/ambiguous")

    with pytest.raises(WorkflowRefusedError) as excinfo:
        t.advance()

    assert excinfo.value.code == "ambiguous_next_control" and t.events() == [] and "/never-submitted" not in REQUESTS
    assert t.status().status == "manual_intervention"


def test_a_visible_captcha_stops_the_application_and_nothing_is_clicked(tab) -> None:
    t = tab("/captcha")

    assert t.status().next_control.status == "captcha"
    with pytest.raises(WorkflowRefusedError) as excinfo:
        t.advance()

    assert excinfo.value.code == "captcha" and t.events() == [] and t.page.evaluate("window.__next === true") is False


def test_an_invisible_captcha_badge_is_not_a_challenge(tab) -> None:
    t = tab("/invisible-captcha")

    assert t.status().next_control.status == "verified"


def test_a_redirect_to_another_website_is_not_read_or_filled(tab, browser: BrowserSession) -> None:
    t = tab("/leave")

    outcome = t.advance()

    assert not outcome.advanced and outcome.inspection is None
    assert outcome.workflow.reason == "external_redirect" and "localhost" in t.page.url
    assert t.status().current_inspected is False
    with pytest.raises(AutofillRefusedError):
        t.fill("First Name", "Alex")  # there is no longer an inspection to fill from


def test_a_page_that_does_not_move_on_is_reported_and_then_stopped_as_a_loop(tab) -> None:
    t = tab("/stuck")

    first = t.advance()
    second = t.advance()

    assert not first.advanced and first.workflow.status == "in_progress"
    assert second.workflow.status == "manual_intervention" and second.workflow.reason == "loop"
    with pytest.raises(WorkflowRefusedError):
        t.advance()
    assert t.page.evaluate("window.__tries") == 2


def test_a_pop_up_opened_by_the_click_is_not_followed(tab, browser: BrowserSession) -> None:
    t = tab("/popup")
    pages_before = len(browser.context.pages)

    outcome = t.advance()

    assert outcome.workflow.reason == "unexpected_popup" and len(browser.context.pages) == pages_before + 1
    assert t.page.url.endswith("/popup")  # this tab never navigated; the new window was left alone


def test_a_tab_the_user_closed_ends_the_workflow(tab) -> None:
    t = tab("/wizard")
    t.page.close()

    status = t.status()

    assert status.status == "inspect_needed" and status.reason == "tab_closed"
    with pytest.raises(WorkflowRefusedError):
        t.advance()


def test_a_page_that_moved_on_its_own_is_not_clicked(tab) -> None:
    t = tab("/wizard")
    t.page.goto(t.url.replace("/wizard", "/stuck"))  # the user navigated the tab themselves

    status = t.status()
    assert status.reason == "page_moved"
    with pytest.raises(WorkflowRefusedError):
        t.advance()
    assert t.events() == []
