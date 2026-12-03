"""Application readiness validation: read the open application page again and say what is, and is not, in order.

This module is strictly READ-ONLY. It never fills, selects, ticks, clears, uploads, clicks, focuses, scrolls,
navigates, submits, or shows the browser's own validation bubbles. The only things it does to a page are:

* ``collect_frame_pairs`` (the inspection's read-only collector) to find the form's fields again,
* ``locator.count`` and ``locator.evaluate`` / ``evaluate_all`` of the read-only scripts below, and the same
  read-only scripts autofill and upload already use to describe a dropdown, a radio group or a file input.

Nothing a person typed or chose ever leaves the page. Values are compared *inside* the page (the approved answer is
the only thing sent in) and only a word comes back: ``equal``, ``similar``, ``different``... Native validity is read
from the ``validity`` flags, which is passive; ``checkValidity()`` (it fires events) and ``reportValidity()`` (it
shows a bubble) are never called, and the browser's validation message (which can quote the value) is never read.
File names, sizes and contents are never returned either, and no local path is ever known to this module.

A previous action's success is never assumed: ``ValidationContext`` (what the app filled or uploaded earlier) is used
only to explain a problem, never to mark a field as fine. A field is ``verified`` only when the live page shows it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from src.application_answers import field_key
from src.browser.autofill import (
    RADIO_GROUP_JS,
    SELECT_STATE_JS,
    SUPPORTED_TYPES,
    AutofillRefusedError,
    Choice,
    _attribute_selector,
    _Live,
    _LiveRadio,
    _LiveSelect,
    _parse,
    is_placeholder,
    pick_choice,
    same_page,
    selector_for,
)
from src.browser.inspection import (
    ApplicationInspection,
    FormField,
    InspectionError,
    _check_inspectable,
    build_inspection,
    collect_frame_pairs,
)
from src.browser.session import BrowserClosedError, BrowserError, is_browser_closed_error
from src.browser.upload import FILE_STATE_JS, FILE_VERIFY_JS, _LiveFile, classify_upload, file_selector
from src.models import StrictModel

# Run inside the page on the one element a field resolved to. READ-ONLY. ``arg.expected`` is the approved answer (or
# null); a text value is compared with it in here and only ``empty`` / ``present`` / ``equal`` / ``similar`` /
# ``different`` comes back, never the value. ``validity`` is a passive property: nothing fires and nothing is shown.
CONTROL_STATE_JS = r"""
(el, arg) => {
  const expected = arg && typeof arg.expected === 'string' ? arg.expected : null;
  const isVisible = (node) => {
    try {
      if (typeof node.checkVisibility === 'function') {
        return node.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true });
      }
    } catch (e) { /* fall through to the layout check */ }
    return !!(node.offsetWidth || node.offsetHeight || node.getClientRects().length);
  };
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const digits = (s) => (s || '').replace(/\D+/g, '');
  const tag = el.tagName.toLowerCase();
  const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
  const typed = tag === 'textarea' || (tag === 'input' && !['checkbox', 'radio', 'file'].includes(type));
  let value_state = 'none';
  if (typed) {
    const value = el.value || '';
    if (!norm(value)) value_state = 'empty';
    else if (expected === null) value_state = 'present';
    else if (value === expected) value_state = 'equal';
    else if (norm(value).toLowerCase() === norm(expected).toLowerCase()) value_state = 'similar';
    else if (digits(value).length >= 7 && digits(value) === digits(expected)) value_state = 'similar';
    else value_state = 'different';
  }
  return {
    tag,
    type,
    visible: isVisible(el),
    disabled: el.disabled === true,
    readonly: el.readOnly === true,
    aria_hidden: el.getAttribute('aria-hidden') === 'true',
    combobox: el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-haspopup'),
    checked: el.checked === true,
    will_validate: el.willValidate === true,
    valid: el.validity ? el.validity.valid : true,
    value_missing: el.validity ? el.validity.valueMissing : false,
    aria_invalid: el.getAttribute('aria-invalid') === 'true',
    value_state,
  };
}
"""

# Run on every radio button of one group (``evaluate_all``), in the same order as ``RADIO_GROUP_JS``. READ-ONLY.
RADIO_VALIDITY_JS = r"""
(els) => Array.from(els).map((el) => ({
  will_validate: el.willValidate === true,
  valid: el.validity ? el.validity.valid : true,
  value_missing: el.validity ? el.validity.valueMissing : false,
  aria_invalid: el.getAttribute('aria-invalid') === 'true',
}))
"""

# Run once per frame. READ-ONLY. Counts the error messages the page shows inside its forms (alerts and the common
# "error" wrappers). Only a number comes back, never the text.
PAGE_ERRORS_JS = r"""
() => {
  const isVisible = (node) => {
    try {
      if (typeof node.checkVisibility === 'function') {
        return node.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true });
      }
    } catch (e) { /* fall through to the layout check */ }
    return !!(node.offsetWidth || node.offsetHeight || node.getClientRects().length);
  };
  let count = 0;
  const selector = '[role="alert"], .error-message, .field-error, .invalid-feedback, .field_with_errors, [class~="error"]';
  for (const node of document.querySelectorAll(selector)) {
    if (!node.closest('form') || !isVisible(node)) continue;
    if (!(node.textContent || '').trim()) continue;
    count += 1;
  }
  return { count };
}
"""

#: Every script this module runs in a page (a test checks each for anything that could change one).
PAGE_SCRIPTS = (CONTROL_STATE_JS, RADIO_VALIDITY_JS, PAGE_ERRORS_JS)

FieldStatus = Literal["verified", "missing", "mismatch", "skipped", "unsupported", "needs_review", "invalid"]
ReadinessStatus = Literal["ready_for_review", "needs_attention", "cannot_validate"]
#: Field types whose text is compared with the approved answer.
_COMPARED_TYPES = frozenset(SUPPORTED_TYPES)

READY_MESSAGE = (
    "Ready for your review. Every field this app could check looks right. This is not a submission and not a "
    "guarantee: look over the whole application yourself in the browser, and submit it yourself if you want to."
)
STEP_NOTE = "Only the step that is on screen now was checked. Earlier steps are not re-checked."
LIMITS_NOTE = (
    "Custom dropdowns, checkboxes and other controls this app cannot read are shown as unsupported: check them yourself."
)


# ----------------------------------------------------------------------------- models


class FieldValidation(StrictModel):
    """One field's result. A label and an explanation in words: never what is in the field."""

    field_key: str
    label: str
    field_type: str
    required: bool
    status: FieldStatus
    explanation: str


