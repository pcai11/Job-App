"""Tests for custom (ARIA) dropdown inspection and autofill (Step 12.2) over the fake Playwright.

No browser is started. The fake page models a widget only as far as these tests need (see ``FakeLocator.click``): a combobox that
opens a popup of ``role="option"`` items (optionally loading late or filtering by typed text), or a visible listbox. It records
every click and refuses everything else, so each test can prove which controls were clicked and that nothing else was touched.
Real-browser checks of the same code are in ``test_autofill_real_browser.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fake_playwright import Rig
from src.application_answers import field_key
from src.browser.autofill import POPUP_POLLS, AutofillRefusedError, AutofillTarget, autofill_page
from src.browser.inspection import FormField, RawFrame, build_inspection

URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"
COUNTRIES = [("0", "United States", "US"), ("1", "Canada", "CA"), ("2", "United Kingdom", "GB")]


def opts(rows: list[tuple[str, str, str | None]], prefix: str = "opt", **extra: object) -> list[dict]:
    return [{"id": f"{prefix}_{i}", "label": label, "value": value, **extra} for i, label, value in rows]


def text(**kw: object) -> dict:
    return {"tag": "input", "type": "text", **kw}


def combo(id_: str = "country", label: str = "Country", rows: list = COUNTRIES, tag: str = "input", **popup: object) -> dict:
    """A custom combobox: ``role="combobox"``, its popup's options only exist once it is opened."""
    element = {"tag": tag, "type": "text" if tag == "input" else "", "role": "combobox", "has_popup": "listbox", "id": id_, "name": id_,
               "label": label, "_popup": {"options": opts(rows), "list_id": f"{id_}_list", **popup}}  # fmt: skip
    return element


def listbox(id_: str = "level", label: str = "Level", rows: list = COUNTRIES, **popup: object) -> dict:
    """A visible ``role="listbox"``: its options are readable at inspection."""
    return {"tag": "div", "type": "", "role": "listbox", "id": id_, "label": label,
            "options": [{"label": lab, "value": val} for _, lab, val in rows], "option_count": len(rows),
            "_popup": {"options": opts(rows, "lb"), **popup}}  # fmt: skip


def page(*extra: dict) -> dict:
    elements = [text(id="first_name", name="first_name", label="First Name *", required=True), *extra]
    return {"frame_url": URL, "title": "Apply", "scope": "selector", "matched_selectors": ["#application_form"],
            "truncated": False, "elements": elements}  # fmt: skip


def keyed(payload: dict) -> list[tuple[str, FormField]]:
    located: list = []
    build_inspection([RawFrame.model_validate(payload)], requested_url=URL, page_url=URL, page_title=None, opened_new_tab=False, located=located)
    taken: set[str] = set()
    return [(field_key(f, taken), f) for f, _, _ in located]


def fields(*extra: dict) -> dict[str, FormField]:
    return {f.label: f for _, f in keyed(page(*extra))}


def target(payload: dict, label: str, answer: str, **kw: object) -> AutofillTarget:
    key, field = next((k, f) for k, f in keyed(payload) if f.label == label)
    return AutofillTarget(answer_id=abs(hash(key)) % 10_000, field_key=key, field=field, text=answer, **kw)  # type: ignore[arg-type]


class Setup:
    def __init__(self, tmp_path: Path, *extra: dict) -> None:
        self.rig = Rig(tmp_path / "profile")
        self.context = self.rig.playwright.context
        self.page = self.context.pages[0]
        self.frame = self.page.main_frame
        self.payload = page(*extra)
        self.page.url = URL
        self.frame.responses = [self.payload]

    def control(self, id_: str) -> dict:
        return next(e for e in self.payload["elements"] if e.get("id") == id_)

    def run(self, *targets: AutofillTarget, expected: set[str] | None = None, inspected: str = URL):
        return autofill_page(
            self.page, requested_url=URL, inspected_page_url=inspected, targets=list(targets),
            expected_keys={k for k, _ in keyed(self.payload)} if expected is None else expected,
        )  # fmt: skip

    def selected(self, id_: str = "country") -> str | None:
        return (self.frame.popups.get(id_) or {}).get("selected")

    @property
    def clicks(self) -> list[str]:
        return [sel for sel in self.context.dropdown_clicks]

    def assert_only_dropdown_clicks(self) -> None:
        c = self.context
        assert c.forbidden == [] and c.selected == [] and c.checked == [] and c.uploaded == [] and c.clicked == []
        assert self.page.visited == [] and not any(e.startswith(("goto", "new_page", "uncheck", "press")) for e in self.rig.events)


