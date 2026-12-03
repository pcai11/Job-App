"""The multi-step workflow's state and judgements, without any browser (pure Python on page facts)."""

from __future__ import annotations

import pytest

from src.application_answers import form_fingerprint
from src.browser.autofill import AutofillFieldResult, AutofillResult
from src.browser.inspection import ApplicationInspection, RawFrame, build_inspection
from src.browser.upload import UploadResult
from src.browser.workflow import (
    MAX_ADVANCE_ATTEMPTS,
    MAX_REVISITS,
    MAX_STEPS,
    NEXT_LABELS,
    ApplicationWorkflow,
    RawControl,
    RawStepFrame,
    WorkflowRefusedError,
    assess_page,
    control_role,
    hosts_related,
    next_problem,
    not_started,
)
from wizard import BASE, Step, Wizard, button, element, link, next_button, personal_step, questions_step, review_step

TAB = object()


def inspection_of(step: Step, *, url: str | None = None) -> ApplicationInspection:
    return build_inspection(
        [RawFrame.model_validate(step.payload())],
        requested_url=BASE,
        page_url=url or step.url,
        page_title=step.title,
        opened_new_tab=False,
    )


def assess(step: Step, inspection: ApplicationInspection | None = None):
    inspection = inspection or inspection_of(step)
    facts = {**Wizard([step])._facts(step), "frame_url": inspection.page_url}  # the main frame is the page itself
    return assess_page([RawStepFrame.model_validate(facts)], inspection)


def observe(workflow: ApplicationWorkflow, step: Step, *, url: str | None = None, now: float = 0.0, **kw):
    inspection = inspection_of(step, url=url)
    workflow.observe(inspection, assess(step, inspection), now=now, **kw)
    return inspection


def new_workflow() -> ApplicationWorkflow:
    return ApplicationWorkflow(BASE, TAB, job_id=7)


def with_fields(step: Step, *extra: dict, drop: tuple[str, ...] = ()) -> Step:
    return Step(step.url, [e for e in step.elements if e["id"] not in drop] + list(extra), list(step.controls), step.title, dict(step.facts))


def result(key: str, status: str = "filled", code: str | None = None) -> AutofillFieldResult:
    return AutofillFieldResult(answer_id=1, field_key=key, label=key, status=status, code=code, reason=None)  # type: ignore[arg-type]


def autofill_result(*items: AutofillFieldResult) -> AutofillResult:
    filled = sum(1 for i in items if i.status == "filled")
    return AutofillResult(considered=len(items), filled=filled, skipped=len(items) - filled, fields=list(items))


# ----------------------------------------------------------------------------- the step's identity


def test_a_step_is_identified_by_its_fields_not_by_its_title_or_address() -> None:
    step = personal_step()
    other_title = Step(step.url, step.elements, step.controls, "Something else entirely", step.facts)
    other_url = Step(BASE + "/other-address", step.elements, step.controls, step.title, step.facts)

    prints = {form_fingerprint(inspection_of(s).fields) for s in (step, other_title, other_url)}

    assert len(prints) == 1


def test_a_step_keeps_its_identity_when_the_page_lists_its_fields_in_another_order() -> None:
    step = personal_step()
    shuffled = Step(step.url, list(reversed(step.elements)), step.controls, step.title, step.facts)

    assert form_fingerprint(inspection_of(step).fields) == form_fingerprint(inspection_of(shuffled).fields)


def test_a_step_gets_a_new_identity_when_a_field_is_added_removed_or_changes_kind() -> None:
    step = personal_step()
    base = form_fingerprint(inspection_of(step).fields)

    added = with_fields(step, element(id="extra", name="extra", label="Extra"))
    removed = with_fields(step, drop=("email",))
    retyped = with_fields(step, drop=("email",))
    retyped.elements.append(element(id="email", name="email", type="url", label="Email *", required=True))

    assert len({base, *(form_fingerprint(inspection_of(s).fields) for s in (added, removed, retyped))}) == 4


# ----------------------------------------------------------------------------- the first step


