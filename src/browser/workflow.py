"""Multi-step application workflow: which step an application is on, and when it is safe to move on.

This module is pure: it never touches a browser. It keeps, in memory only, one ``ApplicationWorkflow``
per job application (keyed by the application's address, held for one app-owned browser tab), and
decides from what the read-only inspection reported:

* which step the tab is on, identified by a fingerprint of the form's fields (``form_fingerprint``),
  never by the page title or address alone;
* whether that step was inspected, filled and given the resume, and which steps came before it;
* whether the page is a likely final review page (several signals, never one button label);
* whether there is exactly one *verified* next-step control, and whether moving on is allowed.

Nothing here submits anything, and nothing here can: the only browser action the workflow ever leads to
is one click on a verified next-step control (``src.browser.navigation``), after the user confirmed. A
final submit control is only ever *counted* as evidence that a page is the end of the application.

State is invalidated rather than trusted: a different tab, a closed tab or browser, a page that moved
without this app doing it, an old inspection, a form that was replaced, a CAPTCHA, an unexpected redirect
to another website, or a step that repeats all stop the workflow until the user inspects again.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, field_validator

from src.application_answers import field_key, form_fingerprint
from src.browser.autofill import AutofillRefusedError, AutofillResult, _words, same_page
from src.browser.inspection import ApplicationInspection, _adapter_for_url, _text
from src.browser.upload import UploadResult
from src.models import StrictModel

# ----------------------------------------------------------------------------- limits

#: An application with more steps than this is not a normal one: stop and let the user take over.
MAX_STEPS = 25
#: Pressing Next on one step this many times without leaving it is a loop.
MAX_ADVANCE_ATTEMPTS = 2
#: Arriving back on a step that was already visited more than this many times is a loop.
MAX_REVISITS = 2
#: Two readings of a step whose fields overlap at least this much are the same step with changed fields.
SAME_STEP_OVERLAP = 0.5

StepState = Literal["current", "completed", "skipped", "final_review"]
WorkflowStatusCode = Literal["not_started", "in_progress", "inspect_needed", "awaiting_review", "manual_intervention"]
ReasonCode = Literal[
    "not_inspected",
    "stale",
    "tab_closed",
    "browser_closed",
    "tab_changed",
    "page_moved",
    "after_navigation",
    "captcha",
    "sign_in",
    "external_redirect",
    "no_form",
    "loop",
    "repeated_step",
    "max_steps",
    "no_next_control",
    "ambiguous_next_control",
    "no_progress",
    "unexpected_popup",
    "click_failed",
]
NextStatus = Literal["verified", "missing", "ambiguous", "disabled", "unverified", "captcha", "unknown"]
ResumeStatus = Literal["none", "uploaded", "unconfirmed", "already_attached"]

#: Problems with the page itself: while one is present nothing is filled or uploaded either.
PAGE_HAZARDS: frozenset[str] = frozenset({"captcha", "sign_in", "external_redirect", "no_form", "unexpected_popup"})


class WorkflowRefusedError(AutofillRefusedError):
    """The workflow will not take this action (it is not safe, or not confirmed). Nothing was done (HTTP 409)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# ----------------------------------------------------------------------------- facts from the page


class RawControl(BaseModel):
    """What the page script reports about one button-like control. Anything else is ignored."""

    model_config = ConfigDict(extra="ignore")
    #: Position among the page's standard buttons (``button``, ``input type=button|submit``), or -1 for
    #: anything else (a link, a ``role=button`` element), which is only ever counted, never clicked.
    index: int = -1
    tag: str = ""
    type: str = ""
    text: str = ""
    aria_label: str = ""
    name: str = ""
    id: str = ""
    #: Which ``<form>`` the control belongs to (its position among the page's forms), or -1.
    form: int = -1
    #: True when the form the control belongs to is not the form it sits in (the ``form=`` attribute).
    foreign_form: bool = False
    #: True when the control sits inside the application's own form (the same scope the inspection reads).
    in_scope: bool = False
    visible: bool = False
    disabled: bool = False
    #: ``formaction`` / ``formtarget``: the control would send the form somewhere of its own.
    formaction: bool = False
    formtarget: bool = False
    #: The control opens a menu or dialog (``aria-haspopup``).
    popup: bool = False

    @field_validator("tag", "type", "name", "id", mode="before")
    @classmethod
    def _short(cls, value: Any) -> str:
        return _text(value, 100).lower() if value is not None else ""

    @field_validator("text", "aria_label", mode="before")
    @classmethod
    def _long(cls, value: Any) -> str:
        return _text(value, 200)


