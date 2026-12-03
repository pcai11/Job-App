"""Resume upload against a REAL headless Chromium, on local test pages and temporary files only.

The fake Playwright in the other tests proves the logic; this proves the page scripts and Playwright's
real ``set_input_files`` behave the way the fake assumes. Everything is local and temporary:

* the browser is headless and uses a throwaway profile folder (never ``data/browser-profile``);
* the pages come from a tiny HTTP server on 127.0.0.1 that exists only for this module;
* the "resume" is a few bytes written to a temporary folder; no real resume is read;
* nothing is submitted anywhere: each page's form only sets a flag if it would be submitted.

The module is skipped (not failed) when Playwright or its Chromium is not installed.
"""

from __future__ import annotations

import hashlib
import http.server
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.application_answers import field_key
from src.browser.inspection import ApplicationInspection, inspect_page
from src.browser.session import BrowserClosedError, BrowserError, BrowserSession, BrowserSettings
from src.browser.upload import UploadFile, UploadRefusedError, UploadTarget, upload_to_page
from src.documents import load_resume

RESUME_BYTES = b"%PDF-1.4\n% synthetic resume for the real-browser tests\n" + bytes(range(256)) * 4 + b"\n%%EOF\n"

TRACKER = """
<script>
  window.__events = [];
  window.__submitted = false;
  window.__changes = 0;
  for (const type of ['click', 'change', 'input', 'submit', 'keydown']) {
    document.addEventListener(type, (e) => {
      const t = e.target;
      window.__events.push(type + ':' + (t.id || t.name || t.tagName));
      if (type === 'change') window.__changes += 1;
      if (type === 'submit') { window.__submitted = true; e.preventDefault(); }
    }, true);
  }
</script>
"""