def test_a_new_workflow_has_no_step_and_needs_an_inspection() -> None:
    workflow = new_workflow()

    snapshot = workflow.snapshot()

    assert (snapshot.status, snapshot.reason, snapshot.current_step, snapshot.steps) == ("inspect_needed", "not_inspected", None, [])
    assert not snapshot.can_advance and snapshot.current_inspected is False and snapshot.submitted is False


def test_the_first_inspection_becomes_step_one() -> None:
    workflow = new_workflow()

    observe(workflow, personal_step())

    snapshot = workflow.snapshot()
    step = snapshot.current_step
    assert snapshot.status == "in_progress" and snapshot.current_inspected and snapshot.current_url == BASE
    assert (step.index, step.state, step.entered, step.field_count, step.required_count) == (1, "current", "start", 4, 4)
    assert step.fingerprint == workflow.fingerprint and snapshot.job_id == 7 and snapshot.can_advance


def test_inspecting_the_same_step_again_changes_nothing_but_the_reading() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step(), now=1)
    first = workflow.snapshot().current_step

    observe(workflow, personal_step(), now=50)

    assert workflow.snapshot().current_step == first and len(workflow.steps) == 1 and workflow.inspected_clock == 50


# ----------------------------------------------------------------------------- moving through steps


def test_steps_are_recorded_in_order_with_what_was_done_on_each() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())
    workflow.record_autofill(autofill_result(result("first_name|first name")))
    workflow.begin_transition("completed")
    observe(workflow, questions_step(), advanced_from=workflow.fingerprint)
    workflow.begin_transition("skipped")
    observe(workflow, review_step(), advanced_from=workflow.fingerprint)

    snapshot = workflow.snapshot()

    assert [(s.index, s.state, s.entered) for s in snapshot.steps] == [(1, "completed", "start"), (2, "skipped", "app"), (3, "final_review", "app")]
    assert snapshot.steps[0].answers_filled == 1 and snapshot.status == "awaiting_review"
    assert workflow.advances == 2


def test_moving_on_invalidates_the_inspection_until_the_new_page_is_read() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())

    workflow.begin_transition("completed")

    snapshot = workflow.snapshot()
    assert snapshot.status == "inspect_needed" and snapshot.reason == "after_navigation" and not snapshot.current_inspected
    with pytest.raises(WorkflowRefusedError):
        workflow.require_actions_allowed("filled")


def test_a_step_that_does_not_change_after_next_is_noted_and_then_stopped_as_a_loop() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())

    for attempt in range(1, MAX_ADVANCE_ATTEMPTS + 1):
        workflow.begin_transition("completed")
        observe(workflow, personal_step(), advanced_from=workflow.fingerprint)
        assert workflow.current.advance_attempts == attempt

    snapshot = workflow.snapshot()
    assert snapshot.status == "manual_intervention" and snapshot.reason == "loop" and not snapshot.can_advance
    assert len(workflow.steps) == 1 and any("stayed on this step" in a for a in snapshot.current_step.attention)


def test_returning_to_an_earlier_step_after_next_is_a_loop() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())
    workflow.begin_transition("completed")
    observe(workflow, questions_step(), advanced_from=workflow.fingerprint)

    workflow.begin_transition("completed")
    observe(workflow, personal_step(), advanced_from=workflow.fingerprint)  # the site sent us back

    snapshot = workflow.snapshot()
    assert snapshot.status == "manual_intervention" and snapshot.reason == "repeated_step" and not snapshot.can_advance
    assert len(workflow.steps) == 2


def test_an_application_with_too_many_steps_is_stopped() -> None:
    workflow = new_workflow()
    for number in range(MAX_STEPS + 1):
        step = Step(BASE + f"#{number}", [element(id=f"q{number}", name=f"q{number}", label=f"Question {number}")], [next_button()], facts={"step_markers": 1})
        workflow.begin_transition("skipped")
        observe(workflow, step, advanced_from=workflow.fingerprint if workflow.current else None)

    snapshot = workflow.snapshot()
    assert snapshot.status == "manual_intervention" and snapshot.reason == "max_steps" and not snapshot.can_advance


# ----------------------------------------------------------------------------- changes made outside this app