class ReadinessCounts(StrictModel):
    verified: int = 0
    missing: int = 0
    mismatch: int = 0
    skipped: int = 0
    unsupported: int = 0
    needs_review: int = 0
    invalid: int = 0


class ReadinessReport(StrictModel):
    """Whether the open application looks ready for the user's own review. Never contains an answer or a path."""

    job_id: int | None = None
    status: ReadinessStatus
    #: Why validation could not run (``cannot_validate`` only), as a short machine-readable code.
    reason: str | None = None
    message: str
    #: True when the user has to inspect the application again before it can be validated.
    reinspection_required: bool
    validated_at: str | None = None
    #: The workflow step that was checked, when the application has one.
    step_index: int | None = None
    step_label: str | None = None
    counts: ReadinessCounts = ReadinessCounts()
    fields: list[FieldValidation] = []
    #: How many error messages the page itself is showing inside its forms.
    page_errors: int = 0
    #: Required fields that this app could not confirm are filled in correctly.
    required_unverified: int = 0
    notes: list[str] = []
    #: Always true: nothing was filled in, selected, uploaded, clicked, navigated or submitted.
    read_only: Literal[True] = True
    #: Always false: this app never submits an application. Not a state that can be reached.
    submitted: Literal[False] = False
    submission_supported: Literal[False] = False
    #: Always true: the user reviews and submits the application themselves.
    manual_review_required: Literal[True] = True


@dataclass(frozen=True)
class ValidationTarget:
    """One field of the inspected form and what the user decided about it (built from a stored answer by the caller)."""

    field_key: str
    field: FormField
    #: The approved answer, or None when there is none (not approved, blank, or a file field).
    expected: str | None = None
    #: The user rejected or set the question aside: leaving it empty is deliberate.
    declined: bool = False


@dataclass(frozen=True)
class ExpectedResume:
    """The resume the profile points at: its file name and size only (never a path or content)."""

    name: str
    size: int


