"""Moving an application to its next step, on the fake Playwright (no browser starts).

Everything the user asked for is checked at the level of what the fake page was asked to do: which buttons were
clicked (only ever the verified next-step control), which scripts ran, and what the workflow says afterwards.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import src.browser.session as browser_session
from fake_playwright import Rig
from src.browser.autofill import AutofillRefusedError
from src.browser.manager import BrowserManager
from src.browser.workflow import WorkflowRefusedError
from wizard import BASE, Step, Wizard, button, element, link, next_button, personal_step, questions_step, three_step_application

URL = BASE


class Setup:
    def __init__(self, rig: Rig, manager: BrowserManager, wizard: Wizard) -> None:
        self.rig, self.manager, self.wizard = rig, manager, wizard
        self.context = rig.playwright.context

    def open(self) -> None:
        self.manager.open_url(URL)
        self.wizard.attach(self.context.pages[0])

    def inspect(self):
        self.open()
        return self.manager.inspect_url(URL)

    @property
    def page(self):
        return self.context.pages[0]

    def status(self, **kw):
        return self.manager.workflow_status(URL, **kw)

    def advance(self, *, skip: bool = True, fingerprint: str | None = None, approved=None, uploads=None):
        current = self.status().current_step
        return self.manager.advance_url(
            URL,
            step_fingerprint=fingerprint or (current.fingerprint if current else "none"),
            approved=approved or {},
            uploads=uploads or {},
            skip_unprocessed=skip,
        )

    def clicked(self) -> list[str]:
        return [text for _, text in self.context.clicked]


@pytest.fixture
def make(tmp_path: Path):
    managers: list[BrowserManager] = []

    def build(wizard: Wizard | None = None) -> Setup:
        rig = Rig(tmp_path / "work" / "browser-profile")
        manager = BrowserManager(lambda: rig.settings, starter=rig.starter, idle_check_seconds=30)
        managers.append(manager)
        return Setup(rig, manager, wizard or three_step_application())

    yield build
    for manager in managers:
        manager.close()


# ----------------------------------------------------------------------------- the happy path


def test_a_verified_next_button_is_clicked_once_and_the_new_step_is_inspected(make) -> None:
    setup = make()
    setup.inspect()

    outcome = setup.advance()

    assert outcome.advanced and setup.clicked() == ["Next"]
    assert outcome.workflow.status == "in_progress" and outcome.workflow.current_step.index == 2
    assert [f.label for f in outcome.inspection.fields][:2] == ["Why do you want to work here?", "Website"]  # the NEW page
    assert outcome.workflow.current_inspected and outcome.workflow.submitted is False
    assert [s.state for s in outcome.workflow.steps] == ["skipped", "current"]
    assert setup.context.forbidden == []


def test_the_new_step_is_read_again_after_every_transition(make) -> None:
    setup = make()
    setup.inspect()
    frame = setup.page.main_frame

    setup.advance()

    assert [e for e in setup.rig.events if e.startswith("click")] == ["click Next"]
    # the fake clears its record of readings when the page changes, so these are all of the NEW page
    assert len(frame.evaluations) >= 1 and len(frame.step_evaluations) >= 1
    assert setup.status().current_inspected is True


def test_each_step_is_a_new_record_with_its_own_state(make) -> None:
    setup = make()
    setup.inspect()
    first = setup.status().current_step

    setup.advance()
    second = setup.status().current_step

    assert first.fingerprint != second.fingerprint and (first.index, second.index) == (1, 2)
    assert second.answers_filled == 0 and second.resume == "none" and second.entered == "app"


# ----------------------------------------------------------------------------- the user decides


def test_the_user_must_have_confirmed_this_very_step(make) -> None:
    setup = make()
    setup.inspect()

    with pytest.raises(WorkflowRefusedError) as excinfo:
        setup.advance(fingerprint="0123456789abcdef")

    assert excinfo.value.code == "step_changed" and setup.clicked() == []


def test_a_step_nothing_was_done_on_is_not_left_without_an_explicit_skip(make) -> None:
    setup = make()
    setup.inspect()

    with pytest.raises(WorkflowRefusedError) as excinfo:
        setup.advance(skip=False)

    assert excinfo.value.code == "not_processed" and setup.clicked() == []
    assert setup.status().current_step.index == 1  # still where it was


def test_approved_answers_that_were_not_filled_must_be_filled_or_explicitly_skipped(make) -> None:
    setup = make()
    setup.inspect()
    key = "first_name|first name"

    with pytest.raises(WorkflowRefusedError) as excinfo:
        setup.advance(skip=False, approved={key: "First Name"})
    assert excinfo.value.code == "unhandled" and setup.clicked() == []
    assert setup.status(approved={key: "First Name"}).pending_answers == ["First Name"]

    outcome = setup.advance(skip=True, approved={key: "First Name"})
    assert outcome.advanced and outcome.workflow.steps[0].state == "skipped"


def test_a_resume_upload_that_is_still_waiting_must_be_done_or_explicitly_skipped(make) -> None:
    setup = make()
    setup.inspect()
    key = "resume|resume cv"

    with pytest.raises(WorkflowRefusedError) as excinfo:
        setup.advance(skip=False, uploads={key: "Resume/CV"})

    assert excinfo.value.code == "unhandled" and setup.clicked() == []
    assert setup.status(uploads={key: "Resume/CV"}).pending_uploads == ["Resume/CV"]


# ----------------------------------------------------------------------------- the next step must be unambiguous


def test_two_possible_next_buttons_is_ambiguous_and_nothing_is_clicked(make) -> None:
    step = personal_step()
    step.controls = [next_button("Next"), next_button("Continue")]
    setup = make(Wizard([step, questions_step()]))
    setup.inspect()

    with pytest.raises(WorkflowRefusedError) as excinfo:
        setup.advance()

    assert excinfo.value.code == "ambiguous_next_control" and setup.clicked() == []
    status = setup.status()
    assert status.status == "manual_intervention" and status.reason == "ambiguous_next_control" and not status.can_advance
    assert "advance in the browser yourself" in status.message


def test_no_next_button_at_all_stops_and_asks_the_user_to_advance(make) -> None:
    step = personal_step()
    step.controls = [button("Back"), button("Save draft")]
    setup = make(Wizard([step, questions_step()]))
    setup.inspect()

    with pytest.raises(WorkflowRefusedError) as excinfo:
        setup.advance()

    assert excinfo.value.code == "no_next_control" and setup.clicked() == []
    assert setup.status().status == "manual_intervention"


def test_a_next_button_beside_a_submit_style_button_is_ambiguous(make) -> None:
    step = personal_step()
    step.controls = [next_button("Next"), button("Submit application", type="submit")]
    setup = make(Wizard([step, questions_step()]))
    setup.inspect()

    with pytest.raises(WorkflowRefusedError) as excinfo:
        setup.advance()

    assert excinfo.value.code == "ambiguous_next_control" and setup.clicked() == []


@pytest.mark.parametrize(
    "control",
    [
        pytest.param(next_button("Next", in_scope=False, form=-1), id="outside the application form"),
        pytest.param(next_button("Next", form=3), id="in some other form"),
        pytest.param(next_button("Next", foreign_form=True), id="owned by another form"),
        pytest.param(next_button("Next", formaction=True), id="sends the form elsewhere"),
        pytest.param(next_button("Next", formtarget=True), id="opens another browsing context"),
        pytest.param(next_button("Next", popup=True), id="opens a menu"),
        pytest.param(next_button("Next", visible=False), id="hidden"),
        pytest.param(next_button("Next", type="reset"), id="a reset button"),
        pytest.param(next_button("Next", type="submit"), id="a submit button on a page with no step markers"),
        pytest.param(link("Next", _to="+1"), id="a link, not a button"),
        pytest.param(next_button("Next", aria_label="Save and exit"), id="whose accessible name says something else"),
    ],
)
def test_a_control_that_cannot_be_verified_is_never_clicked(make, control: dict) -> None:
    step = personal_step()
    step.facts = {"headings": ["Your details"]}  # no step markers
    step.controls = [control]
    setup = make(Wizard([step, questions_step()]))
    setup.inspect()

    with pytest.raises(WorkflowRefusedError):
        setup.advance()

    assert setup.clicked() == [] and setup.page.url == step.url


def test_a_disabled_next_button_is_reported_not_clicked(make) -> None:
    step = personal_step()
    step.controls = [next_button("Next", disabled=True)]
    setup = make(Wizard([step, questions_step()]))
    setup.inspect()

    assert setup.status().next_control.status == "disabled" and not setup.status().can_advance
    with pytest.raises(WorkflowRefusedError):
        setup.advance()
    assert setup.clicked() == []


def test_a_submit_type_next_button_is_allowed_only_on_a_page_that_shows_it_is_a_step(make) -> None:
    step = personal_step()
    step.controls = [next_button("Next", type="submit")]
    setup = make(Wizard([step, questions_step()]))  # personal_step has a step marker
    setup.inspect()

    assert setup.advance().advanced and setup.clicked() == ["Next"]


@pytest.mark.parametrize(
    "text,extra",
    [
        ("Submit", {}), ("Submit application", {}), ("Apply", {}), ("Apply now", {}), ("Finish", {}), ("Complete application", {}),
        ("Send application", {}), ("Confirm", {}), ("Done", {}), ("Next", {"aria_label": "Submit application"}),
        ("Next", {"id": "submit_application"}), ("Next", {"name": "finish"}),
    ],
)
def test_a_button_that_could_submit_is_never_treated_as_the_next_button(make, text: str, extra: dict) -> None:
    step = personal_step()
    step.controls = [button(text, type="submit", _to="+1", **extra)]
    setup = make(Wizard([step, questions_step()]))
    setup.inspect()

    with pytest.raises(WorkflowRefusedError):
        setup.advance()

    assert setup.clicked() == []


def test_only_a_next_button_is_ever_clicked_whatever_else_the_page_offers(make) -> None:
    step = personal_step()
    step.controls = [
        button("Back", _to="-1"), button("Cancel"), button("Save draft"), button("Add another"), link("Apply now", in_scope=False),
        button("Upload", id="upload"), next_button("Save and Continue"),
    ]  # fmt: skip
    setup = make(Wizard([step, questions_step()]))
    setup.inspect()

    setup.advance()

    assert setup.clicked() == ["Save and Continue"]
    assert setup.context.forbidden == []


def test_nothing_but_a_plain_click_on_a_standard_button_is_possible_through_the_fake(make) -> None:
    """Guards the guard: the fake refuses a forced click, a click on a link, and any other locator's click."""
    setup = make()
    setup.inspect()
    frame = setup.page.main_frame

    with pytest.raises(AssertionError):
        frame.locator('[id="first_name"]').click()
    with pytest.raises(AssertionError):
        setup.page.click("#x")
    nav = frame.locator('button, input[type="button"], input[type="submit"]')
    with pytest.raises(AssertionError):
        nav.nth(0).click(force=True)

    assert setup.clicked() == [] and setup.context.forbidden == ["click", "click", "click"]