def test_a_step_whose_questions_changed_in_place_is_still_the_same_step() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())
    workflow.record_autofill(autofill_result(result("first_name|first name"), result("email|email")))
    first = workflow.fingerprint

    observe(workflow, with_fields(personal_step(), element(id="follow_up", name="follow_up", label="Tell us more")))  # a revealed question

    snapshot = workflow.snapshot()
    assert len(workflow.steps) == 1 and workflow.fingerprint != first and snapshot.current_step.field_count == 5
    assert any("changed since the last inspection" in n for n in snapshot.notes)
    assert snapshot.current_step.answers_filled == 2  # what was filled is still there to count


def test_a_replaced_form_is_a_new_step_and_nothing_is_assumed_about_the_old_one() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())
    workflow.record_autofill(autofill_result(result("first_name|first name")))

    observe(workflow, questions_step())  # the form was replaced by the user's own navigation

    snapshot = workflow.snapshot()
    assert [(s.index, s.state, s.entered) for s in snapshot.steps] == [(1, "completed", "start"), (2, "current", "manual")]
    assert snapshot.current_step.answers_filled == 0 and any("outside this app" in n for n in snapshot.notes)


def test_an_unexpected_address_change_with_a_different_form_is_a_new_step() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())

    observe(workflow, questions_step(), url=BASE + "/unexpected")

    assert workflow.current.entered == "manual" and workflow.current.page_url == BASE + "/unexpected"
    assert workflow.steps[0].state == "skipped"  # nothing was filled on it


def test_coming_back_to_a_visited_step_by_hand_forgets_what_was_filled_there() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())
    workflow.record_autofill(autofill_result(result("first_name|first name")))
    observe(workflow, questions_step())

    observe(workflow, personal_step())  # the user went back

    step = workflow.snapshot().current_step
    assert step.index == 1 and step.answers_filled == 0 and workflow.current.visits == 2


def test_going_back_and_forth_too_often_is_a_loop() -> None:
    workflow = new_workflow()
    for _ in range(MAX_REVISITS + 1):
        observe(workflow, personal_step())
        observe(workflow, questions_step())
    observe(workflow, personal_step())

    snapshot = workflow.snapshot()

    assert snapshot.status == "manual_intervention" and snapshot.reason == "loop"


def test_the_application_moving_to_another_website_stops_everything() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())

    observe(workflow, personal_step(), url="https://evil.example.net/phish")

    snapshot = workflow.snapshot()
    assert snapshot.status == "manual_intervention" and snapshot.reason == "external_redirect" and not snapshot.current_inspected
    with pytest.raises(WorkflowRefusedError) as excinfo:
        workflow.require_actions_allowed("filled")
    assert excinfo.value.code == "external_redirect"


@pytest.mark.parametrize(
    "url,expected",
    [
        (BASE, True),
        ("https://boards.greenhouse.io/example/jobs/1?gh_jid=1", True),
        ("https://job-boards.greenhouse.io/example/jobs/1", True),  # a sibling host of the same site
        ("https://apply.example.com/x", False),
        ("https://boards.greenhouse.io.evil.net/x", False),
        ("https://evil.net/boards.greenhouse.io", False),
    ],
)
def test_which_addresses_count_as_the_same_website(url: str, expected: bool) -> None:
    assert hosts_related(url, BASE) is expected
    workflow = new_workflow()
    observe(workflow, personal_step(), url=url)
    assert (workflow.status != "manual_intervention") is expected


def test_a_job_link_that_redirects_to_a_recognised_application_system_is_accepted_once() -> None:
    workflow = ApplicationWorkflow("https://careers.example.com/jobs/1", TAB)

    observe(workflow, personal_step(), url="https://boards.greenhouse.io/example/jobs/1")

    assert workflow.status == "in_progress"
    observe(workflow, personal_step(), url="https://evil.example.net/x")
    assert workflow.reason == "external_redirect"


def test_two_ip_addresses_are_never_the_same_website() -> None:
    assert not hosts_related("http://127.0.0.1:8000/a", "http://127.0.0.2:8000/a")
    assert hosts_related("http://127.0.0.1:8000/a", "http://127.0.0.1:9000/b")
    assert not hosts_related("http://127.0.0.1:8000/a", "http://localhost:8000/a")


