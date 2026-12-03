"""Propose answers for application fields from the candidate profile, and the approval rules.

This module is pure: it never touches a browser, a file, or the network. It takes the
fields found by the read-only inspection (``src.browser.inspection``) and the candidate
profile, and decides for each field:

* ``profile``   - a *direct* match: the answer is copied (or trivially formatted) from
  ``config/profile.json``, and ``source_detail`` says which part of it.
* ``generated`` - an AI suggestion (``src.answer_generation``); only ever set on request.
* ``manual``    - the user typed an answer where nothing was suggested.
* ``none``      - unmatched: the answer is left blank and ``reason`` says why.

Nothing here approves anything. Every answer starts as ``pending`` (or ``excluded`` for
voluntary self-identification questions) and only becomes ``approved`` when the user asks
for exactly that, through ``apply_update``. Only approved answers are *eligible for
autofill* in a later milestone; nothing is filled in by this module or this milestone.

The mapper never invents anything: a value is proposed only when the profile states it, and
when the profile is missing or ambiguous the answer is left blank with an explanation.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from pydantic import computed_field, model_validator

from src.browser.inspection import ApplicationInspection, FormField
from src.models import ApprovedAnswer, CandidateProfile, Education, Employment, StrictModel

AnswerSource = Literal["profile", "generated", "manual", "none"]
AnswerStatus = Literal["pending", "approved", "rejected", "excluded"]

MAX_ANSWER = 5000


class AnswerNotFoundError(Exception):
    """The answer does not exist for this job."""


class AnswerRuleError(Exception):
    """The requested change is not allowed in the answer's current state (HTTP 409)."""


class AnswerValidationError(ValueError):
    """The answer text is not acceptable for this field (HTTP 422)."""


# ----------------------------------------------------------------------------- models


class ApplicationAnswer(StrictModel):
    """One application field with its proposed answer and approval state."""

    id: int
    job_id: int
    #: Stable identity of the field across re-inspections (its id/name and label).
    field_key: str
    #: The field as the inspection reported it (label, type, choices...).
    field: FormField
    #: The current answer text; empty when there is none.
    answer: str
    #: What the system suggested (empty if nothing), so an edit can be undone.
    proposed_answer: str
    source: AnswerSource
    #: Where a ``profile`` answer came from, e.g. ``personal.email``.
    source_detail: str | None
    #: Why the answer is blank, or something to double-check about it.
    reason: str | None
    status: AnswerStatus
    #: True when the user changed the suggested text.
    edited: bool
    #: Voluntary self-identification (equal opportunity / demographic) question.
    eeo: bool
    #: Legal or work-authorization question: only answered from an exact approved answer.
    sensitive: bool
    #: False when the field was not on the form the last time it was inspected.
    on_form: bool
    created_at: str
    updated_at: str
    approved_at: str | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def eligible_for_autofill(self) -> bool:
        """True only for an answer the user approved. A future autofill step may use only these."""
        return (
            self.status == "approved"
            and bool(self.answer.strip())
            and self.on_form
            and self.field.type != "file"
        )


class ApplicationReview(StrictModel):
    job_id: int
    answers: list[ApplicationAnswer]


class PrepareAnswersRequest(StrictModel):
    """The inspection result (from ``POST /api/jobs/{id}/inspect-application``) to prepare answers for."""

    inspection: ApplicationInspection


class AnswerUpdate(StrictModel):
    """A user's edit and/or decision for one answer. At least one field is required."""

    #: New answer text. Editing an approved answer revokes its approval.
    answer: str | None = None
    #: ``approved`` approves the (new) text, ``rejected`` rejects it, ``pending`` revokes an
    #: approval or rejection, ``excluded`` (self-identification questions only) puts the
    #: question aside; ``pending`` includes an excluded one again.
    status: AnswerStatus | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> AnswerUpdate:
        if self.answer is None and self.status is None:
            raise ValueError("Provide an answer, a status, or both.")
        if self.answer is not None and len(self.answer) > MAX_ANSWER:
            raise ValueError(f"The answer is too long (at most {MAX_ANSWER} characters).")
        return self


