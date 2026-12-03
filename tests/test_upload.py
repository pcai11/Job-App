"""Tests for assisted resume upload (``src.browser.upload`` and the manager) over the fake Playwright.

No browser is started. The fake page records every upload (name, size, hash: never the bytes) and
refuses and logs anything else a page could be asked to do, including giving a file input a *path*.
Real-browser checks of the same code are in ``test_upload_real_browser.py``.
"""

from __future__ import annotations

import ast
import hashlib
import re
import threading
from pathlib import Path

import pytest

from fake_playwright import FakeLocator, Rig
from src.application_answers import field_key
from src.browser import upload
from src.browser.autofill import AutofillRefusedError, AutofillTarget, autofill_page
from src.browser.inspection import FormField, InspectionError, RawFrame, build_inspection, inspect_page
from src.browser.manager import BrowserManager
from src.browser.session import BrowserClosedError
from src.browser.upload import (
    FILE_STATE_JS,
    FILE_VERIFY_JS,
    PAGE_SCRIPTS,
    UploadFile,
    UploadRefusedError,
    UploadTarget,
    accept_allows,
    classify_upload,
    describe_accept,
    normalize_accept,
    upload_to_page,
)

URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"
PDF = b"%PDF-1.4\n% a tiny test resume\n%%EOF\n"
FILE = UploadFile(name="Alex Resume.pdf", mime_type="application/pdf", content=PDF)


def text(**kw: object) -> dict:
    return {"tag": "input", "type": "text", **kw}


def file_input(**kw: object) -> dict:
    return {"tag": "input", "type": "file", "id": "resume", "name": "resume", "label": "Resume/CV *", "required": True, **kw}


def cover_letter(**kw: object) -> dict:
    return file_input(id="cover_letter", name="cover_letter", label="Cover Letter", required=False, **kw)


def page(*extra: dict) -> dict:
    elements = [text(id="first_name", name="first_name", label="First Name *", required=True), *extra]
    return {"frame_url": URL, "title": "Apply", "scope": "selector", "matched_selectors": ["#application_form"],
            "truncated": False, "elements": elements}  # fmt: skip


def keyed(payload: dict) -> list[tuple[str, FormField]]:
    located: list = []
    build_inspection(
        [RawFrame.model_validate(payload)], requested_url=URL, page_url=URL, page_title=None, opened_new_tab=False, located=located
    )
    taken: set[str] = set()
    return [(field_key(f, taken), f) for f, _, _ in located]


def target(payload: dict, label: str = "Resume/CV", **kw: object) -> UploadTarget:
    key, field = next((k, f) for k, f in keyed(payload) if f.label == label)
    return UploadTarget(field_key=key, field=field, **kw)  # type: ignore[arg-type]


class Setup:
    def __init__(self, tmp_path: Path, *extra: dict) -> None:
        self.rig = Rig(tmp_path / "profile")
        self.context = self.rig.playwright.context
        self.page = self.context.pages[0]
        self.payload = page(*extra)
        self.page.url = URL
        self.page.main_frame.responses = [self.payload]

    @property
    def expected(self) -> set[str]:
        return {key for key, _ in keyed(self.payload)}

    def run(self, wanted: UploadTarget, file: UploadFile = FILE, *, expected: set[str] | None = None, inspected: str = URL):
        return upload_to_page(
            self.page,
            requested_url=URL,
            inspected_page_url=inspected,
            target=wanted,
            file=file,
            expected_keys=self.expected if expected is None else expected,
        )

    def serve(self, payload: dict) -> None:
        self.page.main_frame.responses = [payload]

    def assert_clean(self) -> None:
        assert self.context.forbidden == []
        assert self.context.filled == [] and self.context.selected == [] and self.context.checked == []
        assert self.page.visited == [] and not any(e.startswith(("goto", "new_page")) for e in self.rig.events)


# ----------------------------------------------------------------------------- what a field is for


