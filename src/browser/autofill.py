"""Assisted autofill: enter the user's *approved* answers into the open application form, then stop.

This is the only place in the project that writes into a web page, so it is deliberately
narrow. It does exactly three kinds of write, and nothing else: ``locator.fill`` on a text-like
field, ``locator.select_option`` on a standard ``<select>`` dropdown, and ``locator.check`` on one
radio button or one checkbox (a single call site, ``_check_once``). For the few custom dropdowns it supports
(below) it also clicks the dropdown to open it and then one verified option of its popup (a single call site,
``_click_once``), and may type a search into an empty searchable combobox (the one ``fill`` call site, ``_fill_once``).
It never unchecks, clicks anything else, presses a key, clears a field, uploads, navigates, or submits.
What it does is bounded by these rules:

* The answers come from the caller (``SQLiteStorage.list_approved_answers``, the only source;
  this module never sees the profile). Each is one the user explicitly approved.
* Custom dropdowns: only an element explicitly marked ``role="combobox"`` or ``role="listbox"`` that the inspection
  found with an ``id`` (``FormField.custom``), single-select. Its popup is the listbox it controls (``aria-controls`` /
  ``aria-owns``); every option must have a unique ``id`` and expose ``aria-selected``, which is how an existing selection
  is protected and how the result is verified. Options are waited for with a bounded poll, matched exactly (or by
  unique case-insensitive equality) and identified by id, never by position; the option must be inside that listbox.
  An existing selection is never replaced or cleared. Legal, consent and self-identification dropdowns are never touched.
* Checkboxes: a group is ticked only where the approved answer names its options exactly (``A; B``, each one
  unambiguous); a single checkbox only for the approved answer ``Checked``. Legal, consent, certification,
  acknowledgment, terms / privacy, background-check, signature, accuracy and self-identification checkboxes are never
  ticked, whatever was approved. Nothing is ever unticked: a group that already has other boxes ticked is left alone.
* Only these fields are filled: text, email, telephone, URL and textarea fields, standard
  single-choice ``<select>`` dropdowns, radio-button groups and checkboxes. File uploads, dates,
  numbers, passwords, hidden controls, custom (non-``<select>``) dropdowns, multi-selects and
  self-identification (EEO) questions are skipped, whatever the answer says. So are dropdown and
  radio questions that ask for consent, certification or acknowledgment.
* The page is re-read first with the same read-only collector as inspection. If the form is not
  exactly the form the answers were prepared for (a field added or removed, a field renamed,
  the page moved on) nothing is filled.
* A field is found by its page ``id`` (or ``name``), and only when exactly one element has it
  (a radio group by its ``name``, with every choice in one form): never by position, and never by
  guessing. The live element's type is re-checked immediately before it is touched.
* A dropdown or radio choice is picked only when the approved answer equals exactly one *usable*
  choice's value or visible label (or, failing an exact match, differs from exactly one only in
  letter case). Disabled and placeholder choices are never used, nothing is matched by similarity
  or position, and the choices on the live page must still be the ones that were inspected.
* A field that already holds text, a selected option or a checked radio is left alone unless the
  caller names it for replacement. Whether it does is decided inside the page for text; for
  dropdowns and radios it is read in memory only, and never reported.
* Afterwards each field is read back (inside the page again) and the outcome reported without
  quoting any answer.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from src.application_answers import field_key, is_eeo, is_eeo_text
from src.browser.inspection import (
    MAX_OPTION_TEXT,
    MAX_OPTIONS,
    ApplicationInspection,
    FieldType,
    FormField,
    InspectionError,
    RawElement,
    _check_inspectable,
    _strip_required_marker,
    _text,
    build_inspection,
    collect_frame_pairs,
)
from src.browser.session import BrowserClosedError, BrowserError, is_browser_closed_error
from src.models import StrictModel

#: Field type -> (tag, input type) of the live element it must be. Nothing else is ever filled.
SUPPORTED_TYPES: dict[str, tuple[str, str]] = {
    "text": ("input", "text"),
    "email": ("input", "email"),
    "phone": ("input", "tel"),
    "url": ("input", "url"),
    "textarea": ("textarea", ""),
}
#: Field types that are chosen from a list the page offers, not typed.
CHOICE_TYPES = frozenset({"select", "radio"})
#: Every field type autofill will touch at all.
FILLABLE_TYPES = frozenset(SUPPORTED_TYPES) | CHOICE_TYPES | {"checkbox"}
FILL_TIMEOUT_MS = 5_000

# Run inside the page on the one element a field resolved to. READ-ONLY: it reports facts about
# the element and never returns what is in it, only whether it is empty.
LIVE_CHECK_JS = r"""
(el) => {
  const visible = (() => {
    try {
      if (typeof el.checkVisibility === 'function') {
        return el.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true });
      }
    } catch (e) { /* fall through to the layout check */ }
    return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  })();
  const tag = el.tagName.toLowerCase();
  return {
    tag,
    type: tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '',
    visible,
    disabled: el.disabled === true,
    readonly: el.readOnly === true,
    combobox: el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-haspopup'),
    aria_hidden: el.getAttribute('aria-hidden') === 'true',
    has_value: (el.value || '').length > 0,
  };
}
"""

# Run after a fill. Compares in the page and returns one word, never the text itself.
VERIFY_JS = r"""
(el, expected) => {
  const value = el.value || '';
  if (!value) return 'empty';
  return value === expected ? 'equal' : 'different';
}
"""

# Run inside the page on one <select>. READ-ONLY: it reports the element's facts and its options
# (the choices a person would pick from: their visible label and ``value`` attribute), plus the
# position of the selected option. The caller uses that position in memory only, to tell whether a
# choice was already made, and never reports it.
SELECT_STATE_JS = r"""
(el) => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const clip = (s, n) => norm(s).slice(0, n);
  const MAX_OPTIONS = 300;
  const visible = (() => {
    try {
      if (typeof el.checkVisibility === 'function') {
        return el.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true });
      }
    } catch (e) { /* fall through to the layout check */ }
    return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  })();
  const tag = el.tagName.toLowerCase();
  const isSelect = tag === 'select';
  return {
    tag,
    multiple: el.multiple === true,
    visible,
    disabled: el.disabled === true,
    aria_hidden: el.getAttribute('aria-hidden') === 'true',
    form: Array.from(document.forms).indexOf(el.closest('form')),
    selected_index: isSelect ? el.selectedIndex : -1,
    option_count: isSelect ? el.options.length : 0,
    options: isSelect ? Array.from(el.options).slice(0, MAX_OPTIONS + 1).map((o) => ({
      label: clip(o.label || o.textContent, 200),
      value: o.hasAttribute('value') ? clip(o.getAttribute('value'), 200) : null,
      disabled: o.matches(':disabled'),
      hidden: o.hidden === true,
    })) : [],
  };
}
"""

# Run inside the page on every radio button of one group (``locator.evaluate_all``). READ-ONLY. Each
# choice is described the same way the inspection describes it (its label, its ``value``
# attribute, whether the inspection would have counted it), plus whether it can be used and
# whether it is checked. Which one is checked is used in memory only, never reported.
RADIO_GROUP_JS = r"""
(els) => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const clip = (s, n) => norm(s).slice(0, n);
  const isVisible = (el) => {
    try {
      if (typeof el.checkVisibility === 'function') {
        return el.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true });
      }
    } catch (e) { /* fall through to the layout check */ }
    return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  };
  const ownText = (node) => {
    if (!node) return '';
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    const parts = [];
    for (let t = walker.nextNode(); t; t = walker.nextNode()) {
      const parent = t.parentElement;
      if (parent && parent.closest('select, textarea, option, script, style, noscript')) continue;
      parts.push(t.nodeValue);
    }
    return clip(parts.join(' '), 600);
  };
  const byIds = (ids) => (ids || '').split(/\s+/).filter(Boolean)
    .map((id) => ownText(document.getElementById(id))).filter(Boolean).join(' ');
  const labelOf = (el) => {
    const parts = [];
    if (el.labels) {
      for (const l of el.labels) { const t = ownText(l); if (t) parts.push(t); }
    }
    if (parts.length) return clip(parts.join(' '), 600);
    return clip(byIds(el.getAttribute('aria-labelledby')) || el.getAttribute('aria-label') || '', 600);
  };
  const forms = Array.from(document.forms);
  return Array.from(els).map((el) => {
    const shown = isVisible(el);
    let counted = el.getAttribute('aria-hidden') !== 'true';
    if (counted && !shown) {
      counted = (!!el.labels && Array.from(el.labels).some(isVisible))
        || (!!el.parentElement && isVisible(el.parentElement));
    }
    return {
      tag: el.tagName.toLowerCase(),
      type: (el.getAttribute('type') || '').toLowerCase(),
      id: el.id || '',
      name: el.getAttribute('name') || '',
      value: el.hasAttribute('value') ? clip(el.getAttribute('value'), 200) : null,
      label: labelOf(el),
      counted,
      visible: shown,
      disabled: el.disabled === true,
      checked: el.checked === true,
      form: forms.indexOf(el.closest('form')),
    };
  });
}
"""

# Run on a custom dropdown (an element marked role="combobox" or role="listbox"). READ-ONLY. Describes the control and the
# listbox it controls (``aria-controls`` / ``aria-owns``, or itself for a listbox): each option's id, text, ``data-value``,
# whether it is disabled or hidden and its ``aria-selected`` state. It reports facts; it never changes the page.
POPUP_JS = r"""
(el) => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const clip = (s, n) => norm(s).slice(0, n);
  const MAX_OPTIONS = 300;
  const isVisible = (node) => {
    try {
      if (typeof node.checkVisibility === 'function') {
        return node.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true });
      }
    } catch (e) { /* fall through to the layout check */ }
    return !!(node.offsetWidth || node.offsetHeight || node.getClientRects().length);
  };
  const ownText = (node) => (node ? clip(node.textContent, 600) : '');
  const labelOf = () => {
    const parts = [];
    if (el.labels) for (const l of el.labels) { const t = ownText(l); if (t) parts.push(t); }
    if (parts.length) return clip(parts.join(' '), 600);
    const by = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
      .map((id) => ownText(document.getElementById(id))).filter(Boolean).join(' ');
    return clip(by || el.getAttribute('aria-label') || '', 600);
  };
  const tag = el.tagName.toLowerCase();
  const role = el.getAttribute('role') || '';
  let list = role === 'listbox' ? el : null;
  if (!list) {
    const ids = ((el.getAttribute('aria-controls') || '') + ' ' + (el.getAttribute('aria-owns') || '')).split(/\s+/);
    for (const id of ids) {
      const found = id ? document.getElementById(id) : null;
      if (found && found.getAttribute('role') === 'listbox') { list = found; break; }
    }
  }
  const options = list ? Array.from(list.querySelectorAll('[role="option"]')).slice(0, MAX_OPTIONS + 1).map((o) => ({
    id: o.id || '',
    label: clip(o.textContent, 200),
    value: o.hasAttribute('data-value') ? clip(o.getAttribute('data-value'), 200) : null,
    selected: o.getAttribute('aria-selected'),
    disabled: o.getAttribute('aria-disabled') === 'true',
    hidden: !isVisible(o),
  })) : [];
  return {
    tag,
    role,
    label: labelOf(),
    visible: isVisible(el),
    disabled: el.disabled === true || el.getAttribute('aria-disabled') === 'true',
    readonly: el.readOnly === true || el.getAttribute('aria-readonly') === 'true',
    expanded: el.getAttribute('aria-expanded'),
    autocomplete: el.getAttribute('aria-autocomplete') || '',
    multiselectable: !!list && list.getAttribute('aria-multiselectable') === 'true',
    form: Array.from(document.forms).indexOf(el.closest('form')),
    has_list: !!list,
    list_id: list ? list.id : '',
    list_visible: list ? isVisible(list) : false,
    value_empty: tag === 'input' ? !(el.value || '').length : null,
    options,
  };
}
"""

# Run on one option element, with the id of the listbox it must be inside. READ-ONLY.
OPTION_JS = r"""
(el, listId) => {
  const isVisible = (node) => {
    try {
      if (typeof node.checkVisibility === 'function') {
        return node.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true });
      }
    } catch (e) { /* fall through to the layout check */ }
    return !!(node.offsetWidth || node.offsetHeight || node.getClientRects().length);
  };
  const list = listId ? document.getElementById(listId) : null;
  return {
    inside: !!list && list.contains(el),
    role: el.getAttribute('role') || '',
    visible: isVisible(el),
    disabled: el.getAttribute('aria-disabled') === 'true',
  };
}
"""

#: Every script autofill runs in a page (a test checks each for anything that could change one).
PAGE_SCRIPTS = (LIVE_CHECK_JS, VERIFY_JS, SELECT_STATE_JS, RADIO_GROUP_JS, POPUP_JS, OPTION_JS)

#: A custom dropdown's popup is waited for in at most this many polls of this many milliseconds (about two seconds).
POPUP_POLLS = 10
POPUP_POLL_MS = 200

SkipCode = Literal[
    "unsupported_type",
    "self_identification",
    "blank_answer",
    "field_missing",
    "ambiguous",
    "changed",
    "not_fillable",
    "existing_value",
    "existing_selection",
    "already_selected",
    "no_matching_option",
    "ambiguous_option",
    "consent",
    "failed",
    "aborted",
]


class AutofillRefusedError(BrowserError):
    """Autofill did not start because it would not be safe (the page or the form changed, no tab...)."""


# ----------------------------------------------------------------------------- result models


class AutofillFieldResult(StrictModel):
    answer_id: int
    field_key: str
    label: str
    #: What kind of field it is (``select`` is a dropdown, ``radio`` a radio-button group).
    field_type: FieldType = "text"
    status: Literal["filled", "skipped"]
    #: Why a skipped field was skipped (machine-readable); None for a filled field.
    code: SkipCode | None = None
    #: For a skipped field, the reason in words; for a filled one, anything worth double-checking.
    reason: str | None = None
    #: ``combobox`` / ``listbox`` for a custom dropdown, so the dashboard can say what kind of control it was.
    custom: str | None = None
    #: A legal / work-authorization question (filled only because the user approved the answer).
    sensitive: bool = False
    #: True when the field already had text (or a choice selected), so the user can choose to
    #: replace it.
    can_replace: bool = False


class AutofillResult(StrictModel):
    """What was entered, and what was not. Never contains the answers themselves."""

    #: Approved answers that were considered.
    considered: int
    filled: int
    skipped: int
    fields: list[AutofillFieldResult]
    #: Always true: the user must review the form themselves.
    manual_review_required: Literal[True] = True
    #: Always false: autofill never submits anything.
    submitted: Literal[False] = False


class AutofillRequest(StrictModel):
    """The user's explicit go-ahead to type approved answers into the open application."""

    #: Must be true: the request is refused unless it says the user confirmed.
    confirm: Literal[True]
    #: Fill only these answers (by field key); omit to fill every approved answer.
    only_keys: list[str] | None = None
    #: Fields whose existing text or selected choice the user agreed to replace. Everything else
    #: is left alone.
    overwrite_keys: list[str] = []


