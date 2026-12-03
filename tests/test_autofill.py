"""Tests for assisted autofill (``src.browser.autofill``) over the fake Playwright.

No browser is started and nothing here can reach a real page: the fake page records every
fill and refuses (and logs) anything else a page could be asked to do.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from fake_playwright import CLOSED_MESSAGE, FakeFrame, FakeLocator, Rig
from src.application_answers import field_key
from src.browser import autofill
from src.browser.autofill import (
    LIVE_CHECK_JS,
    OPTION_JS,
    POPUP_JS,
    PAGE_SCRIPTS,
    RADIO_GROUP_JS,
    SELECT_STATE_JS,
    VERIFY_JS,
    AutofillRefusedError,
    AutofillRequest,
    AutofillTarget,
    autofill_page,
    same_page,
    selector_for,
)
from src.browser.inspection import FormField, InspectionError, RawFrame, build_inspection
from src.browser.manager import BrowserManager
from src.browser.session import BrowserClosedError

URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"


def control(**kw: object) -> dict:
    return {"tag": "input", "type": "text", **kw}


def form(*extra: dict) -> dict:
    """A canned application page: one control of every supported type, plus whatever is added."""
    elements = [
        control(id="first_name", name="first_name", label="First Name *", required=True),
        control(id="email", name="email", type="email", label="Email *", required=True),
        control(id="phone", name="phone", type="tel", label="Phone"),
        control(id="website", name="website", type="url", label="Website"),
        {"tag": "textarea", "id": "why", "label": "Why do you want to work here?"},
        *extra,
    ]
    return {"frame_url": URL, "title": "Apply", "scope": "selector", "matched_selectors": ["#application_form"],
            "truncated": False, "elements": elements}  # fmt: skip


def keyed(payload: dict) -> list[tuple[str, FormField]]:
    located: list = []
    build_inspection(
        [RawFrame.model_validate(payload)], requested_url=URL, page_url=URL, page_title=None, opened_new_tab=False, located=located
    )
    taken: set[str] = set()
    return [(field_key(f, taken), f) for f, _, _ in located]


def target(payload: dict, label: str, text: str = "an answer", **kw: object) -> AutofillTarget:
    key, field = next((k, f) for k, f in keyed(payload) if f.label == label)
    return AutofillTarget(answer_id=abs(hash(key)) % 10_000, field_key=key, field=field, text=text, **kw)  # type: ignore[arg-type]


class Setup:
    def __init__(self, tmp_path: Path, payload: dict | None = None) -> None:
        self.rig = Rig(tmp_path / "profile")
        self.context = self.rig.playwright.context
        self.page = self.context.pages[0]
        self.payload = payload or form()
        self.page.url = URL
        self.page.main_frame.responses = [self.payload]

    @property
    def expected(self) -> set[str]:
        return {key for key, _ in keyed(self.payload)}

    def run(self, *targets: AutofillTarget, expected: set[str] | None = None, inspected: str = URL):
        return autofill_page(
            self.page,
            requested_url=URL,
            inspected_page_url=inspected,
            targets=list(targets),
            expected_keys=self.expected if expected is None else expected,
        )

    def typed(self) -> dict[str, str]:
        return {selector: text for _, selector, text in self.context.filled}

    def assert_untouched_otherwise(self) -> None:
        assert self.context.forbidden == [] and self.context.uploaded == []  # ordinary autofill never uploads
        assert self.page.visited == [] and not any(e.startswith(("goto", "new_page")) for e in self.rig.events)


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def by_label(result, label: str):
    return next(f for f in result.fields if f.label == label)


# ----------------------------------------------------------------------------- supported types


def test_each_supported_field_type_is_filled(setup: Setup) -> None:
    payload = setup.payload
    result = setup.run(
        target(payload, "First Name", "Alex"),
        target(payload, "Email", "alex@example.test"),
        target(payload, "Phone", "+1 555 0100"),
        target(payload, "Website", "https://alex.example.test"),
        target(payload, "Why do you want to work here?", "Because\nof the mission."),
    )

    assert (result.considered, result.filled, result.skipped) == (5, 5, 0)
    assert [(f.status, f.code, f.reason) for f in result.fields] == [("filled", None, None)] * 5
    assert setup.typed() == {
        '[id="first_name"]': "Alex",
        '[id="email"]': "alex@example.test",
        '[id="phone"]': "+1 555 0100",
        '[id="website"]': "https://alex.example.test",
        '[id="why"]': "Because\nof the mission.",
    }
    assert result.manual_review_required is True and result.submitted is False
    setup.assert_untouched_otherwise()


def test_the_result_never_contains_an_answer(setup: Setup) -> None:
    result = setup.run(target(setup.payload, "Email", "private@example.test"))

    assert "private@example.test" not in result.model_dump_json()


def test_a_field_without_an_id_is_found_by_its_name_and_tag(setup: Setup) -> None:
    payload = form(control(name="nickname", label="Nickname"))
    setup.payload = payload
    setup.page.main_frame.responses = [payload]

    result = setup.run(target(payload, "Nickname", "Al"))

    assert result.filled == 1 and setup.typed() == {'input[name="nickname"]': "Al"}


def test_selectors_are_built_from_the_pages_own_identifiers_and_escaped() -> None:
    field = FormField(label="x", type="text", required=False, category="custom", id='we"ird\\id')

    assert selector_for(field) == '[id="we\\"ird\\\\id"]'
    assert selector_for(FormField(label="x", type="text", required=False, category="custom")) is None
    assert selector_for(FormField(label="x", type="text", required=False, category="custom", id="a\nb")) is None
    assert selector_for(FormField(label="x", type="textarea", required=False, category="custom", name="n")) == 'textarea[name="n"]'


# ----------------------------------------------------------------------------- unsupported fields


UNSUPPORTED = [
    ("Resume/CV", control(type="file", id="resume", label="Resume/CV"), "file"),
    ("Start date", control(type="date", id="start", label="Start date"), "date"),
    ("Years", control(type="number", id="years", label="Years"), "number"),
]  # dropdowns and radio buttons are supported since Step 9.6 (test_autofill_choices.py), checkboxes since Step 12.1 (test_autofill_checkboxes.py)


@pytest.mark.parametrize(("label", "element", "kind"), UNSUPPORTED, ids=[u[2] for u in UNSUPPORTED])
def test_unsupported_field_types_are_never_touched(tmp_path: Path, label: str, element: dict, kind: str) -> None:
    setup = Setup(tmp_path, form(element))

    result = setup.run(target(setup.payload, label, "anything"))

    skipped = result.fields[0]
    assert (skipped.status, skipped.code) == ("skipped", "unsupported_type") and kind in skipped.reason
    assert setup.context.filled == [] and setup.context.live_checks == []  # not even looked up
    setup.assert_untouched_otherwise()


def test_a_field_that_became_a_dropdown_since_it_was_prepared_is_not_filled(setup: Setup) -> None:
    stale = target(setup.payload, "First Name", "Alex")
    now = form()
    now["elements"][0] = {"tag": "select", "id": "first_name", "name": "first_name", "label": "First Name *", "options": []}
    setup.payload = now
    setup.page.main_frame.responses = [now]

    result = setup.run(stale)

    assert result.fields[0].code == "changed" and setup.context.filled == []


def test_a_text_field_that_turned_into_a_combobox_is_not_filled(setup: Setup) -> None:
    payload = form(control(id="loc", label="Location", role="combobox"))
    setup.payload = payload
    setup.page.main_frame.responses = [payload]
    stale = target(form(control(id="loc", label="Location")), "Location", "Springfield")

    result = setup.run(stale)

    assert result.fields[0].code in ("changed", "unsupported_type") and setup.context.filled == []


def test_a_live_element_of_another_kind_than_inspected_is_not_filled(tmp_path: Path) -> None:
    setup = Setup(tmp_path, form(control(id="x", label="Notes", _live_type="password")))

    result = setup.run(target(setup.payload, "Notes", "secret"))

    assert result.fields[0].code == "changed" and setup.context.filled == []


# ----------------------------------------------------------------------------- self-identification and blanks


def test_self_identification_fields_are_never_filled(tmp_path: Path) -> None:
    payload = form(
        control(id="gender_text", name="gender", label="Gender"),  # recognised as EEO by its name
        control(id="pronouns", label="What are your pronouns?"),  # recognised by its wording
        control(id="note", label="Anything else?"),  # not EEO itself, but the caller flagged it
    )
    setup = Setup(tmp_path, payload)

    result = setup.run(
        target(payload, "Gender", "Female"),
        target(payload, "What are your pronouns?", "she/her"),
        target(payload, "Anything else?", "text", eeo=True),
    )

    assert [(f.status, f.code) for f in result.fields] == [("skipped", "self_identification")] * 3
    assert setup.context.filled == []


def test_a_blank_answer_is_never_typed(setup: Setup) -> None:
    result = setup.run(target(setup.payload, "First Name", "   "))

    assert (result.fields[0].code, result.filled) == ("blank_answer", 0) and setup.context.filled == []


# ----------------------------------------------------------------------------- existing text


def test_text_that_is_already_in_a_field_is_not_overwritten(tmp_path: Path) -> None:
    payload = form()
    payload["elements"][0]["_value"] = "Typed by the user"
    setup = Setup(tmp_path, payload)

    result = setup.run(target(payload, "First Name", "Alex"), target(payload, "Email", "alex@example.test"))

    kept = by_label(result, "First Name")
    assert (kept.status, kept.code, kept.can_replace) == ("skipped", "existing_value", True)
    assert "already contains text" in kept.reason
    assert setup.typed() == {'[id="email"]': "alex@example.test"}  # the other field was still filled
    assert (result.filled, result.skipped) == (1, 1)


def test_existing_text_is_replaced_only_when_the_user_confirmed_that_field(tmp_path: Path) -> None:
    payload = form()
    payload["elements"][0]["_value"] = "Old"
    payload["elements"][1]["_value"] = "old@example.test"
    setup = Setup(tmp_path, payload)

    result = setup.run(
        target(payload, "First Name", "Alex", overwrite=True),
        target(payload, "Email", "alex@example.test"),
    )

    assert by_label(result, "First Name").status == "filled"
    assert by_label(result, "Email").code == "existing_value"
    assert setup.typed() == {'[id="first_name"]': "Alex"}


def test_whether_a_field_is_empty_is_decided_inside_the_page() -> None:
    """The live check returns a flag, not the field's text."""
    assert "has_value: (el.value || '').length > 0" in LIVE_CHECK_JS
    assert "return 'empty'" in VERIFY_JS and "value: el.value" not in LIVE_CHECK_JS
    assert not re.search(r"return\s+(el\.)?value\s*;", VERIFY_JS)