@pytest.mark.parametrize(
    ("label", "kind"),
    [
        ("Resume/CV", "resume"),
        ("Resume", "resume"),
        ("Upload your résumé", "resume"),
        ("CV", "resume"),
        ("Curriculum Vitae", "resume"),
        ("Cover Letter", "cover_letter"),
        ("Cover letter (optional)", "cover_letter"),
        ("Resume or cover letter", "other"),  # mentions both: never guessed
        ("Portfolio", "other"),
        ("Transcript", "other"),
        ("Attach", "other"),
        ("Resumed work history", "other"),  # a different word
    ],
)
def test_upload_fields_are_classified_by_their_label(label: str, kind: str) -> None:
    assert classify_upload(FormField(label=label, type="file", required=False, category="standard")) == kind


def test_a_field_is_classified_by_its_id_or_name_when_the_label_says_nothing() -> None:
    def field(**kw: str) -> FormField:
        return FormField(label="Attach", type="file", required=False, category="standard", **kw)

    assert classify_upload(field(id="resume")) == "resume"
    assert classify_upload(field(name="job_application[resume]")) == "resume"
    assert classify_upload(field(name="cover_letter")) == "cover_letter"
    assert classify_upload(field(id="resume_and_cover_letter")) == "other"


@pytest.mark.parametrize(
    ("accept", "allowed"),
    [
        (None, True),
        ("", True),
        (".pdf", True),
        (".PDF", True),
        (".doc,.docx,.pdf", True),
        (" .doc , .pdf ", True),
        ("application/pdf", True),
        ("application/*", True),
        ("*/*", True),
        (".docx", False),
        (".doc,.docx", False),
        ("image/*", False),
        ("application/msword", False),
        ("text/plain,application/rtf", False),
        (".pdf2", False),  # not a suffix match of "alex resume.pdf"
        ("nonsense, ???", True),  # no valid token: no restriction, like a browser
        ("nonsense,.docx", False),
    ],
)
def test_accept_lists_are_matched_like_a_browser_would(accept: str | None, allowed: bool) -> None:
    assert accept_allows(accept, "Alex Resume.pdf", "application/pdf") is allowed


def test_accept_lists_compare_equal_regardless_of_order_and_case() -> None:
    assert normalize_accept(".PDF, .docx") == normalize_accept(".docx,.pdf,.pdf")
    assert normalize_accept(".pdf") != normalize_accept(".pdf,.docx")
    assert describe_accept(" .pdf , junk ") == ".pdf" and describe_accept(None) is None


# ----------------------------------------------------------------------------- uploading


def test_the_resume_is_given_to_a_standard_file_input(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input())

    result = setup.run(target(setup.payload))

    assert (result.status, result.code, result.reason) == ("uploaded", None, None)
    assert (result.file_name, result.file_size, result.replaced, result.can_replace) == ("Alex Resume.pdf", len(PDF), False, False)
    assert setup.context.uploaded == [(URL, '[id="resume"]', "Alex Resume.pdf", len(PDF), hashlib.sha256(PDF).hexdigest())]
    assert result.submitted is False and result.manual_review_required is True
    setup.assert_clean()


def test_the_result_has_no_path_and_no_file_content(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input())

    dump = setup.run(target(setup.payload)).model_dump_json()

    assert "%PDF" not in dump and "\\" not in dump and str(tmp_path) not in dump and ":\\" not in dump
    assert set(__import__("json").loads(dump)) == {
        "field_key", "label", "status", "code", "reason", "file_name", "file_size", "replaced", "can_replace",
        "manual_review_required", "submitted",
    }  # fmt: skip


def test_the_page_is_given_bytes_and_a_name_never_a_path(tmp_path: Path) -> None:
    """The fake refuses a path, a list of paths, or any option: only ``{name, mimeType, buffer}`` works."""
    setup = Setup(tmp_path, file_input())
    locator = setup.page.main_frame.locator('[id="resume"]')

    for bad in ("C:\\Users\\me\\resume.pdf", ["a.pdf"], {"name": "a.pdf"}, {"name": "a", "mimeType": "x", "buffer": "str"}):
        with pytest.raises(AssertionError):
            locator.set_input_files(bad)
    with pytest.raises(AssertionError):
        locator.set_input_files({"name": "a", "mimeType": "x", "buffer": b"1"}, force=True)
    assert setup.context.uploaded == []