class RawStepFrame(BaseModel):
    """The page-level facts of one frame, for judging whether it is a step, a review page or a challenge."""

    model_config = ConfigDict(extra="ignore")
    frame_url: str = ""
    title: str = ""
    headings: list[str] = []
    controls: list[RawControl] = []
    #: The forms (positions among the page's forms) that hold the application's fields.
    field_forms: list[int] = []
    #: Containers that call themselves a review, summary or confirmation.
    review_sections: int = 0
    #: Label/value rows (``dt``/``th``) in a summary-like container.
    summary_rows: int = 0
    #: Step indicators (progress bars, ``aria-current="step"``, steppers).
    step_markers: int = 0
    #: The text of the indicator that marks the current step, when the page has one.
    step_label: str = ""
    #: A visible CAPTCHA or bot-challenge widget.
    captcha: bool = False
    #: A visible password field (a sign-in page).
    password: bool = False
    #: How many standard buttons the frame holds (the click re-checks this before using a position).
    button_count: int = 0
    truncated: bool = False

    @field_validator("title", "step_label", mode="before")
    @classmethod
    def _title(cls, value: Any) -> str:
        return _text(value, 200)

    @field_validator("headings", mode="before")
    @classmethod
    def _headings(cls, value: Any) -> list[str]:
        return [_text(item, 200) for item in (value or [])][:20]


# ----------------------------------------------------------------------------- reading the controls

#: The only labels a next-step control may have (after dropping case and punctuation). Exact matches only.
NEXT_LABELS: frozenset[str] = frozenset(
    {
        "next",
        "next step",
        "next page",
        "continue",
        "save and continue",
        "save continue",
        "save and next",
        "save next",
        "continue to next step",
        "continue to the next step",
        "go to next step",
        "proceed",
        "proceed to next step",
    }
)
#: Words that make a control a final one (it ends the application, or may). Never clicked, only counted.
_FINAL_WORD = re.compile(
    r"\b(submit\w*|apply\w*|finish\w*|finali[sz]e\w*|complete\w*|send\w*|confirm\w*|done|publish\w*|register\w*|"
    r"pay\w*|purchase\w*|order|checkout)\b"
)
_FINAL_ATTRIBUTE = re.compile(r"\b(submit|apply|finish|finalize|finalise|complete|confirm)\b")
_REVIEW_HEADING = re.compile(
    r"^(review|confirmation|final review)$|"
    r"\b(review (and )?submit|review (your|my|the) (application|answers|responses|information|details|submission)|"
    r"application (summary|review)|ready to submit|before you submit|final (step|review)|"
    r"confirm (your )?(application|submission|details|answers)|summary of (your )?(application|answers|responses))\b"
)
_INTERSTITIAL_TITLE = re.compile(
    r"^(just a moment|attention required|verify you are human|are you a robot|security check|checking your browser|"
    r"one more step|access denied)"
)


def control_role(control: RawControl) -> Literal["next", "final", "other"]:
    """What a control is for: ``final`` (anything that looks like submitting), ``next``, or ``other``.

    ``final`` wins over everything: it is judged from the visible text, the accessible name and the
    control's own id/name, so a button that *says* Next but is called ``submit`` is still final. A control
    is ``next`` only when its visible text and accessible name agree and are one of ``NEXT_LABELS``.
    """
    words = [w for w in (_words(control.text), _words(control.aria_label)) if w]
    if any(_FINAL_WORD.search(w) for w in words):
        return "final"
    if _FINAL_ATTRIBUTE.search(re.sub(r"[_\-\[\].]+", " ", f"{control.id} {control.name}").lower()):
        return "final"
    visible, accessible = _words(control.text), _words(control.aria_label)
    if visible and accessible and visible != accessible:
        return "other"  # what the control says and what it is called disagree: do not guess
    return "next" if (visible or accessible) in NEXT_LABELS else "other"


def control_label(control: RawControl) -> str:
    return control.text or control.aria_label


def next_problem(control: RawControl, *, field_forms: set[int], step_markers: int) -> str | None:
    """Why a control that says Next still may not be used as the next-step control, or None if it may."""
    if control.index < 0 or control.tag not in ("button", "input"):
        return "it is not a standard button"
    if control.type not in ("button", "submit"):
        return "it is not a plain or form button"
    if not control.visible:
        return "it is hidden"
    if control.disabled:
        return "disabled"
    if control.formaction or control.formtarget:
        return "it would send the form somewhere of its own"
    if control.popup:
        return "it opens a menu or dialog"
    if not control.in_scope or control.foreign_form or control.form < 0 or control.form not in field_forms:
        return "it is not part of the application form"
    if control.type == "submit" and step_markers == 0:
        return "it submits the form and the page shows no sign of being a multi-step form"
    return None