# ----------------------------------------------------------------------------- the final review page


def test_the_app_stops_on_the_final_review_page_and_says_nothing_was_submitted(make) -> None:
    setup = make()
    setup.inspect()
    setup.advance()  # to step 2
    outcome = setup.advance()  # to the review page

    assert outcome.advanced and outcome.workflow.status == "awaiting_review"
    assert outcome.workflow.final_review.confidence == "likely"
    assert any("submit" in signal for signal in outcome.workflow.final_review.signals)
    assert "NOT been submitted" in outcome.message and outcome.workflow.submitted is False
    assert outcome.workflow.steps[-1].state == "final_review" and outcome.workflow.current_url.endswith("#review")
    assert setup.clicked() == ["Next", "Continue"]  # never the Submit button


def test_nothing_moves_the_application_on_from_the_final_review_page(make) -> None:
    setup = make()
    setup.inspect()
    setup.advance()
    setup.advance()

    with pytest.raises(WorkflowRefusedError) as excinfo:
        setup.advance()

    assert excinfo.value.code in ("final_review", "cannot_advance") and "NOT been submitted" in str(excinfo.value)
    assert setup.clicked() == ["Next", "Continue"] and not setup.status().can_advance


def test_going_back_from_the_review_page_clears_the_final_review_state(make) -> None:
    setup = make()
    setup.inspect()
    setup.advance()
    setup.advance()
    setup.wizard.show(1)  # the user clicks Back in the browser themselves

    status = setup.manager.inspect_url(URL) and setup.status()

    assert status.status == "in_progress" and status.final_review is None