def test_a_multiple_file_input_gets_exactly_one_file(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input(multiple=True))

    result = setup.run(target(setup.payload))

    assert result.status == "uploaded" and len(setup.context.uploaded) == 1


@pytest.mark.parametrize("accept", [".pdf", ".PDF,.docx", "application/pdf", "application/*", "*/*", ".doc,.docx,.pdf"])
def test_a_field_that_accepts_the_resumes_type_receives_it(tmp_path: Path, accept: str) -> None:
    setup = Setup(tmp_path, file_input(accept=accept))

    assert setup.run(target(setup.payload)).status == "uploaded"


@pytest.mark.parametrize("accept", [".docx", ".doc,.docx", "image/*", "application/msword"])
def test_a_field_that_does_not_accept_the_resumes_type_is_skipped(tmp_path: Path, accept: str) -> None:
    setup = Setup(tmp_path, file_input(accept=accept))

    result = setup.run(target(setup.payload))

    assert (result.status, result.code) == ("skipped", "accept_mismatch") and setup.context.uploaded == []


def test_a_field_whose_accepted_types_changed_after_inspection_is_not_uploaded_to(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input(accept=".pdf,.docx"))
    prepared = target(setup.payload)
    setup.serve(page(file_input(accept=".docx")))

    result = setup.run(prepared)

    assert (result.status, result.code) == ("skipped", "changed") and "accepted file types" in result.reason
    assert setup.context.uploaded == []


def test_accepted_types_that_change_between_reading_the_form_and_uploading_are_caught(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input(accept=".pdf", _live_accept=".docx"))

    result = setup.run(target(setup.payload))

    assert (result.code, setup.context.uploaded) == ("changed", [])


def test_a_live_accept_list_that_no_longer_allows_the_resume_is_caught_even_if_it_still_equals_the_inspected_one(tmp_path: Path) -> None:
    # equal lists but the file's type is not in them: the field is skipped before the page is touched
    docx_only = file_input(accept=".docx", _live_accept=".docx")
    setup = Setup(tmp_path, docx_only)

    assert setup.run(target(setup.payload)).code == "accept_mismatch" and setup.context.uploaded == []


def test_a_field_that_became_multiple_is_not_uploaded_to(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input(_live_multiple=True))

    assert setup.run(target(setup.payload)).code == "changed" and setup.context.uploaded == []


@pytest.mark.parametrize("required", [True, False])
def test_required_and_optional_resume_fields_are_both_uploadable(tmp_path: Path, required: bool) -> None:
    setup = Setup(tmp_path, file_input(required=required))

    assert setup.run(target(setup.payload)).status == "uploaded"


def test_an_existing_attachment_is_preserved_until_the_user_confirms_replacing_it(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input(_file_count=1))

    kept = setup.run(target(setup.payload))

    assert (kept.status, kept.code, kept.can_replace, kept.replaced) == ("skipped", "existing_attachment", True, False)
    assert "already has a file attached" in kept.reason and setup.context.uploaded == []

    replaced = setup.run(target(setup.payload, replace_existing=True))

    assert (replaced.status, replaced.replaced) == ("uploaded", True) and len(setup.context.uploaded) == 1


def test_uploading_twice_does_not_replace_what_was_just_uploaded(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input())
    assert setup.run(target(setup.payload)).status == "uploaded"

    second = setup.run(target(setup.payload))

    assert (second.code, second.can_replace) == ("existing_attachment", True) and len(setup.context.uploaded) == 1


def test_a_cover_letter_or_other_document_field_never_receives_the_resume(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input(), cover_letter(), file_input(id="portfolio", name="portfolio", label="Portfolio", required=False))

    for label in ("Cover Letter", "Portfolio"):
        result = setup.run(target(setup.payload, label))
        assert (result.status, result.code) == ("skipped", "not_resume_field")

    assert setup.context.uploaded == []


def test_a_text_box_that_asks_for_a_resume_is_never_given_a_file(tmp_path: Path) -> None:
    setup = Setup(tmp_path, text(id="resume_link", name="resume_link", label="Resume link"))
    wanted = target(setup.payload, "Resume link")

    result = setup.run(wanted)

    assert (result.status, result.code) == ("skipped", "changed") and setup.context.uploaded == []