@dataclass(frozen=True)
class PageAssessment:
    """What the read-only page facts say about the page: its hazards, whether it ends the application,
    and whether there is one verified next-step control."""

    available: bool = True
    captcha: bool = False
    #: A CAPTCHA or challenge that *is* the page (no application form, or a known interstitial).
    challenge_page: bool = False
    sign_in: bool = False
    final_review: FinalReview | None = None
    next_status: NextStatus = "missing"
    next_reason: str | None = None
    #: The verified control: its frame (position in the facts) and the control itself.
    next_frame: int = -1
    next_control: RawControl | None = None
    step_label: str = ""
    final_controls: int = 0
    step_markers: int = 0
    #: A frame of the page is hosted by a recognised application system (so the page may be an embedded form).
    ats_frame: bool = False
    notes: tuple[str, ...] = ()


UNAVAILABLE = PageAssessment(
    available=False,
    next_status="unknown",
    next_reason="The page's buttons could not be read, so no next-step control can be verified.",
)


def assess_page(frames: list[RawStepFrame], inspection: ApplicationInspection) -> PageAssessment:
    """Judge a page from its facts. Pure and conservative: every doubt resolves to "do not move on"."""
    has_fields = bool(inspection.fields)
    captcha = any(f.captcha for f in frames)
    sign_in = any(f.password for f in frames)
    interstitial = bool(frames) and bool(_INTERSTITIAL_TITLE.search(_words(frames[0].title)))  # the main frame's title
    challenge_page = (captcha and (not has_fields or interstitial)) or (interstitial and not has_fields)

    candidates: list[tuple[int, RawControl]] = []
    disabled: list[RawControl] = []
    unverified: list[str] = []
    finals = 0
    for frame_index, frame in enumerate(frames):
        forms = set(frame.field_forms)
        for control in frame.controls:
            if not control.visible:
                continue
            role = control_role(control)
            if role == "final":
                finals += control.in_scope  # a link elsewhere on the page ("Apply now") is not the form's own button
            elif role == "next":
                problem = next_problem(control, field_forms=forms, step_markers=frame.step_markers)
                if problem is None:
                    candidates.append((frame_index, control))
                elif problem == "disabled":
                    disabled.append(control)
                else:
                    unverified.append(problem)

    next_status: NextStatus
    next_reason: str | None = None
    chosen: tuple[int, RawControl] | None = None
    if captcha:
        next_status, next_reason = "captcha", "This step contains a CAPTCHA or bot check. Complete it yourself, in the browser."
    elif len(candidates) > 1:
        next_status, next_reason = "ambiguous", f"{len(candidates)} different controls could be the Next button."
    elif len(candidates) == 1 and finals:
        next_status, next_reason = "ambiguous", "The page has both a Next button and a submit-style button."
    elif len(candidates) == 1:
        next_status, chosen = "verified", candidates[0]
    elif disabled:
        next_status = "disabled"
        next_reason = "The Next button is disabled (a required field may be missing)."
    elif unverified:
        next_status = "unverified"
        next_reason = f"A button that says Next was found, but it cannot be used safely: {unverified[0]}."
    else:
        next_status = "missing"
        next_reason = "No Next or Continue button was found on this step."

    review: list[str] = []
    if any(_REVIEW_HEADING.search(_words(h)) for f in frames for h in f.headings):
        review.append("a heading calls the page a review, summary or confirmation")
    if sum(f.review_sections for f in frames) > 0:
        review.append("the page has a review or summary section")
    if sum(f.summary_rows for f in frames) >= 3:
        review.append("the page lists a summary of answers")
    signals = list(review)
    if finals:
        signals.append("a final submit-style button is present (this app never clicks it)")
    if not has_fields and finals:
        signals.append("the page has no fields left to fill")
    likely = (finals > 0 and (bool(review) or not has_fields)) or len(review) >= 2
    possible = not likely and len(review) == 1
    final_review = None
    if likely or possible:
        final_review = FinalReview(confidence="likely" if likely else "possible", signals=signals)

    markers = max((f.step_markers for f in frames), default=0)
    label = next((f.step_label for f in frames if f.step_label), "") or next(
        (h for f in frames for h in f.headings if h), ""
    )
    notes: list[str] = []
    if finals and not review and has_fields and next_status != "ambiguous":
        notes.append("This page has a submit-style button and no Next button, so it may be the last page.")
    return PageAssessment(
        captcha=captcha,
        challenge_page=challenge_page,
        sign_in=sign_in,
        final_review=final_review,
        next_status=next_status,
        next_reason=next_reason,
        next_frame=chosen[0] if chosen else -1,
        next_control=chosen[1] if chosen else None,
        step_label=label,
        final_controls=finals,
        step_markers=markers,
        ats_frame=any(_adapter_for_url(f.frame_url) is not None for f in frames),
        notes=tuple(notes),
    )