def one(result):
    assert len(result.fields) == 1
    return result.fields[0]


# ----------------------------------------------------------------------------- recognition (inspection)


def test_an_aria_combobox_is_recognised_with_its_label_and_unread_choices() -> None:
    for element in (combo(), combo(tag="button")):  # an <input> and a non-input element with the same role
        field = fields(element)["Country"]
        assert (field.type, field.custom, field.options_unavailable, field.options, field.multiple) == ("select", "combobox", True, [], False)
        assert field.id == "country"


def test_a_visible_aria_listbox_is_recognised_and_its_options_are_read() -> None:
    field = fields(listbox())["Level"]

    assert (field.type, field.custom, field.options_unavailable) == ("select", "listbox", False)
    assert [(o.label, o.value) for o in field.options] == [("United States", "US"), ("Canada", "CA"), ("United Kingdom", "GB")]


@pytest.mark.parametrize(
    "element",
    [
        {**combo(), "id": ""},  # no id: cannot be found again
        {k: v for k, v in combo().items() if k != "role"},  # only aria-haspopup: not explicit enough
        {**listbox(), "multiple": True},  # several choices
        {**combo(), "multiple": True},
    ],
    ids=["no id", "no role", "multi listbox", "multi combobox"],
)
def test_anything_not_explicitly_and_identifiably_a_single_select_stays_unsupported(element: dict) -> None:
    assert fields(element)["Country" if element["tag"] == "input" else "Level"].custom is None


def test_an_element_without_an_explicit_aria_role_is_never_a_supported_dropdown() -> None:
    clickable = {"tag": "div", "type": "", "id": "pick", "label": "Pick one", "has_popup": "listbox"}  # no role="combobox" / "listbox"

    assert fields(clickable).get("Pick one") is None or fields(clickable)["Pick one"].custom is None
    # (the page script never even lists such an element: see test_autofill_real_browser.py)


# ----------------------------------------------------------------------------- choosing


def test_an_approved_option_is_chosen_by_opening_the_dropdown_and_clicking_that_one_option(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo())

    field = one(setup.run(target(setup.payload, "Country", "Canada")))

    assert (field.status, field.field_type, field.custom, field.code) == ("filled", "select", "combobox", None)
    assert setup.selected() == "opt_1"
    # open, the one verified option, then (the popup having closed) one reopen and close to read the selection back
    assert setup.clicks == ['[id="country"]', '[id="opt_1"]', '[id="country"]', '[id="country"]']
    assert setup.context.filled == [] and setup.frame.popups["country"]["open"] is False
    setup.assert_only_dropdown_clicks()


@pytest.mark.parametrize("answer", ["Canada", "canada", "CA", "  Canada "])
def test_exact_text_exact_value_and_unique_case_insensitive_matches_are_accepted(tmp_path: Path, answer: str) -> None:
    setup = Setup(tmp_path, combo())

    assert one(setup.run(target(setup.payload, "Country", answer))).status == "filled" and setup.selected() == "opt_1"


@pytest.mark.parametrize("answer", ["Cana", "Canada!", "Can", "UK", "Great Britain", "1"])
def test_anything_that_is_not_exactly_an_option_is_skipped_and_the_dropdown_is_closed_again(tmp_path: Path, answer: str) -> None:
    setup = Setup(tmp_path, combo())

    field = one(setup.run(target(setup.payload, "Country", answer)))

    assert (field.status, field.code) == ("skipped", "no_matching_option") and setup.selected() is None
    assert setup.clicks == ['[id="country"]', '[id="country"]']  # opened to look, closed again; no option was clicked
    assert setup.frame.popups["country"]["open"] is False