# ----------------------------------------------------------------------------- the page changed


def test_a_changed_application_address_stops_everything_before_any_read_or_fill(setup: Setup) -> None:
    setup.page.url = "https://boards.greenhouse.io/example/jobs/2?gh_jid=2"
    reads_before = len(setup.context.evaluations)

    with pytest.raises(AutofillRefusedError, match="moved on"):
        setup.run(target(setup.payload, "First Name", "Alex"))

    assert setup.context.filled == [] and len(setup.context.evaluations) == reads_before


@pytest.mark.parametrize(
    "moved",
    [
        "https://boards.greenhouse.io/example/jobs/1?gh_jid=2",  # another job on the same path
        "https://evil.example/example/jobs/1?gh_jid=1",
        "http://boards.greenhouse.io/example/jobs/1?gh_jid=1",
        "https://boards.greenhouse.io/example/jobs/1/confirmation?gh_jid=1",
        "about:blank",
    ],
)
def test_any_other_page_is_refused(setup: Setup, moved: str) -> None:
    setup.page.url = moved

    with pytest.raises(AutofillRefusedError):
        setup.run(target(setup.payload, "First Name", "Alex"))

    assert setup.context.filled == []


def test_a_fragment_or_trailing_slash_is_still_the_same_page() -> None:
    assert same_page("https://a.test/x/?q=1#top", "https://a.test/x?q=1")
    assert same_page("https://A.test:443/x", "https://a.test/x")
    assert not same_page("https://a.test/x?q=1", "https://a.test/x?q=2")
    assert not same_page("https://a.test:8443/x", "https://a.test/x")
    assert not same_page("https://a.test:bad/x", "https://a.test/x")


