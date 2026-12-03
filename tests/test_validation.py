"""Tests for application readiness validation (``src.browser.validation`` and ``BrowserManager.validate_url``) over the fake
Playwright. No browser is started. The fake page records every fill, choice, check, upload and click and refuses (and logs)
anything else, so each test can prove the validation changed nothing. Real-browser checks are in
``test_validation_real_browser.py``.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pytest

import src.browser.session as session_module
from fake_playwright import Rig, default_step_facts
from src.application_answers import field_key
from src.browser import validation
from src.browser.inspection import FormField, RawFrame, build_inspection
from src.browser.manager import BrowserManager
from src.browser.upload import UploadFile, UploadTarget
from src.browser.validation import ExpectedResume, ValidationTarget

URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"
PDF = b"%PDF-1.4\n% a tiny test resume\n%%EOF\n"
RESUME = ExpectedResume(name="Alex Resume.pdf", size=len(PDF))
SECRET = "Zebra-Quasar-7731"  # stands in for personal data: it must never come back in a report
COUNTRIES = [{"label": "Select...", "value": ""}, {"label": "United States", "value": "US"}, {"label": "Canada", "value": "CA"}]


def text(**kw: object) -> dict:
    return {"tag": "input", "type": "text", **kw}


def dropdown(label: str = "Country *", **kw: object) -> dict:
    return {"tag": "select", "id": "country", "name": "country", "label": label, "options": COUNTRIES, "required": True, **kw}


def radios(name: str, question: str, choices: list[tuple[str, str]], **kw: object) -> list[dict]:
    return [
        {"tag": "input", "type": "radio", "id": f"{name}_{v}", "name": name, "label": lab, "choice_value": v, "question": question, **kw}
        for lab, v in choices
    ]


def file_input(**kw: object) -> dict:
    return {"tag": "input", "type": "file", "id": "resume", "name": "resume", "label": "Resume/CV *", "required": True, **kw}


def page(*extra: dict | list) -> dict:
    flat = [e for item in extra for e in (item if isinstance(item, list) else [item])]
    elements = [text(id="first_name", name="first_name", label="First Name *", required=True), *flat]
    return {"frame_url": URL, "title": "Apply", "scope": "selector", "matched_selectors": ["#application_form"],
            "truncated": False, "elements": elements}  # fmt: skip


def keyed(payload: dict) -> list[tuple[str, FormField]]:
    located: list = []
    build_inspection(
        [RawFrame.model_validate(payload)], requested_url=URL, page_url=URL, page_title=None, opened_new_tab=False, located=located
    )
    taken: set[str] = set()
    return [(field_key(f, taken), f) for f, _, _ in located]


class Setup:
    def __init__(self, tmp_path: Path, *extra: dict | list) -> None:
        self.rig = Rig(tmp_path / "profile")
        self.context = self.rig.playwright.context
        self.payload = page(*extra)
        self.context.sites[URL] = {"title": "Apply", "main": self.payload}
        self.manager = BrowserManager(lambda: self.rig.settings, starter=self.rig.starter, idle_check_seconds=30)
        self.manager.open_url(URL)
        self.manager.inspect_url(URL)
        self.page = self.context.pages[0]
        self.frame = self.page.main_frame
        self.targets_at_inspection = keyed(self.payload)

    def control(self, id_: str) -> dict:
        return next(e for e in self.payload["elements"] if e.get("id") == id_)

    def type_into(self, id_: str, value: str) -> None:
        self.frame.values[(id(self.frame), id_)] = value

    def attach(self, id_: str, name: str, size: int) -> None:
        self.frame.files[(id(self.frame), id_)] = [(name, size)]

    def run(self, answers: dict[str, str] | None = None, declined: tuple[str, ...] = (), resume: ExpectedResume | None = RESUME,
            keys: set[str] | None = None):  # fmt: skip
        answers = answers or {}
        targets = [
            ValidationTarget(key, field, expected=answers.get(field.label), declined=field.label in declined)
            for key, field in self.targets_at_inspection
        ]
        return self.manager.validate_url(URL, targets, keys if keys is not None else {k for k, _ in self.targets_at_inspection}, resume)

    def assert_nothing_changed(self) -> None:
        c = self.context
        assert c.forbidden == [] and c.filled == [] and c.selected == [] and c.checked == [] and c.uploaded == [] and c.clicked == []
        assert self.page.visited == [URL] and len(c.pages) == 1
        assert not any(e.startswith(("fill", "select", "check", "upload", "click")) for e in self.rig.events)

    def close(self) -> None:
        self.manager.close()


@pytest.fixture
def setup_for(tmp_path: Path):
    made: list[Setup] = []

    def build(*extra: dict | list) -> Setup:
        made.append(Setup(tmp_path / f"case{len(made)}", *extra))
        return made[-1]

    yield build
    for setup in made:
        setup.close()


def by_label(report) -> dict[str, validation.FieldValidation]:
    return {f.label: f for f in report.fields}


# ----------------------------------------------------------------------------- a form that is in order


def test_a_form_whose_fields_all_match_is_ready_for_review_never_ready_to_submit(setup_for) -> None:
    setup = setup_for(
        text(id="email", name="email", type="email", label="Email *", required=True),
        dropdown(),
        radios("auth", "Authorized to work?", [("Yes", "yes"), ("No", "no")], required=True),
        file_input(),
    )
    setup.type_into("first_name", "Alex")
    setup.type_into("email", "alex@example.test")
    setup.control("country")["_selected"] = 1
    setup.control("auth_yes")["_checked"] = True
    setup.attach("resume", RESUME.name, RESUME.size)

    report = setup.run({"First Name": "Alex", "Email": "alex@example.test", "Country": "United States", "Authorized to work?": "Yes"})

    assert report.status == "ready_for_review" and report.counts.verified == 5 and report.counts.missing == 0
    assert report.message.startswith("Ready for your review") and "submit" in report.message.lower()
    assert (report.submitted, report.submission_supported, report.manual_review_required, report.read_only) == (False, False, True, True)
    assert report.required_unverified == 0 and report.reinspection_required is False and report.validated_at
    assert report.step_index == 1 and "Only the step" in " ".join(report.notes)
    setup.assert_nothing_changed()


# ----------------------------------------------------------------------------- text fields


def test_required_and_optional_blank_fields(setup_for) -> None:
    setup = setup_for(text(id="nick", name="nick", label="Nickname"), text(id="pet", name="pet", label="Pet"),
                      text(id="hobby", name="hobby", label="Hobby"))  # fmt: skip

    report = setup.run({"Pet": "Rex"}, declined=("Hobby",))
    fields = by_label(report)

    assert fields["First Name"].status == "missing"  # required
    assert fields["Nickname"].status == "skipped"  # optional, no answer
    assert fields["Pet"].status == "mismatch" and "optional" in fields["Pet"].explanation  # optional but has an approved answer
    assert fields["Hobby"].status == "skipped" and "chose not to answer" in fields["Hobby"].explanation
    assert report.status == "needs_attention" and report.counts.missing == 1 and report.counts.skipped == 2
    setup.assert_nothing_changed()


@pytest.mark.parametrize(
    ("typed", "expected_status"),
    [
        ("Alex", "verified"),
        ("alex", "needs_review"),  # only the letter case differs
        ("  Alex  ", "needs_review"),
        ("Alexander", "mismatch"),
    ],
)
def test_a_text_value_is_compared_with_the_approved_answer(setup_for, typed: str, expected_status: str) -> None:
    setup = setup_for()
    setup.type_into("first_name", typed)

    assert by_label(setup.run({"First Name": "Alex"}))["First Name"].status == expected_status


def test_a_reformatted_phone_number_needs_review_not_a_mismatch(setup_for) -> None:
    setup = setup_for(text(id="phone", name="phone", type="tel", label="Phone *", required=True))
    setup.type_into("first_name", "Alex")
    setup.type_into("phone", "+1 (555) 010-0123")

    assert by_label(setup.run({"First Name": "Alex", "Phone": "+1 555 010 0123"}))["Phone"].status == "needs_review"


def test_a_value_that_was_not_approved_cannot_be_verified(setup_for) -> None:
    setup = setup_for()
    setup.type_into("first_name", "typed by the user")

    report = setup.run({})  # no approved answer

    assert by_label(report)["First Name"].status == "needs_review"
    assert report.status == "ready_for_review" and report.counts.needs_review == 1  # populated, not a known problem
    assert "could not be verified" in " ".join(report.notes)


def test_a_field_the_app_filled_earlier_but_that_is_empty_now_is_not_assumed_fine(setup_for) -> None:
    setup = setup_for()
    key = setup.targets_at_inspection[0][0]
    workflow = setup.manager._workflows[URL]  # what the app believes it did
    workflow.current.filled.add(key)
    workflow.current.handled.add(key)

    field = by_label(setup.run({"First Name": "Alex"}))["First Name"]

    assert field.status == "missing" and "filled it earlier" in field.explanation


def test_the_browsers_own_validity_is_read_without_showing_anything(setup_for) -> None:
    setup = setup_for(text(id="email", name="email", type="email", label="Email", _invalid=True),
                      text(id="site", name="site", type="url", label="Website", _aria_invalid=True))  # fmt: skip
    setup.type_into("first_name", "Alex")
    setup.type_into("email", "not-an-email")
    setup.type_into("site", "https://example.test")

    report = setup.run({"First Name": "Alex", "Email": "not-an-email", "Website": "https://example.test"})
    fields = by_label(report)

    assert fields["Email"].status == "invalid" and fields["Website"].status == "invalid"
    assert fields["First Name"].status == "verified" and report.status == "needs_attention"
    assert "not-an-email" not in report.model_dump_json()
    setup.assert_nothing_changed()


def test_error_messages_the_page_shows_need_attention_even_when_every_field_matches(setup_for) -> None:
    setup = setup_for()
    setup.type_into("first_name", "Alex")
    setup.frame.page_errors = 2

    report = setup.run({"First Name": "Alex"})

    assert report.status == "needs_attention" and report.page_errors == 2 and "2 error message" in report.message


# ----------------------------------------------------------------------------- dropdowns


@pytest.mark.parametrize(
    ("selected", "answer", "status"),
    [
        (1, "United States", "verified"),
        (2, "United States", "mismatch"),
        (0, "United States", "missing"),  # still on the placeholder
        (-1, "United States", "missing"),  # nothing selected
        (1, "Narnia", "needs_review"),  # the approved answer is not one of the choices
        (1, None, "needs_review"),  # chosen by the user, not from an approved answer
    ],
)
def test_a_required_dropdown_is_checked_against_its_choices_and_the_approved_answer(setup_for, selected: int, answer: str | None, status: str) -> None:
    setup = setup_for(dropdown())
    setup.control("country")["_selected"] = selected

    report = setup.run({"Country": answer} if answer else {})

    assert by_label(report)["Country"].status == status


def test_an_optional_placeholder_dropdown_is_skipped_and_a_disabled_choice_is_invalid(setup_for) -> None:
    setup = setup_for(dropdown("Country", required=False))
    assert by_label(setup.run())["Country"].status == "skipped"

    setup.control("country")["options"] = [*COUNTRIES, {"label": "Atlantis", "value": "AT", "disabled": True}]
    setup.control("country")["_selected"] = 3
    assert by_label(setup.run())["Country"].status == "invalid"


def test_a_custom_dropdown_is_unsupported_and_a_required_one_blocks_readiness(setup_for) -> None:
    setup = setup_for({"tag": "input", "type": "text", "id": "school", "name": "school", "label": "School *", "required": True,
                       "role": "combobox"})  # fmt: skip
    setup.type_into("first_name", "Alex")

    report = setup.run({"First Name": "Alex"})

    assert by_label(report)["School"].status == "unsupported" and report.counts.verified == 1
    assert report.status == "needs_attention" and "could not be checked" in report.message and report.required_unverified == 1


# ----------------------------------------------------------------------------- radio buttons


@pytest.mark.parametrize(
    ("checked", "answer", "status"),
    [
        ("auth_yes", "Yes", "verified"),
        ("auth_no", "Yes", "mismatch"),
        (None, "Yes", "missing"),
        ("auth_yes", "Maybe", "needs_review"),
        ("auth_yes", None, "needs_review"),
    ],
)
def test_a_required_radio_group_needs_exactly_the_approved_choice(setup_for, checked: str | None, answer: str | None, status: str) -> None:
    setup = setup_for(radios("auth", "Authorized to work?", [("Yes", "yes"), ("No", "no")], required=True))
    if checked:
        setup.control(checked)["_checked"] = True

    report = setup.run({"Authorized to work?": answer} if answer else {})

    assert by_label(report)["Authorized to work?"].status == status


def test_two_checked_radio_buttons_or_a_changed_group_are_not_trusted(setup_for) -> None:
    setup = setup_for(radios("auth", "Authorized to work?", [("Yes", "yes"), ("No", "no")], required=True))
    setup.control("auth_yes")["_checked"] = True
    setup.control("auth_no")["_checked"] = True
    assert by_label(setup.run({"Authorized to work?": "Yes"}))["Authorized to work?"].status == "invalid"

    setup.control("auth_no")["_live_type"] = "text"  # the live element is no longer a radio button
    assert by_label(setup.run({"Authorized to work?": "Yes"}))["Authorized to work?"].status == "unsupported"


# ----------------------------------------------------------------------------- resume uploads


def test_the_resume_must_be_the_file_attached_to_the_resume_field(setup_for) -> None:
    setup = setup_for(file_input(), file_input(id="cover_letter", name="cover_letter", label="Cover Letter", required=False))

    assert by_label(setup.run())["Resume/CV"].status == "missing"  # nothing attached
    setup.attach("resume", RESUME.name, RESUME.size)
    assert by_label(setup.run())["Resume/CV"].status == "verified"
    setup.attach("resume", "Other.pdf", 7)
    other = by_label(setup.run())["Resume/CV"]
    assert other.status == "mismatch" and "Other.pdf" not in other.explanation
    assert by_label(setup.run(resume=None))["Resume/CV"].status == "needs_review"  # the resume itself could not be read

    setup.attach("cover_letter", "letter.pdf", 9)
    cover = by_label(setup.run())["Cover Letter"]
    assert cover.status == "needs_review" and "letter.pdf" not in cover.explanation  # the app never uploads these
    setup.assert_nothing_changed()


def test_a_page_that_cleared_the_file_input_after_an_upload_is_unverifiable_not_verified(setup_for) -> None:
    setup = setup_for(file_input(_clears=True))
    key = next(k for k, f in setup.targets_at_inspection if f.type == "file")
    field = next(f for k, f in setup.targets_at_inspection if f.type == "file")
    upload = setup.manager.upload_url(
        URL, UploadTarget(key, field), UploadFile("Alex Resume.pdf", "application/pdf", PDF), {k for k, _ in setup.targets_at_inspection}
    )
    assert upload.status == "unconfirmed"

    resume = by_label(setup.run())["Resume/CV"]

    assert resume.status == "needs_review" and "cannot be independently confirmed" in resume.explanation


def test_an_upload_the_page_no_longer_holds_is_missing_not_assumed(setup_for) -> None:
    setup = setup_for(file_input())
    key, field = next((k, f) for k, f in setup.targets_at_inspection if f.type == "file")
    setup.manager.upload_url(URL, UploadTarget(key, field), UploadFile("Alex Resume.pdf", "application/pdf", PDF), {k for k, _ in setup.targets_at_inspection})
    setup.frame.files.clear()  # the page dropped it (a reload, a reset...)

    resume = by_label(setup.run())["Resume/CV"]

    assert resume.status == "missing" and "no longer holds it" in resume.explanation


def test_the_report_never_contains_a_file_name_or_a_path(setup_for) -> None:
    setup = setup_for(file_input())
    setup.attach("resume", RESUME.name, RESUME.size)

    dump = setup.run().model_dump_json()

    assert "Alex Resume" not in dump and "%PDF" not in dump and ":\\" not in dump and "\\\\" not in dump


# ----------------------------------------------------------------------------- when it cannot be validated


def cannot(report, reason: str) -> None:
    assert report.status == "cannot_validate" and report.reason == reason and report.reinspection_required is True
    assert report.fields == [] and report.counts == validation.ReadinessCounts()


def test_a_stale_inspection_cannot_be_validated_until_it_is_inspected_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(session_module, "_now", lambda: clock[0])
    setup = Setup(tmp_path)
    try:
        clock[0] += 30 * 60 + 1
        cannot(setup.run(), "stale")
        assert setup.context.validation_reads == []  # the page was not even read

        setup.manager.inspect_url(URL)
        assert setup.run().status != "cannot_validate"
    finally:
        setup.close()


def test_a_page_that_moved_or_a_form_that_changed_cannot_be_validated(setup_for) -> None:
    setup = setup_for()
    setup.page.url = "https://boards.greenhouse.io/example/jobs/2?gh_jid=2"
    cannot(setup.run(), "page_moved")

    setup = setup_for()
    setup.payload["elements"].append(text(id="extra", name="extra", label="Extra"))  # a field appeared
    cannot(setup.run(), "form_changed")

    setup = setup_for()
    setup.run()
    cannot(setup.run(keys=set()), "form_changed")  # the answers were prepared for a different form
    setup.assert_nothing_changed()


def test_a_missing_or_closed_browser_tab_cannot_be_validated_and_nothing_is_opened(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    manager = BrowserManager(lambda: rig.settings, starter=rig.starter, idle_check_seconds=30)
    try:
        assert manager.validate_url(URL, [], set(), None).reason == "browser_closed"
        assert rig.starts == 0  # validating never starts a browser

        rig.playwright.context.sites[URL] = {"title": "Apply", "main": page()}
        manager.open_url(URL)
        assert manager.validate_url(URL, [], set(), None).reason == "not_inspected"  # opened, never inspected
        manager.inspect_url(URL)
        rig.playwright.context.pages[0].close_tab()
        pages = len(rig.playwright.context.pages)
        cannot(manager.validate_url(URL, [], set(), None), "tab_closed")
        assert len(rig.playwright.context.pages) == pages

        manager.open_url(URL)
        manager.inspect_url(URL)
        rig.playwright.context.simulate_user_closing_the_window()
        cannot(manager.validate_url(URL, [], set(), None), "browser_closed")
        assert rig.starts == 1
    finally:
        manager.close()


def test_a_tab_the_user_opened_themselves_is_never_read(setup_for) -> None:
    setup = setup_for()
    mine = setup.context.new_page()
    mine.url = URL
    mine.main_frame.responses = [setup.payload]

    setup.run()

    assert mine.main_frame.evaluations == [] and setup.frame.evaluations


def test_a_captcha_challenge_page_is_not_validated(setup_for) -> None:
    setup = setup_for()
    setup.payload["elements"] = []  # a bot check in place of the form
    setup.frame.step_facts = {**default_step_facts(setup.frame), "captcha": True, "title": "Just a moment..."}
    setup.manager.inspect_url(URL)

    cannot(setup.run(), "captcha")


# ----------------------------------------------------------------------------- read-only and private


def test_validation_only_ever_runs_its_own_read_only_scripts_and_changes_nothing(setup_for) -> None:
    setup = setup_for(dropdown(), radios("auth", "Authorized to work?", [("Yes", "yes"), ("No", "no")], required=True), file_input())
    before = list(setup.rig.events)

    setup.run({"First Name": "Alex", "Country": "Canada", "Authorized to work?": "Yes"})

    setup.assert_nothing_changed()
    assert [e for e in setup.rig.events if e not in before] == []  # not one fill / select / check / upload / click / goto event
    assert setup.context.validation_reads  # and it did read the page


def test_validation_does_not_move_the_inspection_or_the_workflow(setup_for) -> None:
    setup = setup_for()
    before = setup.manager.workflow_status(URL)

    for _ in range(3):
        setup.run({"First Name": "Alex"})

    after = setup.manager.workflow_status(URL)
    assert (after.status, after.current_inspected, after.inspected_at, after.pending_answers) == (
        before.status, before.current_inspected, before.inspected_at, before.pending_answers)  # fmt: skip
    assert after.current_step.answers_filled == 0 and after.current_step.fingerprint == before.current_step.fingerprint


def test_no_answer_or_value_appears_in_the_report_or_the_logs(setup_for, caplog: pytest.LogCaptureFixture) -> None:
    setup = setup_for(text(id="email", name="email", type="email", label="Email", _invalid=True), dropdown(),
                      radios("auth", "Authorized to work?", [("Yes", "yes"), ("No", "no")], required=True))  # fmt: skip
    setup.type_into("first_name", SECRET)
    setup.type_into("email", SECRET + "@example.test")
    setup.control("country")["_selected"] = 2
    setup.control("auth_no")["_checked"] = True
    with caplog.at_level(logging.DEBUG):
        report = setup.run({"First Name": "different-" + SECRET, "Email": SECRET + "!", "Country": "United States", "Authorized to work?": "Yes"})

    dump = report.model_dump_json()
    assert report.counts.mismatch == 3 and report.counts.invalid == 1
    for private in (SECRET, "United States", "Canada", "alex"):
        assert private not in dump, private
    assert SECRET not in caplog.text and SECRET not in json.dumps(setup.rig.events)


# ----------------------------------------------------------------------------- the scripts themselves


def test_the_validation_scripts_cannot_change_a_page_or_read_what_the_browser_would_quote() -> None:
    assert validation.PAGE_SCRIPTS == (validation.CONTROL_STATE_JS, validation.RADIO_VALIDITY_JS, validation.PAGE_ERRORS_JS)
    for script in validation.PAGE_SCRIPTS:
        for forbidden in (
            ".click(", ".submit(", "requestSubmit", ".focus(", ".blur(", "dispatchEvent", "setAttribute", "removeAttribute",
            "appendChild", "insertBefore", ".remove(", "scrollIntoView", ".scroll", "fetch(", "XMLHttpRequest", "sendBeacon",
            "window.open", "localStorage", "sessionStorage", "document.cookie", "execCommand", ".select(", ".reset(", ".write(",
            "innerHTML", "postMessage", "eval(", "checkValidity", "reportValidity", "setCustomValidity", "validationMessage", ".files",
            ".selected", ".options",
        ):  # fmt: skip
            assert forbidden not in script, forbidden
        assert not re.search(r"\.[A-Za-z]+\s*=(?!=)", script)  # no property is ever assigned
        assert not re.search(r"\blocation\s*=(?!=)", script)


def test_the_module_calls_nothing_that_can_act_on_a_page() -> None:
    import ast

    tree = ast.parse(Path(validation.__file__).read_text(encoding="utf-8"))
    called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}

    assert called & {"fill", "click", "check", "uncheck", "select_option", "set_input_files", "press", "goto", "reload", "hover",
                     "focus", "dispatch_event", "evaluate_handle", "submit", "requestSubmit", "type"} == set()  # fmt: skip
    assert called & {"evaluate", "evaluate_all", "count", "locator"} == {"evaluate", "evaluate_all", "count", "locator"}