@dataclass(frozen=True)
class AutofillTarget:
    """One approved answer to enter (built from an ``ApplicationAnswer`` by the caller)."""

    answer_id: int
    field_key: str
    field: FormField
    text: str
    eeo: bool = False
    sensitive: bool = False
    #: The user confirmed replacing the text (or the selected choice) that is already there.
    overwrite: bool = False


# ----------------------------------------------------------------------------- helpers


def same_page(first: str, second: str) -> bool:
    """True when two addresses are the same page: scheme, host, port, path and query (not ``#``)."""

    def normal(url: str) -> tuple[str, str, int | None, str, str]:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        port = parts.port or {"http": 80, "https": 443}.get(scheme)
        return scheme, (parts.hostname or "").lower(), port, parts.path.rstrip("/"), parts.query

    try:
        return normal(first) == normal(second)
    except ValueError:
        return False


def _attribute_clause(attribute: str, value: str) -> str | None:
    if not value or re.search(r"[\x00-\x1f\x7f]", value):
        return None
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'[{attribute}="{escaped}"]'


def _attribute_selector(attribute: str, value: str, tag: str = "") -> str | None:
    clause = _attribute_clause(attribute, value)
    return None if clause is None else f"{tag}{clause}"


RADIO_SELECTOR = 'input[type="radio"]'
CHECKBOX_SELECTOR = 'input[type="checkbox"]'