def test_a_field_added_to_the_form_stops_autofill(setup: Setup) -> None:
    prepared = setup.expected
    wanted = target(setup.payload, "First Name", "Alex")
    now = form(control(id="surprise", label="A brand new question"))
    setup.payload = now
    setup.page.main_frame.responses = [now]

    with pytest.raises(AutofillRefusedError, match=r"changed.*1 field\(s\) added, 0 removed"):
        setup.run(wanted, expected=prepared)

    assert setup.context.filled == []


def test_a_field_removed_from_the_form_stops_autofill(setup: Setup) -> None:
    prepared = setup.expected
    wanted = target(setup.payload, "First Name", "Alex")
    now = form()
    del now["elements"][2]
    setup.page.main_frame.responses = [now]

    with pytest.raises(AutofillRefusedError, match=r"0 field\(s\) added, 1 removed"):
        setup.run(wanted, expected=prepared)

    assert setup.context.filled == []


def test_a_renamed_field_counts_as_a_changed_form(setup: Setup) -> None:
    prepared = setup.expected
    wanted = target(setup.payload, "Email", "alex@example.test")
    now = form()
    now["elements"][1]["label"] = "Work email *"
    setup.page.main_frame.responses = [now]

    with pytest.raises(AutofillRefusedError, match="changed"):
        setup.run(wanted, expected=prepared)

    assert setup.context.filled == []