# ----------------------------------------------------------------------------- hosts


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


_SECOND_LEVEL = frozenset({"co", "com", "org", "net", "gov", "ac", "edu"})


_IP_ADDRESS = re.compile(r"^(\d{1,3}(\.\d{1,3}){3}|[0-9a-f:]*:[0-9a-f:]*)$")


def _site(host: str) -> str:
    """The registrable part of a host (``careers.example.com`` -> ``example.com``), roughly. An IP address is its own site."""
    if _IP_ADDRESS.match(host):
        return host
    labels = host.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def hosts_related(first: str, second: str) -> bool:
    """True when two web addresses are on the same website (same host, or the same registrable domain)."""
    a, b = _host(first), _host(second)
    if not a or not b:
        return False
    return a == b or _site(a) == _site(b)


# ----------------------------------------------------------------------------- response models


class WorkflowStep(StrictModel):
    index: int
    fingerprint: str
    label: str
    page_url: str
    state: StepState
    field_count: int
    required_count: int
    answers_filled: int
    answers_skipped: int
    resume: ResumeStatus
    #: Required fields on this step that this app did not fill (the user may have filled them).
    required_unfilled: int
    #: Where the step was entered from: the start, a confirmed advance, or a change made outside this app.
    entered: Literal["start", "app", "manual"]
    attention: list[str]


class FinalReview(StrictModel):
    #: ``likely`` (a final submit-style control plus a review signal) or ``possible`` (a single review signal).
    confidence: Literal["likely", "possible"]
    #: The evidence, in words.
    signals: list[str]


class NextControlInfo(StrictModel):
    status: NextStatus
    #: The visible text of the verified control (``Next``), when there is one.
    label: str | None = None
    reason: str | None = None


class WorkflowStatus(StrictModel):
    """Where an application is, for the dashboard. Never contains an answer."""

    job_id: int | None = None
    application_url: str
    status: WorkflowStatusCode
    reason: ReasonCode | None = None
    message: str
    #: The address the application tab showed when it was last inspected.
    current_url: str | None = None
    current_step: WorkflowStep | None = None
    steps: list[WorkflowStep] = []
    #: True when the current step has a fresh inspection of the page that is still showing.
    current_inspected: bool = False
    inspected_at: str | None = None
    final_review: FinalReview | None = None
    next_control: NextControlInfo | None = None
    can_advance: bool = False
    advance_blockers: list[str] = []
    #: Approved answers / resume uploads of this step that no fill or upload has dealt with yet.
    pending_answers: list[str] = []
    pending_uploads: list[str] = []
    #: True once the resume was attached anywhere in this application.
    resume_uploaded: bool = False
    notes: list[str] = []
    #: Always false: this app never submits an application. Not a state that can be reached.
    submitted: Literal[False] = False
    submission_supported: Literal[False] = False
    #: Always true: the user reviews and submits the application themselves.
    manual_review_required: Literal[True] = True


# ----------------------------------------------------------------------------- the workflow


@dataclass
class _Step:
    index: int
    fingerprint: str
    keys: frozenset[str]
    required_keys: frozenset[str]
    label: str
    page_url: str
    entered: Literal["start", "app", "manual"]
    state: StepState = "current"
    #: Answers a fill run dealt with (filled, or skipped with a reason), by field key.
    handled: set[str] = field(default_factory=set)
    filled: set[str] = field(default_factory=set)
    fill_runs: int = 0
    #: Resume uploads dealt with on this step: field key -> ``uploaded`` / ``unconfirmed`` / ``already_attached``.
    uploads: dict[str, str] = field(default_factory=dict)
    attention: list[str] = field(default_factory=list)
    advance_attempts: int = 0
    visits: int = 1

    def forget_work(self) -> None:
        """Nothing that was entered here is assumed to still be there (the page may have been reset)."""
        self.handled.clear()
        self.filled.clear()
        self.uploads.clear()
        self.fill_runs = 0
        self.advance_attempts = 0