@dataclass
class ValidationContext:
    """What the app itself did on this step earlier. Used only to explain a problem, never to pass a field."""

    filled: set[str] = field(default_factory=set)
    handled: set[str] = field(default_factory=set)
    uploads: dict[str, str] = field(default_factory=dict)
    step_index: int | None = None
    step_label: str | None = None
    notes: list[str] = field(default_factory=list)


class _ControlState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tag: str = ""
    type: str = ""
    visible: bool = False
    disabled: bool = False
    readonly: bool = False
    aria_hidden: bool = False
    combobox: bool = False
    checked: bool = False
    will_validate: bool = False
    valid: bool = True
    value_missing: bool = False
    aria_invalid: bool = False
    value_state: str = "none"

    @property
    def invalid(self) -> bool:
        return self.aria_invalid or (self.will_validate and not self.valid)


class _Validity(BaseModel):
    model_config = ConfigDict(extra="ignore")
    will_validate: bool = False
    valid: bool = True
    value_missing: bool = False
    aria_invalid: bool = False

    @property
    def invalid(self) -> bool:
        return self.aria_invalid or (self.will_validate and not self.valid)


Outcome = tuple[FieldStatus, str]


# ----------------------------------------------------------------------------- results that need no page


def unavailable(code: str, message: str, *, job_id: int | None = None, context: ValidationContext | None = None) -> ReadinessReport:
    """``cannot_validate``: the page is stale, gone or not safe to read, so nothing was checked."""
    return ReadinessReport(
        job_id=job_id,
        status="cannot_validate",
        reason=code,
        message=message,
        reinspection_required=True,
        step_index=context.step_index if context else None,
        step_label=context.step_label if context else None,
    )


def _history(key: str, expected: str | None, context: ValidationContext) -> str:
    if key in context.filled:
        return " This app filled it earlier, but the page does not confirm it now."
    if expected and key in context.handled:
        return " Autofill skipped it earlier."
    return ""


def _blank(target: ValidationTarget, live: FormField, context: ValidationContext, what: str, detail: str = "") -> Outcome:
    """A field with nothing in it: a problem if it is required (or has an approved answer), else deliberately skipped."""
    note = _history(target.field_key, target.expected, context)
    if live.required:
        return "missing", f"This required {what} {detail or 'is empty'}.{note}"
    if target.expected:
        return "mismatch", f"This optional {what} {detail or 'is empty'}, but an approved answer exists for it.{note}"
    if target.declined:
        return "skipped", f"You chose not to answer this {what}, and it is empty."
    return "skipped", f"This optional {what} {detail or 'is empty'}, and there is no approved answer for it."


# ----------------------------------------------------------------------------- checking one field


def _selector(field_: FormField) -> str | None:
    if field_.type == "file":
        return file_selector(field_)
    if field_.type in ("radio", "select") or field_.type in SUPPORTED_TYPES:
        return selector_for(field_)
    if field_.id:
        return _attribute_selector("id", field_.id)
    return _attribute_selector("name", field_.name or "", "input")


def _control(locator: Any, expected: str | None) -> _ControlState | None:
    try:
        return _ControlState.model_validate(locator.evaluate(CONTROL_STATE_JS, {"expected": expected}))
    except ValueError:
        return None


def _unreadable(state: _ControlState | None, tags: tuple[str, ...], type_: str | None = None) -> Outcome | None:
    """Why a control cannot be read at all (not the control inspected, a custom widget, hidden or disabled)."""
    if state is None or state.tag not in tags or (type_ is not None and state.type != type_):
        return "unsupported", "The field on the page is not the kind of field that was inspected, so it could not be checked."
    if state.combobox or state.aria_hidden:
        return "unsupported", "This is a custom control that cannot be read without opening it, so check it yourself."
    if state.disabled:
        return "unsupported", "The field is disabled, so it could not be checked."
    if not state.visible:
        return "unsupported", "The field is hidden, so it could not be checked."
    return None