def test_a_review_page_with_nothing_left_to_fill_is_recorded_as_a_step_of_its_own() -> None:
    workflow = new_workflow()
    observe(workflow, questions_step())
    workflow.begin_transition("completed")
    nothing_left = Step(BASE + "#review", [], [button("Back"), button("Submit application", type="submit")],
                        facts={"headings": ["Review your application"], "review_sections": 1, "summary_rows": 4})  # fmt: skip

    observe(workflow, nothing_left, advanced_from=workflow.fingerprint)

    snapshot = workflow.snapshot()
    assert snapshot.status == "awaiting_review" and [s.state for s in snapshot.steps] == ["completed", "final_review"]
    assert snapshot.current_step.index == 2 and snapshot.current_step.field_count == 0


def test_the_company_domain_and_its_subdomains_are_one_website() -> None:
    assert hosts_related("https://careers.example.com/a", "https://apply.example.com/b")
    assert hosts_related("https://a.example.co.uk", "https://b.example.co.uk")
    assert not hosts_related("https://a.example.co.uk", "https://b.other.co.uk")
    assert not hosts_related("", BASE)


# ----------------------------------------------------------------------------- invalidation


@pytest.mark.parametrize("reason", ["tab_closed", "browser_closed", "tab_changed", "page_moved", "stale"])
def test_an_invalidated_workflow_allows_nothing_until_the_next_inspection(reason: str) -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())

    workflow.invalidate(reason, "Nothing is trusted.")  # type: ignore[arg-type]

    snapshot = workflow.snapshot()
    assert snapshot.status == "inspect_needed" and snapshot.reason == reason and not snapshot.can_advance
    assert [s.index for s in snapshot.steps] == [1]  # the history is still shown
    with pytest.raises(WorkflowRefusedError):
        workflow.require_actions_allowed("filled")
    observe(workflow, personal_step())
    assert workflow.snapshot().status == "in_progress"
    workflow.require_actions_allowed("filled")


def test_a_hazard_is_cleared_only_by_a_new_inspection_that_no_longer_shows_it() -> None:
    workflow = new_workflow()
    challenge = Step(BASE, [], [], title="Just a moment...", facts={"captcha": True})
    observe(workflow, challenge)
    assert workflow.status == "manual_intervention" and workflow.reason == "captcha"

    observe(workflow, personal_step())

    assert workflow.status == "in_progress" and workflow.reason is None


# ----------------------------------------------------------------------------- what the user did


def test_a_fill_run_marks_every_answer_it_dealt_with_and_counts_each_once() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())
    run = autofill_result(result("first_name|first name"), result("email|email", "skipped", "existing_value"), result("last_name|last name", "skipped", "failed"))

    workflow.record_autofill(run)
    workflow.record_autofill(run)

    step = workflow.snapshot().current_step
    assert (step.answers_filled, step.answers_skipped) == (1, 2)
    assert sum("approved answer(s) were not filled" in a for a in step.attention) == 1  # only the failure, once
    assert workflow.current.handled == {"first_name|first name", "email|email", "last_name|last name"}


def test_pending_answers_and_uploads_are_those_of_this_step_that_nothing_dealt_with() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())
    approved = {"first_name|first name": "First Name", "email|email": "Email", "elsewhere|other step": "Other"}
    uploads = {"resume|resume cv": "Resume/CV"}
    workflow.record_autofill(autofill_result(result("first_name|first name")))

    snapshot = workflow.snapshot(approved=approved, uploads=uploads)

    assert snapshot.pending_answers == ["Email"]  # the other step's answer is not this step's business
    assert snapshot.pending_uploads == ["Resume/CV"]