def test_a_field_that_was_renamed_into_a_cover_letter_field_is_not_uploaded_to(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input())
    prepared = target(setup.payload)
    setup.serve(page(file_input(label="Cover Letter")))

    with pytest.raises(UploadRefusedError, match="changed"):  # the key includes the label: the form is a different one
        setup.run(prepared)

    assert setup.context.uploaded == []


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"_directory": True}, "changed"),
        ({"_disabled": True}, "not_uploadable"),
        ({"_counted": False}, "not_uploadable"),
        ({"_live_type": "button"}, "changed"),
        ({"_live_tag": "div"}, "changed"),
        ({"form": 0, "_live_form": 1}, "changed"),
    ],
    ids=["directory-picker", "disabled", "hidden", "now-a-button", "now-a-div", "other-form"],
)
def test_a_file_input_that_is_not_the_one_that_was_inspected_is_not_uploaded_to(tmp_path: Path, changes: dict, code: str) -> None:
    setup = Setup(tmp_path, file_input(**changes))

    result = setup.run(target(setup.payload))

    assert (result.status, result.code) == ("skipped", code) and setup.context.uploaded == []


def test_a_field_found_by_name_only(tmp_path: Path) -> None:
    named = {"tag": "input", "type": "file", "name": "resume", "label": "Resume/CV"}
    setup = Setup(tmp_path, named)

    result = setup.run(target(setup.payload))

    assert result.status == "uploaded" and setup.context.uploaded[0][1] == 'input[type="file"][name="resume"]'


def test_two_elements_with_the_same_id_are_never_guessed_between(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input(), file_input(name="resume2", label="Resume (again)"))

    result = setup.run(target(setup.payload))

    assert (result.code, setup.context.uploaded) == ("ambiguous", [])


def test_a_field_with_no_id_or_name_is_not_uploaded_to(tmp_path: Path) -> None:
    setup = Setup(tmp_path, {"tag": "input", "type": "file", "label": "Resume/CV"})

    result = setup.run(target(setup.payload))

    assert (result.code, setup.context.uploaded) == ("ambiguous", [])


def test_a_field_that_vanished_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = Setup(tmp_path, file_input())
    monkeypatch.setattr(setup.page.main_frame, "locator", lambda selector: FakeLocator(setup.page.main_frame, selector, []))

    assert setup.run(target(setup.payload)).code == "field_missing"


def test_a_detached_input_is_reported_as_failed_without_crashing(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input(_detached=True))

    result = setup.run(target(setup.payload))

    assert (result.status, result.code) == ("skipped", "failed") and "went away" in result.reason


def test_a_page_that_clears_the_input_after_reading_the_file_is_unconfirmed_not_uploaded(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input(_clears=True))

    result = setup.run(target(setup.payload))

    assert (result.status, result.code) == ("unconfirmed", "unconfirmed") and "cleared the file input" in result.reason
    assert len(setup.context.uploaded) == 1  # it was given to the page


def test_a_page_that_ends_up_with_a_different_file_is_unconfirmed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = Setup(tmp_path, file_input())
    original = FakeLocator.set_input_files

    def swap(self: FakeLocator, files: dict | None = None, **kw: object) -> None:
        original(self, files, **kw)
        self.frame.files[self._key()] = [("other.pdf", 3)]

    monkeypatch.setattr(FakeLocator, "set_input_files", swap)

    assert setup.run(target(setup.payload)).status == "unconfirmed"


# ----------------------------------------------------------------------------- the page and the form