def checkbox_selector(field: FormField) -> str | None:
    """A group of checkboxes is every checkbox with the group's ``name``; a single one is found by its own id (or name)."""
    if field.multiple:
        return _attribute_selector("name", field.name or "", CHECKBOX_SELECTOR)
    if field.id:
        return _attribute_selector("id", field.id, CHECKBOX_SELECTOR)
    return _attribute_selector("name", field.name or "", CHECKBOX_SELECTOR)


def selector_for(field: FormField) -> str | None:
    """A CSS selector built from the field's own id (or name). None when it has neither.

    A radio group has no id of its own: it is every radio button with the group's ``name``.
    """
    if field.type == "radio":
        return _attribute_selector("name", field.name or "", RADIO_SELECTOR)
    if field.type == "checkbox":
        return checkbox_selector(field)
    if field.type == "select":
        if field.id:
            return _attribute_selector("id", field.id)
        return _attribute_selector("name", field.name or "", "select")
    tag = SUPPORTED_TYPES[field.type][0]
    if field.id:
        return _attribute_selector("id", field.id)
    if field.name:
        return _attribute_selector("name", field.name, tag)
    return None


def _skipped(target: AutofillTarget, code: SkipCode, reason: str, *, can_replace: bool = False) -> AutofillFieldResult:
    return AutofillFieldResult(
        answer_id=target.answer_id,
        field_key=target.field_key,
        label=target.field.label,
        field_type=target.field.type,
        status="skipped",
        code=code,
        reason=reason,
        custom=target.field.custom,
        sensitive=target.sensitive,
        can_replace=can_replace,
    )


def _filled(target: AutofillTarget, caution: str | None = None) -> AutofillFieldResult:
    return AutofillFieldResult(
        answer_id=target.answer_id,
        field_key=target.field_key,
        label=target.field.label,
        field_type=target.field.type,
        status="filled",
        reason=caution,
        custom=target.field.custom,
        sensitive=target.sensitive,
    )


def _not_eligible(target: AutofillTarget, field: FormField | None = None) -> AutofillFieldResult | None:
    """A skip for anything autofill must never touch, whatever the answer says."""
    candidates = [target.field] + ([field] if field is not None else [])
    if target.eeo or any(is_eeo(f) for f in candidates):
        return _skipped(target, "self_identification", "Self-identification questions are never filled by autofill.")
    for candidate in candidates:
        if candidate.type not in FILLABLE_TYPES:
            return _skipped(
                target,
                "unsupported_type",
                "Autofill only fills text, email, phone, URL, long-text, dropdown and radio-button fields, "
                f"not “{candidate.type}” fields.",
            )
    if not target.text.strip():
        return _skipped(target, "blank_answer", "The approved answer is blank.")
    return None


# ----------------------------------------------------------------------------- choosing from a list


class _LiveOption(BaseModel):
    """One ``<option>`` as the page script reports it."""

    model_config = ConfigDict(extra="ignore")
    label: str = ""
    value: str | None = None
    disabled: bool = False
    hidden: bool = False

    @field_validator("label", mode="before")
    @classmethod
    def _label(cls, value: Any) -> str:
        return _text(value, MAX_OPTION_TEXT)

    @field_validator("value", mode="before")
    @classmethod
    def _value(cls, value: Any) -> str | None:
        return None if value is None else _text(value, MAX_OPTION_TEXT)