def _check_typed(target: ValidationTarget, live: FormField, locator: Any, context: ValidationContext) -> Outcome:
    compared = live.type in _COMPARED_TYPES
    state = _control(locator, target.expected if compared else None)
    if live.type in SUPPORTED_TYPES:
        tag, input_type = SUPPORTED_TYPES[live.type]
        problem = _unreadable(state, (tag,), input_type or None)
    else:
        problem = _unreadable(state, ("input", "textarea"))
    if problem:
        return problem
    assert state is not None
    if state.value_state == "empty":
        return _blank(target, live, context, "field")
    if state.invalid:
        return "invalid", "The browser reports this field as invalid (for example a wrong format). Fix it in the browser."
    if not compared:
        return "needs_review", "This field has a value, but this kind of field cannot be compared with an answer. Check it yourself."
    if target.expected is None:
        return "needs_review", "This field has a value that did not come from an approved answer, so it cannot be verified. Check it yourself."
    if state.value_state == "equal":
        return "verified", "The page shows the approved answer."
    if state.value_state == "similar":
        return "needs_review", "The value differs from the approved answer only in spacing, case or formatting. Check it."
    return "mismatch", "The value on the page is different from the approved answer."


def _check_checkbox(target: ValidationTarget, live: FormField, locator: Any, context: ValidationContext) -> Outcome:
    if live.multiple:
        return "unsupported", "This is a group of checkboxes, which this app cannot check. Check it yourself."
    state = _control(locator, None)
    problem = _unreadable(state, ("input",), "checkbox")
    if problem:
        return problem
    assert state is not None
    if not state.checked:
        return _blank(target, live, context, "checkbox", "is not ticked")
    if state.invalid:
        return "invalid", "The browser reports this checkbox as invalid. Check it in the browser."
    return "needs_review", "This checkbox is ticked. This app never ticks checkboxes, so check that it should be."


def _check_select(target: ValidationTarget, live: FormField, locator: Any, context: ValidationContext) -> Outcome:
    if live.multiple or live.options_unavailable or not live.options:
        return "unsupported", "This is a custom or multiple-choice dropdown that this app cannot read. Check it yourself."
    state = _parse(_LiveSelect, locator.evaluate(SELECT_STATE_JS))
    control = _control(locator, None)
    if state is None or state.tag != "select" or state.multiple or state.aria_hidden:
        return "unsupported", "The field on the page is not the standard dropdown that was inspected."
    if state.disabled or not state.visible:
        return "unsupported", "The dropdown is hidden or disabled, so it could not be checked."
    selected = state.selected_index
    if not 0 <= selected < len(state.options):
        return _blank(target, live, context, "dropdown", "has nothing selected")
    chosen = state.options[selected]
    if is_placeholder(chosen, selected):
        return _blank(target, live, context, "dropdown", "is still on its placeholder choice")
    if chosen.disabled:
        return "invalid", "The selected choice is disabled, so it is not a valid selection."
    if control is not None and control.invalid:
        return "invalid", "The browser reports this dropdown as invalid. Check it in the browser."
    if target.expected is None:
        return "needs_review", "A choice is selected that did not come from an approved answer, so it cannot be verified. Check it yourself."
    choices = [Choice(o.label, o.value, usable=not (o.disabled or is_placeholder(o, i))) for i, o in enumerate(state.options)]
    _, index = pick_choice(target.expected, choices)
    if index is None:
        return "needs_review", "The approved answer is not exactly one of this dropdown's choices, so the selection cannot be verified."
    if index == selected:
        return "verified", "The selected choice is the approved answer."
    return "mismatch", "A different choice is selected than the approved answer."


def _check_radio(target: ValidationTarget, live: _Live, frame: Any, context: ValidationContext) -> Outcome:
    field_ = live.field
    selector = selector_for(field_)
    if selector is None:
        return "unsupported", "The radio group has no name, so it could not be identified."
    locator = frame.locator(selector)
    group = [_parse(_LiveRadio, item) for item in locator.evaluate_all(RADIO_GROUP_JS) or []]
    validity = [_parse(_Validity, item) for item in locator.evaluate_all(RADIO_VALIDITY_JS) or []]
    if len(group) != len(validity) or any(item is None for item in group + validity):
        return "unsupported", "The radio group on the page is not what was inspected."
    pairs = [(radio, valid) for radio, valid in zip(group, validity, strict=True) if radio.counted]
    if (
        not pairs
        or any(r.tag != "input" or r.type != "radio" or r.name != field_.name or r.form != live.raw.form for r, _ in pairs)
    ):
        return "unsupported", "The radio group on the page is not what was inspected."
    checked = [i for i, (radio, _) in enumerate(pairs) if radio.checked]
    if len(checked) > 1:
        return "invalid", "More than one choice of this group is selected."
    if not checked:
        return _blank(target, field_, context, "radio group", "has no choice selected")
    index = checked[0]
    chosen, validity_of = pairs[index]
    if chosen.disabled:
        return "invalid", "The selected choice is disabled, so it is not a valid selection."
    if validity_of.invalid:
        return "invalid", "The browser reports this group as invalid. Check it in the browser."
    if target.expected is None:
        return "needs_review", "A choice is selected that did not come from an approved answer, so it cannot be verified. Check it yourself."
    choices = [Choice(r.label or r.value or "", r.value, usable=not r.disabled) for r, _ in pairs]
    _, match = pick_choice(target.expected, choices)
    if match is None:
        return "needs_review", "The approved answer is not exactly one of this group's choices, so the selection cannot be verified."
    if match == index:
        return "verified", "The selected choice is the approved answer."
    return "mismatch", "A different choice is selected than the approved answer."