@pytest.mark.parametrize(
    "moved",
    [
        "https://boards.greenhouse.io/example/jobs/2?gh_jid=2",
        "https://evil.example/example/jobs/1?gh_jid=1",
        "http://boards.greenhouse.io/example/jobs/1?gh_jid=1",
        "https://boards.greenhouse.io/example/jobs/1/confirmation?gh_jid=1",
        "about:blank",
    ],
)
def test_any_other_page_is_refused_before_anything_is_read_or_uploaded(tmp_path: Path, moved: str) -> None:
    setup = Setup(tmp_path, file_input())
    wanted = target(setup.payload)
    reads = len(setup.context.evaluations)
    setup.page.url = moved

    with pytest.raises(UploadRefusedError):
        setup.run(wanted)

    assert setup.context.uploaded == [] and len(setup.context.evaluations) == reads


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p["elements"].append(text(id="new_q", label="A brand new question")),
        lambda p: p["elements"].pop(0),
        lambda p: p["elements"][0].update(label="Given name"),
    ],
    ids=["added", "removed", "renamed"],
)
def test_a_form_that_changed_since_inspection_is_refused_before_any_upload(tmp_path: Path, mutate) -> None:
    setup = Setup(tmp_path, file_input())
    prepared, wanted = setup.expected, target(setup.payload)
    now = page(file_input())
    mutate(now)
    setup.serve(now)

    with pytest.raises(UploadRefusedError, match="changed since it was inspected"):
        setup.run(wanted, expected=prepared)

    assert setup.context.uploaded == []


def test_a_page_with_no_form_is_refused(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input())
    wanted = target(setup.payload)
    setup.serve({**setup.payload, "elements": []})

    with pytest.raises(UploadRefusedError, match="No application form"):
        setup.run(wanted)


def test_an_error_page_or_non_web_page_is_refused(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input())
    wanted = target(setup.payload)
    for bad in ("chrome-error://chromewebdata/", "file:///etc/passwd"):
        setup.page.url = bad
        with pytest.raises(InspectionError):
            setup.run(wanted, inspected=bad)
    assert setup.context.uploaded == []


def test_a_closed_browser_is_reported_as_closed(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input())
    wanted = target(setup.payload)
    setup.context.simulate_user_closing_the_window()

    with pytest.raises(BrowserClosedError):
        setup.run(wanted)


def test_a_browser_closed_during_the_upload_is_reported_as_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = Setup(tmp_path, file_input())
    original = FakeLocator.set_input_files

    def upload_then_close(self: FakeLocator, files: dict | None = None, **kw: object) -> None:
        original(self, files, **kw)
        self.context.simulate_user_closing_the_window()

    monkeypatch.setattr(FakeLocator, "set_input_files", upload_then_close)

    with pytest.raises(BrowserClosedError):
        setup.run(target(setup.payload))


def test_a_page_that_navigates_after_the_upload_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = Setup(tmp_path, file_input())
    original = FakeLocator.set_input_files

    def upload_then_navigate(self: FakeLocator, files: dict | None = None, **kw: object) -> None:
        original(self, files, **kw)
        self.frame.page.url = "https://boards.greenhouse.io/example/confirmation"

    monkeypatch.setattr(FakeLocator, "set_input_files", upload_then_navigate)

    result = setup.run(target(setup.payload))

    assert (result.status, result.code) == ("unconfirmed", "navigated") and "Check the browser window" in result.reason


def test_a_page_that_errors_is_an_inspection_error_not_a_crash(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input())
    wanted = target(setup.payload)
    setup.page.main_frame.evaluate_error = RuntimeError("Execution context was destroyed")

    with pytest.raises(InspectionError, match="could not be inspected"):
        setup.run(wanted)


def test_an_upload_clicks_types_selects_navigates_and_submits_nothing(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input(), cover_letter())

    setup.run(target(setup.payload))

    setup.assert_clean()
    assert setup.context.pages == [setup.page]
    assert [e for e in setup.rig.events if e.split(" ")[0] not in ("start", "launch")] == ['upload [id="resume"]']


def test_inspection_and_ordinary_autofill_never_upload(tmp_path: Path) -> None:
    setup = Setup(tmp_path, file_input(), cover_letter())
    inspect_page(setup.page, requested_url=URL, opened_new_tab=False)
    wanted = [AutofillTarget(i, k, f, "resume.pdf") for i, (k, f) in enumerate(keyed(setup.payload)) if f.type == "file"]

    result = autofill_page(setup.page, requested_url=URL, inspected_page_url=URL, targets=wanted, expected_keys=setup.expected)

    assert [(f.status, f.code) for f in result.fields] == [("skipped", "unsupported_type")] * 2
    assert setup.context.uploaded == [] and setup.context.forbidden == []