class GeneratedAnswer(StrictModel):
    """What the AI returns for one question (see ``src.answer_generation``)."""

    #: False when the profile does not contain what is needed to answer truthfully.
    can_answer: bool
    answer: str
    #: The profile facts the answer relies on, each quoted or paraphrased closely.
    facts_used: list[str]
    #: Why the question could not be answered, or what to double-check.
    reason: str


@dataclass(frozen=True)
class Proposal:
    answer: str = ""
    source: AnswerSource = "none"
    detail: str | None = None
    reason: str | None = None
    eeo: bool = False
    sensitive: bool = False


# ----------------------------------------------------------------------------- text helpers


def _norm(text: str | None) -> str:
    """Lower-case, punctuation-free, single-spaced text for comparing labels."""
    value = (text or "").casefold().replace("’", "").replace("'", "").replace("_", " ")
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", value)).strip()


def _keys(field: FormField) -> set[str]:
    """The page's own ids/names in a comparable form (``job_application[first_name]`` -> ``first_name``)."""
    keys: set[str] = set()
    for raw in (field.id, field.name):
        if not raw:
            continue
        inner = re.findall(r"\[([^\]]+)\]", raw)
        keys.add((inner[-1] if inner else raw.removesuffix("[]")).lower().replace("-", "_"))
    return keys


def field_key(field: FormField, taken: set[str]) -> str:
    """A stable key for a field: its id/name and label, made unique within one form."""
    base = f"{(field.name or field.id or '').strip().lower()}|{_norm(field.label)}"[:300]
    key, number = base, 1
    while key in taken:
        number += 1
        key = f"{base}#{number}"
    taken.add(key)
    return key


def form_fingerprint(fields: Sequence[FormField]) -> str:
    """A stable identity for the form on a page: its fields' keys and types, whatever their order.

    Deliberately not the page title or address, so a form that keeps its URL (a single-page app moving
    to its next step) still gets a new identity, and the same form reached by another address keeps its own.
    """
    taken: set[str] = set()
    parts = sorted(f"{field_key(field, taken)}|{field.type}" for field in fields)
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


# ----------------------------------------------------------------------------- classification

_EEO_LABEL = re.compile(
    r"\b(gender|race|racial|ethnic\w*|hispanic|latino|latina|latinx|veterans?|military status|disabilit\w*|"
    r"sexual orientation|transgender|lgbt\w*|pronouns?|protected class|self identif\w+|date of birth|"
    r"religio\w*|marital status)\b"
)
_SENSITIVE_LABEL = re.compile(
    r"\b(authori[sz]ed|authori[sz]ation|work permit|visas?|sponsor\w*|citizen\w*|right to work|"
    r"eligible to work|eligibility to work|legally|immigration|clearance|background checks?|criminal|"
    r"convict\w*|felony|felonies|export control\w*|itar|over 18|18 years|age of 18)\b"
)


def is_eeo_text(text: str) -> bool:
    """True when a label, choice or description reads like a voluntary self-identification (demographic) item."""
    return bool(_EEO_LABEL.search(_norm(text)))


def is_eeo(field: FormField) -> bool:
    return field.category == "eeo" or bool(_EEO_LABEL.search(_norm(f"{field.label} {field.description or ''}")))


def is_sensitive(field: FormField) -> bool:
    return bool(_SENSITIVE_LABEL.search(_norm(f"{field.label} {field.description or ''}")))


# ----------------------------------------------------------------------------- profile lookups


def _found(value: str, detail: str, note: str | None = None) -> Proposal:
    return Proposal(answer=value, source="profile", detail=detail, reason=note)


def _missing(what: str) -> Proposal:
    return Proposal(reason=f"Your profile has no {what}. Add it to your profile, or type an answer yourself.")


def _personal(attribute: str, what: str) -> Callable[[CandidateProfile], Proposal]:
    def resolve(profile: CandidateProfile) -> Proposal:
        value = (getattr(profile.personal, attribute) or "").strip()
        return _found(value, f"personal.{attribute}") if value else _missing(what)

    return resolve