PAGES = {
    "/apply": f"""<html><head><title>Apply</title>{TRACKER}</head><body>
<form id="application_form" action="/never-submitted">
<label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text" required>
<label for="resume">Resume/CV *</label><input id="resume" name="resume" type="file" accept=".pdf,.doc,.docx" required>
<label for="cover_letter">Cover Letter</label><input id="cover_letter" name="cover_letter" type="file">
<label for="portfolio">Portfolio</label><input id="portfolio" name="portfolio" type="file" multiple>
<label for="multi_resume">Resume (multiple)</label><input id="multi_resume" name="multi_resume" type="file" multiple>
<label for="docx_resume">Resume (Word only)</label><input id="docx_resume" name="docx_resume" type="file" accept=".docx">
<label for="folder_resume">Resume folder</label><input id="folder_resume" name="folder_resume" type="file" webkitdirectory>
<label for="styled_resume">Resume (styled)</label><input id="styled_resume" name="styled_resume" type="file" style="display:none">
<label for="clearing_resume">Resume (clears)</label><input id="clearing_resume" name="clearing_resume" type="file"
  onchange="window.__seen = this.files[0].name; this.value = ''">
<label><input type="checkbox" id="terms" name="terms"> I agree to the terms</label>
<div id="dropzone" role="button" tabindex="0" onclick="window.__dropzone_clicked = true">Drop your resume here or click to upload</div>
<button type="submit" id="submit_button">Submit Application</button>
</form></body></html>""",
    "/widget-only": f"""<html><head><title>Widget</title>{TRACKER}</head><body>
<form id="application_form" action="/never-submitted">
<label for="first_name">First Name *</label><input id="first_name" name="first_name" type="text">
<div id="dropzone" role="button" tabindex="0" onclick="window.__dropzone_clicked = true">Upload your resume</div>
<button type="button" id="attach" onclick="window.__attach_clicked = true">Attach resume</button>
<button type="submit" id="submit_button">Submit</button>
</form></body></html>""",
    "/elsewhere": "<html><body>elsewhere</body></html>",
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
    profile = tmp_path_factory.mktemp("real-upload-browser") / "profile"
    session = BrowserSession(BrowserSettings(profile_dir=profile, headless=True), starter=lambda: sync_playwright().start())
    try:
        session.start()
    except BrowserError as exc:
        pytest.skip(f"Chromium could not be started: {exc}")
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def resume_file(tmp_path: Path) -> UploadFile:
    """A real, validated resume read from a temporary approved folder (the same path as the API takes)."""
    folder = tmp_path / "documents"
    folder.mkdir()
    path = folder / "Alex Rivera Resume.pdf"
    path.write_bytes(RESUME_BYTES)
    info = load_resume(str(path), [folder])
    return UploadFile(name=info.info.name, mime_type=info.info.mime_type, content=info.content)


class Tab:
    def __init__(self, session: BrowserSession, url: str) -> None:
        self.url = url
        self.page = session.open_tab(url)
        self.inspection: ApplicationInspection = inspect_page(self.page, requested_url=url, opened_new_tab=True)
        taken: set[str] = set()
        self.keyed = [(field_key(f, taken), f) for f in self.inspection.fields]
        self.expected = {key for key, _ in self.keyed}

    def target(self, label: str, **kw: object) -> UploadTarget:
        key, field = next((k, f) for k, f in self.keyed if f.label == label)
        return UploadTarget(field_key=key, field=field, **kw)  # type: ignore[arg-type]

    def upload(self, label: str, file: UploadFile, **kw: object):
        return upload_to_page(
            self.page,
            requested_url=self.url,
            inspected_page_url=self.inspection.page_url,
            target=self.target(label, **kw),
            file=file,
            expected_keys=self.expected,
        )

    def js(self, script: str, arg: object = None) -> object:
        return self.page.evaluate(script, arg)

    def events(self) -> list[str]:
        return self.page.evaluate("window.__events")

    def received(self, selector: str) -> dict | None:
        """What the page's own file input holds: name, size, type and the SHA-256 of its contents."""
        return self.page.evaluate(
            """async (s) => {
              const f = document.querySelector(s).files[0];
              if (!f) return null;
              const digest = await crypto.subtle.digest('SHA-256', await f.arrayBuffer());
              return { name: f.name, size: f.size, type: f.type,
                       sha256: Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, '0')).join('') };
            }""",
            selector,
        )

    def close(self) -> None:
        self.page.close()


@pytest.fixture
def apply(browser: BrowserSession, server: str) -> Iterator[Tab]:
    tab = Tab(browser, server + "/apply")
    yield tab
    tab.close()


# ----------------------------------------------------------------------------- inspection


def test_inspection_describes_the_file_fields_without_reading_any_file(apply: Tab) -> None:
    files = {f.label: f for _, f in apply.keyed if f.type == "file"}

    assert set(files) == {"Resume/CV", "Cover Letter", "Portfolio", "Resume (multiple)", "Resume (Word only)", "Resume folder", "Resume (styled)", "Resume (clears)"}
    resume = files["Resume/CV"]
    assert (resume.required, resume.multiple, resume.accept, resume.id) == (True, False, ".pdf,.doc,.docx", "resume")
    assert files["Portfolio"].multiple is True and files["Cover Letter"].required is False
    assert apply.js("window.__changes") == 0 and not [e for e in apply.events() if e.startswith(("click", "change", "input"))]


def test_a_custom_upload_widget_without_a_file_input_is_not_a_field_and_is_never_touched(browser: BrowserSession, server: str, resume_file: UploadFile) -> None:
    tab = Tab(browser, server + "/widget-only")
    try:
        assert [f.label for _, f in tab.keyed if f.type == "file"] == []
        with pytest.raises(StopIteration):
            tab.target("Upload your resume")
        assert tab.js("window.__dropzone_clicked === undefined && window.__attach_clicked === undefined") is True
    finally:
        tab.close()


# ----------------------------------------------------------------------------- uploading


def test_the_resume_really_arrives_in_the_pages_file_input_byte_for_byte(apply: Tab, resume_file: UploadFile) -> None:
    result = apply.upload("Resume/CV", resume_file)

    assert (result.status, result.code, result.replaced) == ("uploaded", None, False)
    received = apply.received("#resume")
    assert received == {
        "name": "Alex Rivera Resume.pdf",
        "size": len(RESUME_BYTES),
        "type": "application/pdf",
        "sha256": hashlib.sha256(RESUME_BYTES).hexdigest(),
    }
    assert apply.js("document.querySelector('#resume').value").endswith("Alex Rivera Resume.pdf")  # a fake path: the page never sees the real one
    assert "change:resume" in apply.events()  # the page saw a real change event
    assert result.submitted is False and "documents" not in result.model_dump_json()


def test_nothing_but_the_one_file_input_is_touched(apply: Tab, resume_file: UploadFile) -> None:
    apply.upload("Resume/CV", resume_file)

    assert apply.js("window.__submitted") is False
    assert apply.js("window.__dropzone_clicked === undefined") is True  # the custom drop zone was not clicked
    assert apply.js("document.querySelector('#terms').checked") is False
    assert apply.js("document.querySelector('#first_name').value") == ""
    assert apply.js("document.querySelector('#cover_letter').files.length") == 0
    assert apply.js("document.querySelector('#portfolio').files.length") == 0
    assert not [e for e in apply.events() if e.startswith(("click", "keydown", "submit"))]
    assert apply.page.url == apply.inspection.page_url  # never navigated


def test_a_multiple_file_input_gets_exactly_the_one_resume(apply: Tab, resume_file: UploadFile) -> None:
    assert apply.target("Resume (multiple)").field.multiple is True

    result = apply.upload("Resume (multiple)", resume_file)

    assert result.status == "uploaded" and apply.js("document.querySelector('#multi_resume').files.length") == 1
    assert apply.received("#multi_resume")["sha256"] == resume_file.sha256


def test_a_hidden_standard_input_behind_a_visible_label_is_filled_without_any_click(apply: Tab, resume_file: UploadFile) -> None:
    result = apply.upload("Resume (styled)", resume_file)

    assert result.status == "uploaded" and apply.received("#styled_resume")["name"] == "Alex Rivera Resume.pdf"
    assert not [e for e in apply.events() if e.startswith("click")]


def test_other_document_fields_never_receive_the_resume(apply: Tab, resume_file: UploadFile) -> None:
    for label in ("Cover Letter", "Portfolio"):
        result = apply.upload(label, resume_file)
        assert (result.status, result.code) == ("skipped", "not_resume_field"), label

    assert apply.js("document.querySelector('#cover_letter').files.length + document.querySelector('#portfolio').files.length") == 0


def test_a_field_that_does_not_accept_the_resumes_type_is_skipped(apply: Tab, resume_file: UploadFile) -> None:
    result = apply.upload("Resume (Word only)", resume_file)

    assert (result.status, result.code) == ("skipped", "accept_mismatch")
    assert apply.js("document.querySelector('#docx_resume').files.length") == 0


def test_a_directory_picker_is_never_given_a_file(apply: Tab, resume_file: UploadFile) -> None:
    result = apply.upload("Resume folder", resume_file)

    assert (result.status, result.code) == ("skipped", "changed")
    assert apply.js("document.querySelector('#folder_resume').files.length") == 0


def test_an_existing_attachment_is_kept_until_the_user_confirms_replacing_it(apply: Tab, resume_file: UploadFile) -> None:
    assert apply.upload("Resume/CV", resume_file).status == "uploaded"
    newer = UploadFile(name="Newer Resume.pdf", mime_type="application/pdf", content=RESUME_BYTES + b"% v2\n")

    kept = apply.upload("Resume/CV", newer)

    assert (kept.status, kept.code, kept.can_replace) == ("skipped", "existing_attachment", True)
    assert apply.received("#resume")["name"] == "Alex Rivera Resume.pdf"  # untouched

    replaced = apply.upload("Resume/CV", newer, replace_existing=True)

    assert (replaced.status, replaced.replaced) == ("uploaded", True)
    assert apply.received("#resume") == {
        "name": "Newer Resume.pdf",
        "size": newer.size,
        "type": "application/pdf",
        "sha256": newer.sha256,
    }


def test_a_page_that_clears_the_input_after_reading_the_file_is_reported_unconfirmed(apply: Tab, resume_file: UploadFile) -> None:
    result = apply.upload("Resume (clears)", resume_file)

    assert (result.status, result.code) == ("unconfirmed", "unconfirmed")
    assert apply.js("window.__seen") == "Alex Rivera Resume.pdf"  # the page did receive it


def test_a_field_whose_accepted_types_changed_after_inspection_is_not_uploaded_to(apply: Tab, resume_file: UploadFile) -> None:
    prepared = apply.target("Resume/CV")
    apply.js("document.querySelector('#resume').setAttribute('accept', '.docx')")

    result = upload_to_page(
        apply.page, requested_url=apply.url, inspected_page_url=apply.inspection.page_url, target=prepared, file=resume_file,
        expected_keys=apply.expected,
    )

    assert (result.status, result.code) == ("skipped", "changed")
    assert apply.js("document.querySelector('#resume').files.length") == 0


def test_a_file_input_that_was_disabled_or_turned_into_a_text_box_is_not_uploaded_to(apply: Tab, resume_file: UploadFile) -> None:
    apply.js("document.querySelector('#resume').disabled = true")
    result = apply.upload("Resume/CV", resume_file)

    assert (result.status, result.code) == ("skipped", "not_uploadable")


def test_a_file_input_that_moved_to_another_form_is_not_uploaded_to(apply: Tab, resume_file: UploadFile) -> None:
    apply.js(
        "const f = document.createElement('form'); f.id = 'other'; document.body.append(f);"
        "f.append(document.querySelector('#resume'))"
    )

    # the form's fields are no longer the ones that were inspected (the moved input left the application form)
    with pytest.raises(UploadRefusedError):
        apply.upload("Resume/CV", resume_file)

    assert apply.js("document.querySelector('#resume').files.length") == 0


def test_a_form_that_gained_a_field_is_refused_before_any_upload(apply: Tab, resume_file: UploadFile) -> None:
    prepared = apply.target("Resume/CV")
    apply.js("document.querySelector('#application_form').insertAdjacentHTML('beforeend', '<input id=\"new_q\" type=\"text\">')")

    with pytest.raises(UploadRefusedError, match="changed"):
        upload_to_page(
            apply.page, requested_url=apply.url, inspected_page_url=apply.inspection.page_url, target=prepared, file=resume_file,
            expected_keys=apply.expected,
        )

    assert apply.js("document.querySelector('#resume').files.length") == 0


def test_a_tab_that_moved_to_another_page_is_refused(apply: Tab, server: str, resume_file: UploadFile) -> None:
    prepared = apply.target("Resume/CV")
    apply.page.goto(server + "/elsewhere")

    with pytest.raises(UploadRefusedError, match="moved on"):
        upload_to_page(
            apply.page, requested_url=apply.url, inspected_page_url=apply.inspection.page_url, target=prepared, file=resume_file,
            expected_keys=apply.expected,
        )


def test_a_closed_tab_is_reported_as_a_closed_browser_error(apply: Tab, resume_file: UploadFile) -> None:
    prepared = apply.target("Resume/CV")
    apply.page.close()

    with pytest.raises(BrowserClosedError):
        upload_to_page(
            apply.page, requested_url=apply.url, inspected_page_url=apply.inspection.page_url, target=prepared, file=resume_file,
            expected_keys=apply.expected,
        )