def test_a_page_with_no_form_is_refused(setup: Setup) -> None:
    setup.page.main_frame.responses = [{**form(), "elements": []}]

    with pytest.raises(AutofillRefusedError, match="No application form"):
        setup.run(target(setup.payload, "First Name", "Alex"))


def test_an_error_page_or_non_web_page_is_refused(setup: Setup) -> None:
    for bad in ("chrome-error://chromewebdata/", "file:///etc/passwd"):
        setup.page.url = bad
        with pytest.raises(InspectionError):
            setup.run(target(setup.payload, "First Name", "Alex"), inspected=bad)
    assert setup.context.filled == []


def test_a_field_that_is_gone_when_filling_starts_is_skipped(setup: Setup) -> None:
    wanted = target(setup.payload, "First Name", "Alex")
    # keys still match, but the element is missing from the page by the time it is looked up
    setup.page.main_frame.locator = lambda selector: FakeLocator(setup.page.main_frame, selector, [])  # type: ignore[method-assign]

    result = setup.run(wanted)

    assert (result.fields[0].code, setup.context.filled) == ("field_missing", [])


def test_a_field_whose_label_or_type_no_longer_matches_is_skipped(setup: Setup) -> None:
    wanted = target(setup.payload, "Email", "alex@example.test")
    other = FormField(label="Email", type="textarea", required=True, category="standard", id="email")

    result = setup.run(AutofillTarget(wanted.answer_id, wanted.field_key, other, "alex@example.test"))

    assert result.fields[0].code in ("changed", "unsupported_type") and setup.context.filled == []


# ----------------------------------------------------------------------------- stale, ambiguous, partial


def test_two_elements_with_the_same_id_are_never_guessed_between(tmp_path: Path) -> None:
    payload = form(control(id="dup", label="Left"), control(id="dup", label="Right"))
    setup = Setup(tmp_path, payload)

    result = setup.run(target(payload, "Left", "text"), target(payload, "Right", "text"))

    assert [(f.status, f.code) for f in result.fields] == [("skipped", "ambiguous")] * 2
    assert setup.context.filled == []


def test_a_field_with_no_id_or_name_is_not_filled(tmp_path: Path) -> None:
    payload = form(control(label="Mystery"))
    setup = Setup(tmp_path, payload)

    result = setup.run(target(payload, "Mystery", "text"))

    assert (result.fields[0].code, setup.context.filled) == ("ambiguous", [])
    assert "no id or name" in result.fields[0].reason