def _name_part(which: Literal["first", "last"]) -> Callable[[CandidateProfile], Proposal]:
    def resolve(profile: CandidateProfile) -> Proposal:
        parts = (profile.personal.full_name or "").split()
        if not parts:
            return _missing("name")
        if len(parts) > 2:
            return Proposal(
                reason="Your full name has more than two parts, so it can't be split into first and last "
                "name reliably. Type it yourself."
            )
        if which == "first":
            return _found(parts[0], "personal.full_name (first word)")
        if len(parts) == 1:
            return Proposal(reason="Your profile name is a single word, so there is no last name to use.")
        return _found(parts[1], "personal.full_name (last word)")

    return resolve


def _latest_education(profile: CandidateProfile) -> tuple[Education | None, str | None]:
    if not profile.education:
        return None, None
    entry = max(profile.education, key=lambda e: (e.end_date or "9999", e.start_date or ""))
    note = None
    if len(profile.education) > 1:
        note = f"Used your most recent education entry ({entry.institution}); your profile has {len(profile.education)}."
    return entry, note


def _education_attribute(attribute: str, what: str) -> Callable[[CandidateProfile], Proposal]:
    def resolve(profile: CandidateProfile) -> Proposal:
        entry, note = _latest_education(profile)
        if entry is None:
            return _missing("education")
        value = (getattr(entry, attribute) or "").strip()
        return _found(value, f"education.{attribute}", note) if value else _missing(f"{what} for your education")

    return resolve


def _graduation(year_only: bool) -> Callable[[CandidateProfile], Proposal]:
    def resolve(profile: CandidateProfile) -> Proposal:
        entry, note = _latest_education(profile)
        if entry is None:
            return _missing("education")
        end = (entry.end_date or "").strip()
        if year_only:
            end = end[:4] if re.match(r"^\d{4}", end) else ""
        return _found(end, "education.end_date", note) if end else _missing("graduation date")

    return resolve


def _jobs_by_recency(profile: CandidateProfile) -> list[Employment]:
    return sorted(
        profile.employment, key=lambda e: (e.current, e.end_date or "", e.start_date or ""), reverse=True
    )


def _employment_attribute(which: Literal["current", "recent", "previous"], attribute: str) -> Callable[[CandidateProfile], Proposal]:
    what = "company" if attribute == "company" else "job title"

    def resolve(profile: CandidateProfile) -> Proposal:
        ordered = _jobs_by_recency(profile)
        if not ordered:
            return _missing("employment history")
        note = None
        if which == "current":
            current = [e for e in ordered if e.current]
            if not current:
                return Proposal(reason="No job in your profile is marked as current, so there is no current employer to use.")
            entry = current[0]
            if len(current) > 1:
                note = f"Your profile marks {len(current)} jobs as current; used the one that started most recently."
        elif which == "recent":
            entry = ordered[0]
        else:
            previous = [e for e in ordered if not e.current]
            if not previous:
                return Proposal(reason="Your profile has no previous job (every job is marked current).")
            entry = previous[0]
        return _found(getattr(entry, attribute), f"employment.{attribute}", note) if getattr(entry, attribute) else _missing(what)

    return resolve


def _span(start: str | None, end: str | None, current: bool) -> str:
    finish = "present" if current else (end or "")
    if start and finish:
        return f" ({start} – {finish})"
    if start:
        return f" (from {start})"
    if finish:
        return f" (until {finish})"
    return ""


def _employment_history(profile: CandidateProfile) -> Proposal:
    if not profile.employment:
        return _missing("employment history")
    lines = [
        f"{e.title}, {e.company}{', ' + e.location if e.location else ''}{_span(e.start_date, e.end_date, e.current)}"
        for e in _jobs_by_recency(profile)
    ]
    return _found("\n".join(lines), "employment")


def _education_history(profile: CandidateProfile) -> Proposal:
    if not profile.education:
        return _missing("education")
    ordered = sorted(profile.education, key=lambda e: (e.end_date or "9999", e.start_date or ""), reverse=True)
    lines = []
    for e in ordered:
        study = " in ".join(part for part in (e.degree, e.field_of_study) if part)
        lines.append(f"{study + ', ' if study else ''}{e.institution}{_span(e.start_date, e.end_date, False)}")
    return _found("\n".join(lines), "education")