def test_ambiguous_options_are_never_guessed(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo(rows=[("a", "Other", "x"), ("b", "Other", "y"), ("c", "Canada", "CA")]))

    field = one(setup.run(target(setup.payload, "Country", "Other")))

    assert (field.status, field.code) == ("skipped", "ambiguous_option") and setup.selected() is None
    twins = Setup(tmp_path / "t", combo(rows=[("a", "Yes", "1"), ("b", "YES", "2")]))
    assert one(twins.run(target(twins.payload, "Country", "yes"))).code == "ambiguous_option"  # two that differ only in case


@pytest.mark.parametrize("flag", ["disabled", "hidden"])
def test_a_disabled_or_hidden_option_is_never_chosen(tmp_path: Path, flag: str) -> None:
    setup = Setup(tmp_path, combo())
    setup.control("country")["_popup"]["options"][1][flag] = True

    field = one(setup.run(target(setup.payload, "Country", "Canada")))

    assert (field.status, field.code) == ("skipped", "no_matching_option") and setup.selected() is None


def test_options_that_load_late_are_waited_for_within_a_bound(tmp_path: Path) -> None:
    late = Setup(tmp_path / "a", combo(async_polls=3))
    assert one(late.run(target(late.payload, "Country", "Canada"))).status == "filled" and late.frame.polls >= 3

    never = Setup(tmp_path / "b", combo(async_polls=10_000))
    field = one(never.run(target(never.payload, "Country", "Canada")))

    assert (field.status, field.code) == ("skipped", "not_fillable") and "did not show its choices" in field.reason
    assert never.frame.polls <= POPUP_POLLS and never.selected() is None  # the wait is bounded and nothing was clicked but the dropdown


def test_a_searchable_combobox_is_typed_into_only_when_the_option_is_not_listed_and_the_box_is_empty(tmp_path: Path) -> None:
    searchable = {"searchable": True, "autocomplete": "list", "initial": ["opt_0"]}  # only the first option is shown until typed into
    setup = Setup(tmp_path, combo(**searchable))

    field = one(setup.run(target(setup.payload, "Country", "Canada")))

    assert field.status == "filled" and setup.selected() == "opt_1"
    assert [text_ for _, _, text_ in setup.context.filled] == ["Canada"]  # the exact approved text, once
    listed = Setup(tmp_path / "b", combo(**searchable))
    assert one(listed.run(target(listed.payload, "Country", "United States"))).status == "filled"
    assert listed.context.filled == []  # already listed: nothing typed


def test_search_text_that_finds_nothing_is_taken_back_and_nothing_is_chosen(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo(searchable=True, autocomplete="list", initial=["opt_0"]))

    field = one(setup.run(target(setup.payload, "Country", "Narnia")))

    assert (field.status, field.code) == ("skipped", "no_matching_option") and setup.selected() is None
    assert [t for _, _, t in setup.context.filled] == ["Narnia", ""]  # typed, then the same empty box restored


def test_a_combobox_that_already_has_text_is_never_typed_into(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo(searchable=True, autocomplete="list", initial=["opt_0"]))
    setup.control("country")["_value"] = "Canad"  # the box already holds the user's own text

    field = one(setup.run(target(setup.payload, "Country", "Canada")))

    assert field.status in ("skipped", "filled") and setup.context.filled == []


def test_a_visible_listbox_is_chosen_without_opening_anything(tmp_path: Path) -> None:
    setup = Setup(tmp_path, listbox())

    field = one(setup.run(target(setup.payload, "Level", "Canada")))

    assert (field.status, field.custom) == ("filled", "listbox") and setup.selected("level") == "lb_1"
    assert setup.clicks == ['[id="lb_1"]']  # just the option
    setup.assert_only_dropdown_clicks()


# ----------------------------------------------------------------------------- existing selections