def test_hidden_disabled_and_read_only_fields_are_skipped(tmp_path: Path) -> None:
    payload = form(
        control(id="h", label="Hidden one", visible=False),
        control(id="d", label="Disabled one", _disabled=True),
        control(id="r", label="Read-only one", _readonly=True),
    )
    setup = Setup(tmp_path, payload)

    result = setup.run(*(target(payload, label, "text") for label in ("Hidden one", "Disabled one", "Read-only one")))

    assert [(f.status, f.code) for f in result.fields] == [("skipped", "not_fillable")] * 3
    assert setup.context.filled == []


def test_a_detached_element_is_skipped_and_the_rest_are_still_filled(tmp_path: Path) -> None:
    payload = form()
    payload["elements"][1]["_detached"] = True
    setup = Setup(tmp_path, payload)

    result = setup.run(
        target(payload, "First Name", "Alex"),
        target(payload, "Email", "alex@example.test"),
        target(payload, "Phone", "+1 555 0100"),
    )

    assert [(f.label, f.status, f.code) for f in result.fields] == [
        ("First Name", "filled", None),
        ("Email", "skipped", "failed"),
        ("Phone", "filled", None),
    ]
    assert (result.considered, result.filled, result.skipped) == (3, 2, 1)
    assert "went away" in by_label(result, "Email").reason


def test_if_the_page_moves_during_filling_the_remaining_fields_are_not_touched(setup: Setup, monkeypatch) -> None:
    original = FakeLocator.fill

    def fill_then_navigate(self: FakeLocator, value: str, **kw: object) -> None:
        original(self, value, **kw)
        self.frame.page.url = "https://boards.greenhouse.io/example/confirmation"

    monkeypatch.setattr(FakeLocator, "fill", fill_then_navigate)

    result = setup.run(
        target(setup.payload, "First Name", "Alex"),
        target(setup.payload, "Email", "alex@example.test"),
        target(setup.payload, "Phone", "+1 555 0100"),
    )

    assert [(f.status, f.code) for f in result.fields] == [("filled", None), ("skipped", "aborted"), ("skipped", "aborted")]
    assert list(setup.typed()) == ['[id="first_name"]']


def test_a_failure_that_also_moves_the_page_aborts_the_rest(setup: Setup, monkeypatch) -> None:
    def fail_and_navigate(self: FakeLocator, value: str, **kw: object) -> None:
        self.frame.page.url = "https://elsewhere.example/"
        raise RuntimeError("Execution context was destroyed, most likely because of a navigation")

    monkeypatch.setattr(FakeLocator, "fill", fail_and_navigate)

    result = setup.run(target(setup.payload, "First Name", "Alex"), target(setup.payload, "Email", "alex@example.test"))

    assert [f.code for f in result.fields] == ["failed", "aborted"]


def test_text_the_page_reformats_is_reported_for_checking(tmp_path: Path) -> None:
    payload = form()
    payload["elements"][2]["_sanitize"] = True  # the page upper-cases what is typed
    setup = Setup(tmp_path, payload)

    result = setup.run(target(payload, "Phone", "+1 555 0100 ext. 5"))

    assert result.fields[0].status == "filled" and "changed the text" in result.fields[0].reason


def test_text_the_page_discards_is_not_reported_as_filled(tmp_path: Path) -> None:
    payload = form()
    payload["elements"][0]["_rejects"] = True
    setup = Setup(tmp_path, payload)

    result = setup.run(target(payload, "First Name", "Alex"))

    assert (result.fields[0].status, result.fields[0].code, result.filled) == ("skipped", "failed", 0)


def test_a_sensitive_flag_is_carried_into_the_result(setup: Setup) -> None:
    result = setup.run(target(setup.payload, "First Name", "Alex", sensitive=True))

    assert result.fields[0].sensitive is True


# ----------------------------------------------------------------------------- frames


GREENHOUSE_FRAME = "https://boards.greenhouse.io/embed/job_app?for=example&token=1"