def test_an_ambiguous_page_is_treated_as_possibly_final_and_stops(make) -> None:
    step = Step(
        BASE + "#maybe",
        [element(id="note", name="note", label="Anything else?")],
        [next_button("Next")],
        facts={"headings": ["Review your answers"], "step_markers": 1},
    )  # one review signal, no submit button
    setup = make(Wizard([personal_step(), step]))
    setup.inspect()
    outcome = setup.advance()

    assert outcome.workflow.status == "awaiting_review" and outcome.workflow.final_review.confidence == "possible"
    assert "may be the final review page" in outcome.message or "final review" in outcome.message
    assert not outcome.workflow.can_advance


# ----------------------------------------------------------------------------- unexpected things


def test_a_redirect_to_another_website_stops_without_reading_it(make) -> None:
    setup = make()
    setup.inspect()
    elsewhere = "https://evil.example.net/login"

    frame = setup.page.main_frame
    reads_at_click: list[int] = []

    def leave(page):
        page.url = elsewhere
        reads_at_click.append(len(frame.evaluations) + len(frame.step_evaluations))

    setup.wizard.steps[0].controls = [next_button("Next", to=None, _on_click=leave)]

    outcome = setup.advance()

    assert not outcome.advanced and outcome.inspection is None
    assert outcome.workflow.status == "manual_intervention" and outcome.workflow.reason == "external_redirect"
    assert "different website" in outcome.message
    # nothing on the other website was read: no script ran in the page after the click
    assert len(frame.evaluations) + len(frame.step_evaluations) == reads_at_click[0]
    assert setup.status().current_inspected is False
    with pytest.raises(AutofillRefusedError):
        setup.manager.autofill_url(URL, [], set())  # nothing may be filled on the stranger's page