def test_an_existing_selection_is_never_replaced_or_cleared(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo())
    setup.control("country")["_popup"]["options"][2]["selected"] = True  # the user already chose the United Kingdom

    field = one(setup.run(target(setup.payload, "Country", "Canada")))

    assert (field.status, field.code, field.can_replace) == ("skipped", "existing_selection", False)
    assert setup.selected() == "opt_2" and setup.clicks == ['[id="country"]', '[id="country"]']  # no option clicked, still the UK
    forced = one(setup.run(target(setup.payload, "Country", "Canada", overwrite=True)))
    assert forced.code == "existing_selection" and setup.selected() == "opt_2"  # replacement is not offered


def test_an_existing_correct_selection_is_reported_as_already_selected(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo(), listbox())
    setup.control("country")["_popup"]["options"][1]["selected"] = True
    setup.control("level")["_popup"]["options"][1]["selected"] = True

    result = setup.run(target(setup.payload, "Country", "Canada"), target(setup.payload, "Level", "CA"))

    assert [(f.status, f.code) for f in result.fields] == [("skipped", "already_selected")] * 2
    assert setup.clicks == ['[id="country"]', '[id="country"]']  # only the open and close of the combobox; no option clicked


# ----------------------------------------------------------------------------- what cannot be verified


@pytest.mark.parametrize(
    ("config", "reason"),
    [({"no_aria_selected": True}, "aria-selected"), ({"multiselectable": True}, "several")],
)
def test_a_widget_that_cannot_be_read_or_verified_is_skipped_before_any_option_is_clicked(tmp_path: Path, config: dict, reason: str) -> None:
    setup = Setup(tmp_path, combo(**config))

    field = one(setup.run(target(setup.payload, "Country", "Canada")))

    assert (field.status, field.code) == ("skipped", "unsupported_type") and reason in field.reason and setup.selected() is None
    assert '[id="opt_1"]' not in setup.clicks


def test_options_without_unique_ids_cannot_be_told_apart_and_are_not_clicked(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo())
    for option in setup.control("country")["_popup"]["options"]:
        option["id"] = ""

    field = one(setup.run(target(setup.payload, "Country", "Canada")))

    assert (field.status, field.code) == ("skipped", "unsupported_type") and "unique ids" in field.reason
    duplicate = Setup(tmp_path / "d", combo())
    for option in duplicate.control("country")["_popup"]["options"]:
        option["id"] = "same"
    assert one(duplicate.run(target(duplicate.payload, "Country", "Canada"))).code == "unsupported_type"


def test_a_choice_the_page_does_not_keep_or_confirm_is_reported_not_assumed(tmp_path: Path) -> None:
    for config in ({"keeps": False}, {"rejects": True}):
        setup = Setup(tmp_path / str(config), combo(**config))

        field = one(setup.run(target(setup.payload, "Country", "Canada")))

        assert (field.status, field.code) == ("skipped", "failed") and "does not confirm" in field.reason
        assert setup.selected() is None


def test_an_option_that_is_not_inside_the_dropdowns_own_list_is_not_clicked(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo())
    setup.control("country")["_popup"]["options"][1]["outside"] = True  # the same id exists elsewhere on the page

    field = one(setup.run(target(setup.payload, "Country", "Canada")))

    assert (field.status, field.code) == ("skipped", "changed") and '[id="opt_1"]' not in setup.clicks


def test_a_popup_that_is_not_a_listbox_is_not_trusted(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo(no_list=True))

    field = one(setup.run(target(setup.payload, "Country", "Canada")))

    assert (field.status, field.code) == ("skipped", "not_fillable") and setup.selected() is None


# ----------------------------------------------------------------------------- live revalidation