def test_leaving_a_step_needs_it_to_have_been_dealt_with_or_explicitly_skipped() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())

    with pytest.raises(WorkflowRefusedError) as nothing_done:
        workflow.check_ready(approved={}, uploads={}, skip=False)
    assert workflow.check_ready(approved={}, uploads={}, skip=True) == "skipped"
    workflow.record_autofill(autofill_result(result("first_name|first name")))
    assert workflow.check_ready(approved={"first_name|first name": "First Name"}, uploads={}, skip=False) == "completed"
    with pytest.raises(WorkflowRefusedError) as pending:
        workflow.check_ready(approved={"email|email": "Email"}, uploads={}, skip=False)
    assert workflow.check_ready(approved={"email|email": "Email"}, uploads={}, skip=True) == "skipped"

    assert (nothing_done.value.code, pending.value.code) == ("not_processed", "unhandled")


def test_the_resume_is_never_uploaded_again_in_one_application_without_confirmation() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())
    workflow.check_resume_upload("resume|resume cv", False)  # the first upload is fine
    workflow.record_upload(UploadResult(field_key="resume|resume cv", label="Resume/CV", status="unconfirmed", file_name="r.pdf", file_size=1))

    with pytest.raises(WorkflowRefusedError) as again:
        workflow.check_resume_upload("resume|resume cv", False)  # the page cleared it: nothing shows it is still there
    with pytest.raises(WorkflowRefusedError):
        workflow.check_resume_upload("cv2|upload your cv", False)  # another field is still a second upload
    workflow.check_resume_upload("cv2|upload your cv", True)  # explicitly confirmed

    assert again.value.code == "resume_already_uploaded" and workflow.snapshot().resume_uploaded
    assert workflow.snapshot().current_step.resume == "unconfirmed"


def test_a_confirmed_upload_is_left_to_the_pages_own_check_on_the_same_visit() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())
    workflow.record_upload(UploadResult(field_key="resume|resume cv", label="Resume/CV", status="uploaded", file_name="r.pdf", file_size=1))

    workflow.check_resume_upload("resume|resume cv", False)  # the live field will answer "already attached"

    observe(workflow, questions_step())
    observe(workflow, personal_step())  # back again: the page may have been reset, so this is no longer trusted
    with pytest.raises(WorkflowRefusedError):
        workflow.check_resume_upload("resume|resume cv", False)


def test_a_skipped_upload_is_not_a_resume_upload() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())

    workflow.record_upload(UploadResult(field_key="resume|resume cv", label="r", status="skipped", code="not_resume_field", file_name="r.pdf", file_size=1))

    assert not workflow.resume_uploaded
    workflow.check_resume_upload("resume|resume cv", False)


def test_required_fields_the_app_did_not_fill_are_called_out_as_needing_attention() -> None:
    workflow = new_workflow()
    observe(workflow, personal_step())
    workflow.record_autofill(autofill_result(result("first_name|first name")))

    step = workflow.snapshot().current_step

    assert step.required_unfilled == 3 and any("3 required field(s) were not filled by this app" in a for a in step.attention)


# ----------------------------------------------------------------------------- reading the buttons


def ctl(text: str, **kw) -> RawControl:
    return RawControl.model_validate(button(text, index=0, **kw))


@pytest.mark.parametrize("text", sorted(NEXT_LABELS) + ["NEXT", "Next →", "  Next  ", "Save & Continue", "Next Step >"])
def test_these_labels_are_next_buttons(text: str) -> None:
    assert control_role(ctl(text)) == "next"


@pytest.mark.parametrize(
    "text",
    ["Submit", "Submit Application", "Apply", "Apply Now", "Apply and continue", "Finish", "Finalize", "Complete", "Complete application",
     "Send", "Confirm", "Done", "Place order", "Register", "Continue and submit", "Next: Submit"],
)  # fmt: skip
def test_these_labels_are_final_never_next(text: str) -> None:
    assert control_role(ctl(text)) == "final"


@pytest.mark.parametrize("text", ["Back", "Previous", "Cancel", "Save draft", "Save for later", "Review", "Review and edit", "Add another", "Upload", "", "Nextt", "Continue later"])
def test_these_labels_are_neither(text: str) -> None:
    assert control_role(ctl(text)) == "other"