class _LiveSelect(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tag: str = ""
    multiple: bool = False
    visible: bool = False
    disabled: bool = False
    aria_hidden: bool = False
    form: int = -1
    selected_index: int = -1
    option_count: int = 0
    options: list[_LiveOption] = []


class _LiveRadio(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tag: str = ""
    type: str = ""
    id: str = ""
    name: str = ""
    value: str | None = None
    label: str = ""
    counted: bool = False
    visible: bool = False
    disabled: bool = False
    checked: bool = False
    form: int = -1

    @field_validator("id", "name", "type", mode="before")
    @classmethod
    def _short(cls, value: Any) -> str:
        return _text(value, MAX_OPTION_TEXT)

    @field_validator("label", mode="before")
    @classmethod
    def _label(cls, value: Any) -> str:
        return _text(value, 500)

    @field_validator("value", mode="before")
    @classmethod
    def _value(cls, value: Any) -> str | None:
        return None if value is None else _text(value, MAX_OPTION_TEXT)

    @property
    def option(self) -> tuple[str, str | None]:
        """The choice as ``build_inspection`` lists it: ``(label, value)``."""
        return (self.label or self.value or "", self.value)


@dataclass(frozen=True)
class Choice:
    """One selectable choice of a dropdown or radio group, as it is on the live page."""

    label: str
    value: str | None
    #: False for a disabled, hidden or placeholder choice: it is never picked.
    usable: bool = True


#: The wording of a dropdown's "nothing chosen yet" entry (after dropping punctuation and case).
_PLACEHOLDER_LABEL = re.compile(
    r"^(|(please )?(select|choose|pick)( (an?|one|your|the|from|list|option|item|answer|choice|value|response|below))*"
    r"|make a selection|none selected|no selection)$"
)
#: Dropdown and radio questions that are consent, certification or acknowledgment.
_CONSENT = re.compile(
    r"\b(consent\w*|certif\w+|acknowledg\w*|attest\w*|i agree|agree to|i accept|terms and conditions|"
    r"terms of (use|service)|privacy (policy|notice))\b"
)


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _words(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]|_", " ", text.casefold())).strip()


def _is_consent(*texts: str) -> bool:
    return bool(_CONSENT.search(_words(" ".join(texts))))


def is_placeholder(option: _LiveOption, position: int) -> bool:
    """True for a dropdown's "nothing chosen" entry: an empty value, a hidden option, or a first
    option that is disabled or reads like "Select…"."""
    if option.value == "" or option.hidden or not option.label:
        return True
    return position == 0 and (option.disabled or bool(_PLACEHOLDER_LABEL.match(_words(option.label))))


def pick_choice(answer: str, choices: list[Choice]) -> tuple[Literal["match", "none", "ambiguous", "unusable"], int | None]:
    """The one choice ``answer`` names, or why there is none. Never a guess.

    1. A usable choice whose value or visible label *equals* the answer. Exactly one: that is it.
       Several: ambiguous.
    2. Otherwise a usable choice that equals it ignoring letter case. Exactly one: that is it.
       Several: ambiguous.
    3. Otherwise no match; ``unusable`` when only a disabled or placeholder choice matches.

    Nothing is matched by similarity (``USA`` is not ``United States``), by position, or by
    meaning. Whitespace is compared as the page shows it (runs collapsed).
    """
    text = _squash(answer)

    def hits(fold: bool, usable: bool) -> list[int]:
        def same(candidate: str | None) -> bool:
            if candidate is None:
                return False
            return candidate.casefold() == text.casefold() if fold else candidate == text

        return [i for i, c in enumerate(choices) if c.usable == usable and (same(c.label) or same(c.value))]

    for fold in (False, True):
        found = hits(fold, usable=True)
        if len(found) == 1:
            return "match", found[0]
        if len(found) > 1:
            return "ambiguous", None
    return ("unusable", None) if hits(True, usable=False) else ("none", None)


def _no_choice(target: AutofillTarget, outcome: str, what: str) -> AutofillFieldResult:
    if outcome == "ambiguous":
        return _skipped(
            target,
            "ambiguous_option",
            f"More than one choice in this {what} could match the approved answer, so none was picked.",
        )
    if outcome == "unusable":
        return _skipped(
            target,
            "no_matching_option",
            f"The only choice that matches the approved answer is disabled, hidden or a placeholder, so this {what} was left as it is.",
        )
    return _skipped(
        target,
        "no_matching_option",
        f"No choice in this {what} is exactly the approved answer (nothing is matched by similar wording), "
        "so it was left as it is.",
    )


def _existing(target: AutofillTarget, what: str, *, same_choice: bool) -> AutofillFieldResult:
    if same_choice:
        return _skipped(target, "existing_selection", f"This {what} is already set to the approved answer. Nothing was changed.")
    return _skipped(
        target,
        "existing_selection",
        f"This {what} already has a choice selected, so it was left as it is.",
        can_replace=True,
    )


def _parse(model: type[BaseModel], payload: Any) -> Any | None:
    try:
        return model.model_validate(payload)
    except ValidationError:
        return None


def _fill_select(
    live: "_Live", target: AutofillTarget, locator: Any
) -> AutofillFieldResult:
    """Choose the approved option in a standard ``<select>``, then read the choice back."""
    field = live.field
    if field.multiple or target.field.multiple:
        return _skipped(target, "unsupported_type", "Autofill does not fill multiple-choice lists.")
    if field.options_unavailable or not field.options:
        return _skipped(
            target,
            "unsupported_type",
            "This is a custom dropdown (its choices only exist once it is opened), not a standard one, so autofill "
            "does not fill it.",
        )
    if _is_consent(field.label):
        return _skipped(target, "consent", "Consent, certification and acknowledgment questions are never answered by autofill.")

    state = _parse(_LiveSelect, locator.evaluate(SELECT_STATE_JS))
    if state is None or state.tag != "select" or state.multiple or state.aria_hidden:
        return _skipped(target, "changed", "The field on the page is not the standard dropdown that was inspected.")
    if state.form != live.raw.form:
        return _skipped(target, "changed", "The dropdown is not in the same form as when it was inspected.")
    if not state.visible or state.disabled:
        return _skipped(target, "not_fillable", "The dropdown is hidden or disabled.")
    if state.option_count > MAX_OPTIONS:
        return _skipped(target, "changed", "The dropdown has more choices than were inspected.")

    # The choices on the page now must be exactly the ones that were inspected (and prepared for).
    listed = [(o.label, o.value) for o in state.options if o.value != "" and o.label][:MAX_OPTIONS]
    if listed != [(o.label, o.value) for o in field.options] or listed != [(o.label, o.value) for o in target.field.options]:
        return _skipped(target, "changed", "The dropdown's choices are not the same as when the answer was prepared.")

    choices = [
        Choice(o.label, o.value, usable=not (o.disabled or is_placeholder(o, i)))
        for i, o in enumerate(state.options)
    ]
    outcome, index = pick_choice(target.text, choices)
    if index is None:
        return _no_choice(target, outcome, "dropdown")
    chosen = state.options[index]
    if _is_consent(chosen.label):
        return _skipped(target, "consent", "Consent, certification and acknowledgment choices are never selected by autofill.")

    selected = state.selected_index
    has_selection = 0 <= selected < len(state.options) and not is_placeholder(state.options[selected], selected)
    if has_selection and (selected == index or not target.overwrite):
        return _existing(target, "dropdown", same_choice=selected == index)

    expected = chosen.value if chosen.value is not None else chosen.label
    if sum((o.value if o.value is not None else o.label) == expected for o in state.options) != 1:
        return _skipped(target, "ambiguous_option", "More than one choice in this dropdown has the same value, so none was picked.")

    locator.select_option(value=expected, timeout=FILL_TIMEOUT_MS)

    try:
        after = _parse(_LiveSelect, locator.evaluate(SELECT_STATE_JS))
    except Exception as exc:
        if is_browser_closed_error(exc):
            raise
        return _filled(target, "The choice was selected but could not be checked afterwards. Check it.")
    if after is None or not 0 <= after.selected_index < len(after.options):
        return _skipped(target, "failed", "The page did not keep the choice that was selected.")
    now = after.options[after.selected_index]
    if (now.value if now.value is not None else now.label) != expected or is_placeholder(now, after.selected_index):
        return _skipped(target, "failed", "The page ended up with a different choice selected than the one that was chosen. Check it.")
    return _filled(target)


def _check_once(locator: Any) -> None:
    """The only ``check()`` in the project: one plain, unforced check of one radio button or one checkbox."""
    locator.check(timeout=FILL_TIMEOUT_MS)


def _radio_identity(live: "_Live", choice: _LiveRadio) -> str | None:
    """A selector that matches exactly this one radio button of the group, built from its own id or value."""
    base = selector_for(live.field)
    if base is None:
        return None
    if choice.id:
        clause = _attribute_clause("id", choice.id)
    elif choice.value:
        clause = _attribute_clause("value", choice.value)
    else:
        clause = None
    return None if clause is None else base + clause


def _fill_radio(live: "_Live", target: AutofillTarget, frame: Any) -> AutofillFieldResult:
    """Check the one radio button the approved answer names, then read the group back."""
    field = live.field
    group_selector = selector_for(field)
    if group_selector is None:
        return _skipped(target, "ambiguous", "The radio group has no name, so it cannot be identified safely.")
    if field.multiple or len(field.options) < 2 or len(target.field.options) < 2:
        return _skipped(
            target, "unsupported_type", "Autofill only fills a group of two or more radio buttons, not a single one."
        )
    if _is_consent(field.label):
        return _skipped(target, "consent", "Consent, certification and acknowledgment questions are never answered by autofill.")

    def read(locator: Any) -> list[_LiveRadio] | None:
        payload = locator.evaluate_all(RADIO_GROUP_JS)
        if not isinstance(payload, list):
            return None
        parsed = [_parse(_LiveRadio, item) for item in payload]
        return None if any(item is None for item in parsed) else parsed

    group = read(frame.locator(group_selector))
    if group is None:
        return _skipped(target, "changed", "The radio group on the page is not what was inspected.")
    # The group is the radio buttons of this name that the inspection counted, all in one form.
    members = [c for c in group if c.counted]
    if (
        not members
        or any(c.tag != "input" or c.type != "radio" or c.name != field.name for c in members)
        or any(c.form != live.raw.form for c in members)
    ):
        return _skipped(target, "changed", "The radio group on the page is not what was inspected.")
    listed = [c.option for c in members]
    if listed != [(o.label, o.value) for o in field.options] or listed != [(o.label, o.value) for o in target.field.options]:
        return _skipped(target, "changed", "The radio group's choices are not the same as when the answer was prepared.")

    choices = [Choice(c.label or c.value or "", c.value, usable=c.visible and not c.disabled) for c in members]
    outcome, index = pick_choice(target.text, choices)
    if index is None:
        return _no_choice(target, outcome, "radio group")
    chosen = members[index]
    if _is_consent(chosen.label or chosen.value or ""):
        return _skipped(target, "consent", "Consent, certification and acknowledgment choices are never selected by autofill.")

    has_selection = any(c.checked for c in members)
    if has_selection and (chosen.checked or not target.overwrite):
        return _existing(target, "radio group", same_choice=chosen.checked)

    selector = _radio_identity(live, chosen)
    if selector is None:
        return _skipped(target, "ambiguous", "This radio button has no id or value, so it cannot be identified safely.")
    button = frame.locator(selector)
    if button.count() != 1:
        return _skipped(target, "ambiguous", "More than one radio button on the page matches this choice, so none was picked.")
    alone = read(button)  # look at that one button again immediately before using it
    if alone is None or len(alone) != 1 or alone[0].option != chosen.option or not alone[0].counted or not alone[0].visible or alone[0].disabled:
        return _skipped(target, "changed", "The radio button changed while it was being filled.")

    _check_once(button)

    try:
        after = read(frame.locator(group_selector))
    except Exception as exc:
        if is_browser_closed_error(exc):
            raise
        return _filled(target, "The choice was selected but could not be checked afterwards. Check it.")
    checked = [c for c in (after or []) if c.counted and c.checked]
    if len(checked) != 1 or checked[0].option != chosen.option:
        return _skipped(target, "failed", "The page did not keep the choice that was selected. Check the group.")
    return _filled(target)


# ----------------------------------------------------------------------------- checkboxes

#: Checkbox wording that is legal, consent-like or an attestation: never ticked, whatever was approved.
_LEGAL = re.compile(
    r"\b(consent\w*|certif\w+|attest\w*|acknowledg\w*|agree\w*|accept\w*|authori[sz]\w*|terms|conditions|privacy|"
    r"polic(?:y|ies)|signatur\w*|e ?sign\w*|sign(?:ed|ing)?|declar\w*|affirm\w*|confirm\w*|accura\w+|truth\w*|"
    r"background|disclos\w*|waive\w*|binding|understand\w*|gdpr|opt in|opt out|subscribe|newsletter|marketing|"
    r"i have read|under penalty|perjury)\b"
)
SINGLE_CHECKBOX_ANSWER = "checked"


def _checkbox_exclusion(*texts: str) -> tuple[SkipCode, str] | None:
    """``(skip code, reason)`` for a checkbox with this wording that is never ticked, or None."""
    text = " ".join(texts)
    if is_eeo_text(text):
        return "self_identification", "Self-identification questions are never answered by autofill."
    if _LEGAL.search(_words(text)):
        return (
            "consent",
            "Legal, consent, certification, terms, background-check, signature and similar checkboxes are never ticked "
            "by autofill. Read it and tick it yourself.",
        )
    return None


def _read_boxes(locator: Any) -> list[_LiveRadio] | None:
    payload = locator.evaluate_all(RADIO_GROUP_JS)  # read-only; describes every checkbox of the group, ticked or not
    if not isinstance(payload, list):
        return None
    parsed = [_parse(_LiveRadio, item) for item in payload]
    return None if any(item is None for item in parsed) else parsed


def _fill_checkbox(live: "_Live", target: AutofillTarget, frame: Any) -> AutofillFieldResult:
    """Tick exactly the approved boxes of a group (or the one box), never untick anything, and read each result back."""
    field = live.field
    group = field.multiple
    selector = checkbox_selector(field)
    if selector is None:
        return _skipped(target, "ambiguous", "The checkbox has no id or name, so it cannot be identified safely.")
    if group and (len(field.options) < 2 or len(target.field.options) < 2):
        return _skipped(target, "unsupported_type", "Autofill only fills a group of two or more checkboxes.")
    if (excluded := _checkbox_exclusion(field.label, field.description or "")) is not None:
        return _skipped(target, *excluded)
    if group and any(";" in (o.label or "") or ";" in (o.value or "") for o in field.options):
        return _skipped(target, "unsupported_type", "A choice contains a semicolon, so a multiple answer cannot be read unambiguously.")
    if not group and _squash(target.text).casefold() != SINGLE_CHECKBOX_ANSWER:
        return _skipped(
            target,
            "no_matching_option",
            "A single checkbox is only ticked when the approved answer is “Checked”. Autofill never unticks anything.",
        )

    members_all = _read_boxes(frame.locator(selector))
    if members_all is None:
        return _skipped(target, "changed", "The checkboxes on the page are not what was inspected.")
    members = [c for c in members_all if c.counted]
    if (
        not members
        or any(c.tag != "input" or c.type != "checkbox" for c in members)
        or any(c.form != live.raw.form for c in members)
    ):
        return _skipped(target, "changed", "The checkboxes on the page are not what was inspected.")
    if group:
        listed = [c.option for c in members]
        if any(c.name != field.name for c in members) or listed != [(o.label, o.value) for o in field.options] or listed != [(o.label, o.value) for o in target.field.options]:
            return _skipped(target, "changed", "The checkbox group's choices are not the same as when the answer was prepared.")
    else:
        only = members[0]
        label = _strip_required_marker(only.label)[0]
        if len(members) != 1 or (field.id and only.id != field.id):
            return _skipped(target, "changed", "The checkbox on the page is not the one that was inspected.")
        if not label or label != field.label:
            return _skipped(target, "changed", "The checkbox's label is not the same as when it was inspected, so it was not ticked.")
        if (excluded := _checkbox_exclusion(label)) is not None:
            return _skipped(target, *excluded)

    choices = [Choice(c.label or c.value or "", c.value, usable=c.visible and not c.disabled) for c in members]
    if group:
        wanted: set[int] = set()
        for part in (p.strip() for p in target.text.split(";") if p.strip()):
            outcome, index = pick_choice(part, choices)
            if index is None:
                return _no_choice(target, outcome, "checkbox group")
            wanted.add(index)
    else:
        if not choices[0].usable:
            return _skipped(target, "not_fillable", "The checkbox is hidden or disabled.")
        wanted = {0}
    for index in wanted:  # the boxes that would be ticked: none may be excluded
        if (excluded := _checkbox_exclusion(members[index].label, members[index].value or "")) is not None:
            return _skipped(target, *excluded)

    ticked = {i for i, c in enumerate(members) if c.checked}
    missing = sorted(wanted - ticked)
    if not missing:
        extra = " Other boxes are ticked too; autofill never unticks anything." if ticked - wanted else ""
        return _skipped(target, "already_selected", f"The approved box(es) are already ticked. Nothing was changed.{extra}")
    if ticked - wanted:
        return _skipped(
            target,
            "existing_selection",
            "Other boxes are already ticked than the approved answer. Autofill never unticks anything, so it was left as it "
            "is: change it yourself if it is wrong.",
        )

    done: set[int] = set()
    try:
        for index in missing:
            member = members[index]
            if group:
                base = selector
                clause = _attribute_clause("id", member.id) if member.id else (_attribute_clause("value", member.value) if member.value else None)
                if clause is None:
                    return _partial(target, done, missing, "a checkbox has no id or value, so it cannot be identified safely")
                identity = base + clause
            else:
                identity = selector
            button = frame.locator(identity)
            if button.count() != 1:
                return _partial(target, done, missing, "more than one element matches a checkbox")
            alone = _read_boxes(button)  # look at that one box again immediately before using it
            if (
                alone is None or len(alone) != 1 or alone[0].option != member.option or not alone[0].counted
                or not alone[0].visible or alone[0].disabled or alone[0].checked or alone[0].type != "checkbox"
                or _checkbox_exclusion(alone[0].label, alone[0].value or "") is not None
            ):  # fmt: skip
                return _partial(target, done, missing, "a checkbox changed while it was being filled")
            _check_once(button)
            done.add(index)
            after = _read_boxes(frame.locator(selector))
            now = {i for i, c in enumerate([c for c in (after or []) if c.counted]) if c.checked}
            if after is None or len([c for c in after if c.counted]) != len(members) or now != ticked | done:
                return _partial(target, done - {index}, missing, "the page did not keep the choice, or changed another box")
    except Exception as exc:
        if is_browser_closed_error(exc):
            raise
        return _partial(target, done, missing, "a checkbox changed or went away")
    already = len(ticked)
    return _filled(target, f"Ticked {len(done)} checkbox(es)." + (f" {already} already ticked." if already else ""))


def _partial(target: AutofillTarget, done: set[int], missing: list[int], why: str) -> AutofillFieldResult:
    return _skipped(
        target,
        "failed",
        f"Stopped after ticking {len(done)} of {len(missing)} box(es): {why}. Nothing was unticked. Check the group.",
    )


# ----------------------------------------------------------------------------- custom dropdowns


class _PopupOption(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = ""
    label: str = ""
    value: str | None = None
    selected: str | None = None
    disabled: bool = False
    hidden: bool = False

    @field_validator("id", "label", mode="before")
    @classmethod
    def _short(cls, value: Any) -> str:
        return _text(value, MAX_OPTION_TEXT)


class _Popup(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tag: str = ""
    role: str = ""
    label: str = ""
    visible: bool = False
    disabled: bool = False
    readonly: bool = False
    expanded: str | None = None
    autocomplete: str = ""
    multiselectable: bool = False
    form: int = -1
    has_list: bool = False
    list_id: str = ""
    list_visible: bool = False
    value_empty: bool | None = None
    options: list[_PopupOption] = []

    @property
    def shown(self) -> bool:
        return self.has_list and self.list_visible and bool(self.options)


class _OptionState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    inside: bool = False
    role: str = ""
    visible: bool = False
    disabled: bool = False


def _click_once(locator: Any) -> None:
    """The only ``click()`` in autofill: one plain, unforced click on a verified custom dropdown or one of its options."""
    locator.click(timeout=FILL_TIMEOUT_MS)


def _fill_once(locator: Any, text: str) -> None:
    """The only ``fill()`` in autofill: types into a text field, or a search into an empty searchable combobox."""
    locator.fill(text, timeout=FILL_TIMEOUT_MS)


def _sensitive_dropdown(*texts: str) -> tuple[SkipCode, str] | None:
    text = " ".join(texts)
    if is_eeo_text(text):
        return "self_identification", "Self-identification questions are never answered by autofill."
    if _LEGAL.search(_words(text)) or _is_consent(text):
        return "consent", "Legal, consent and certification dropdowns are never answered by autofill. Answer it yourself."
    return None


def _read_popup(locator: Any) -> _Popup | None:
    return _parse(_Popup, locator.evaluate(POPUP_JS))


def _wait_for_options(frame: Any, locator: Any) -> _Popup | None:
    """The popup once it shows options, polling a bounded number of times (the options may load asynchronously)."""
    popup = None
    for attempt in range(POPUP_POLLS):
        popup = _read_popup(locator)
        if popup is not None and popup.shown:
            return popup
        if attempt < POPUP_POLLS - 1:
            frame.wait_for_timeout(POPUP_POLL_MS)
    return popup


def _close_if_open(locator: Any, opened: bool) -> None:
    """Undo only what this run did: one more click on the dropdown if it opened it and it is still open. Best effort."""
    if not opened:
        return
    try:
        popup = _read_popup(locator)
        if popup is not None and popup.expanded == "true":
            _click_once(locator)
    except Exception as exc:
        if is_browser_closed_error(exc):
            raise


def _identifiable(popup: _Popup) -> str | None:
    """Why the options cannot be told apart or their selection state cannot be read, or None."""
    ids = [o.id for o in popup.options]
    if len(popup.options) > MAX_OPTIONS:
        return "The dropdown has more choices than can be read."
    if any(not i for i in ids) or len(set(ids)) != len(ids):
        return "Its choices have no unique ids, so a single choice cannot be identified safely."
    if any(o.selected not in ("true", "false") for o in popup.options):
        return "It does not say which choice is selected (aria-selected), so an existing selection cannot be protected or the result verified."
    return None


def _fill_custom(live: "_Live", target: AutofillTarget, frame: Any) -> AutofillFieldResult:
    """Choose the one approved option of a supported custom dropdown, then verify it. Never replaces a selection."""
    field = live.field
    kind = field.custom
    if kind is None or target.field.custom != kind or field.multiple or not field.id:
        return _skipped(target, "unsupported_type", "This custom dropdown is not one autofill supports (it needs an explicit combobox or listbox role, an id, and a single choice).")
    if (excluded := _sensitive_dropdown(field.label, field.description or "")) is not None:
        return _skipped(target, *excluded)
    selector = _attribute_selector("id", field.id)
    if selector is None:
        return _skipped(target, "ambiguous", "The dropdown has no usable id, so it cannot be identified safely.")
    locator = frame.locator(selector)
    count = locator.count()
    if count != 1:
        return _skipped(target, "ambiguous" if count > 1 else "field_missing", "More than one element on the page matches this field." if count > 1 else "This field is no longer on the page.")

    popup = _read_popup(locator)
    if popup is None or popup.role != kind or (kind == "listbox") != (popup.tag != "input" and popup.role == "listbox"):
        return _skipped(target, "changed", "The control on the page is not the custom dropdown that was inspected.")
    if popup.form != live.raw.form:
        return _skipped(target, "changed", "The dropdown is not in the same form as when it was inspected.")
    label = _strip_required_marker(popup.label)[0]
    if not label or label != field.label:
        return _skipped(target, "changed", "The dropdown's label is not the same as when it was inspected, so it was left alone.")
    if not popup.visible or popup.disabled or popup.readonly:
        return _skipped(target, "not_fillable", "The dropdown is hidden, disabled or read-only.")
    if popup.multiselectable:
        return _skipped(target, "unsupported_type", "This dropdown allows several choices, which autofill does not fill.")

    opened = False
    try:
        if kind == "combobox":
            if not popup.shown:  # the choices only exist once it is opened
                _click_once(locator)
                opened = True
                popup = _wait_for_options(frame, locator)
        if popup is None or not popup.shown:
            _close_if_open(locator, opened)
            return _skipped(target, "not_fillable", "The dropdown did not show its choices, so nothing was chosen.")
        if (problem := _identifiable(popup)) is not None:
            _close_if_open(locator, opened)
            return _skipped(target, "unsupported_type", problem)
        if kind == "listbox" and [(o.label, o.value) for o in popup.options] != [(o.label, o.value) for o in field.options]:
            return _skipped(target, "changed", "The list's choices are not the same as when it was inspected.")

        def pick(current: _Popup) -> tuple[str, int | None]:
            choices = [Choice(o.label, o.value, usable=not (o.disabled or o.hidden)) for o in current.options]
            return pick_choice(target.text, choices)

        outcome, index = pick(popup)
        searchable = kind == "combobox" and popup.tag == "input" and popup.autocomplete in ("list", "both") and popup.value_empty
        if index is None and outcome == "none" and searchable:
            _fill_once(locator, target.text)  # type the exact approved text to filter a searchable list
            for attempt in range(POPUP_POLLS):  # the old options stay until the filtered ones arrive: wait (bounded) for a match
                frame.wait_for_timeout(POPUP_POLL_MS)
                popup = _read_popup(locator)
                if popup is not None and popup.shown and _identifiable(popup) is None:
                    outcome, index = pick(popup)
                    if index is not None or outcome != "none":
                        break
            if index is None:
                _fill_once(locator, "")  # take back the search text this run typed (the box was empty before)
        if index is None or popup is None:
            _close_if_open(locator, opened)
            return _no_choice(target, outcome, "dropdown")
        chosen = popup.options[index]
        if (excluded := _sensitive_dropdown(chosen.label, chosen.value or "")) is not None:
            _close_if_open(locator, opened)
            return _skipped(target, *excluded)

        selected = [o.id for o in popup.options if o.selected == "true"]
        if selected:  # an existing selection is kept, never replaced or cleared
            _close_if_open(locator, opened)
            if selected == [chosen.id]:
                return _skipped(target, "already_selected", "This dropdown is already set to the approved answer. Nothing was changed.")
            return _skipped(target, "existing_selection", "This dropdown already has a different choice selected. Autofill never replaces or clears a custom dropdown's selection, so it was left as it is.")

        option = frame.locator(_attribute_selector("id", chosen.id))
        if option.count() != 1:
            _close_if_open(locator, opened)
            return _skipped(target, "ambiguous", "More than one element on the page matches this choice, so none was picked.")
        state = _parse(_OptionState, option.evaluate(OPTION_JS, popup.list_id))
        if state is None or not state.inside or state.role != "option" or not state.visible or state.disabled:
            _close_if_open(locator, opened)
            return _skipped(target, "changed", "The choice is not (any longer) an enabled option of this dropdown's list.")
        _click_once(option)
        confirmed = _confirm_selection(frame, locator, chosen.id, kind)
    except Exception as exc:
        if is_browser_closed_error(exc):
            raise
        _close_if_open(locator, opened)
        return _skipped(target, "failed", "The dropdown changed or did not respond while it was being filled. Check it.")
    if confirmed:
        return _filled(target)
    return _skipped(target, "failed", "The choice was clicked but the page does not confirm it is selected. Check it in the browser window.")


def _confirm_selection(frame: Any, locator: Any, chosen_id: str, kind: str) -> bool:
    """True only when the page shows exactly the chosen option as selected (``aria-selected``). Reopens a closed
    combobox once to look, and closes it again; never loops."""

    def exactly(popup: _Popup | None) -> bool | None:
        if popup is None or not popup.shown or chosen_id not in [o.id for o in popup.options]:
            return None
        return [o.id for o in popup.options if o.selected == "true"] == [chosen_id]

    for attempt in range(POPUP_POLLS):
        seen = exactly(_read_popup(locator))
        if seen is not None:
            return seen
        if kind == "listbox" or attempt == POPUP_POLLS - 1:
            break
        popup = _read_popup(locator)
        if popup is not None and popup.expanded != "true":
            break  # closed (the choice was made): look once more below
        frame.wait_for_timeout(POPUP_POLL_MS)
    if kind != "combobox":
        return False
    _click_once(locator)  # reopen once to read the selection, then close again
    seen = exactly(_wait_for_options(frame, locator))
    _close_if_open(locator, True)
    return bool(seen)


# ----------------------------------------------------------------------------- filling


class _Live(NamedTuple):
    """A field as the page shows it now: what it is, which frame it is in, and its first raw control."""

    field: FormField
    frame_index: int
    raw: RawElement


def _fill_text(target: AutofillTarget, live_field: FormField, locator: Any) -> AutofillFieldResult:
    tag, input_type = SUPPORTED_TYPES[live_field.type]
    state = locator.evaluate(LIVE_CHECK_JS)
    if (
        not isinstance(state, dict)
        or state.get("tag") != tag
        or state.get("type") != input_type
        or state.get("combobox")
        or state.get("aria_hidden")
    ):
        return _skipped(target, "changed", "The field on the page is not the kind of field that was inspected.")
    if not state.get("visible") or state.get("disabled") or state.get("readonly"):
        return _skipped(target, "not_fillable", "The field is hidden, disabled or read-only.")
    if state.get("has_value") and not target.overwrite:
        return _skipped(
            target,
            "existing_value",
            "The field already contains text, so it was left as it is.",
            can_replace=True,
        )

    _fill_once(locator, target.text)
    try:
        outcome = locator.evaluate(VERIFY_JS, target.text)
    except Exception as exc:
        if is_browser_closed_error(exc):
            raise
        return _filled(target, "The text was entered but could not be checked afterwards. Check it.")
    if outcome == "empty":
        return _skipped(target, "failed", "The page did not keep the text that was entered.")
    if outcome != "equal":
        return _filled(target, "The page changed the text as it was entered (for example reformatted it). Check it.")
    return _filled(target)


def _fill_one(
    pairs: list[tuple[Any, Any]],
    live: dict[str, _Live],
    target: AutofillTarget,
) -> AutofillFieldResult:
    early = _not_eligible(target)
    if early is not None:
        return early

    found = live.get(target.field_key)
    if found is None:
        return _skipped(target, "field_missing", "This field is no longer on the page.")
    if found.field.type != target.field.type or found.field.label != target.field.label:
        return _skipped(target, "changed", "This field is not the same as when the answer was prepared.")
    early = _not_eligible(target, found.field)
    if early is not None:
        return early

    selector = selector_for(found.field)
    if selector is None:
        return _skipped(target, "ambiguous", "The field has no id or name, so it cannot be identified safely.")
    frame = pairs[found.frame_index][0]
    if found.field.type == "select" and (found.field.custom or target.field.custom):  # a custom (ARIA) dropdown
        return _fill_custom(found, target, frame)
    if found.field.type == "checkbox":  # a group (or a single box) of checkboxes, checked inside _fill_checkbox
        return _fill_checkbox(found, target, frame)
    if found.field.type == "radio":  # a group: every radio button of that name, checked inside _fill_radio
        return _fill_radio(found, target, frame)

    locator = frame.locator(selector)
    count = locator.count()
    if count != 1:
        return _skipped(
            target,
            "ambiguous" if count > 1 else "field_missing",
            "More than one element on the page matches this field." if count > 1 else "This field is no longer on the page.",
        )
    if found.field.type == "select":
        return _fill_select(found, target, locator)
    return _fill_text(target, found.field, locator)


def autofill_page(
    page: Any,
    *,
    requested_url: str,
    inspected_page_url: str,
    targets: list[AutofillTarget],
    expected_keys: set[str],
    form_check: Callable[[ApplicationInspection], None] | None = None,
) -> AutofillResult:
    """Fill ``targets`` into ``page``, a tab this program opened and inspected, then stop.

    ``form_check`` (the multi-step workflow's) is called with the freshly read form before anything is typed
    and may raise ``AutofillRefusedError`` to stop, for example when the form is not the step that was inspected.

    ``expected_keys`` are the keys of every field on the form the answers were prepared for.
    Raises ``AutofillRefusedError`` (before anything is typed) if the page is not that form any
    more, ``BrowserClosedError`` if the browser went away, and ``InspectionError`` if the page
    could not be read. Per-field problems are reported as skipped fields instead.
    """
    try:
        _check_inspectable(page.url)
        if not same_page(page.url, inspected_page_url):
            raise AutofillRefusedError(
                "The page has moved on since it was inspected, so nothing was filled. "
                "Go back to the application page (or open it again) and inspect it again."
            )
        pairs = collect_frame_pairs(page)
        located: list[tuple[FormField, int, Any]] = []
        inspection = build_inspection(
            [raw for _, raw in pairs],
            requested_url=requested_url,
            page_url=page.url,
            page_title=None,
            opened_new_tab=False,
            located=located,
        )
        if not inspection.fields:
            raise AutofillRefusedError(
                "No application form was found on the page (it may need you to sign in, or it may be showing "
                "a verification challenge). Nothing was filled."
            )
        taken: set[str] = set()
        live = {field_key(field, taken): _Live(field, frame_index, raw) for field, frame_index, raw in located}
        if set(live) != expected_keys:
            added, removed = len(set(live) - expected_keys), len(expected_keys - set(live))
            raise AutofillRefusedError(
                f"The application form has changed since it was inspected ({added} field(s) added, {removed} "
                "removed or renamed), so nothing was filled. Inspect the application again and refresh the answers."
            )
        if form_check is not None:
            form_check(inspection)
        if not same_page(page.url, inspected_page_url):  # the page moved while it was being read
            raise AutofillRefusedError("The page changed while it was being read, so nothing was filled.")

        results: list[AutofillFieldResult] = []
        aborted = False
        for target in targets:
            if aborted:
                results.append(_skipped(target, "aborted", "Autofill stopped because the page changed."))
                continue
            try:
                result = _fill_one(pairs, live, target)
            except Exception as exc:
                if is_browser_closed_error(exc):
                    raise
                # A stale or detached element, or a field that stopped accepting input: record it.
                result = _skipped(target, "failed", "The field changed or went away while it was being filled.")
            results.append(result)
            # Whatever happened, continue only while we are still on the inspected page.
            if not same_page(page.url, inspected_page_url):
                aborted = True
    except BrowserError:
        raise
    except Exception as exc:
        if is_browser_closed_error(exc):
            raise BrowserClosedError("The browser window was closed.") from exc
        first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        raise InspectionError(f"The page could not be read for autofill: {first}") from exc

    filled = sum(1 for r in results if r.status == "filled")
    return AutofillResult(considered=len(targets), filled=filled, skipped=len(results) - filled, fields=results)