class ApplicationWorkflow:
    """The state of one job application in one app-owned tab. Lives in the browser worker thread's memory."""

    def __init__(self, application_url: str, tab: Any, *, job_id: int | None = None) -> None:
        self.application_url = application_url
        #: The tab this workflow belongs to. A different tab is a different workflow.
        self.tab = tab
        self.job_id = job_id
        self.steps: list[_Step] = []
        self.current: _Step | None = None
        self.status: WorkflowStatusCode = "inspect_needed"
        self.reason: ReasonCode | None = "not_inspected"
        self.message = "The application has not been inspected yet."
        #: True while the current step has a fresh inspection of the page that is still showing.
        self.valid = False
        self.inspected_page_url: str | None = None
        self.inspected_wall: str | None = None
        self.inspected_clock: float | None = None
        self.assessment: PageAssessment = UNAVAILABLE
        self.final_review: FinalReview | None = None
        #: The resume, once attached anywhere in this application: field key -> status.
        self.resume_uploads: dict[str, str] = {}
        self.advances = 0
        self.notes: list[str] = []
        self._allowed_hosts: set[str] = {application_url}
        self._leaving: StepState | None = None

    # ------------------------------------------------------------- reading the state

    @property
    def resume_uploaded(self) -> bool:
        return bool(self.resume_uploads)

    @property
    def fingerprint(self) -> str | None:
        return self.current.fingerprint if self.current else None

    def _pending_answers(self, approved: Mapping[str, str]) -> list[str]:
        step = self.current
        if step is None:
            return []
        return [label for key, label in approved.items() if key in step.keys and key not in step.handled]

    def _pending_uploads(self, uploads: Mapping[str, str]) -> list[str]:
        step = self.current
        if step is None or self.resume_uploaded:
            return []  # a resume that was already attached is never a pending upload
        return [label for key, label in uploads.items() if key in step.keys and key not in step.uploads]

    def advance_blockers(self) -> list[str]:
        """Everything that, right now, prevents moving to the next step (not counting the user's confirmation)."""
        if self.current is None or not self.valid:
            return ["Inspect the current step first."]
        if self.status == "awaiting_review":
            return ["This looks like the final review page. The application has NOT been submitted, and this app never submits it."]
        if self.status == "manual_intervention":
            return [self.message]
        if self.status != "in_progress":
            return [self.message]
        control = self.assessment.next_control
        if self.assessment.next_status != "verified" or control is None:
            return [self.assessment.next_reason or "The next step could not be identified."]
        if self.current.advance_attempts >= MAX_ADVANCE_ATTEMPTS:
            return ["Next was pressed on this step more than once without moving on. Advance in the browser yourself."]
        if self.advances >= MAX_STEPS:
            return ["This application has more steps than this app will move through on its own."]
        return []

    # ------------------------------------------------------------- observing the page

    def observe(
        self,
        inspection: ApplicationInspection,
        assessment: PageAssessment,
        *,
        now: float,
        advanced_from: str | None = None,
    ) -> None:
        """Record a fresh inspection of the tab. ``advanced_from`` is the fingerprint of the step this app
        just left by clicking its Next button (None for an ordinary inspection)."""
        leaving, self._leaving = self._leaving, None
        self.assessment = assessment
        self.final_review = assessment.final_review
        self.notes = list(assessment.notes)
        self.inspected_page_url = inspection.page_url
        self.inspected_clock = now
        self.inspected_wall = datetime.now(UTC).isoformat(timespec="seconds")
        self.valid = True
        self.status, self.reason = "in_progress", None  # only what is found now can stop the workflow
        if not assessment.available:
            self.notes.append(assessment.next_reason or "")

        if not self._host_allowed(inspection):
            self.valid = False
            self._block(
                "external_redirect",
                f"The application tab is now on {_host(inspection.page_url) or 'another website'}, which is not the website "
                "this application is on. Nothing will be read or filled there. Go back to the application in the browser, "
                "then inspect again.",
            )
            return
        if assessment.challenge_page:
            self._block(
                "captcha",
                "The page is showing a CAPTCHA or bot check. This app does not handle those: complete it yourself in the "
                "browser, then inspect again.",
            )
            return
        if assessment.sign_in:
            self._block(
                "sign_in",
                "The page has a password field, so it looks like a sign-in page. Sign in yourself in the browser, then inspect again.",
            )
            return

        if inspection.fields or assessment.final_review is not None:
            self._place(inspection, advanced_from, leaving)  # a review page with nothing left to fill is a step too
            if self.status == "manual_intervention":
                return  # the step bookkeeping found a loop
        if not inspection.fields and assessment.final_review is None:
            self._block(
                "no_form",
                "No application form was found on this page. It may need you to sign in, or it may have finished loading "
                "late. Check the browser window, then inspect again. If you submitted the application yourself, that "
                "happened outside this app.",
            )
            return
        if assessment.final_review is not None:
            if self.current is not None:
                self.current.state = "final_review"
            likely = assessment.final_review.confidence == "likely"
            self.status, self.reason = "awaiting_review", None
            self.message = (
                "This looks like the final review page. The application has NOT been submitted. Review it in the browser; "
                "submitting is up to you."
                if likely
                else "This may be the final review page, so the app stopped here. The application has NOT been submitted. "
                "Check the page in the browser."
            )
            return
        step = self.current
        if step is not None and step.state == "final_review":
            step.state = "current"  # the page no longer looks like the end of the application
        position = f"Step {step.index}" if step else "This step"
        self.message = f"{position} is inspected. Fill it in, then move on when you are ready."

    def _host_allowed(self, inspection: ApplicationInspection) -> bool:
        page = inspection.page_url
        if any(hosts_related(page, allowed) for allowed in self._allowed_hosts):
            return True
        adapter = _adapter_for_url(page)
        if adapter is not None and any(adapter.matches_url(allowed) for allowed in self._allowed_hosts):
            self._allowed_hosts.add(page)
            return True
        if not self.steps and (adapter is not None or self.assessment.ats_frame):
            # the job link redirected to a recognised application system (or to a page that embeds one)
            self._allowed_hosts.add(page)
            return True
        return False

    def _place(self, inspection: ApplicationInspection, advanced_from: str | None, leaving: StepState | None) -> None:
        taken: set[str] = set()
        keyed = [(field_key(f, taken), f) for f in inspection.fields]
        keys = frozenset(key for key, _ in keyed)
        required = frozenset(key for key, f in keyed if f.required)
        fingerprint = form_fingerprint(inspection.fields)
        page_url = inspection.page_url
        label = self.assessment.step_label or inspection.page_title or "Application step"
        step = self.current

        if step is None:
            self._enter(fingerprint, keys, required, label, page_url, "start")
            return

        if advanced_from is not None:
            if fingerprint == step.fingerprint:
                step.advance_attempts += 1
                step.attention.append("The page stayed on this step after Next. A required field may be missing or the page may be showing an error.")
                if step.advance_attempts >= MAX_ADVANCE_ATTEMPTS:
                    self._block("loop", "Next was pressed on this step more than once without moving on. Fix the step in the browser, or advance yourself, then inspect again.")
                return
            seen = self._known(fingerprint)
            if seen is not None:
                self._revisit(seen, fingerprint, keys, required, label, page_url)
                self._block("repeated_step", "Moving on brought the application back to a step it had already been on. The app stopped to avoid a loop. Advance in the browser yourself, then inspect again.")
                return
            step.state = leaving or ("completed" if step.fill_runs or step.uploads else "skipped")
            self.advances += 1
            self._enter(fingerprint, keys, required, label, page_url, "app")
            return

        # an ordinary inspection
        if fingerprint == step.fingerprint:
            if not same_page(page_url, step.page_url):
                step.page_url = page_url
            step.label = label
            return
        overlap = len(keys & step.keys) / len(keys | step.keys) if (keys | step.keys) else 1.0
        if same_page(page_url, step.page_url) and overlap >= SAME_STEP_OVERLAP:
            # the same step, with questions added or removed (a dropdown revealed a follow-up question)
            step.fingerprint, step.keys, step.required_keys, step.label = fingerprint, keys, required, label
            step.handled &= keys
            step.filled &= keys
            step.uploads = {k: v for k, v in step.uploads.items() if k in keys}
            self.notes.append("The questions on this step changed since the last inspection. Prepare the answers again before filling.")
            return
        # The address or the whole form changed without this app doing it: nothing about the old step is trusted.
        seen = self._known(fingerprint)
        if seen is not None:
            self._revisit(seen, fingerprint, keys, required, label, page_url)
            if seen.visits > MAX_REVISITS:
                self._block("loop", "The application keeps coming back to the same step. The app stopped; advance in the browser yourself.")
            return
        step.state = "completed" if step.fill_runs or step.uploads else "skipped"
        self._enter(fingerprint, keys, required, label, page_url, "manual")
        self.notes.append("The page changed outside this app, so what was filled on the earlier step is not assumed to be there.")

    def _known(self, fingerprint: str) -> _Step | None:
        return next((s for s in self.steps if s.fingerprint == fingerprint), None)

    def _revisit(self, seen: _Step, fingerprint: str, keys: frozenset[str], required: frozenset[str], label: str, page_url: str) -> None:
        if self.current is not None and self.current is not seen and self.current.state == "current":
            self.current.state = "completed" if self.current.fill_runs or self.current.uploads else "skipped"
        seen.visits += 1
        seen.keys, seen.required_keys, seen.page_url, seen.label = keys, required, page_url, label
        seen.state = "current"
        seen.forget_work()
        self.current = seen

    def _enter(self, fingerprint: str, keys: frozenset[str], required: frozenset[str], label: str, page_url: str, entered: Literal["start", "app", "manual"]) -> None:
        step = _Step(len(self.steps) + 1, fingerprint, keys, required, label, page_url, entered)
        self.steps.append(step)
        self.current = step
        if len(self.steps) > MAX_STEPS:
            self._block("max_steps", f"This application has more than {MAX_STEPS} steps, which is not normal. The app stopped; continue in the browser yourself.")

    def _block(self, reason: ReasonCode, message: str) -> None:
        self.status, self.reason, self.message = "manual_intervention", reason, message
        if self.current is not None and message not in self.current.attention:
            self.current.attention.append(message)

    # ------------------------------------------------------------- invalidation

    def invalidate(self, reason: ReasonCode, message: str) -> None:
        """The inspection can no longer be trusted: nothing is filled, uploaded or advanced until the user inspects again."""
        self.valid = False
        self.status, self.reason, self.message = "inspect_needed", reason, message
        self.final_review = None

    def begin_transition(self, leaving: StepState) -> None:
        """The app is about to click Next: the page will change, so the current inspection stops being valid."""
        self.valid = False
        self._leaving = leaving
        self.status, self.reason = "inspect_needed", "after_navigation"
        self.message = "Moving to the next step. The new page has to be inspected before anything is filled."

    def stop_for_manual(self, reason: ReasonCode, message: str) -> None:
        """Stop and ask the user to take over (the next step could not be identified, or something unexpected happened)."""
        self._block(reason, message)

    def url_related(self, url: str) -> bool:
        """True when ``url`` is on the website this application is on (so reading it is not reading a stranger's page)."""
        return any(hosts_related(url, allowed) for allowed in self._allowed_hosts)

    def failed_transition(self, reason: ReasonCode, message: str) -> None:
        """A click did not lead to a readable new page."""
        self._leaving = None
        self.valid = False
        self._block(reason, message)

    # ------------------------------------------------------------- what the user did here

    def require_actions_allowed(self, did_not: str) -> None:
        """Raise unless filling or uploading on the current page is allowed right now."""
        if self.status == "manual_intervention" and self.reason in PAGE_HAZARDS:
            raise WorkflowRefusedError(self.reason, f"{self.message} Nothing was {did_not}.")
        if self.current is None or not self.valid:
            raise WorkflowRefusedError("inspect_needed", f"The page has not been inspected since it changed, so nothing was {did_not}. Inspect the application again.")
        if self.status == "inspect_needed":
            raise WorkflowRefusedError("inspect_needed", f"{self.message} Nothing was {did_not}.")

    def record_autofill(self, result: AutofillResult) -> None:
        step = self.current
        if step is None:
            return
        step.fill_runs += 1
        for item in result.fields:
            step.handled.add(item.field_key)
            if item.status == "filled":
                step.filled.add(item.field_key)
        problems = sum(
            1
            for item in result.fields
            if item.status == "skipped" and item.code not in ("existing_value", "existing_selection", "blank_answer")
        )
        note = f"{problems} approved answer(s) were not filled. Check them in the browser."
        step.attention = [a for a in step.attention if not a.endswith("approved answer(s) were not filled. Check them in the browser.")]
        if problems:
            step.attention.append(note)

    def check_resume_upload(self, field_key: str, replace_existing: bool) -> None:
        """Never attach the resume a second time in one application unless the user explicitly confirmed replacing it.

        The one exception is the same field, on the visit where the page confirmed it holds the file: the upload's
        own check of the live field then answers "already attached" without touching it.
        """
        if replace_existing or not self.resume_uploaded:
            return
        step = self.current
        if step is not None and step.uploads.get(field_key) == "uploaded":
            return
        raise WorkflowRefusedError(
            "resume_already_uploaded",
            "The resume was already attached in this application, so it was not uploaded again. "
            "If you really want to attach it again, confirm that you are replacing it.",
        )

    def record_upload(self, result: UploadResult) -> None:
        step = self.current
        if step is None:
            return
        if result.status in ("uploaded", "unconfirmed"):
            step.uploads[result.field_key] = result.status
            self.resume_uploads[result.field_key] = result.status
        elif result.code == "existing_attachment":
            step.uploads[result.field_key] = "already_attached"

    # ------------------------------------------------------------- the gate before moving on

    def check_ready(self, *, approved: Mapping[str, str], uploads: Mapping[str, str], skip: bool) -> StepState:
        """Raise ``WorkflowRefusedError`` unless the current step has been dealt with (or the user explicitly skipped
        what is left). Returns the state the step will have once it is left."""
        step = self.current
        assert step is not None
        pending = self._pending_answers(approved) + self._pending_uploads(uploads)
        if pending and not skip:
            raise WorkflowRefusedError(
                "unhandled",
                f"{len(pending)} approved answer(s) or upload(s) on this step have not been filled or uploaded yet "
                f"({', '.join(pending[:5])}{'…' if len(pending) > 5 else ''}). Fill them, or choose to skip them, before moving on.",
            )
        processed = bool(step.fill_runs or step.uploads)
        if not processed and not skip:
            raise WorkflowRefusedError(
                "not_processed",
                "Nothing has been filled or uploaded on this step. Fill it in first, or choose to move on without filling anything.",
            )
        return "completed" if processed and not pending else "skipped"

    # ------------------------------------------------------------- the dashboard's view

    def _step_view(self, step: _Step) -> WorkflowStep:
        unfilled = len(step.required_keys - (step.filled | set(step.uploads)))
        resume: ResumeStatus = "none"
        if step.uploads:
            resume = "uploaded" if "uploaded" in step.uploads.values() else (
                "unconfirmed" if "unconfirmed" in step.uploads.values() else "already_attached"
            )
        attention = list(step.attention)
        if unfilled:
            attention.append(f"{unfilled} required field(s) were not filled by this app (you may have filled them yourself).")
        return WorkflowStep(
            index=step.index,
            fingerprint=step.fingerprint,
            label=step.label,
            page_url=step.page_url,
            state=step.state,
            field_count=len(step.keys),
            required_count=len(step.required_keys),
            answers_filled=len(step.filled),
            answers_skipped=len(step.handled - step.filled),
            resume=resume,
            required_unfilled=unfilled,
            entered=step.entered,
            attention=attention,
        )

    def snapshot(
        self,
        *,
        approved: Mapping[str, str] | None = None,
        uploads: Mapping[str, str] | None = None,
        job_id: int | None = None,
    ) -> WorkflowStatus:
        blockers = self.advance_blockers()
        control = self.assessment.next_control
        next_info = None
        if self.current is not None and self.valid:
            next_info = NextControlInfo(
                status=self.assessment.next_status,
                label=control_label(control) if control else None,
                reason=self.assessment.next_reason,
            )
        return WorkflowStatus(
            job_id=job_id if job_id is not None else self.job_id,
            application_url=self.application_url,
            status=self.status,
            reason=self.reason,
            message=self.message,
            current_url=self.inspected_page_url,
            current_step=self._step_view(self.current) if self.current else None,
            steps=[self._step_view(s) for s in self.steps],
            current_inspected=self.valid,
            inspected_at=self.inspected_wall,
            final_review=self.final_review if self.status == "awaiting_review" else None,
            next_control=next_info,
            can_advance=not blockers,
            advance_blockers=blockers,
            pending_answers=self._pending_answers(approved or {}),
            pending_uploads=self._pending_uploads(uploads or {}),
            resume_uploaded=self.resume_uploaded,
            notes=[n for n in self.notes if n],
        )


def not_started(application_url: str, job_id: int | None = None) -> WorkflowStatus:
    """The status of an application that has no workflow yet (nothing was opened or inspected)."""
    return WorkflowStatus(
        job_id=job_id,
        application_url=application_url,
        status="not_started",
        message="Open the application and inspect it to start. Nothing has been filled, and nothing is ever submitted by this app.",
        advance_blockers=["Inspect the application first."],
    )