def _distinct(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result = []
    for value in values:
        cleaned = value.strip()
        if cleaned and cleaned.casefold() not in seen:
            seen.add(cleaned.casefold())
            result.append(cleaned)
    return result


def _skills(profile: CandidateProfile) -> Proposal:
    skills = _distinct(profile.technical_skills)
    return _found(", ".join(skills), "technical_skills") if skills else _missing("technical skills")


def _technologies(profile: CandidateProfile) -> Proposal:
    technologies = _distinct(
        [*profile.technical_skills]
        + [t for e in profile.employment for t in e.technologies]
        + [t for p in profile.projects for t in p.technologies]
    )
    if not technologies:
        return _missing("technologies")
    return _found(", ".join(technologies), "technical_skills, employment and projects technologies")


# ----------------------------------------------------------------------------- the rules


@dataclass(frozen=True)
class _Rule:
    label: re.Pattern[str]
    resolve: Callable[[CandidateProfile], Proposal]
    #: Field ids/names that mean the same thing as the label.
    keys: frozenset[str] = frozenset()
    #: Field types the rule applies to (None: any).
    types: frozenset[str] | None = None
    #: Field input types that identify the field regardless of its label.
    by_type: frozenset[str] = frozenset()
    max_words: int | None = None


def _re(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


_TEXTUAL = frozenset({"text", "textarea", "url", "other"})
_SHORT = frozenset({"text", "url", "other"})
_LONG = frozenset({"text", "textarea"})

# Order matters: the first rule that fits wins. Labels are matched whole (after normalising),
# so "Why do you want to join our company?" is not mistaken for "Company".
_RULES: tuple[_Rule, ...] = (
    _Rule(_re(r"^(legal |your )?(first|given) name$"), _name_part("first"), frozenset({"first_name", "given_name", "firstname"}), _SHORT),
    _Rule(_re(r"^(legal |your )?(last|family|sur) ?name$"), _name_part("last"), frozenset({"last_name", "family_name", "surname", "lastname"}), _SHORT),
    _Rule(_re(r"^(your |legal |candidate )?(full )?name$"), _personal("full_name", "name"), frozenset({"full_name", "name"}), _SHORT),
    _Rule(_re(r"^(your |personal )?e ?mail( address)?$"), _personal("email", "email address"), frozenset({"email", "email_address"}), frozenset({"text", "email", "other"}), by_type=frozenset({"email"})),
    _Rule(_re(r"^(your |mobile |cell |contact )?(phone|telephone|mobile)( number)?$"), _personal("phone", "phone number"), frozenset({"phone", "phone_number", "mobile"}), frozenset({"text", "phone", "other"}), by_type=frozenset({"phone"})),
    _Rule(
        _re(r"^(current |your |home )?location( city)?$|^(current )?location (city|and state)$|^where are you (currently )?(located|based)$"),
        _personal("location", "location"),
        frozenset({"location", "candidate_location"}),
        _SHORT,
    ),
    _Rule(_re(r"\blinkedin\b"), _personal("linkedin_url", "LinkedIn URL"), frozenset({"linkedin", "linkedin_url"}), frozenset({"text", "url"}), max_words=6),
    _Rule(
        _re(r"^(your |personal )?(website|web site|portfolio|personal site|homepage)( url| link)?( or portfolio)?$|^website or portfolio( url| link)?$"),
        _personal("website_url", "website"),
        frozenset({"website", "website_url", "portfolio"}),
        frozenset({"text", "url"}),
    ),
    _Rule(_re(r"^(school|university|college|institution)( name)?$|^school or university$"), _education_attribute("institution", "school"), frozenset({"school", "school_name", "education_school_name"}), _SHORT),
    _Rule(
        _re(r"^degree( type| level)?$|^highest (level of )?(education|degree)( completed| attained)?$|^(level of education|education level)$"),
        _education_attribute("degree", "degree"),
        frozenset({"degree", "education_degree"}),
        frozenset({"text", "select", "radio", "other"}),
    ),
    _Rule(_re(r"^(discipline|field of study|major|area of study|course of study)$"), _education_attribute("field_of_study", "field of study"), frozenset({"discipline", "education_discipline", "field_of_study"}), frozenset({"text", "select", "other"})),
    _Rule(_re(r"^graduation year$|^year of graduation$"), _graduation(year_only=True), types=_SHORT),
    _Rule(_re(r"^graduation date$|^when did you graduate$"), _graduation(year_only=False), types=_SHORT),
    _Rule(_re(r"^education( history| background)?$"), _education_history, types=_LONG),
    _Rule(_re(r"^(most recent|latest|last) (company|employer|organi[sz]ation)( name)?$"), _employment_attribute("recent", "company"), types=_SHORT),
    _Rule(_re(r"^previous (company|employer|organi[sz]ation)( name)?$"), _employment_attribute("previous", "company"), types=_SHORT),
    _Rule(
        _re(r"^((current|present) )?(company|employer|organi[sz]ation)( name)?$"),
        _employment_attribute("current", "company"),
        frozenset({"company", "current_company", "employer"}),
        _SHORT,
    ),
    _Rule(_re(r"^(most recent|latest|last) (job |position |role )?title$"), _employment_attribute("recent", "title"), types=_SHORT),
    _Rule(_re(r"^previous (job |position |role )?title$"), _employment_attribute("previous", "title"), types=_SHORT),
    _Rule(_re(r"^(current|present) (job |position |role )?title$|^(job|position|role) title$|^current (position|role)$"), _employment_attribute("current", "title"), types=_SHORT),
    _Rule(_re(r"^(employment|work|professional|job) (history|experience)$|^work history$"), _employment_history, types=_LONG),
    _Rule(_re(r"\b(technolog(y|ies)|tech stack)\b"), _technologies, types=_LONG, max_words=6),
    _Rule(_re(r"\b(skills?|programming languages)\b"), _skills, types=_LONG, max_words=6),
)


def _rule_for(field: FormField) -> _Rule | None:
    label = _norm(field.label)
    keys = _keys(field)
    for rule in _RULES:
        if rule.types is not None and field.type not in rule.types and field.type not in rule.by_type:
            continue
        if rule.max_words is not None and len(label.split()) > rule.max_words:
            continue
        if rule.label.search(label) or (rule.keys & keys) or (field.type in rule.by_type):
            return rule
    return None


# ----------------------------------------------------------------------------- approved answers

_NEGATIONS = frozenset({"no", "not", "never", "without", "non", "cannot", "cant", "dont", "wont", "none"})
_STOP = frozenset(
    {"a", "an", "the", "of", "to", "in", "on", "at", "for", "and", "or", "you", "your", "are", "is", "do", "does", "have", "has", "be", "will", "would", "can", "could", "please", "any", "this", "that", "with", "if"}
)


def _same_question(first: str, second: str, *, exact_only: bool) -> bool:
    a, b = _norm(first), _norm(second)
    if not a or not b:
        return False
    if a == b:
        return True
    if exact_only:
        return False
    ta, tb = set(a.split()), set(b.split())
    if (ta & _NEGATIONS) != (tb & _NEGATIONS):
        return False
    ca, cb = ta - _STOP, tb - _STOP
    return bool(ca and cb) and len(ca & cb) / len(ca | cb) >= 0.8


def _approved_answer(field: FormField, profile: CandidateProfile, *, sensitive: bool) -> Proposal | None:
    """An answer the user already wrote in the profile for (nearly) this exact question.

    Legal and work-authorization questions need the *exact* same wording: a near match could
    flip the meaning ("Do you require sponsorship?" vs "Will you not require sponsorship?").
    """
    hits: list[tuple[int, ApprovedAnswer]] = [
        (index, item)
        for index, item in enumerate(profile.approved_answers)
        if item.answer.strip() and _same_question(field.label, item.question, exact_only=sensitive)
    ]
    if not hits:
        return None
    if len({item.answer.strip().casefold() for _, item in hits}) > 1:
        return Proposal(reason="Several approved answers in your profile match this question with different answers, so none was used.")
    index, item = hits[0]
    note = f"Context saved with this answer: {item.context}" if item.context else None
    return _found(item.answer.strip(), f"approved_answers[{index}]", note)


# ----------------------------------------------------------------------------- choices


def match_choices(field: FormField, answer: str) -> str | None:
    """``answer`` as the form's own choice label(s), or None if it is not (all) among the choices."""
    labels = {option.label.strip().casefold(): option.label for option in field.options}
    parts = [part.strip() for part in answer.split(";")] if field.multiple else [answer.strip()]
    matched = [labels.get(part.casefold()) for part in parts if part]
    if not matched or any(item is None for item in matched):
        return None
    return "; ".join(item for item in matched if item)


def _fit_to_choices(proposal: Proposal, field: FormField) -> Proposal:
    if not proposal.answer or field.type not in ("select", "radio", "checkbox"):
        return proposal
    if field.options:
        fitted = match_choices(field, proposal.answer)
        if fitted is None:
            return Proposal(
                reason=f"Your profile says “{proposal.answer}”, which isn't one of the choices on the form. "
                "Pick the right choice yourself.",
                eeo=proposal.eeo,
                sensitive=proposal.sensitive,
            )
        return replace(proposal, answer=fitted)
    if field.options_unavailable:
        return replace(
            proposal,
            reason="This dropdown's choices could not be read, so check that the answer matches one of them. "
            + (proposal.reason or ""),
        )
    return proposal


# ----------------------------------------------------------------------------- proposing


def propose_answer(field: FormField, profile: CandidateProfile) -> Proposal:
    """The proposed answer (possibly blank, with a reason) for one inspected field."""
    eeo = is_eeo(field)
    sensitive = is_sensitive(field) and not eeo
    if eeo:
        return Proposal(
            eeo=True,
            reason="Voluntary self-identification question. It is never answered or approved automatically; "
            "include it only if you want to answer it yourself.",
        )
    if field.type == "file":
        return Proposal(
            sensitive=sensitive,
            reason="File uploads (resume, cover letter...) are not handled in this step; a later milestone covers uploads.",
        )
    if field.type == "checkbox" and not field.options:
        return Proposal(reason="Consent and confirmation checkboxes are never answered automatically.")

    # An answer the user wrote themselves in the profile beats anything derived.
    approved = _approved_answer(field, profile, sensitive=sensitive)
    if approved is not None:
        return replace(_fit_to_choices(approved, field), sensitive=sensitive)

    if sensitive:
        return Proposal(
            sensitive=True,
            reason="This looks like a legal or work-authorization question. It is only answered from your profile "
            "when the profile has an approved answer to this exact question, so it is left blank for you.",
        )

    rule = _rule_for(field)
    if rule is None:
        return Proposal(reason="Nothing in your profile answers this question.")
    return _fit_to_choices(rule.resolve(profile), field)


def build_proposals(
    fields: Sequence[FormField], profile: CandidateProfile
) -> list[tuple[str, FormField, Proposal]]:
    """``(field_key, field, proposal)`` for each inspected field, in page order."""
    taken: set[str] = set()
    return [(field_key(field, taken), field, propose_answer(field, profile)) for field in fields]


# ----------------------------------------------------------------------------- state rules

_FILE_MESSAGE = "File uploads are not answered in this step."
_EXCLUDED_MESSAGE = (
    "This voluntary self-identification question is excluded. Include it first if you want to answer it yourself."
)


def apply_update(
    current: ApplicationAnswer, *, answer: str | None, status: AnswerStatus | None, now: str
) -> ApplicationAnswer:
    """The answer after the user's edit and/or decision. The only way an answer becomes approved.

    * Editing the text of an approved answer revokes the approval: what was approved is what
      was shown, so changed text must be approved again.
    * Approval needs non-blank text and, when the form lists choices, one of them.
    * A self-identification question starts excluded and can only be approved after the user
      explicitly includes it (``pending``).
    """
    new_answer, new_status = current.answer, current.status
    edited, source, approved_at = current.edited, current.source, current.approved_at

    if answer is not None:
        text = answer.strip()
        if len(text) > MAX_ANSWER:
            raise AnswerValidationError(f"The answer is too long (at most {MAX_ANSWER} characters).")
        if text != current.answer:
            if current.field.type == "file":
                raise AnswerRuleError(_FILE_MESSAGE)
            if current.status == "excluded":
                raise AnswerRuleError(_EXCLUDED_MESSAGE)
            new_answer = text
            edited = text != current.proposed_answer
            if source == "none" and text:
                source = "manual"
            elif source == "manual" and not text:
                source = "none"
            if new_status == "approved":
                new_status, approved_at = "pending", None

    if status is not None and status != new_status:
        if status == "approved":
            if new_status == "excluded":
                raise AnswerRuleError(_EXCLUDED_MESSAGE)
            if current.field.type == "file":
                raise AnswerRuleError(_FILE_MESSAGE)
            if not new_answer.strip():
                raise AnswerValidationError("Write an answer before approving it.")
            if current.field.options:
                fitted = match_choices(current.field, new_answer)
                if fitted is None:
                    raise AnswerValidationError(
                        "The answer must be one of the form's choices: "
                        + ", ".join(option.label for option in current.field.options[:10])
                        + ("…" if len(current.field.options) > 10 else "")
                    )
                new_answer = fitted
            new_status, approved_at = "approved", now
        elif status == "rejected":
            if new_status == "excluded":
                raise AnswerRuleError(_EXCLUDED_MESSAGE)
            new_status, approved_at = "rejected", None
        elif status == "pending":
            new_status, approved_at = "pending", None
        else:  # excluded
            if not current.eeo:
                raise AnswerRuleError("Only voluntary self-identification questions can be excluded.")
            new_status, approved_at = "excluded", None

    changes = {
        "answer": new_answer,
        "status": new_status,
        "edited": edited,
        "source": source,
        "approved_at": approved_at,
    }
    if all(getattr(current, name) == value for name, value in changes.items()):
        return current
    return current.model_copy(update={**changes, "updated_at": now})


# ----------------------------------------------------------------------------- AI suggestions

GENERATED_CAUTION = (
    "Generated by AI from your profile. It is not approved and may be wrong: check every claim before approving."
)


def check_generation_allowed(current: ApplicationAnswer) -> None:
    """Raise ``AnswerRuleError`` unless an AI suggestion may be requested for this field."""
    if current.eeo or current.status == "excluded":
        raise AnswerRuleError("Self-identification questions are never answered by AI.")
    if current.sensitive:
        raise AnswerRuleError("Legal and work-authorization questions are never answered by AI. Answer it yourself.")
    if current.field.type not in ("text", "textarea"):
        raise AnswerRuleError("AI suggestions are only available for free-text questions.")
    if current.status == "approved":
        raise AnswerRuleError("Revoke the approval before asking for a new suggestion.")
    if current.answer and current.source != "generated":
        raise AnswerRuleError("This question already has an answer. Clear it first to ask for an AI suggestion.")


def apply_generated(current: ApplicationAnswer, generated: GeneratedAnswer, now: str) -> ApplicationAnswer:
    """Store an AI suggestion on ``current``: always unapproved, and blank if it cannot be grounded."""
    check_generation_allowed(current)
    text = generated.answer.strip()[:MAX_ANSWER]
    facts = [fact for fact in generated.facts_used if fact.strip()]
    if generated.can_answer and text and facts:
        update = {
            "answer": text,
            "proposed_answer": text,
            "source": "generated",
            "source_detail": "AI suggestion based on: " + "; ".join(facts)[:600],
            "reason": GENERATED_CAUTION,
        }
    else:
        update = {
            "answer": "",
            "proposed_answer": "",
            "source": "none",
            "source_detail": None,
            "reason": generated.reason.strip()
            or "The AI could not answer this from the facts in your profile, so it was left blank.",
        }
    return current.model_copy(update={**update, "status": "pending", "edited": False, "approved_at": None, "updated_at": now})