def _check_file(
    target: ValidationTarget, live: FormField, locator: Any, resume: ExpectedResume | None, context: ValidationContext
) -> Outcome:
    state = _parse(_LiveFile, locator.evaluate(FILE_STATE_JS))
    control = _control(locator, None)
    if state is None or state.tag != "input" or state.type != "file" or state.directory:
        return "unsupported", "The field on the page is not a standard file input, so it could not be checked."
    if state.disabled or not state.counted:
        return "unsupported", "The file input is disabled or hidden, so it could not be checked."
    kind = classify_upload(live)
    key = target.field_key
    if state.file_count == 0:
        if kind == "resume" and context.uploads.get(key) == "unconfirmed":
            return (
                "needs_review",
                "The app attached your resume earlier, but the page cleared the file input afterwards, so the attachment "
                "cannot be independently confirmed. Check the form in the browser.",
            )
        detail = "has no file attached"
        if kind == "resume" and context.uploads.get(key) == "uploaded":
            return _blank(target, live, context, "upload", detail + ". The app attached your resume earlier, but the page no longer holds it")
        return _blank(target, live, context, "upload", detail)
    if control is not None and control.invalid:
        return "invalid", "The browser reports this file input as invalid. Check it in the browser."
    if kind != "resume":
        return "needs_review", "A file is attached. This app only attaches your resume, to resume fields, so it cannot verify this one. Check it yourself."
    if resume is None:
        return "needs_review", "A file is attached, but your resume could not be read to compare it with. Check it yourself."
    if state.file_count > 1:
        return "needs_review", "More than one file is attached to this resume field. Check it yourself."
    if locator.evaluate(FILE_VERIFY_JS, {"name": resume.name, "size": resume.size}) == "equal":
        return "verified", "The page holds your resume in this field (its name and size match)."
    return "mismatch", "A file other than your resume is attached to this resume field."


def _check_field(
    pairs: list[tuple[Any, Any]], live: _Live, target: ValidationTarget, resume: ExpectedResume | None, context: ValidationContext
) -> Outcome:
    field_ = live.field
    if field_.type != target.field.type:
        return "unsupported", "This field is not the same kind of field as when it was inspected."
    frame = pairs[live.frame_index][0]
    if field_.type == "radio":
        return _check_radio(target, live, frame, context)
    if field_.type == "checkbox" and field_.multiple:
        return "unsupported", "This is a group of checkboxes, which this app cannot check. Check it yourself."
    selector = _selector(field_)
    if selector is None:
        return "unsupported", "The field has no id or name, so it could not be identified safely."
    locator = frame.locator(selector)
    count = locator.count()
    if count != 1:
        return "unsupported", (
            "More than one element on the page matches this field, so it could not be identified."
            if count > 1
            else "The field could not be found on the page again."
        )
    if field_.type == "select":
        return _check_select(target, field_, locator, context)
    if field_.type == "file":
        return _check_file(target, field_, locator, resume, context)
    if field_.type == "checkbox":
        return _check_checkbox(target, field_, locator, context)
    return _check_typed(target, field_, locator, context)


# ----------------------------------------------------------------------------- the report


