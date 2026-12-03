"""Tests for checkbox autofill (Step 12.1) over the fake Playwright.

No browser is started. The fake page records every check and refuses (and logs) anything else: unchecking, clicking, forcing,
filling... Each test can therefore prove that only the approved boxes were ticked, that nothing was ever unticked, and that an
excluded (legal, consent or self-identification) checkbox was never touched even though an answer was approved for it.
Real-browser checks are in ``test_autofill_real_browser.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fake_playwright import Rig
from src.application_answers import field_key
from src.browser.autofill import AutofillRefusedError, AutofillTarget, autofill_page
from src.browser.inspection import FormField, RawFrame, build_inspection

URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"
SKILLS = [("Python", "py"), ("Go", "go"), ("Rust", "rs")]


def text(**kw: object) -> dict:
    return {"tag": "input", "type": "text", **kw}


def boxes(name: str, question: str, choices: list[tuple[str, str]], **kw: object) -> list[dict]:
    """A checkbox group: one control per ``(label, value)``, each with its own id."""
    return [
        {"tag": "input", "type": "checkbox", "id": f"{name}_{v}", "name": name, "label": lab, "choice_value": v, "question": question, **kw}
        for lab, v in choices
    ]


def single(label: str = "Open to relocation", id_: str = "relocate", **kw: object) -> dict:
    return {"tag": "input", "type": "checkbox", "id": id_, "name": id_, "label": label, "choice_value": "1", **kw}


def page(*extra: dict | list) -> dict:
    flat = [e for item in extra for e in (item if isinstance(item, list) else [item])]
    elements = [text(id="first_name", name="first_name", label="First Name *", required=True), *flat]
    return {"frame_url": URL, "title": "Apply", "scope": "selector", "matched_selectors": ["#application_form"],
            "truncated": False, "elements": elements}  # fmt: skip


def keyed(payload: dict) -> list[tuple[str, FormField]]:
    located: list = []
    build_inspection([RawFrame.model_validate(payload)], requested_url=URL, page_url=URL, page_title=None, opened_new_tab=False, located=located)
    taken: set[str] = set()
    return [(field_key(f, taken), f) for f, _, _ in located]


def target(payload: dict, label: str, answer: str, **kw: object) -> AutofillTarget:
    key, field = next((k, f) for k, f in keyed(payload) if f.label == label)
    return AutofillTarget(answer_id=abs(hash(key)) % 10_000, field_key=key, field=field, text=answer, **kw)  # type: ignore[arg-type]


class Setup:
    def __init__(self, tmp_path: Path, *extra: dict | list) -> None:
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

    @property
    def ticked(self) -> set[str]:
        return {box[0] for box in self.frame.ticked}

    def assert_only_checks(self) -> None:
        """Whatever happened, the page was only ever asked to tick a box: no unticking, clicking, filling or navigating."""
        assert self.context.forbidden == [] and self.context.filled == [] and self.context.selected == [] and self.context.uploaded == []
        assert self.page.visited == [] and not any(e.startswith(("goto", "new_page", "click", "uncheck")) for e in self.rig.events)


def one(result):
    assert len(result.fields) == 1
    return result.fields[0]


# ----------------------------------------------------------------------------- ticking


def test_a_single_checkbox_is_ticked_only_for_the_approved_answer_checked(tmp_path: Path) -> None:
    setup = Setup(tmp_path, single())

    result = setup.run(target(setup.payload, "Open to relocation", " checked "))

    field = one(result)
    assert (field.status, field.code, field.field_type) == ("filled", None, "checkbox") and "Ticked 1" in field.reason
    assert setup.ticked == {"relocate"} and len(setup.context.checked) == 1
    assert setup.context.checked[0][1] == 'input[type="checkbox"][id="relocate"]'
    setup.assert_only_checks()


@pytest.mark.parametrize("answer", ["Yes", "true", "Unchecked", "No", "Checked, please", "relocate"])
def test_any_other_answer_for_a_single_checkbox_ticks_nothing(tmp_path: Path, answer: str) -> None:
    setup = Setup(tmp_path, single())

    field = one(setup.run(target(setup.payload, "Open to relocation", answer)))

    assert (field.status, field.code) == ("skipped", "no_matching_option") and "Checked" in field.reason
    assert setup.ticked == set() and setup.context.checked == []
    setup.assert_only_checks()


def test_a_group_ticks_exactly_the_approved_options(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS))

    field = one(setup.run(target(setup.payload, "Skills", "Python; Rust")))

    assert (field.status, field.field_type) == ("filled", "checkbox") and "Ticked 2" in field.reason
    assert setup.ticked == {"skills_py", "skills_rs"}  # never every box, never Go
    assert [sel for _, sel in setup.context.checked] == ['input[type="checkbox"][name="skills"][id="skills_py"]', 'input[type="checkbox"][name="skills"][id="skills_rs"]']
    setup.assert_only_checks()


def test_a_group_can_have_one_option_approved_and_matches_by_label_value_or_case(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS))

    assert one(setup.run(target(setup.payload, "Skills", "go"))).status == "filled"  # differs from the label only in case
    assert setup.ticked == {"skills_go"}
    assert one(setup.run(target(setup.payload, "Skills", "go; rs"))).status == "filled"  # the choice's value (Go stays ticked)
    assert setup.ticked == {"skills_go", "skills_rs"}


@pytest.mark.parametrize("answer", ["Pyth", "Python 3", "Cobol", "Python; Cobol", "Python;", "All of them", "pythons"])
def test_an_answer_that_is_not_exactly_the_choices_ticks_nothing_not_even_the_part_that_matches(tmp_path: Path, answer: str) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS))

    field = one(setup.run(target(setup.payload, "Skills", answer)))

    if answer == "Python;":  # a trailing separator is just an empty part: the one real option is still exact
        assert field.status == "filled" and setup.ticked == {"skills_py"}
        return
    assert (field.status, field.code) == ("skipped", "no_matching_option") and "left as it is" in field.reason
    assert setup.ticked == set() and setup.context.checked == []


def test_two_choices_that_could_both_match_are_ambiguous_and_nothing_is_ticked(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("tools", "Tools", [("Other", "a"), ("Other", "b"), ("Git", "g")]))

    field = one(setup.run(target(setup.payload, "Tools", "Other")))

    assert (field.status, field.code) == ("skipped", "ambiguous_option") and setup.context.checked == []


def test_a_field_without_an_approved_answer_is_never_ticked(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS), single())

    result = setup.run(target(setup.payload, "First Name", "Alex"))  # only the first name was approved

    assert result.filled == 1  # the first name only
    assert setup.ticked == set() and setup.context.checked == []
    blank = one(setup.run(target(setup.payload, "Skills", "  ")))
    assert (blank.status, blank.code) == ("skipped", "blank_answer") and setup.context.checked == []


# ----------------------------------------------------------------------------- existing selections


def test_boxes_that_are_already_ticked_are_left_alone(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS, _checked=True), single(_checked=True, id_="r2", label="Other box"))

    group = one(setup.run(target(setup.payload, "Skills", "Python; Go")))
    lone = one(setup.run(target(setup.payload, "Other box", "Checked")))

    assert (group.status, group.code) == ("skipped", "already_selected") and "already ticked" in group.reason
    assert (lone.status, lone.code) == ("skipped", "already_selected")
    assert setup.context.checked == [] and setup.ticked == set()  # no click at all; the page's own ticks are untouched


def test_an_approved_answer_that_conflicts_with_an_existing_selection_is_reported_and_skipped(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS))
    setup.control("skills_rs")["_checked"] = True  # the user already ticked Rust

    field = one(setup.run(target(setup.payload, "Skills", "Python")))

    assert (field.status, field.code, field.can_replace) == ("skipped", "existing_selection", False)
    assert "never unticks" in field.reason
    assert setup.ticked == set() and setup.context.checked == []  # Python was not added, Rust was not unticked
    assert one(setup.run(target(setup.payload, "Skills", "Python", overwrite=True))).code == "existing_selection"  # replacing is not offered
    assert setup.context.checked == []
    setup.assert_only_checks()


def test_new_options_are_added_beside_existing_ones_that_the_answer_also_names(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS))
    setup.control("skills_py")["_checked"] = True

    field = one(setup.run(target(setup.payload, "Skills", "Python; Go")))

    assert field.status == "filled" and "1 already ticked" in field.reason
    assert setup.ticked == {"skills_go"} and len(setup.context.checked) == 1  # only Go was clicked; Python stayed as it was


# ----------------------------------------------------------------------------- unusable boxes


@pytest.mark.parametrize(("key", "value"), [("_disabled", True), ("visible", False)])
def test_a_disabled_or_hidden_option_is_never_ticked(tmp_path: Path, key: str, value: object) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS))
    setup.control("skills_go")[key] = value

    field = one(setup.run(target(setup.payload, "Skills", "Python; Go")))

    assert (field.status, field.code) == ("skipped", "no_matching_option") and setup.ticked == set()  # not even Python


@pytest.mark.parametrize(("key", "value"), [("_disabled", True), ("visible", False)])
def test_a_disabled_or_hidden_single_checkbox_is_not_ticked(tmp_path: Path, key: str, value: object) -> None:
    setup = Setup(tmp_path, single(**{key: value}))

    field = one(setup.run(target(setup.payload, "Open to relocation", "Checked")))

    assert (field.status, field.code) == ("skipped", "not_fillable") and setup.context.checked == []


def test_a_box_that_was_removed_or_changed_since_the_inspection_stops_the_field(tmp_path: Path) -> None:
    removed = Setup(tmp_path / "a", boxes("skills", "Skills", SKILLS))
    removed.control("skills_go")["_counted"] = False  # the inspection counted it; the live page no longer does
    assert one(removed.run(target(removed.payload, "Skills", "Python"))).code == "changed" and removed.context.checked == []

    other_form = Setup(tmp_path / "b", boxes("skills", "Skills", SKILLS))
    other_form.control("skills_py")["_live_form"] = 1
    assert one(other_form.run(target(other_form.payload, "Skills", "Python"))).code == "changed" and other_form.context.checked == []

    not_a_box = Setup(tmp_path / "c", boxes("skills", "Skills", SKILLS))
    not_a_box.control("skills_py")["_live_type"] = "radio"
    assert one(not_a_box.run(target(not_a_box.payload, "Skills", "Python"))).code == "changed" and not_a_box.context.checked == []


def test_a_form_that_changed_or_a_page_that_moved_refuses_before_anything_is_ticked(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS))
    wanted = target(setup.payload, "Skills", "Python")
    expected = {k for k, _ in keyed(setup.payload)}

    with pytest.raises(AutofillRefusedError, match="moved on"):
        setup.run(wanted, expected=expected, inspected="https://boards.greenhouse.io/example/jobs/2")
    setup.frame.responses = [page(boxes("skills", "Skills", SKILLS), single())]  # a field appeared
    with pytest.raises(AutofillRefusedError, match="changed since"):
        setup.run(wanted, expected=expected)
    setup.frame.responses = [page()]  # the group is gone
    with pytest.raises(AutofillRefusedError, match="changed since"):
        setup.run(wanted, expected=expected)

    assert setup.context.checked == [] and setup.ticked == set()


# ----------------------------------------------------------------------------- never ticked, whatever was approved

EXCLUDED_SINGLE = [
    "I agree to the terms and conditions",
    "I certify that the information above is true and complete",
    "I acknowledge receipt of the privacy notice",
    "I authorize a background check",
    "I consent to the processing of my personal data",
    "Electronic signature: I sign this application",
    "I confirm my answers are accurate",
    "I have read and understand the privacy policy",
    "Subscribe me to the newsletter",
    "I declare that I am legally authorized to work in the United States",
    "Veteran status: I am a protected veteran",
    "I have a disability",
]


@pytest.mark.parametrize("label", EXCLUDED_SINGLE)
def test_legal_consent_and_self_identification_checkboxes_are_never_ticked_even_when_approved(tmp_path: Path, label: str) -> None:
    setup = Setup(tmp_path, single(label=label, id_="legal"))

    field = one(setup.run(target(setup.payload, label, "Checked")))

    assert field.status == "skipped" and field.code in ("consent", "self_identification")
    assert setup.context.checked == [] and setup.ticked == set()
    assert setup.context.live_checks == []  # excluded before the live element was even looked at
    setup.assert_only_checks()


@pytest.mark.parametrize(
    ("question", "choices", "answer"),
    [
        ("Agreements", [("I agree to the terms", "t"), ("I agree to receive emails", "e")], "I agree to the terms"),  # the group itself
        ("Select all that apply", [("I certify the above is true", "c"), ("Python", "p")], "I certify the above is true"),  # a chosen option
        ("Select all that apply", [("Hispanic or Latino", "h"), ("Python", "p")], "Hispanic or Latino"),  # a demographic option
        ("Race / ethnicity", [("Asian", "a"), ("White", "w")], "Asian"),  # a demographic question
        ("Screening", [("Background check consent", "b"), ("Python", "p")], "Python; Background check consent"),  # one excluded option taints the answer
    ],
)
def test_an_excluded_option_or_group_is_never_ticked_and_the_rest_of_the_answer_is_not_applied(tmp_path: Path, question: str, choices: list, answer: str) -> None:
    setup = Setup(tmp_path, boxes("grp", question, choices))

    field = one(setup.run(target(setup.payload, question, answer)))

    assert field.status == "skipped" and field.code in ("consent", "self_identification")
    assert setup.context.checked == [] and setup.ticked == set()


def test_an_ordinary_group_beside_excluded_ones_is_still_filled_and_the_excluded_stay_untouched(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS), single(label="I agree to the terms", id_="terms"), single(label="I certify this is accurate", id_="cert"))

    result = setup.run(
        target(setup.payload, "Skills", "Python"),
        target(setup.payload, "I agree to the terms", "Checked"),
        target(setup.payload, "I certify this is accurate", "Checked"),
    )

    assert [(f.status, f.code) for f in result.fields] == [("filled", None), ("skipped", "consent"), ("skipped", "consent")]
    assert setup.ticked == {"skills_py"} and "terms" not in setup.ticked and "cert" not in setup.ticked
    assert all("terms" not in sel and "cert" not in sel for _, sel in setup.context.checked)


def test_a_field_flagged_as_self_identification_by_the_caller_is_skipped(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS))

    field = one(setup.run(target(setup.payload, "Skills", "Python", eeo=True)))

    assert (field.status, field.code) == ("skipped", "self_identification") and setup.context.checked == []


# ----------------------------------------------------------------------------- read back, partial failures, no unticking


def test_a_tick_the_page_does_not_keep_is_reported_and_stops_the_group(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS))
    setup.control("skills_py")["_rejects"] = True

    field = one(setup.run(target(setup.payload, "Skills", "Python; Go; Rust")))

    assert (field.status, field.code) == ("skipped", "failed") and "Stopped after ticking 0 of 3" in field.reason and "Nothing was unticked" in field.reason
    assert setup.ticked == set() and len(setup.context.checked) == 1  # it stopped at the first box that did not stick
    setup.assert_only_checks()


def test_a_page_that_unticks_another_box_when_one_is_ticked_is_noticed(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS))
    setup.control("skills_go")["_unticks"] = "skills_py"  # the page's own script unticks Python when Go is ticked

    field = one(setup.run(target(setup.payload, "Skills", "Python; Go")))

    assert (field.status, field.code) == ("skipped", "failed") and "changed another box" in field.reason
    assert setup.context.forbidden == []  # the app itself never unticked anything


def test_a_partial_failure_reports_how_far_it_got_and_keeps_what_was_ticked(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS))
    setup.control("skills_go")["_detached"] = True  # the box goes away as it is clicked

    result = setup.run(target(setup.payload, "Skills", "Python; Go; Rust"), target(setup.payload, "First Name", "Alex"))

    field = result.fields[0]
    assert (field.status, field.code) == ("skipped", "failed") and "Stopped after ticking 1 of 3" in field.reason
    assert setup.ticked == {"skills_py"} and result.fields[1].status == "filled"  # Python stays ticked; later fields still run
    assert setup.context.forbidden == [] and [t for _, _, t in setup.context.filled] == ["Alex"]


def test_nothing_is_ever_unticked_and_the_pages_own_ticks_survive_every_outcome(tmp_path: Path) -> None:
    setup = Setup(tmp_path, boxes("skills", "Skills", SKILLS), boxes("tools", "Tools", [("Git", "g"), ("Docker", "d")]), single(_checked=True, id_="box"))
    setup.control("skills_rs")["_checked"] = True
    setup.control("tools_g")["_checked"] = True

    setup.run(
        target(setup.payload, "Skills", "Python"),  # conflict: skipped
        target(setup.payload, "Tools", "Git; Docker"),  # adds Docker beside the ticked Git
        target(setup.payload, "Open to relocation", "Checked"),  # already ticked
    )

    assert setup.ticked == {"tools_d"} and setup.context.forbidden == []
    live = {c["id"]: c for c in setup.frame.current_controls()}
    assert live["skills_rs"]["_checked"] and live["tools_g"]["_checked"]  # never cleared
    assert not any(e.startswith("uncheck") for e in setup.rig.events)


def test_uncheck_is_not_something_the_fake_page_will_do_so_a_test_would_catch_an_attempt(tmp_path: Path) -> None:
    setup = Setup(tmp_path, single())
    locator = setup.frame.locator('input[type="checkbox"][id="relocate"]')

    with pytest.raises(AssertionError):
        locator.uncheck()
    with pytest.raises(AssertionError):
        locator.check(force=True)
    with pytest.raises(AssertionError):
        locator.click()
    assert setup.context.forbidden == ["uncheck", "check", "click"] and setup.ticked == set()
