"""Application readiness validation against a REAL headless Chromium, on local test pages only.

The fake Playwright in ``test_validation.py`` proves the logic; this proves the page scripts really read what a browser holds
(native ``validity``, selected options, checked radio buttons, attached files) and that reading changes nothing a page could
notice: no click, input, change, focus, ``invalid`` or submit event, and the same element keeps the focus.

Everything is local and temporary: a headless browser with a throwaway profile (never ``data/browser-profile``), pages from a
tiny HTTP server on 127.0.0.1, and a few bytes as the "resume". The test code itself sets up each page's state (typing and
choosing as a user would); only ``validate_page`` is under test. Skipped, not failed, when Chromium is not installed.
"""

from __future__ import annotations

import http.server
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.application_answers import field_key
from src.browser.inspection import inspect_page
from src.browser.session import BrowserError, BrowserSession, BrowserSettings
from src.browser.validation import ExpectedResume, ValidationContext, ValidationTarget, validate_page

RESUME_BYTES = b"%PDF-1.4\n% synthetic resume for the real-browser tests\n%%EOF\n"
RESUME = ExpectedResume(name="resume.pdf", size=len(RESUME_BYTES))

TRACKER = """
<script>
  window.__events = [];
  window.__submitted = false;
  for (const type of ['click', 'change', 'input', 'submit', 'keydown', 'invalid', 'focus', 'blur', 'focusin', 'scroll']) {
    document.addEventListener(type, (e) => {
      window.__events.push(type + ':' + ((e.target && (e.target.id || e.target.name || e.target.tagName)) || 'document'));
      if (type === 'submit') { window.__submitted = true; e.preventDefault(); }
    }, true);
  }
</script>
"""

PAGES = {
    "/apply": f"""<html><head><title>Apply</title>{TRACKER}</head><body>
<form id="application_form" action="/never-submitted">
<label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text" required>
<label for="email">Email *</label><input id="email" name="email" type="email" required>
<label for="zip">ZIP</label><input id="zip" name="zip" type="text" pattern="[0-9]{{5}}">
<label for="country">Country *</label><select id="country" name="country" required>
  <option value="">Select...</option><option value="US">United States</option><option value="CA">Canada</option></select>
<fieldset><legend>Authorized to work? *</legend>
  <label><input type="radio" name="auth" value="yes" required> Yes</label><label><input type="radio" name="auth" value="no"> No</label></fieldset>
<label for="resume">Resume/CV *</label><input id="resume" name="resume" type="file" required>
<label><input type="checkbox" id="terms" name="terms" required> I agree to the terms</label>
<label for="school">School</label><input id="school" name="school" type="text" role="combobox" aria-haspopup="listbox">
<button type="submit" id="submit_button">Submit Application</button>
</form></body></html>""",
    "/errors": f"""<html><head><title>Errors</title>{TRACKER}</head><body>
<div role="alert">Outside the form: not counted</div>
<form id="application_form" action="/never-submitted">
<label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text" required>
<div role="alert" id="shown">Please fix the highlighted fields</div>
<div role="alert" id="hidden" style="display:none">Hidden: not counted</div>
<div class="error-message" id="empty"></div>
<button type="submit">Submit</button>
</form></body></html>""",
}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - the name http.server looks for
        body = PAGES.get(self.path.split("?")[0])
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((body or "").encode())

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture(scope="module")
def browser(tmp_path_factory: pytest.TempPathFactory) -> Iterator[BrowserSession]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.skip("Playwright is not installed")
    profile = tmp_path_factory.mktemp("real-validation-browser") / "profile"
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
    def __init__(self, session: BrowserSession, url: str) -> None:
        self.url = url
        self.page = session.open_tab(url)
        self.inspection = inspect_page(self.page, requested_url=url, opened_new_tab=True)
        taken: set[str] = set()
        self.keyed = [(field_key(f, taken), f) for f in self.inspection.fields]

    def validate(self, answers: dict[str, str] | None = None):
        answers = answers or {}
        targets = [ValidationTarget(key, field, expected=answers.get(field.label)) for key, field in self.keyed]
        return validate_page(
            self.page, requested_url=self.url, inspected_page_url=self.inspection.page_url, targets=targets,
            expected_keys={k for k, _ in self.keyed}, resume=RESUME, context=ValidationContext(),
        )  # fmt: skip

    def state(self) -> tuple:
        return tuple(self.page.evaluate("[window.__events, window.__submitted, document.activeElement && document.activeElement.id]"))