def test_a_new_tab_opened_by_the_click_is_not_followed_or_read(make) -> None:
    setup = make()
    setup.inspect()

    def popup(page):
        page.context.new_page()
        setup.wizard.show(1)

    setup.wizard.steps[0].controls = [next_button("Next", to=None, _on_click=popup)]

    outcome = setup.advance()

    assert outcome.workflow.status == "manual_intervention" and outcome.workflow.reason == "unexpected_popup"
    new_tab = setup.context.pages[-1]
    assert new_tab is not setup.page and new_tab.main_frame.evaluations == [] and new_tab.main_frame.step_evaluations == []


def test_a_page_that_stays_on_the_same_step_is_reported_and_a_second_try_is_a_loop(make) -> None:
    setup = make()
    setup.inspect()
    setup.wizard.steps[0].controls = [next_button("Next", to=0)]  # the site re-shows the same step (a validation error)

    first = setup.advance()
    assert not first.advanced and first.workflow.status == "in_progress" and "stayed on the same step" in first.message
    assert any("stayed on this step" in a for a in first.workflow.current_step.attention)

    second = setup.advance()
    assert not second.advanced and second.workflow.status == "manual_intervention" and second.workflow.reason == "loop"
    with pytest.raises(WorkflowRefusedError):
        setup.advance()
    assert setup.clicked() == ["Next", "Next"]  # never a third press


def test_coming_back_to_a_step_that_was_already_visited_is_a_loop_and_stops(make) -> None:
    setup = make()
    setup.inspect()
    setup.advance()  # to step 2
    setup.wizard.steps[1].controls = [next_button("Continue", to=0)]  # the site sends us back to step 1

    outcome = setup.advance()

    assert not outcome.advanced and outcome.workflow.reason == "repeated_step"
    assert outcome.workflow.status == "manual_intervention" and "loop" in outcome.message


def test_a_captcha_on_a_step_with_fields_is_never_passed_or_clicked_through(make) -> None:
    step = personal_step()
    step.facts = {**step.facts, "captcha": True}
    setup = make(Wizard([step, questions_step()]))
    setup.inspect()

    with pytest.raises(WorkflowRefusedError) as excinfo:
        setup.advance()

    assert excinfo.value.code == "captcha" and setup.clicked() == []
    assert "Complete it yourself" in str(excinfo.value)
    assert setup.status().next_control.status == "captcha"


def test_a_page_that_is_just_a_challenge_stops_everything_until_the_user_deals_with_it(make) -> None:
    challenge = Step(BASE, [], [], title="Just a moment...", facts={"captcha": True})
    setup = make(Wizard([challenge]))
    setup.inspect()

    status = setup.status()
    assert status.status == "manual_intervention" and status.reason == "captcha" and not status.can_advance
    with pytest.raises(AutofillRefusedError):
        setup.manager.autofill_url(URL, [], set())
    assert setup.clicked() == []


def test_a_sign_in_page_stops_the_workflow(make) -> None:
    login = Step(BASE, [element(id="email", name="email", type="email", label="Email")], [next_button("Continue")],
                 facts={"password": True})  # fmt: skip
    setup = make(Wizard([login]))
    setup.inspect()

    assert setup.status().reason == "sign_in"
    with pytest.raises(WorkflowRefusedError):
        setup.advance()
    assert setup.clicked() == []