def test_a_control_that_changed_since_the_inspection_is_not_touched(tmp_path: Path) -> None:
    label = Setup(tmp_path / "a", combo())
    label.control("country")["_popup"]["_live_label"] = "Province"
    assert one(label.run(target(label.payload, "Country", "Canada"))).code == "changed" and label.clicks == []

    other_form = Setup(tmp_path / "b", combo())
    other_form.control("country")["_live_form"] = 1
    assert one(other_form.run(target(other_form.payload, "Country", "Canada"))).code == "changed" and other_form.clicks == []

    disabled = Setup(tmp_path / "c", combo())
    disabled.control("country")["_disabled"] = True
    assert one(disabled.run(target(disabled.payload, "Country", "Canada"))).code == "not_fillable" and disabled.clicks == []

    not_a_box = Setup(tmp_path / "d", combo())
    not_a_box.control("country")["role"] = "listbox"  # the live element has a different role now
    assert one(not_a_box.run(target(not_a_box.payload, "Country", "Canada"))).status == "skipped" and not_a_box.clicks == []


def test_a_listbox_whose_options_changed_is_not_clicked(tmp_path: Path) -> None:
    setup = Setup(tmp_path, listbox())
    setup.control("level")["_popup"]["options"][1]["label"] = "Canada (new)"

    field = one(setup.run(target(setup.payload, "Level", "Canada")))

    assert (field.status, field.code) == ("skipped", "changed") and setup.clicks == []


def test_a_stale_inspection_or_changed_form_is_refused_before_anything_is_clicked(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo())
    wanted = target(setup.payload, "Country", "Canada")
    expected = {k for k, _ in keyed(setup.payload)}

    with pytest.raises(AutofillRefusedError, match="moved on"):
        setup.run(wanted, expected=expected, inspected="https://boards.greenhouse.io/example/jobs/2")
    setup.frame.responses = [page(combo(), text(id="extra", name="extra", label="Extra"))]
    with pytest.raises(AutofillRefusedError, match="changed since"):
        setup.run(wanted, expected=expected)
    setup.frame.responses = [page()]  # the dropdown is gone
    with pytest.raises(AutofillRefusedError, match="changed since"):
        setup.run(wanted, expected=expected)

    assert setup.clicks == [] and setup.selected() is None


# ----------------------------------------------------------------------------- never touched


@pytest.mark.parametrize(
    "label",
    ["I agree to the terms and conditions", "Do you consent to a background check?", "I certify this is accurate", "Veteran status", "Gender", "Are you legally authorized to work in the US?"],
)
def test_legal_consent_and_demographic_dropdowns_are_never_opened_even_when_approved(tmp_path: Path, label: str) -> None:
    setup = Setup(tmp_path, combo(id_="sensitive", label=label, rows=[("y", "Yes", "y"), ("n", "No", "n")]))

    field = one(setup.run(target(setup.payload, label, "Yes")))

    assert field.status == "skipped" and field.code in ("consent", "self_identification")
    assert setup.clicks == [] and setup.context.validation_reads == []  # not clicked, not even looked at


def test_an_excluded_option_is_never_clicked_and_the_dropdown_is_closed_again(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo(label="Preferences", rows=[("a", "I agree to the terms", "a"), ("b", "Skip", "b")]))

    field = one(setup.run(target(setup.payload, "Preferences", "I agree to the terms")))

    assert (field.status, field.code) == ("skipped", "consent") and setup.selected() is None
    assert setup.clicks == ['[id="country"]', '[id="country"]']


def test_a_dropdown_without_an_approved_answer_is_never_opened_and_ordinary_fields_still_work(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo(), listbox())

    result = setup.run(target(setup.payload, "First Name", "Alex"))

    assert [f.status for f in result.fields] == ["filled"] and setup.clicks == [] and setup.selected() is None


def test_nothing_but_the_dropdowns_and_their_options_is_ever_clicked(tmp_path: Path) -> None:
    setup = Setup(tmp_path, combo(), listbox(), text(id="school", name="school", label="School"))

    setup.run(target(setup.payload, "Country", "Canada"), target(setup.payload, "Level", "United Kingdom"), target(setup.payload, "School", "State U"))

    assert setup.clicks == ['[id="country"]', '[id="opt_1"]', '[id="country"]', '[id="country"]', '[id="lb_2"]']  # the listbox needs no reopening
    assert [t for _, _, t in setup.context.filled] == ["State U"]
    setup.assert_only_dropdown_clicks()