def test_an_embedded_application_form_is_filled_in_its_own_frame(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    page = rig.playwright.context.pages[0]
    page.url = "https://example.com/careers?gh_jid=1"
    page.main_frame.responses = [{**form(), "frame_url": page.url, "scope": "document", "matched_selectors": [], "elements": []}]
    embedded = {**form(), "frame_url": GREENHOUSE_FRAME}
    broken = FakeFrame(page, "https://boards.greenhouse.io/embed/broken", {})
    broken.evaluate_error = RuntimeError("frame went away")
    good = FakeFrame(page, GREENHOUSE_FRAME, embedded)
    page.child_frames = [broken, good]  # a frame that cannot be read must not shift which frame a field is in
    located: list = []
    build_inspection([RawFrame.model_validate(embedded)], requested_url=page.url, page_url=page.url, page_title=None,
                     opened_new_tab=False, located=located)  # fmt: skip
    taken: set[str] = set()
    keys = {field_key(f, taken): f for f, _, _ in located}
    key = next(k for k, f in keys.items() if f.label == "Email")

    result = autofill_page(
        page,
        requested_url=page.url,
        inspected_page_url=page.url,
        targets=[AutofillTarget(1, key, keys[key], "alex@example.test")],
        expected_keys=set(keys),
    )

    assert result.filled == 1
    assert rig.playwright.context.filled == [(GREENHOUSE_FRAME, '[id="email"]', "alex@example.test")]


# ----------------------------------------------------------------------------- closed browser, no side effects


def test_a_closed_browser_is_reported_as_closed(setup: Setup) -> None:
    wanted = target(setup.payload, "First Name", "Alex")
    setup.context.simulate_user_closing_the_window()

    with pytest.raises(BrowserClosedError):
        setup.run(wanted)


def test_a_browser_closed_in_the_middle_of_filling_is_reported_as_closed(setup: Setup, monkeypatch) -> None:
    original = FakeLocator.fill

    def fill_then_close(self: FakeLocator, value: str, **kw: object) -> None:
        original(self, value, **kw)
        self.context.simulate_user_closing_the_window()

    monkeypatch.setattr(FakeLocator, "fill", fill_then_close)

    with pytest.raises(BrowserClosedError):
        setup.run(target(setup.payload, "First Name", "Alex"), target(setup.payload, "Email", "a@example.test"))

    assert len(setup.context.filled) == 1  # it stopped at once


def test_a_page_that_errors_is_an_inspection_error_not_a_crash(setup: Setup) -> None:
    setup.page.main_frame.evaluate_error = RuntimeError("Execution context was destroyed")

    with pytest.raises(InspectionError, match="could not be"):
        setup.run(target(setup.payload, "First Name", "Alex"))


def test_the_fake_locator_really_refuses_everything_but_what_autofill_may_do(setup: Setup) -> None:
    """Guards the guard: clicking, typing keys, unchecking, uploading and the rest are all refused and logged."""
    locator = setup.page.main_frame.locator('[id="first_name"]')
    actions = ("dblclick", "press", "uncheck", "set_checked", "set_input_files", "type", "dispatch_event", "clear",
               "focus", "hover", "tap", "drag_to", "evaluate_handle")  # fmt: skip

    for action in actions:
        with pytest.raises(AssertionError):
            getattr(locator, action)("x")

    assert setup.context.forbidden == list(actions)
    with pytest.raises(AssertionError):
        locator.click()  # only a custom dropdown or one of its options may be clicked (Step 12.2)
    assert setup.context.forbidden[-1] == "click"
    # the two choosing calls exist, but only in their plain form and only on the right kind of element
    with pytest.raises(AssertionError):
        locator.select_option(index=0)
    with pytest.raises(AssertionError):
        locator.select_option(label="x")
    with pytest.raises(AssertionError):
        locator.select_option(value="x")  # not a <select>
    with pytest.raises(AssertionError):
        locator.check()  # not a radio button
    with pytest.raises(AssertionError):
        locator.check(force=True)
    with pytest.raises(AssertionError):
        setup.page.fill("#x", "text")  # filling straight on the page (not through a checked locator) is still refused


def test_a_full_run_clicks_nothing_uploads_nothing_and_never_navigates(setup: Setup) -> None:
    payload = setup.payload
    setup.run(*(target(payload, label, "text") for label in ("First Name", "Email", "Phone", "Website")))

    setup.assert_untouched_otherwise()
    assert setup.context.pages == [setup.page]  # no tab opened
    assert not any(isinstance(e, str) and e.startswith(("goto", "new_page")) for e in setup.rig.events)


def test_the_live_scripts_cannot_change_a_page_or_leak_its_text() -> None:
    assert PAGE_SCRIPTS == (LIVE_CHECK_JS, VERIFY_JS, SELECT_STATE_JS, RADIO_GROUP_JS, POPUP_JS, OPTION_JS)
    for script in PAGE_SCRIPTS:
        for forbidden in (
            ".click(", ".submit(", ".focus(", ".blur(", "dispatchEvent", "innerHTML", "setAttribute", ".remove(",
            "fetch(", "XMLHttpRequest", "sendBeacon", "localStorage", "document.cookie", "window.open", "location.",
            ".value =", ".value=", ".files", "requestSubmit", "scroll", ".select(", ".reset(", ".add(", ".append",
        ):  # fmt: skip
            assert forbidden not in script, forbidden
        # reading a state is fine (the radio script reports ``checked``); assigning one never is
        assert not re.search(r"\.(checked|selected|selectedIndex|value|disabled|hidden)\s*=(?!=)", script)
    for script in (LIVE_CHECK_JS, VERIFY_JS, SELECT_STATE_JS):
        assert ".checked" not in script, script
    # what leaves the page is only flags and one of three words
    assert not re.search(r"return\s+(el\.)?value\s*;", VERIFY_JS)


def test_the_module_can_only_ever_fill() -> None:
    source = Path(autofill.__file__).read_text(encoding="utf-8")

    for forbidden in (".dblclick(", ".press(", ".uncheck(", ".set_checked(", ".set_input_files(", ".type(",
                      ".dispatch_event(", ".clear(", ".goto(", ".reload(", ".go_back(", ".evaluate_handle(", ".keyboard", ".mouse",
                      ".hover(", ".tap(", ".drag_to(", ".focus(", ".submit(", "requestSubmit"):  # fmt: skip
        assert forbidden not in source, forbidden
    # exactly one call site for each of the three kinds of write, and nothing else
    assert source.count(".fill(") == 1
    assert source.count(".select_option(") == 1
    assert source.count(".check(") == 1
    # Step 12.2: custom dropdowns add exactly one click call site (a verified dropdown or one of its options)
    assert source.count(".click(") == 1 and "def _click_once" in source


def test_the_autofill_module_never_reads_the_profile_or_the_database() -> None:
    tree = ast.parse(Path(autofill.__file__).read_text(encoding="utf-8"))
    imported = {
        (node.module or "") if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        for alias in getattr(node, "names", [])
        if isinstance(node, (ast.Import, ast.ImportFrom))
    } | {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}

    assert not {m for m in imported if m.startswith(("src.storage", "src.profile", "sqlite3", "openai", "src.answer_generation"))}
    # the only thing it takes from the answer system is the field-key and self-identification helpers
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "src.application_answers" for a in n.names}
    assert names == {"field_key", "is_eeo", "is_eeo_text"}


