"""Tests for dropdown (``<select>``) and radio-button autofill (Step 9.6) over the fake Playwright.

No browser is started. The fake page records every fill, every dropdown choice and every radio
check, and refuses (and logs) anything else a page could be asked to do: a click, a key press, an
upload, choosing an option by position or label, unchecking... Real-browser checks of the same code
are in ``test_autofill_real_browser.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fake_playwright import FakeLocator, Rig
from src.application_answers import field_key
from src.browser.autofill import (
    AutofillRefusedError,
    AutofillTarget,
    Choice,
    autofill_page,
    pick_choice,
    selector_for,
)
from src.browser.inspection import FormField, RawFrame, build_inspection
from src.browser.manager import BrowserManager
from src.browser.session import BrowserClosedError

URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"

COUNTRIES = [
    {"label": "Select...", "value": ""},
    {"label": "United States", "value": "US"},
    {"label": "United Kingdom", "value": "GB"},
    {"label": "Canada", "value": "CA"},
]


def text(**kw: object) -> dict:
    return {"tag": "input", "type": "text", **kw}


def dropdown(label: str = "Country", options: list[dict] | None = None, **kw: object) -> dict:
    return {"tag": "select", "id": "country", "name": "country", "label": label, "options": COUNTRIES if options is None else options, **kw}


def radios(name: str, question: str, choices: list[tuple[str, str]], **kw: object) -> list[dict]:
    """A radio group: one control per ``(label, value)``, each with its own id."""
    return [
        {"tag": "input", "type": "radio", "id": f"{name}_{value}", "name": name, "label": label, "choice_value": value, "question": question, **kw}
        for label, value in choices
    ]


YES_NO = [("Yes", "yes"), ("No", "no")]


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


def target(payload: dict, label: str, answer: str, **kw: object) -> AutofillTarget:
    key, field = next((k, f) for k, f in keyed(payload) if f.label == label)
    return AutofillTarget(answer_id=abs(hash(key)) % 10_000, field_key=key, field=field, text=answer, **kw)  # type: ignore[arg-type]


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

    def run(self, *targets: AutofillTarget, expected: set[str] | None = None, inspected: str = URL):
        return autofill_page(
            self.page,
            requested_url=URL,
            inspected_page_url=inspected,
            targets=list(targets),
            expected_keys=self.expected if expected is None else expected,
        )

    def serve(self, payload: dict) -> None:
        """The page now shows ``payload`` instead (it changed after it was inspected)."""
        self.page.main_frame.responses = [payload]

    def assert_clean(self) -> None:
        assert self.context.forbidden == [] and self.context.uploaded == []
        assert self.page.visited == [] and not any(e.startswith(("goto", "new_page")) for e in self.rig.events)


def one(result):
    assert len(result.fields) == 1
    return result.fields[0]


# ----------------------------------------------------------------------------- choosing: the rules


def choice(label: str, value: str | None = None, usable: bool = True) -> Choice:
    return Choice(label, value, usable)


@pytest.mark.parametrize(
    ("answer", "choices", "expected"),
    [
        ("GB", [choice("United States", "US"), choice("United Kingdom", "GB")], ("match", 1)),  # value
        ("United Kingdom", [choice("United States", "US"), choice("United Kingdom", "GB")], ("match", 1)),  # label
        ("united kingdom", [choice("United States", "US"), choice("United Kingdom", "GB")], ("match", 1)),  # unique, case
        ("gb", [choice("United States", "US"), choice("United Kingdom", "GB")], ("match", 1)),  # unique, case, value
        ("Yes", [choice("yes", "1"), choice("Yes", "2")], ("match", 1)),  # an exact match beats a case-only one
        ("YES", [choice("yes", "1"), choice("Yes", "2")], ("ambiguous", None)),  # two that differ only in case
        ("Other", [choice("Other", "a"), choice("Other", "b")], ("ambiguous", None)),  # two exact matches
        ("b", [choice("b", "a"), choice("c", "b")], ("ambiguous", None)),  # one by label, another by value
        ("USA", [choice("United States", "US")], ("none", None)),  # never "equivalent wording"
        ("United States of America", [choice("United States", "US")], ("none", None)),
        ("U", [choice("United States", "US")], ("none", None)),  # never a prefix
        ("Yes", [choice("Yes, I am", "y")], ("none", None)),
        ("US", [choice("US", "us", usable=False)], ("unusable", None)),
        ("Select an option", [choice("Select an option", "none", usable=False), choice("A", "a")], ("unusable", None)),
        ("US", [choice("US", "x", usable=False), choice("us", "y")], ("match", 1)),  # a disabled match is ignored
        ("  United   States ", [choice("United States", "US")], ("match", 0)),  # whitespace as the page shows it
        ("", [choice("A", "a")], ("none", None)),
        ("Yes", [], ("none", None)),
        ("Same", [choice("Same")], ("match", 0)),  # a choice with no value attribute matches by label
    ],
)
def test_pick_choice_matches_exactly_or_not_at_all(answer: str, choices: list[Choice], expected: tuple) -> None:
    assert pick_choice(answer, choices) == expected


def test_selectors_for_choice_fields_use_the_pages_own_identifiers() -> None:
    kw = {"required": False, "category": "custom"}
    assert selector_for(FormField(label="x", type="select", id="country", **kw)) == '[id="country"]'  # type: ignore[arg-type]
    assert selector_for(FormField(label="x", type="select", name="c", **kw)) == 'select[name="c"]'  # type: ignore[arg-type]
    assert selector_for(FormField(label="x", type="radio", name="grp", **kw)) == 'input[type="radio"][name="grp"]'  # type: ignore[arg-type]
    assert selector_for(FormField(label="x", type="radio", **kw)) is None  # type: ignore[arg-type]
    assert selector_for(FormField(label="x", type="select", **kw)) is None  # type: ignore[arg-type]


# ----------------------------------------------------------------------------- dropdowns


def test_a_dropdown_is_filled_by_exact_option_value(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown())

    result = setup.run(target(setup.payload, "Country", "GB"))

    assert (one(result).status, one(result).code, one(result).field_type) == ("filled", None, "select")
    assert setup.context.selected == [(URL, '[id="country"]', "GB")]
    assert (result.filled, result.skipped) == (1, 0)
    setup.assert_clean()


def test_a_dropdown_is_filled_by_exact_visible_label(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown())

    result = setup.run(target(setup.payload, "Country", "United States"))

    assert one(result).status == "filled"
    assert setup.context.selected == [(URL, '[id="country"]', "US")]  # chosen by the option's value


def test_a_unique_case_insensitive_match_is_used(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown())

    result = setup.run(target(setup.payload, "Country", "united kingdom"))

    assert one(result).status == "filled" and setup.context.selected == [(URL, '[id="country"]', "GB")]


def test_a_case_insensitive_match_that_is_ambiguous_is_skipped(tmp_path: Path) -> None:
    options = [{"label": "Please select", "value": ""}, {"label": "Yes", "value": "1"}, {"label": "yes", "value": "2"}]
    setup = Setup(tmp_path, dropdown("Eligible?", options))

    result = setup.run(target(setup.payload, "Eligible?", "YES"))

    assert (one(result).status, one(result).code) == ("skipped", "ambiguous_option")
    assert "More than one choice" in one(result).reason
    assert setup.context.selected == []


def test_two_options_with_the_same_text_are_never_guessed_between(tmp_path: Path) -> None:
    options = [{"label": "Other", "value": "a"}, {"label": "Other", "value": "b"}]
    setup = Setup(tmp_path, dropdown("Source", options, _selected=-1))

    result = setup.run(target(setup.payload, "Source", "Other"))

    assert (one(result).code, setup.context.selected) == ("ambiguous_option", [])


def test_equivalent_wording_is_never_assumed(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown())

    for answer in ("USA", "U.S.", "United States of America", "America"):
        result = setup.run(target(setup.payload, "Country", answer))
        assert (one(result).status, one(result).code) == ("skipped", "no_matching_option")
        assert "similar wording" in one(result).reason

    assert setup.context.selected == []


def test_an_answer_that_is_not_an_option_is_skipped(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown())

    result = setup.run(target(setup.payload, "Country", "Narnia"))

    assert (one(result).code, result.filled, setup.context.selected) == ("no_matching_option", 0, [])


def test_a_disabled_option_is_never_chosen(tmp_path: Path) -> None:
    options = [*COUNTRIES[:2], {"label": "Canada", "value": "CA", "disabled": True}]
    setup = Setup(tmp_path, dropdown(options=options))

    result = setup.run(target(setup.payload, "Country", "Canada"))

    assert (one(result).status, one(result).code) == ("skipped", "no_matching_option")
    assert "disabled, hidden or a placeholder" in one(result).reason and setup.context.selected == []


def test_a_disabled_option_is_ignored_when_another_option_matches(tmp_path: Path) -> None:
    options = [COUNTRIES[0], {"label": "US", "value": "x", "disabled": True}, {"label": "us", "value": "y"}]
    setup = Setup(tmp_path, dropdown(options=options))

    result = setup.run(target(setup.payload, "Country", "US"))

    assert one(result).status == "filled" and setup.context.selected == [(URL, '[id="country"]', "y")]


@pytest.mark.parametrize(
    "placeholder",
    [
        {"label": "Select an option", "value": "none"},  # reads like a placeholder, but has a value
        {"label": "-- Please choose --", "value": "-1"},
        {"label": "Select...", "value": "default", "disabled": True},
    ],
)
def test_a_placeholder_option_is_never_chosen(tmp_path: Path, placeholder: dict) -> None:
    setup = Setup(tmp_path, dropdown(options=[placeholder, *COUNTRIES[1:]], _selected=1))

    result = setup.run(target(setup.payload, "Country", placeholder["label"]))

    assert (one(result).status, one(result).code) == ("skipped", "no_matching_option")
    assert setup.context.selected == []


def test_a_hidden_option_is_never_chosen(tmp_path: Path) -> None:
    options = [*COUNTRIES, {"label": "Atlantis", "value": "AT", "hidden": True}]
    setup = Setup(tmp_path, dropdown(options=options))

    result = setup.run(target(setup.payload, "Country", "Atlantis"))

    assert (one(result).code, setup.context.selected) == ("no_matching_option", [])


def test_the_placeholder_that_a_dropdown_starts_on_is_not_an_existing_selection(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown())  # the browser shows "Select..." first

    result = setup.run(target(setup.payload, "Country", "Canada"))

    assert one(result).status == "filled" and one(result).can_replace is False


def test_an_existing_dropdown_selection_is_preserved(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown(_selected=3))  # the user already picked Canada

    result = setup.run(target(setup.payload, "Country", "United States"))

    assert (one(result).status, one(result).code, one(result).can_replace) == ("skipped", "existing_selection", True)
    assert "already has a choice selected" in one(result).reason
    assert setup.context.selected == []
    assert "Canada" not in result.model_dump_json()  # what was selected is never reported


def test_a_dropdown_already_set_to_the_answer_is_left_alone_and_cannot_be_replaced(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown(_selected=1))

    for overwrite in (False, True):
        result = setup.run(target(setup.payload, "Country", "United States", overwrite=overwrite))
        assert (one(result).status, one(result).code, one(result).can_replace) == ("skipped", "existing_selection", False)
        assert "already set to the approved answer" in one(result).reason

    assert setup.context.selected == []


def test_an_existing_dropdown_selection_is_replaced_only_when_the_user_confirmed(tmp_path: Path) -> None:
    other = dropdown("Region", [COUNTRIES[0], {"label": "North", "value": "n"}, {"label": "South", "value": "s"}], id="region", name="region", _selected=1)
    setup = Setup(tmp_path, dropdown(_selected=3), other)

    result = setup.run(
        target(setup.payload, "Country", "United States", overwrite=True),
        target(setup.payload, "Region", "South"),  # not confirmed: kept
    )

    assert [(f.label, f.status, f.code) for f in result.fields] == [
        ("Country", "filled", None), ("Region", "skipped", "existing_selection")
    ]  # fmt: skip
    assert setup.context.selected == [(URL, '[id="country"]', "US")]


def test_options_that_changed_after_inspection_stop_the_dropdown_being_filled(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown())
    prepared = target(setup.payload, "Country", "United States")
    changed = page(dropdown(options=[*COUNTRIES, {"label": "Mexico", "value": "MX"}]))
    setup.serve(changed)

    result = setup.run(prepared)

    assert (one(result).status, one(result).code) == ("skipped", "changed")
    assert "choices are not the same" in one(result).reason and setup.context.selected == []


def test_options_that_change_between_reading_the_form_and_choosing_are_caught(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown(_live_options=COUNTRIES[:3]))  # the page drops Canada after it was read

    result = setup.run(target(setup.payload, "Country", "United States"))

    assert (one(result).code, setup.context.selected) == ("changed", [])


def test_a_renamed_option_counts_as_changed(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown())
    prepared = target(setup.payload, "Country", "United States")
    renamed = [{"label": "USA", "value": "US"} if o["value"] == "US" else o for o in COUNTRIES]
    setup.serve(page(dropdown(options=renamed)))

    assert one(setup.run(prepared)).code == "changed"


def test_a_dropdown_moved_to_another_form_is_not_filled(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown(form=0, _live_form=1))

    result = setup.run(target(setup.payload, "Country", "United States"))

    assert (one(result).code, setup.context.selected) == ("changed", [])
    assert "same form" in one(result).reason


def test_a_page_that_selects_something_else_is_reported_as_not_filled(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown(_selects_other=True))

    result = setup.run(target(setup.payload, "Country", "United States"))

    assert (one(result).status, one(result).code, result.filled) == ("skipped", "failed", 0)
    assert "different choice" in one(result).reason


def test_a_dropdown_value_that_is_not_unique_is_never_guessed(tmp_path: Path) -> None:
    options = [COUNTRIES[0], {"label": "United States", "value": "US"}, {"label": "Americas", "value": "US"}]
    setup = Setup(tmp_path, dropdown(options=options))

    result = setup.run(target(setup.payload, "Country", "United States"))

    assert (one(result).code, setup.context.selected) == ("ambiguous_option", [])


def test_an_option_without_a_value_attribute_is_chosen_by_its_label(tmp_path: Path) -> None:
    options = [{"label": "Pick", "value": ""}, {"label": "Full-time", "value": None}, {"label": "Part-time", "value": None}]
    setup = Setup(tmp_path, dropdown("Type", options))

    result = setup.run(target(setup.payload, "Type", "Part-time"))

    assert one(result).status == "filled" and setup.context.selected == [(URL, '[id="country"]', "Part-time")]


@pytest.mark.parametrize(
    ("control_kw", "code"),
    [
        ({"visible": False}, "not_fillable"),
        ({"_disabled": True}, "not_fillable"),
        ({"multiple": True}, "unsupported_type"),
        ({"_live_tag": "div"}, "changed"),
    ],
)
def test_dropdowns_that_cannot_be_used_are_skipped(tmp_path: Path, control_kw: dict, code: str) -> None:
    setup = Setup(tmp_path, dropdown(**control_kw))

    result = setup.run(target(setup.payload, "Country", "United States"))

    assert (one(result).status, one(result).code) == ("skipped", code) and setup.context.selected == []


def test_a_custom_dropdown_widget_is_not_a_standard_select_and_is_skipped(tmp_path: Path) -> None:
    widget = text(id="school", name="school", label="School", has_popup="listbox")  # inspected as a dropdown without choices
    setup = Setup(tmp_path, widget)

    result = setup.run(target(setup.payload, "School", "State University"))

    assert (one(result).status, one(result).code) == ("skipped", "unsupported_type")
    assert "custom dropdown" in one(result).reason
    assert setup.context.selected == [] and setup.context.filled == []


def test_a_dropdown_with_the_same_id_as_another_element_is_ambiguous(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown(), dropdown("Other country", id="country", name="other"))

    result = setup.run(target(setup.payload, "Country", "Canada"))

    assert (one(result).code, setup.context.selected) == ("ambiguous", [])


def test_a_dropdown_without_id_or_name_is_not_filled(tmp_path: Path) -> None:
    anonymous = {"tag": "select", "label": "Country", "options": COUNTRIES}
    setup = Setup(tmp_path, anonymous)

    result = setup.run(target(setup.payload, "Country", "Canada"))

    assert (one(result).code, setup.context.selected) == ("ambiguous", [])


def test_a_dropdown_found_by_name_only(tmp_path: Path) -> None:
    named = {"tag": "select", "name": "country", "label": "Country", "options": COUNTRIES}
    setup = Setup(tmp_path, named)

    result = setup.run(target(setup.payload, "Country", "Canada"))

    assert one(result).status == "filled" and setup.context.selected == [(URL, 'select[name="country"]', "CA")]


def test_consent_style_dropdowns_are_never_filled(tmp_path: Path) -> None:
    ack = dropdown("I acknowledge the privacy policy", [COUNTRIES[0], {"label": "Yes", "value": "y"}], id="ack", name="ack")
    certify = dropdown("Status", [COUNTRIES[0], {"label": "I certify this is true", "value": "c"}], id="cert", name="cert")
    setup = Setup(tmp_path, ack, certify)

    result = setup.run(target(setup.payload, "I acknowledge the privacy policy", "Yes"), target(setup.payload, "Status", "I certify this is true"))

    assert [(f.status, f.code) for f in result.fields] == [("skipped", "consent")] * 2
    assert setup.context.selected == []


def test_a_detached_dropdown_is_skipped_and_the_rest_are_still_filled(tmp_path: Path) -> None:
    gone = dropdown("Gone", id="gone", name="gone", _detached=True)
    setup = Setup(tmp_path, gone, dropdown())

    result = setup.run(target(setup.payload, "Gone", "United States"), target(setup.payload, "Country", "Canada"))

    assert [(f.label, f.status, f.code) for f in result.fields] == [("Gone", "skipped", "failed"), ("Country", "filled", None)]
    assert setup.context.selected == [(URL, '[id="country"]', "CA")]


def test_a_dropdown_and_text_fields_are_filled_in_one_run(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown(), *radios("relocate", "Willing to relocate?", YES_NO))

    result = setup.run(
        target(setup.payload, "First Name", "Alex"),
        target(setup.payload, "Country", "Canada"),
        target(setup.payload, "Willing to relocate?", "No"),
    )

    assert [(f.field_type, f.status) for f in result.fields] == [("text", "filled"), ("select", "filled"), ("radio", "filled")]
    assert (result.considered, result.filled, result.skipped) == (3, 3, 0)
    assert [e for e in setup.rig.events if e.startswith(("fill", "select", "check"))] == [
        'fill [id="first_name"]',
        'select [id="country"]',
        'check input[type="radio"][name="relocate"][id="relocate_no"]',
    ]
    setup.assert_clean()


# ----------------------------------------------------------------------------- radio buttons


def test_a_radio_group_is_filled_by_exact_label(tmp_path: Path) -> None:
    setup = Setup(tmp_path, *radios("relocate", "Willing to relocate?", YES_NO))

    result = setup.run(target(setup.payload, "Willing to relocate?", "Yes"))

    assert (one(result).status, one(result).field_type, one(result).code) == ("filled", "radio", None)
    assert setup.context.checked == [(URL, 'input[type="radio"][name="relocate"][id="relocate_yes"]')]
    setup.assert_clean()


def test_a_radio_group_is_filled_by_exact_value(tmp_path: Path) -> None:
    setup = Setup(tmp_path, *radios("relocate", "Willing to relocate?", [("Yes, gladly", "yes"), ("No, thanks", "no")]))

    result = setup.run(target(setup.payload, "Willing to relocate?", "no"))

    assert one(result).status == "filled"
    assert setup.context.checked == [(URL, 'input[type="radio"][name="relocate"][id="relocate_no"]')]


def test_a_unique_case_insensitive_radio_match_is_used(tmp_path: Path) -> None:
    setup = Setup(tmp_path, *radios("relocate", "Willing to relocate?", YES_NO))

    result = setup.run(target(setup.payload, "Willing to relocate?", "yes"))

    assert one(result).status == "filled" and len(setup.context.checked) == 1


def test_an_ambiguous_radio_answer_is_skipped(tmp_path: Path) -> None:
    group = radios("pick", "Pick one", [("Yes", "a"), ("yes", "b")])
    setup = Setup(tmp_path, *group)

    result = setup.run(target(setup.payload, "Pick one", "YES"))

    assert (one(result).status, one(result).code) == ("skipped", "ambiguous_option") and setup.context.checked == []


def test_a_radio_answer_that_is_not_a_choice_is_skipped(tmp_path: Path) -> None:
    setup = Setup(tmp_path, *radios("relocate", "Willing to relocate?", YES_NO))

    for answer in ("Maybe", "Y", "Yes, I would", "Sure"):
        result = setup.run(target(setup.payload, "Willing to relocate?", answer))
        assert (one(result).status, one(result).code) == ("skipped", "no_matching_option")

    assert setup.context.checked == []


def test_a_radio_choice_is_never_picked_by_position(tmp_path: Path) -> None:
    setup = Setup(tmp_path, *radios("size", "Size", [("Small", "s"), ("Medium", "m"), ("Large", "l")]))

    for answer in ("1", "first", "2", "last", "Second"):
        assert one(setup.run(target(setup.payload, "Size", answer))).status == "skipped"

    assert setup.context.checked == []


def test_a_disabled_or_hidden_radio_choice_is_never_checked(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO)
    group[0]["_disabled"] = True
    group[1]["visible"] = False
    setup = Setup(tmp_path, *group)

    for answer in ("Yes", "No"):
        result = setup.run(target(setup.payload, "Willing to relocate?", answer))
        assert (one(result).status, one(result).code) == ("skipped", "no_matching_option")
        assert "disabled, hidden or a placeholder" in one(result).reason

    assert setup.context.checked == []


def test_an_existing_radio_selection_is_preserved(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO)
    group[1]["_checked"] = True  # the user already chose No
    setup = Setup(tmp_path, *group)

    result = setup.run(target(setup.payload, "Willing to relocate?", "Yes"))

    assert (one(result).status, one(result).code, one(result).can_replace) == ("skipped", "existing_selection", True)
    assert "already has a choice selected" in one(result).reason
    assert setup.context.checked == []


def test_a_radio_group_already_set_to_the_answer_is_left_alone(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO)
    group[0]["_checked"] = True
    setup = Setup(tmp_path, *group)

    for overwrite in (False, True):
        result = setup.run(target(setup.payload, "Willing to relocate?", "Yes", overwrite=overwrite))
        assert (one(result).code, one(result).can_replace) == ("existing_selection", False)

    assert setup.context.checked == []


def test_an_existing_radio_selection_is_replaced_only_when_the_user_confirmed(tmp_path: Path) -> None:
    first = radios("relocate", "Willing to relocate?", YES_NO)
    first[1]["_checked"] = True
    second = radios("remote", "Prefer remote?", YES_NO)
    second[1]["_checked"] = True
    setup = Setup(tmp_path, *first, *second)

    result = setup.run(
        target(setup.payload, "Willing to relocate?", "Yes", overwrite=True),
        target(setup.payload, "Prefer remote?", "Yes"),
    )

    assert [(f.label, f.status, f.code) for f in result.fields] == [
        ("Willing to relocate?", "filled", None), ("Prefer remote?", "skipped", "existing_selection")
    ]  # fmt: skip
    assert setup.context.checked == [(URL, 'input[type="radio"][name="relocate"][id="relocate_yes"]')]


@pytest.mark.parametrize(
    "change",
    [
        lambda group: group.append({**group[0], "id": "relocate_maybe", "label": "Maybe", "choice_value": "maybe"}),  # a choice added
        lambda group: group.pop(),  # a choice removed
        lambda group: group[0].update(label="Yes please"),  # a choice renamed
        lambda group: group[0].update(choice_value="y"),  # a choice's value changed
        lambda group: group.reverse(),  # reordered
    ],
    ids=["added", "removed", "renamed", "revalued", "reordered"],
)
def test_a_radio_group_whose_choices_changed_after_inspection_is_not_filled(tmp_path: Path, change) -> None:
    three = [*YES_NO, ("Maybe", "maybe")]
    setup = Setup(tmp_path, *radios("relocate", "Willing to relocate?", three))
    prepared = target(setup.payload, "Willing to relocate?", "Yes")
    group = radios("relocate", "Willing to relocate?", three)
    change(group)
    setup.serve(page(*group))

    result = setup.run(prepared)

    assert (one(result).status, one(result).code) == ("skipped", "changed") and setup.context.checked == []


def test_a_radio_group_that_lost_its_name_or_moved_is_not_filled(tmp_path: Path) -> None:
    setup = Setup(tmp_path, *radios("relocate", "Willing to relocate?", YES_NO))
    prepared = target(setup.payload, "Willing to relocate?", "Yes")
    setup.serve(page())  # the group is gone

    with pytest.raises(AutofillRefusedError, match="changed"):
        setup.run(prepared)

    assert setup.context.checked == []


def test_a_radio_group_that_is_in_another_form_now_is_not_filled(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO, form=0)
    group[1]["_live_form"] = 1
    setup = Setup(tmp_path, *group)

    result = setup.run(target(setup.payload, "Willing to relocate?", "Yes"))

    assert (one(result).code, setup.context.checked) == ("changed", [])


def test_a_radio_that_is_not_one_any_more_is_not_filled(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO)
    group[0]["_live_type"] = "checkbox"
    setup = Setup(tmp_path, *group)

    result = setup.run(target(setup.payload, "Willing to relocate?", "Yes"))

    assert (one(result).code, setup.context.checked) == ("changed", [])


def test_a_radio_button_that_is_not_in_a_group_is_never_checked(tmp_path: Path) -> None:
    single = radios("agree", "Newsletter", [("Subscribe", "1")])
    setup = Setup(tmp_path, *single)

    result = setup.run(target(setup.payload, "Newsletter", "Subscribe"))

    assert (one(result).status, one(result).code) == ("skipped", "unsupported_type") and setup.context.checked == []


def test_radio_buttons_without_a_name_are_never_checked(tmp_path: Path) -> None:
    nameless = [{"tag": "input", "type": "radio", "id": f"r{i}", "label": label, "choice_value": label, "question": "Q"} for i, label in enumerate(("A", "B"))]
    setup = Setup(tmp_path, *nameless)

    wanted = [AutofillTarget(i, key, field, "A") for i, (key, field) in enumerate(keyed(setup.payload)) if field.type == "radio"]
    assert len(wanted) == 2

    results = setup.run(*wanted)

    assert all(f.status == "skipped" for f in results.fields) and setup.context.checked == []


def test_a_radio_choice_with_neither_id_nor_value_cannot_be_identified(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO)
    for member in group:
        del member["id"]
        del member["choice_value"]
    setup = Setup(tmp_path, *group)

    result = setup.run(target(setup.payload, "Willing to relocate?", "Yes"))

    assert (one(result).status, one(result).code) == ("skipped", "ambiguous") and setup.context.checked == []


def test_a_radio_choice_without_an_id_is_found_by_name_and_value(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO)
    for member in group:
        del member["id"]
    setup = Setup(tmp_path, *group)

    result = setup.run(target(setup.payload, "Willing to relocate?", "No"))

    assert one(result).status == "filled"
    assert setup.context.checked == [(URL, 'input[type="radio"][name="relocate"][value="no"]')]


def test_two_radio_buttons_with_the_same_id_are_never_guessed_between(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO)
    group[1]["id"] = group[0]["id"]
    setup = Setup(tmp_path, *group)

    result = setup.run(target(setup.payload, "Willing to relocate?", "Yes"))

    assert (one(result).code, setup.context.checked) == ("ambiguous", [])


@pytest.mark.parametrize("change", [{"disabled": True}, {"visible": False}, {"counted": False}, {"label": "Nope"}])
def test_a_radio_button_that_changes_between_reading_the_group_and_checking_it_is_not_checked(
    tmp_path: Path, monkeypatch, change: dict
) -> None:
    setup = Setup(tmp_path, *radios("relocate", "Willing to relocate?", YES_NO))
    original = FakeLocator.evaluate_all

    def evaluate_all(self: FakeLocator, script: str, arg: object = None) -> list[dict]:
        state = original(self, script, arg)
        # the group read is fine; by the time the single button is looked at again, it has changed
        return [{**item, **change} for item in state] if "[id=" in self.selector else state

    monkeypatch.setattr(FakeLocator, "evaluate_all", evaluate_all)

    result = setup.run(target(setup.payload, "Willing to relocate?", "Yes"))

    assert (one(result).status, one(result).code) == ("skipped", "changed") and setup.context.checked == []


def test_a_page_that_does_not_keep_the_radio_check_is_reported(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO, _rejects=True)
    setup = Setup(tmp_path, *group)

    result = setup.run(target(setup.payload, "Willing to relocate?", "Yes"))

    assert (one(result).status, one(result).code, result.filled) == ("skipped", "failed", 0)


def test_a_page_that_checks_a_different_radio_is_reported(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO)
    group[0]["_checks_other"] = True
    setup = Setup(tmp_path, *group)

    result = setup.run(target(setup.payload, "Willing to relocate?", "Yes"))

    assert (one(result).status, one(result).code) == ("skipped", "failed")


def test_consent_style_radio_groups_are_never_filled(tmp_path: Path) -> None:
    by_question = radios("ack", "I acknowledge and consent to the privacy policy", YES_NO)
    by_choice = radios("cert", "Application", [("I certify the above is true", "c"), ("Not yet", "n")])
    setup = Setup(tmp_path, *by_question, *by_choice)

    result = setup.run(
        target(setup.payload, "I acknowledge and consent to the privacy policy", "Yes"),
        target(setup.payload, "Application", "I certify the above is true"),
    )

    assert [(f.status, f.code) for f in result.fields] == [("skipped", "consent")] * 2
    assert setup.context.checked == []


def test_each_radio_group_is_one_check_and_nothing_is_ever_unchecked(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO)
    group[1]["_checked"] = True
    setup = Setup(tmp_path, *group)

    setup.run(target(setup.payload, "Willing to relocate?", "Yes", overwrite=True))

    assert len(setup.context.checked) == 1 and setup.context.forbidden == []


# ----------------------------------------------------------------------------- safety


def test_a_blank_answer_is_never_chosen(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown(), *radios("relocate", "Willing to relocate?", YES_NO))

    result = setup.run(target(setup.payload, "Country", "  "), target(setup.payload, "Willing to relocate?", ""))

    assert [(f.status, f.code) for f in result.fields] == [("skipped", "blank_answer")] * 2
    assert setup.context.selected == [] and setup.context.checked == [] and setup.context.live_checks == []


def test_self_identification_dropdowns_and_radios_are_never_filled(tmp_path: Path) -> None:
    gender = dropdown("Gender", [COUNTRIES[0], {"label": "Female", "value": "f"}], id="gender", name="gender")  # EEO by its name
    veteran = dropdown("Are you a protected veteran?", [COUNTRIES[0], {"label": "No", "value": "n"}], id="vet", name="vet")  # by its wording
    race = radios("race", "Race", [("Asian", "a"), ("White", "w")])  # by its name
    pronouns = radios("pn", "What are your pronouns?", [("she/her", "s"), ("he/him", "h")])  # by its wording
    flagged = dropdown("Anything else?", id="flagged", name="flagged")  # not EEO itself, but the caller flagged it
    setup = Setup(tmp_path, gender, veteran, *race, *pronouns, flagged)

    result = setup.run(
        target(setup.payload, "Gender", "Female"),
        target(setup.payload, "Are you a protected veteran?", "No"),
        target(setup.payload, "Race", "Asian"),
        target(setup.payload, "What are your pronouns?", "she/her"),
        target(setup.payload, "Anything else?", "Canada", eeo=True),
    )

    assert [(f.status, f.code) for f in result.fields] == [("skipped", "self_identification")] * 5
    assert setup.context.selected == [] and setup.context.checked == [] and setup.context.live_checks == []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p["elements"].append(text(id="new_q", label="A brand new question")),  # a field added
        lambda p: p["elements"].pop(1),  # a field removed
        lambda p: p["elements"][1].update(label="Nation"),  # a field renamed
    ],
    ids=["added", "removed", "renamed"],
)
def test_a_form_that_changed_since_inspection_is_refused_before_any_choice(tmp_path: Path, mutate) -> None:
    setup = Setup(tmp_path, dropdown(), *radios("relocate", "Willing to relocate?", YES_NO))
    prepared = setup.expected
    wanted = [target(setup.payload, "Country", "Canada"), target(setup.payload, "Willing to relocate?", "Yes")]
    now = page(dropdown(), *radios("relocate", "Willing to relocate?", YES_NO))
    mutate(now)
    setup.serve(now)

    with pytest.raises(AutofillRefusedError, match="changed"):
        setup.run(*wanted, expected=prepared)

    assert setup.context.selected == [] and setup.context.checked == []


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
def test_the_wrong_page_is_refused_before_any_choice(tmp_path: Path, moved: str) -> None:
    setup = Setup(tmp_path, dropdown(), *radios("relocate", "Willing to relocate?", YES_NO))
    wanted = [target(setup.payload, "Country", "Canada"), target(setup.payload, "Willing to relocate?", "Yes")]
    reads = len(setup.context.evaluations)
    setup.page.url = moved

    with pytest.raises(AutofillRefusedError):
        setup.run(*wanted)

    assert setup.context.selected == [] and setup.context.checked == [] and len(setup.context.evaluations) == reads


def test_if_the_page_moves_during_a_dropdown_choice_the_remaining_fields_are_not_touched(tmp_path: Path, monkeypatch) -> None:
    setup = Setup(tmp_path, dropdown(), *radios("relocate", "Willing to relocate?", YES_NO))
    original = FakeLocator.select_option

    def choose_then_navigate(self: FakeLocator, value: str | None = None, **kw: object):
        done = original(self, value, **kw)
        self.frame.page.url = "https://boards.greenhouse.io/example/confirmation"
        return done

    monkeypatch.setattr(FakeLocator, "select_option", choose_then_navigate)

    result = setup.run(
        target(setup.payload, "Country", "Canada"),
        target(setup.payload, "Willing to relocate?", "Yes"),
        target(setup.payload, "First Name", "Alex"),
    )

    assert [(f.status, f.code) for f in result.fields] == [("filled", None), ("skipped", "aborted"), ("skipped", "aborted")]
    assert setup.context.checked == [] and setup.context.filled == []


def test_if_the_page_moves_during_a_radio_check_the_remaining_fields_are_not_touched(tmp_path: Path, monkeypatch) -> None:
    setup = Setup(tmp_path, *radios("relocate", "Willing to relocate?", YES_NO), dropdown())
    original = FakeLocator.check

    def check_then_navigate(self: FakeLocator, **kw: object) -> None:
        original(self, **kw)
        self.frame.page.url = "https://elsewhere.example/"

    monkeypatch.setattr(FakeLocator, "check", check_then_navigate)

    result = setup.run(target(setup.payload, "Willing to relocate?", "Yes"), target(setup.payload, "Country", "Canada"))

    assert [(f.status, f.code) for f in result.fields] == [("filled", None), ("skipped", "aborted")]
    assert setup.context.selected == []


def test_a_closed_browser_is_reported_as_closed_for_choices(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown(), *radios("relocate", "Willing to relocate?", YES_NO))
    wanted = [target(setup.payload, "Country", "Canada"), target(setup.payload, "Willing to relocate?", "Yes")]
    setup.context.simulate_user_closing_the_window()

    with pytest.raises(BrowserClosedError):
        setup.run(*wanted)


def test_a_browser_closed_in_the_middle_of_a_choice_stops_everything(tmp_path: Path, monkeypatch) -> None:
    setup = Setup(tmp_path, dropdown(), *radios("relocate", "Willing to relocate?", YES_NO))
    original = FakeLocator.select_option

    def choose_then_close(self: FakeLocator, value: str | None = None, **kw: object):
        done = original(self, value, **kw)
        self.context.simulate_user_closing_the_window()
        return done

    monkeypatch.setattr(FakeLocator, "select_option", choose_then_close)

    with pytest.raises(BrowserClosedError):
        setup.run(target(setup.payload, "Country", "Canada"), target(setup.payload, "Willing to relocate?", "Yes"))

    assert len(setup.context.selected) == 1 and setup.context.checked == []


def test_a_browser_closed_in_the_middle_of_a_radio_check_stops_everything(tmp_path: Path, monkeypatch) -> None:
    setup = Setup(tmp_path, *radios("relocate", "Willing to relocate?", YES_NO), dropdown())
    original = FakeLocator.check

    def check_then_close(self: FakeLocator, **kw: object) -> None:
        original(self, **kw)
        self.context.simulate_user_closing_the_window()

    monkeypatch.setattr(FakeLocator, "check", check_then_close)

    with pytest.raises(BrowserClosedError):
        setup.run(target(setup.payload, "Willing to relocate?", "Yes"), target(setup.payload, "Country", "Canada"))

    assert setup.context.selected == []


def test_a_stale_radio_button_is_skipped_and_the_rest_are_still_filled(tmp_path: Path) -> None:
    group = radios("relocate", "Willing to relocate?", YES_NO)
    group[0]["_detached"] = True
    setup = Setup(tmp_path, *group, dropdown())

    result = setup.run(target(setup.payload, "Willing to relocate?", "Yes"), target(setup.payload, "Country", "Canada"))

    assert [(f.label, f.status, f.code) for f in result.fields] == [
        ("Willing to relocate?", "skipped", "failed"), ("Country", "filled", None)
    ]  # fmt: skip


def test_the_result_never_contains_an_answer_or_a_selected_choice(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown(_selected=3), *radios("relocate", "Willing to relocate?", YES_NO, _checked=False))

    result = setup.run(target(setup.payload, "Country", "United Kingdom"), target(setup.payload, "Willing to relocate?", "Yes"))

    dump = result.model_dump_json()
    for secret in ("United Kingdom", "Canada", '"GB"', '"CA"'):
        assert secret not in dump
    assert result.manual_review_required is True and result.submitted is False


def test_choice_fields_never_click_upload_navigate_or_open_a_tab(tmp_path: Path) -> None:
    setup = Setup(tmp_path, dropdown(), *radios("relocate", "Willing to relocate?", YES_NO))

    setup.run(target(setup.payload, "Country", "Canada"), target(setup.payload, "Willing to relocate?", "No"))

    setup.assert_clean()
    assert setup.context.pages == [setup.page]
    assert [e for e in setup.rig.events if e.split(" ")[0] not in ("start", "launch")] == [
        'select [id="country"]',
        'check input[type="radio"][name="relocate"][id="relocate_no"]',
    ]


# ----------------------------------------------------------------------------- through the manager


def make_manager(rig: Rig) -> BrowserManager:
    return BrowserManager(lambda: rig.settings, starter=rig.starter, idle_check_seconds=30)


def test_choices_are_made_only_in_the_tab_this_app_opened_and_inspected(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    payload = page(dropdown(), *radios("relocate", "Willing to relocate?", YES_NO))
    rig.playwright.context.sites[URL] = {"title": "Apply", "main": payload}
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        context = rig.playwright.context
        mine = context.new_page()  # the user opens the same address in their own tab
        mine.url = URL
        mine.main_frame.responses = [payload]
        keys = {k for k, _ in keyed(payload)}

        result = manager.autofill_url(
            URL, [target(payload, "Country", "Canada"), target(payload, "Willing to relocate?", "Yes")], keys
        )

        assert result.filled == 2
        assert mine.main_frame.evaluations == []  # never even read
        assert context.selected and context.checked and context.forbidden == []
    finally:
        manager.close()


def test_a_closed_tab_or_window_is_refused_for_choices(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "profile")
    payload = page(dropdown())
    rig.playwright.context.sites[URL] = {"title": "Apply", "main": payload}
    manager = make_manager(rig)
    try:
        manager.open_url(URL)
        manager.inspect_url(URL)
        wanted = [target(payload, "Country", "Canada")]
        keys = {k for k, _ in keyed(payload)}
        rig.playwright.context.pages[0].close_tab()

        with pytest.raises(AutofillRefusedError, match="not open any more"):
            manager.autofill_url(URL, wanted, keys)

        manager.open_url(URL)
        manager.inspect_url(URL)
        rig.playwright.context.simulate_user_closing_the_window()
        with pytest.raises(AutofillRefusedError, match="window was closed"):
            manager.autofill_url(URL, wanted, keys)
        assert rig.playwright.context.selected == []
    finally:
        manager.close()