# ----------------------------------------------------------------------------- the source and the scripts


def test_the_module_can_only_ever_upload() -> None:
    source = Path(upload.__file__).read_text(encoding="utf-8")

    for forbidden in (".click(", ".dblclick(", ".press(", ".check(", ".uncheck(", ".select_option(", ".fill(", ".type(", ".dispatch_event(",
                      ".clear(", ".goto(", ".reload(", ".go_back(", ".evaluate_handle(", ".keyboard", ".mouse", ".hover(", ".tap(",
                      ".focus(", ".submit(", "requestSubmit", "expect_file_chooser", "filechooser", "open("):  # fmt: skip
        assert forbidden not in source, forbidden
    assert source.count(".set_input_files(") == 1
    # it is given bytes: the one call passes `files=` (never a path argument)
    assert re.search(r"\.set_input_files\(\s*files=\{", source)


def test_the_upload_module_never_reads_files_the_profile_the_database_or_the_ai() -> None:
    tree = ast.parse(Path(upload.__file__).read_text(encoding="utf-8"))
    imported = {
        (node.module or "") if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        for alias in getattr(node, "names", [])
        if isinstance(node, (ast.Import, ast.ImportFrom))
    } | {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}

    assert not {m for m in imported if m.startswith(("src.storage", "src.profile", "src.documents", "sqlite3", "openai", "src.answer_generation", "pathlib", "os", "shutil", "builtins"))}
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id in ("open", "Path")]


def test_the_page_scripts_cannot_change_a_page_or_leak_file_details() -> None:
    assert PAGE_SCRIPTS == (FILE_STATE_JS, FILE_VERIFY_JS)
    for script in PAGE_SCRIPTS:
        for forbidden in (
            ".click(", ".submit(", ".focus(", ".blur(", "dispatchEvent", "innerHTML", "setAttribute", ".remove(", "fetch(",
            "XMLHttpRequest", "sendBeacon", "localStorage", "document.cookie", "window.open", "location.", ".value", "DataTransfer",
            "FileReader", "requestSubmit", "scroll", ".add(", ".append", ".text(", ".arrayBuffer(", "URL.createObjectURL",
        ):  # fmt: skip
            assert forbidden not in script, forbidden
        assert not re.search(r"\.(files|checked|selected|disabled|multiple|accept)\s*=(?!=)", script)
    # the state script reports a count and flags; it never touches a file's name, size, type or contents
    assert "files.length" in FILE_STATE_JS
    assert not re.search(r"files\[|\.name|\.size|\.type\b", FILE_STATE_JS)
    # the verify script answers with one of three words, compared inside the page
    assert re.findall(r"return\s+([^;]+);", FILE_VERIFY_JS) == ["'empty'", "files.length === 1 && files[0].name === expected.name && files[0].size === expected.size\n    ? 'equal' : 'different'"]


def test_the_file_object_does_not_print_its_contents() -> None:
    assert "%PDF" not in repr(FILE) and FILE.size == len(PDF) and FILE.sha256 == hashlib.sha256(PDF).hexdigest()


# ----------------------------------------------------------------------------- through the manager


def make_manager(rig: Rig) -> BrowserManager:
    return BrowserManager(lambda: rig.settings, starter=rig.starter, idle_check_seconds=30)


def site(rig: Rig, payload: dict | None = None) -> dict:
    payload = payload or page(file_input())
    rig.playwright.context.sites[URL] = {"title": "Apply", "main": payload}
    return payload