def test_a_click_that_fails_leaves_nothing_inspected_and_nothing_fillable(make) -> None:
    setup = make()
    setup.inspect()
    setup.wizard.steps[0].controls = [next_button("Next", _click_error=RuntimeError("boom"))]

    outcome = setup.advance()

    assert not outcome.advanced and outcome.workflow.reason == "click_failed" and not outcome.workflow.current_inspected
    with pytest.raises(AutofillRefusedError):
        setup.manager.autofill_url(URL, [], set())


def test_a_button_that_changes_between_reading_and_clicking_is_not_clicked(make) -> None:
    setup = make()
    setup.inspect()
    setup.wizard.steps[0].controls = [next_button("Next", _live={"text": "Delete everything"})]

    with pytest.raises(WorkflowRefusedError) as excinfo:
        setup.advance()

    assert excinfo.value.code == "changed" and setup.clicked() == []


def test_buttons_that_changed_in_number_are_not_clicked(make) -> None:
    setup = make()
    setup.inspect()
    setup.wizard.steps[0].facts = {"button_count": 9}  # the script says nine buttons, the page has two

    with pytest.raises(WorkflowRefusedError):
        setup.advance()

    assert setup.clicked() == []


# ----------------------------------------------------------------------------- the tab and the browser


def test_the_workflow_belongs_to_one_tab(make) -> None:
    setup = make()
    setup.inspect()
    setup.advance()
    assert setup.status().current_step.index == 2

    setup.page.close_tab()  # the user closes the application tab
    status = setup.status()

    assert status.status == "inspect_needed" and status.reason == "tab_closed" and not status.current_inspected
    assert [s.index for s in status.steps] == [1, 2]  # what was done is still shown
    with pytest.raises(WorkflowRefusedError):
        setup.advance()


def test_a_new_tab_for_the_same_application_starts_a_new_workflow(make) -> None:
    setup = make()
    setup.inspect()
    setup.advance()
    old_tab = setup.page
    old_tab.close_tab()

    setup.manager.open_url(URL)  # opens a fresh tab
    fresh = setup.context.pages[-1]
    assert fresh is not old_tab
    Wizard([personal_step(), questions_step()]).attach(fresh)
    setup.manager.inspect_url(URL)

    status = setup.status()
    assert [s.index for s in status.steps] == [1] and status.current_step.answers_filled == 0 and not status.resume_uploaded


def test_the_browser_closing_invalidates_the_workflow(make) -> None:
    setup = make()
    setup.inspect()
    setup.context.simulate_user_closing_the_window()

    status = setup.status()

    assert status.status == "inspect_needed" and status.reason == "browser_closed"
    with pytest.raises(WorkflowRefusedError):
        setup.advance()
    assert setup.clicked() == []


def test_a_page_that_moved_on_its_own_must_be_inspected_again_before_moving_on(make) -> None:
    setup = make()
    setup.inspect()
    setup.page.url = BASE + "/somewhere-else"  # the user (or the site) navigated

    status = setup.status()
    assert status.status == "inspect_needed" and status.reason == "page_moved" and not status.can_advance
    with pytest.raises(WorkflowRefusedError):
        setup.advance()
    assert setup.clicked() == []


def test_an_old_inspection_is_not_good_enough_to_move_on(make, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = make()
    setup.inspect()
    now = browser_session._now()
    monkeypatch.setattr(browser_session, "_now", lambda: now + 31 * 60)

    assert setup.status().reason == "stale"
    with pytest.raises(WorkflowRefusedError):
        setup.advance()
    assert setup.clicked() == []


def test_a_form_that_changed_since_it_was_inspected_is_not_moved_on_from(make) -> None:
    setup = make()
    setup.inspect()
    confirmed = setup.status().current_step.fingerprint
    setup.wizard.steps[0].elements.append(element(id="surprise", name="surprise", label="A new question"))

    with pytest.raises(WorkflowRefusedError) as excinfo:
        setup.advance(fingerprint=confirmed)

    assert excinfo.value.code == "step_changed" and setup.clicked() == []


def test_without_an_inspection_there_is_nothing_to_advance(make) -> None:
    setup = make()

    assert setup.status().status == "not_started"
    with pytest.raises(WorkflowRefusedError):
        setup.advance(fingerprint="x")
    assert setup.rig.starts == 0  # no browser was started to find out