def test_the_request_must_carry_the_users_confirmation() -> None:
    with pytest.raises(ValueError):
        AutofillRequest.model_validate({})
    with pytest.raises(ValueError):
        AutofillRequest.model_validate({"confirm": False})
    with pytest.raises(ValueError):
        AutofillRequest.model_validate({"confirm": True, "surprise": 1})
    request = AutofillRequest.model_validate({"confirm": True})
    assert request.only_keys is None and request.overwrite_keys == []


# ----------------------------------------------------------------------------- tab tracking in the session and manager


def make_manager(rig: Rig) -> BrowserManager:
    return BrowserManager(lambda: rig.settings, starter=rig.starter, idle_check_seconds=30)


def site(rig: Rig, payload: dict | None = None) -> None:
    rig.playwright.context.sites[URL] = {"title": "Apply", "main": payload or form()}


def test_autofill_never_starts_a_browser(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    manager = make_manager(rig)
    try:
        with pytest.raises(AutofillRefusedError, match="No application browser window is open"):
            manager.autofill_url(URL, [], set())
        assert rig.starts == 0 and "launch" not in rig.events
    finally:
        manager.close()


def test_autofill_needs_the_tab_this_app_opened_and_inspected(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        wanted = target(form(), "First Name", "Alex")
        keys = {k for k, _ in keyed(form())}

        with pytest.raises(AutofillRefusedError, match="has not been inspected"):
            manager.autofill_url(URL, [wanted], keys)  # opened, never inspected

        manager.inspect_url(URL)
        result = manager.autofill_url(URL, [wanted], keys)

        assert result.filled == 1
        assert rig.playwright.context.filled == [(URL, '[id="first_name"]', "Alex")]
    finally:
        manager.close()


def test_a_tab_the_user_opened_themselves_is_never_filled(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        context = rig.playwright.context
        mine = context.new_page()  # the user opens the same address in their own tab
        mine.url = URL
        mine.main_frame.responses = [form()]
        opened_by_app = context.pages[0]

        manager.autofill_url(URL, [target(form(), "Email", "alex@example.test")], {k for k, _ in keyed(form())})

        assert context.filled_pages == [opened_by_app] and mine not in context.filled_pages
    finally:
        manager.close()


def test_a_tab_opened_again_must_be_inspected_again(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        manager.open_url(URL)  # a new tab for the same job: the earlier inspection no longer applies

        with pytest.raises(AutofillRefusedError, match="has not been inspected"):
            manager.autofill_url(URL, [target(form(), "Email", "a@example.test")], {k for k, _ in keyed(form())})
        assert rig.playwright.context.filled == []
    finally:
        manager.close()


def test_a_closed_application_tab_is_refused_and_nothing_new_is_opened(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        tab = rig.playwright.context.pages[0]
        tab.close_tab()
        pages, events = len(rig.playwright.context.pages), list(rig.events)

        with pytest.raises(AutofillRefusedError, match="not open any more"):
            manager.autofill_url(URL, [target(form(), "Email", "a@example.test")], {k for k, _ in keyed(form())})

        assert len(rig.playwright.context.pages) == pages and list(rig.events) == events
    finally:
        manager.close()


def test_a_closed_browser_window_is_refused_and_released(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        rig.playwright.context.simulate_user_closing_the_window()

        with pytest.raises(AutofillRefusedError, match="window was closed"):
            manager.autofill_url(URL, [target(form(), "Email", "a@example.test")], {k for k, _ in keyed(form())})
        with pytest.raises(AutofillRefusedError, match="No application browser window is open"):
            manager.autofill_url(URL, [], set())  # the dead session was dropped, not restarted
        assert rig.starts == 1
    finally:
        manager.close()


def test_all_browser_work_still_happens_on_the_one_worker_thread(tmp_path: Path) -> None:
    import threading

    rig = Rig(tmp_path / "profile")
    site(rig)
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        manager.autofill_url(URL, [target(form(), "Email", "a@example.test")], {k for k, _ in keyed(form())})
        assert len(rig.events.threads) == 1 and threading.get_ident() not in rig.events.threads
    finally:
        manager.close()


def test_the_session_forgets_an_inspection_when_the_tab_is_replaced_or_closed(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    site(rig)
    with rig.session() as session:
        session.open_tab(URL)
        assert session.inspected_page_url(URL) is None
        session.mark_inspected(URL, URL + "#x")
        assert session.inspected_page_url(URL) == URL + "#x"
        session.open_tab(URL)  # replaced
        assert session.inspected_page_url(URL) is None
        session.mark_inspected(URL, URL)
        session.tab_for(URL).close_tab()
        assert session.inspected_page_url(URL) is None
        session.mark_inspected("https://never-opened.example/", "x")  # unknown tabs are ignored
        assert session.inspected_page_url("https://never-opened.example/") is None


def test_the_results_are_json_serialisable(setup: Setup) -> None:
    result = setup.run(target(setup.payload, "First Name", "Alex"))

    payload = json.loads(result.model_dump_json())
    assert payload["manual_review_required"] is True and payload["submitted"] is False
    assert set(payload["fields"][0]) == {
        "answer_id", "field_key", "label", "field_type", "status", "code", "reason", "custom", "sensitive", "can_replace"
    }  # fmt: skip
    assert payload["fields"][0]["field_type"] == "text"


_ = CLOSED_MESSAGE  # imported for parity with the other browser tests