def _report(
    fields: list[FieldValidation], page_errors: int, context: ValidationContext, job_id: int | None
) -> ReadinessReport:
    counts = ReadinessCounts(**{status: sum(1 for f in fields if f.status == status) for status in ReadinessCounts.model_fields})
    problems = counts.missing + counts.mismatch + counts.invalid
    unresolved = sum(1 for f in fields if f.required and f.status == "unsupported")
    required_unverified = sum(1 for f in fields if f.required and f.status != "verified")
    notes = [STEP_NOTE, *context.notes]
    if counts.unsupported:
        notes.append(LIMITS_NOTE)
    if problems or page_errors or unresolved:
        parts = []
        if problems:
            parts.append(f"{problems} field(s) are missing, different from the approved answer, or invalid")
        if unresolved:
            parts.append(f"{unresolved} required field(s) could not be checked by this app")
        if page_errors:
            parts.append(f"the page is showing {page_errors} error message(s)")
        status: ReadinessStatus = "needs_attention"
        message = "Needs attention: " + "; ".join(parts) + ". Fix them in the browser, then run the validation again."
    else:
        status = "ready_for_review"
        message = READY_MESSAGE
        if counts.needs_review:
            notes.append(f"{counts.needs_review} populated field(s) could not be verified against an approved answer: check them yourself.")
    return ReadinessReport(
        job_id=job_id,
        status=status,
        message=message,
        reinspection_required=False,
        validated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        step_index=context.step_index,
        step_label=context.step_label,
        counts=counts,
        fields=fields,
        page_errors=page_errors,
        required_unverified=required_unverified,
        notes=notes,
    )


def validate_page(
    page: Any,
    *,
    requested_url: str,
    inspected_page_url: str,
    targets: list[ValidationTarget],
    expected_keys: set[str],
    resume: ExpectedResume | None,
    context: ValidationContext,
    job_id: int | None = None,
    form_check: Callable[[ApplicationInspection], None] | None = None,
) -> ReadinessReport:
    """Read ``page``, a tab this program opened and inspected, and report what is and is not in order. Changes nothing.

    A page that moved, a form that changed, or one that cannot be read is a ``cannot_validate`` report, not an error.
    ``BrowserClosedError`` is raised if the browser went away; the caller decides what to do about it.
    """

    def stop(code: str, message: str) -> ReadinessReport:
        return unavailable(code, message, job_id=job_id, context=context)

    try:
        _check_inspectable(page.url)
        if not same_page(page.url, inspected_page_url):
            return stop("page_moved", "The page has moved on since it was inspected. Inspect the application again.")
        pairs = collect_frame_pairs(page)
        located: list[tuple[FormField, int, Any]] = []
        inspection = build_inspection(
            [raw for _, raw in pairs], requested_url=requested_url, page_url=page.url, page_title=None,
            opened_new_tab=False, located=located,
        )  # fmt: skip
        if not inspection.fields:
            return stop("no_form", "No application form was found on the page (it may need you to sign in, or it may be the final review page). Check it yourself.")
        taken: set[str] = set()
        live = {field_key(f, taken): _Live(f, frame_index, raw) for f, frame_index, raw in located}
        if set(live) != expected_keys:
            added, removed = len(set(live) - expected_keys), len(expected_keys - set(live))
            return stop(
                "form_changed",
                f"The application form has changed since it was inspected ({added} field(s) added, {removed} removed or renamed). "
                "Inspect the application again and refresh the answers.",
            )
        if form_check is not None:
            try:
                form_check(inspection)
            except AutofillRefusedError as exc:
                return stop(getattr(exc, "code", "form_changed"), str(exc))

        results: list[FieldValidation] = []
        for target in targets:
            found = live.get(target.field_key)
            if found is None:
                continue
            try:
                status, explanation = _check_field(pairs, found, target, resume, context)
            except Exception as exc:
                if is_browser_closed_error(exc):
                    raise
                status, explanation = "unsupported", "The field changed or went away while it was being read."
            results.append(
                FieldValidation(
                    field_key=target.field_key, label=found.field.label, field_type=found.field.type,
                    required=found.field.required, status=status, explanation=explanation,
                )  # fmt: skip
            )

        page_errors = 0
        for frame, _ in pairs:
            try:
                page_errors += int(frame.evaluate(PAGE_ERRORS_JS).get("count", 0))
            except Exception as exc:
                if is_browser_closed_error(exc):
                    raise
        if not same_page(page.url, inspected_page_url):  # the page moved while it was being read
            return stop("page_moved", "The page changed while it was being read. Inspect the application again.")
        return _report(results, page_errors, context, job_id)
    except BrowserError:
        raise
    except Exception as exc:
        if is_browser_closed_error(exc):
            raise BrowserClosedError("The browser window was closed.") from exc
        first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        raise InspectionError(f"The page could not be read for validation: {first}") from exc