def test_an_upload_never_starts_a_browser(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    payload = page(file_input())
    manager = make_manager(rig)
    try:
        with pytest.raises(UploadRefusedError, match="No application browser window is open"):
            manager.upload_url(URL, target(payload), FILE, set())
        assert rig.starts == 0 and "launch" not in rig.events
    finally:
        manager.close()


def test_an_upload_needs_the_tab_this_app_opened_and_inspected(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    payload = site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        keys = {k for k, _ in keyed(payload)}

        with pytest.raises(UploadRefusedError, match="has not been inspected"):
            manager.upload_url(URL, target(payload), FILE, keys)  # opened, never inspected
        manager.inspect_url(URL)
        result = manager.upload_url(URL, target(payload), FILE, keys)

        assert result.status == "uploaded"
        assert rig.playwright.context.uploaded == [(URL, '[id="resume"]', FILE.name, FILE.size, FILE.sha256)]
    finally:
        manager.close()


def test_a_tab_the_user_opened_themselves_is_never_uploaded_to(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    payload = site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        context = rig.playwright.context
        mine = context.new_page()
        mine.url = URL
        mine.main_frame.responses = [payload]
        opened_by_app = context.pages[0]
        manager.upload_url(URL, target(payload), FILE, {k for k, _ in keyed(payload)})

        assert mine.main_frame.evaluations == [] and opened_by_app.main_frame.evaluations
        assert len(context.uploaded) == 1
    finally:
        manager.close()


def test_a_tab_opened_again_must_be_inspected_again(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    payload = site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        manager.open_url(URL)

        with pytest.raises(UploadRefusedError, match="has not been inspected"):
            manager.upload_url(URL, target(payload), FILE, {k for k, _ in keyed(payload)})
        assert rig.playwright.context.uploaded == []
    finally:
        manager.close()


def test_a_stale_inspection_is_refused_and_a_fresh_one_is_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.browser.session as session_module

    clock = [1000.0]
    monkeypatch.setattr(session_module, "_now", lambda: clock[0])
    rig = Rig(tmp_path / "profile")
    payload = site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        keys = {k for k, _ in keyed(payload)}

        clock[0] += 30 * 60 + 1
        with pytest.raises(UploadRefusedError, match="more than 30 minutes old"):
            manager.upload_url(URL, target(payload), FILE, keys)
        assert rig.playwright.context.uploaded == []

        manager.inspect_url(URL)  # inspected again: fresh
        clock[0] += 29 * 60
        assert manager.upload_url(URL, target(payload), FILE, keys).status == "uploaded"
    finally:
        manager.close()


def test_a_closed_tab_or_window_is_refused_and_nothing_new_is_opened(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    payload = site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        keys = {k for k, _ in keyed(payload)}
        rig.playwright.context.pages[0].close_tab()
        pages = len(rig.playwright.context.pages)

        with pytest.raises(UploadRefusedError, match="not open any more"):
            manager.upload_url(URL, target(payload), FILE, keys)
        assert len(rig.playwright.context.pages) == pages

        manager.open_url(URL)
        manager.inspect_url(URL)
        rig.playwright.context.simulate_user_closing_the_window()
        with pytest.raises(UploadRefusedError, match="window was closed"):
            manager.upload_url(URL, target(payload), FILE, keys)
        with pytest.raises(UploadRefusedError, match="No application browser window is open"):
            manager.upload_url(URL, target(payload), FILE, keys)  # the dead session was dropped, not restarted
        assert rig.playwright.context.uploaded == [] and rig.starts == 1
    finally:
        manager.close()


def test_all_browser_work_for_an_upload_stays_on_the_one_worker_thread(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    payload = site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        manager.upload_url(URL, target(payload), FILE, {k for k, _ in keyed(payload)})
        assert len(rig.events.threads) == 1 and threading.get_ident() not in rig.events.threads
    finally:
        manager.close()


def test_the_session_ages_an_inspection_and_forgets_it_with_the_tab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.browser.session as session_module

    clock = [50.0]
    monkeypatch.setattr(session_module, "_now", lambda: clock[0])
    rig = Rig(tmp_path / "profile")
    site(rig)
    with rig.session() as session:
        session.open_tab(URL)
        assert session.inspection_age(URL) is None
        session.mark_inspected(URL, URL)
        clock[0] += 12
        assert session.inspection_age(URL) == 12
        session.open_tab(URL)  # replaced
        assert session.inspection_age(URL) is None
        session.mark_inspected(URL, URL)
        session.tab_for(URL).close_tab()
        assert session.inspection_age(URL) is None