def test_a_control_whose_name_and_text_disagree_is_not_used() -> None:
    assert control_role(ctl("Next", aria_label="Save and exit")) == "other"
    assert control_role(ctl("Next", aria_label="Next")) == "next"
    assert control_role(ctl("Next", aria_label="Submit")) == "final"
    assert control_role(ctl("Next", id="submit")) == "final"
    assert control_role(ctl("Next", name="job_application[submit]")) == "final"


def test_why_a_next_button_cannot_be_used_is_always_explained() -> None:
    forms = {0}
    assert next_problem(ctl("Next"), field_forms=forms, step_markers=0) is None
    assert next_problem(ctl("Next", type="submit"), field_forms=forms, step_markers=1) is None
    assert "multi-step" in next_problem(ctl("Next", type="submit"), field_forms=forms, step_markers=0)
    assert next_problem(ctl("Next", disabled=True), field_forms=forms, step_markers=0) == "disabled"
    assert next_problem(ctl("Next", form=1), field_forms=forms, step_markers=0)
    assert next_problem(RawControl.model_validate(link("Next")), field_forms=forms, step_markers=0)


# ----------------------------------------------------------------------------- the final review page


def final_of(step: Step):
    return assess(step).final_review


def page(headings=(), *, controls=(), elements=(element(id="q", name="q", label="Question"),), **facts) -> Step:
    return Step(BASE, list(elements), list(controls), facts={"headings": list(headings), **facts})


def test_a_review_heading_with_a_submit_button_is_a_likely_final_review() -> None:
    review = final_of(page(["Review your application"], controls=[button("Back"), button("Submit application", type="submit")]))

    assert review.confidence == "likely"
    assert any("heading" in s for s in review.signals) and any("submit" in s for s in review.signals)


def test_two_review_signals_are_enough_even_without_a_submit_button() -> None:
    review = final_of(page(["Review and submit"], review_sections=1, summary_rows=4))

    assert review is not None and review.confidence == "likely"


def test_one_review_signal_alone_is_only_a_possible_final_review() -> None:
    assert final_of(page(["Review your answers"])).confidence == "possible"
    assert final_of(page([], review_sections=1, summary_rows=2)).confidence == "possible"
    assert final_of(page([], summary_rows=5)).confidence == "possible"


def test_a_page_with_no_fields_left_and_a_submit_button_is_a_likely_final_page() -> None:
    review = final_of(page([], controls=[button("Submit", type="submit")], elements=()))

    assert review.confidence == "likely" and any("no fields" in s for s in review.signals)


def test_a_normal_single_page_form_with_a_submit_button_is_not_called_a_final_review() -> None:
    step = page(["Apply for this job", "Summary of the role"], controls=[button("Submit application", type="submit")])

    assessment = assess(step)

    assert assessment.final_review is None  # one big form is a form to fill, not a review page
    assert any("may be the last page" in n for n in assessment.notes) and assessment.next_status == "missing"


def test_a_submit_link_elsewhere_on_the_page_is_not_evidence() -> None:
    step = page(["Review your application"], controls=[link("Apply now", in_scope=False), next_button("Next")], step_markers=1)

    assessment = assess(step)

    assert assessment.final_controls == 0 and assessment.next_status == "verified"
    assert assessment.final_review.confidence == "possible"  # the heading alone still makes it worth a look


def test_nothing_is_final_when_there_is_no_sign_of_it() -> None:
    assert final_of(personal_step()) is None and final_of(questions_step()) is None


@pytest.mark.parametrize("title", ["Just a moment...", "Attention Required! | Cloudflare", "Verify you are human", "Are you a robot?"])
def test_a_bot_check_page_is_recognised_by_its_title_when_it_has_no_form(title: str) -> None:
    challenge = Step(BASE, [], [], title=title, facts={})

    assert assess(challenge).challenge_page is True


def test_a_captcha_widget_on_a_form_is_not_the_whole_page() -> None:
    step = personal_step()
    step.facts = {**step.facts, "captcha": True}

    assessment = assess(step)

    assert assessment.captcha and not assessment.challenge_page and assessment.next_status == "captcha"


def test_not_started_has_nothing_to_go_on() -> None:
    status = not_started(BASE, 3)

    assert (status.status, status.job_id, status.submitted, status.can_advance) == ("not_started", 3, False, False)