@pytest.fixture
def apply(browser: BrowserSession, server: str) -> Iterator[Tab]:
    tab = Tab(browser, server + "/apply")
    yield tab
    tab.page.close()


def statuses(report) -> dict[str, str]:
    return {f.label: f.status for f in report.fields}


def test_a_real_form_is_read_through_native_validity_and_nothing_on_the_page_notices(apply: Tab, tmp_path: Path) -> None:
    page = apply.page
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(RESUME_BYTES)
    answers = {"First Name": "Alex", "Email": "alex@example.test", "Country": "United States", "Authorized to work?": "Yes"}

    # a half-finished form: the test types and chooses as a person would, before the validation looks
    page.fill("#first_name", "Alex")
    page.fill("#email", "not-an-email")
    page.fill("#zip", "ABC")
    page.select_option("#country", "US")
    page.set_input_files("#resume", str(resume))
    before = apply.state()

    report = apply.validate(answers)

    assert apply.state() == before  # no event of any kind reached the page, and the focus did not move
    found = statuses(report)
    assert found["First Name"] == "verified" and found["Country"] == "verified" and found["Resume/CV"] == "verified"
    assert found["Email"] == "invalid" and found["ZIP"] == "invalid"  # the browser's own validity, read passively
    assert found["Authorized to work?"] == "missing" and found["I agree to the terms"] == "missing"
    assert found["School"] == "unsupported"  # a custom combobox cannot be read
    assert report.status == "needs_attention" and report.counts.invalid == 2 and report.counts.missing == 2
    dump = report.model_dump_json()
    assert "not-an-email" not in dump and "alex@example.test" not in dump and "resume.pdf" not in dump and str(tmp_path) not in dump

    # the user fixes it in the browser; validating again is just as quiet and now agrees
    page.fill("#email", "alex@example.test")
    page.fill("#zip", "")
    page.check("input[name=auth][value=yes]")
    page.check("#terms")
    before = apply.state()

    report = apply.validate(answers)

    assert apply.state() == before and page.evaluate("window.__submitted") is False
    found = statuses(report)
    assert (found["Email"], found["Authorized to work?"], found["ZIP"]) == ("verified", "verified", "skipped")
    assert found["I agree to the terms"] == "needs_review"  # ticked, but the app can never say it should be
    assert report.status == "ready_for_review"  # the unreadable combobox is optional, so it alone does not block
    assert report.counts.missing == 0 and report.counts.invalid == 0 and report.counts.mismatch == 0 and report.counts.unsupported == 1


def test_a_different_choice_or_value_is_a_mismatch_and_an_empty_required_file_is_missing(apply: Tab) -> None:
    apply.page.fill("#first_name", "Alexander")
    apply.page.select_option("#country", "CA")
    apply.page.check("input[name=auth][value=no]")

    found = statuses(apply.validate({"First Name": "Alex", "Country": "United States", "Authorized to work?": "Yes"}))

    assert (found["First Name"], found["Country"], found["Authorized to work?"], found["Resume/CV"]) == (
        "mismatch", "mismatch", "mismatch", "missing")  # fmt: skip


def test_error_messages_shown_inside_the_form_are_counted_and_hidden_ones_are_not(browser: BrowserSession, server: str) -> None:
    tab = Tab(browser, server + "/errors")
    try:
        tab.page.fill("#first_name", "Alex")
        before = tab.state()

        report = tab.validate({"First Name": "Alex"})

        assert report.page_errors == 1 and report.status == "needs_attention" and tab.state() == before
        assert statuses(report) == {"First Name": "verified"}
    finally:
        tab.page.close()
