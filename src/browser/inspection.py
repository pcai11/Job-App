"""Read-only inspection of a job application page.

``inspect_page`` looks at a page the browser already has open and reports the form fields
and questions on it as structured data. It never changes the page:

* The only thing run inside the page is ``COLLECTOR_JS``, a short script that reads
  attributes and text. It does not click, type, focus, scroll, submit, fetch, or modify
  the DOM, and it never reads what has been typed into a field (so personal data that
  you entered in the browser is not captured).
* Everything else (deciding what is a dropdown, which fields are required, which
  questions are custom) happens here in plain Python on the collected facts, so it can be
  tested without a browser.

Support for a new applicant-tracking system is one more ``AtsAdapter`` in ``ADAPTERS``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from src.browser.session import BrowserClosedError, BrowserError, is_browser_closed_error
from src.models import StrictModel

# ----------------------------------------------------------------------------- limits

MAX_FIELDS = 200
MAX_OPTIONS = 300
MAX_LABEL = 500
MAX_OPTION_TEXT = 200
#: After a page opens, how long to keep looking for a form that renders late (single-page apps).
SETTLE_POLLS = 12
POLL_MS = 500
LOAD_TIMEOUT_MS = 15_000


class InspectionError(BrowserError):
    """The page could not be inspected (it did not load, changed underneath us, or is not a web page)."""


# ----------------------------------------------------------------------------- result models

FieldType = Literal[
    "text", "email", "phone", "url", "number", "date", "textarea", "select", "radio", "checkbox", "file", "other"
]
FieldCategory = Literal["standard", "custom", "eeo"]


class FieldOption(StrictModel):
    label: str
    value: str | None = None


class FormField(StrictModel):
    #: The question or field label as the page shows it (without a trailing ``*``).
    label: str
    type: FieldType
    required: bool
    #: ``standard`` (name, email, resume...), ``custom`` (the employer's own question), or
    #: ``eeo`` (voluntary self-identification questions).
    category: FieldCategory
    #: The page's own identifiers for the field, when it has them.
    id: str | None = None
    name: str | None = None
    #: Choices for dropdowns, radio groups and checkbox groups.
    options: list[FieldOption] = []
    #: True when this is a dropdown whose choices only exist once it is opened. The
    #: inspection never opens anything, so they are not listed.
    options_unavailable: bool = False
    #: True when more than one choice can be picked.
    multiple: bool = False
    #: ``combobox`` / ``listbox`` for a custom dropdown that is explicitly marked with that ARIA role, single-select and
    #: has an ``id`` (so it can be found again): the only custom dropdowns autofill will touch. None for everything else.
    custom: Literal["combobox", "listbox"] | None = None
    placeholder: str | None = None
    #: Help text attached to the field, if any.
    description: str | None = None
    #: For file uploads, the accepted file types.
    accept: str | None = None


class ApplicationInspection(StrictModel):
    #: Always true: nothing was filled in, uploaded, clicked or submitted.
    read_only: Literal[True] = True
    #: The address that was requested (the job's URL).
    url: str
    #: The address the inspected tab was showing (it can differ after a redirect).
    page_url: str
    page_title: str | None = None
    #: The applicant-tracking system recognised, or ``unknown`` for a generic reading.
    ats: Literal["greenhouse", "unknown"]
    #: True when the page was opened for this inspection, false when an existing tab was used.
    opened_new_tab: bool
    form_found: bool
    fields: list[FormField]
    #: Things worth knowing about this result (sign-in pages, dropdowns that were not opened...).
    notes: list[str]
    inspected_at: str


# ----------------------------------------------------------------------------- ATS adapters


@dataclass(frozen=True)
class AtsAdapter:
    name: Literal["greenhouse", "unknown"]
    #: Pages and embedded frames on these hosts (and their subdomains) are inspected.
    hosts: tuple[str, ...]
    #: CSS selectors for this ATS's application form, tried before falling back to any ``<form>``.
    form_selectors: tuple[str, ...]
    #: Field ids/names this ATS uses for its standard fields.
    standard_keys: frozenset[str]

    def matches_url(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        return any(host == h or host.endswith("." + h) for h in self.hosts)


_COMMON_STANDARD = {"first_name", "last_name", "name", "full_name", "email", "phone", "resume", "cv", "cover_letter", "location"}

GREENHOUSE = AtsAdapter(
    name="greenhouse",
    hosts=("greenhouse.io",),
    form_selectors=(
        "#application_form",
        "#application-form",
        "form#application",
        "#grnhse_app form",
        "form[action*='greenhouse.io']",
    ),
    standard_keys=frozenset(
        _COMMON_STANDARD
        | {"preferred_name", "resume_text", "cover_letter_text", "country", "candidate_location"}
    ),
)
UNKNOWN = AtsAdapter(name="unknown", hosts=(), form_selectors=(), standard_keys=frozenset(_COMMON_STANDARD))

ADAPTERS: tuple[AtsAdapter, ...] = (GREENHOUSE,)

#: Voluntary self-identification (equal-opportunity) questions. They are flagged so that a
#: later milestone never treats them like ordinary application answers.
EEO_KEYS = frozenset(
    {"gender", "race", "ethnicity", "hispanic_ethnicity", "veteran_status", "disability_status", "sexual_orientation", "transgender"}
)
_STANDARD_AUTOCOMPLETE = frozenset(
    {"name", "given-name", "family-name", "additional-name", "email", "tel", "tel-national", "tel-country-code"}
)


def _adapter_for_url(url: str) -> AtsAdapter | None:
    return next((a for a in ADAPTERS if a.matches_url(url)), None)


def _all_scope_selectors() -> list[str]:
    return [selector for adapter in ADAPTERS for selector in adapter.form_selectors]


# ----------------------------------------------------------------------------- the page script

# Runs inside the page via ``frame.evaluate``. READ-ONLY: it only reads attributes, text and
# layout. (A test checks this source for anything that could change a page.) It reads the
# ``value`` attribute of radio buttons, checkboxes and <option>s (the choice a person would
# pick) and never the value of a text box, text area or dropdown (what a person typed or chose).
COLLECTOR_JS = r"""
(options) => {
  const MAX_ELEMENTS = 300;
  const MAX_OPTIONS = 300;
  const SKIPPED_TYPES = new Set(['hidden', 'submit', 'button', 'image', 'reset']);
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

  // Text of a node, ignoring form controls inside it (a label that wraps a <select> must
  // not include the select's options).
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

  // The question a group of radio buttons / checkboxes answers: a legend, a labelled group,
  // or the nearest label-like text before the choices.
  const LABELISH = 'label, legend, h1, h2, h3, h4, h5, h6, p, [class*="label" i], [class*="question" i]';
  const questionOf = (el) => {
    const group = el.closest('fieldset, [role="radiogroup"], [role="group"]');
    if (group) {
      const legend = group.tagName === 'FIELDSET' ? group.querySelector(':scope > legend') : null;
      const fromGroup = (legend && ownText(legend))
        || byIds(group.getAttribute('aria-labelledby'))
        || clip(group.getAttribute('aria-label') || '', 600);
      if (fromGroup) return fromGroup;
    }
    let node = el;
    for (let depth = 0; depth < 5 && node.parentElement; depth++) {
      const parent = node.parentElement;
      if (parent.tagName === 'FORM') break;
      let found = '';
      for (const child of parent.children) {
        if (child === node) break;
        if (child.matches(LABELISH) && !child.querySelector('input, select, textarea')) {
          const t = ownText(child);
          if (t) found = t;
        }
      }
      if (found) return found;
      node = parent;
    }
    return '';
  };

  let roots = [];
  const matched = [];
  for (const selector of options.scopeSelectors || []) {
    let found = [];
    try { found = Array.from(document.querySelectorAll(selector)); } catch (e) { continue; }
    if (found.length) { matched.push(selector); roots.push(...found); }
  }
  let scope = 'selector';
  if (!roots.length) { roots = Array.from(document.forms); scope = 'form'; }
  if (!roots.length) { roots = [document.body || document.documentElement]; scope = 'document'; }

  // Custom dropdowns are recognised only by their explicit ARIA roles: a combobox, or a listbox that no combobox controls
  // (a combobox's own popup is not a field). Arbitrary clickable elements are never dropdowns.
  const controlled = new Set();
  for (const root of roots) {
    for (const c of root.querySelectorAll('[role="combobox"]')) {
      const ids = (c.getAttribute('aria-controls') || '') + ' ' + (c.getAttribute('aria-owns') || '');
      for (const id of ids.split(/\s+/)) if (id) controlled.add(id);
    }
  }
  const controls = new Set();
  for (const root of roots) {
    for (const control of root.querySelectorAll('input, select, textarea, [role="combobox"], [role="listbox"]')) {
      const role = control.getAttribute('role');
      const native = ['input', 'select', 'textarea'].includes(control.tagName.toLowerCase());
      if (role === 'listbox' && !native && control.id && controlled.has(control.id)) continue;
      if (role === 'combobox' && !native && control.querySelector('input, textarea')) continue;  // a wrapper: its input is the field
      controls.add(control);
    }
  }
  const ordered = Array.from(controls).sort(
    (a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1));
  const forms = Array.from(document.forms);

  const elements = [];
  let truncated = false;
  for (const el of ordered) {
    const tag = el.tagName.toLowerCase();
    const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
    if (SKIPPED_TYPES.has(type)) continue;
    // A control that marks itself aria-hidden is not something a person fills in (for example
    // the invisible "required" helper input that dropdown widgets add beside the real one).
    if (el.getAttribute('aria-hidden') === 'true') continue;
    const labelled = type === 'radio' || type === 'checkbox' || type === 'file';
    // Custom-styled file pickers, radio buttons and checkboxes often hide the real control
    // (display: none) behind a button or a styled label, so count one whose wrapper is shown.
    let visible = isVisible(el);
    if (!visible && labelled) {
      visible = (!!el.labels && Array.from(el.labels).some(isVisible))
        || (!!el.parentElement && isVisible(el.parentElement));
    }
    if (!visible) continue;
    if (elements.length >= MAX_ELEMENTS) { truncated = true; break; }

    const label = labelOf(el);
    let choices = [];
    let optionCount = 0;
    if (el.getAttribute('role') === 'listbox' && tag !== 'select') {
      const listed = Array.from(el.querySelectorAll('[role="option"]'));
      optionCount = listed.length;
      choices = listed.slice(0, MAX_OPTIONS + 1).map((o) => ({
        label: clip(o.textContent, 200),
        value: o.hasAttribute('data-value') ? clip(o.getAttribute('data-value'), 200) : null,
      }));
    } else if (tag === 'select') {
      optionCount = el.options.length;
      choices = Array.from(el.options).slice(0, MAX_OPTIONS + 1).map((o) => ({
        label: clip(o.label || o.textContent, 200),
        value: o.hasAttribute('value') ? clip(o.getAttribute('value'), 200) : null,
      }));
    }
    elements.push({
      tag,
      type,
      name: el.getAttribute('name') || '',
      id: el.id || '',
      placeholder: el.getAttribute('placeholder') || '',
      autocomplete: el.getAttribute('autocomplete') || '',
      accept: el.getAttribute('accept') || '',
      role: el.getAttribute('role') || '',
      has_popup: el.getAttribute('aria-haspopup') || '',
      required: el.required === true,
      aria_required: el.getAttribute('aria-required') === 'true',
      multiple: el.multiple === true || el.getAttribute('aria-multiselectable') === 'true',
      label,
      question: (labelled || !label) ? questionOf(el) : '',
      description: byIds(el.getAttribute('aria-describedby')),
      choice_value: (type === 'radio' || type === 'checkbox') ? el.getAttribute('value') : null,
      options: choices,
      option_count: optionCount,
      form: forms.indexOf(el.closest('form')),
    });
  }
  return {
    frame_url: location.href,
    title: document.title,
    scope,
    matched_selectors: matched,
    truncated,
    elements,
  };
}
"""


# ----------------------------------------------------------------------------- raw data from the page


def _text(value: Any, limit: int) -> str:
    if value is None:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    return re.sub(r"\s+", " ", cleaned).strip()[:limit]


class RawOption(BaseModel):
    model_config = ConfigDict(extra="ignore")
    label: str = ""
    value: str | None = None

    @field_validator("label", mode="before")
    @classmethod
    def _label(cls, value: Any) -> str:
        return _text(value, MAX_OPTION_TEXT)

    @field_validator("value", mode="before")
    @classmethod
    def _value(cls, value: Any) -> str | None:
        return None if value is None else _text(value, MAX_OPTION_TEXT)


class RawElement(BaseModel):
    """What the page script reports about one control. Anything else is ignored."""

    model_config = ConfigDict(extra="ignore")
    tag: str = ""
    type: str = ""
    name: str = ""
    id: str = ""
    placeholder: str = ""
    autocomplete: str = ""
    accept: str = ""
    role: str = ""
    has_popup: str = ""
    required: bool = False
    aria_required: bool = False
    multiple: bool = False
    label: str = ""
    question: str = ""
    description: str = ""
    choice_value: str | None = None
    options: list[RawOption] = []
    option_count: int = 0
    form: int = -1

    @field_validator(
        "tag", "type", "name", "id", "placeholder", "autocomplete", "accept", "role", "has_popup", mode="before"
    )
    @classmethod
    def _short(cls, value: Any) -> str:
        return _text(value, 200)

    @field_validator("label", "question", "description", mode="before")
    @classmethod
    def _long(cls, value: Any) -> str:
        return _text(value, MAX_LABEL)

    @field_validator("choice_value", mode="before")
    @classmethod
    def _choice(cls, value: Any) -> str | None:
        return None if value is None else _text(value, MAX_OPTION_TEXT)


class RawFrame(BaseModel):
    model_config = ConfigDict(extra="ignore")
    frame_url: str = ""
    title: str = ""
    scope: str = "document"
    matched_selectors: list[str] = []
    truncated: bool = False
    elements: list[RawElement] = []


# ----------------------------------------------------------------------------- building the result

_MARKER = re.compile(r"\s*(?:\*+|\(\s*required\s*\))\s*$", re.IGNORECASE)
#: Button-style text an upload control is often "labelled" with, instead of what the file is.
_UPLOAD_VERB = re.compile(r"^\s*(attach|upload|browse|choose|select|add|drop)\b[\w\s/]{0,30}$", re.IGNORECASE)
_INPUT_TYPES: dict[str, FieldType] = {
    "text": "text",
    "email": "email",
    "tel": "phone",
    "url": "url",
    "number": "number",
    "date": "date",
    "datetime-local": "date",
    "month": "date",
    "week": "date",
    "time": "date",
    "file": "file",
    "radio": "radio",
    "checkbox": "checkbox",
}


def _strip_required_marker(label: str) -> tuple[str, bool]:
    stripped = _MARKER.sub("", label).strip()
    return stripped, stripped != label.strip()


def _humanize(identifier: str) -> str:
    inner = re.findall(r"\[([^\]]+)\]", identifier)
    base = inner[-1] if inner else identifier
    return re.sub(r"[\s_\-\[\]]+", " ", base).strip()


def _normalized_keys(element: RawElement) -> list[str]:
    keys = []
    for raw in (element.id, element.name):
        if not raw:
            continue
        inner = re.findall(r"\[([^\]]+)\]", raw)
        keys.append((inner[-1] if inner else raw.removesuffix("[]")).lower().replace("-", "_"))
    return keys


def _kind(element: RawElement) -> FieldType | None:
    """The field type, or None for controls that are not application fields."""
    if element.tag == "textarea":
        return "textarea"
    if element.tag == "select":
        return "select"
    if element.type in ("password", "search"):
        return None
    if element.role in ("combobox", "listbox") and element.tag != "input":
        return "select"  # an explicitly marked custom dropdown (never an arbitrary clickable element)
    kind = _INPUT_TYPES.get(element.type, "other")
    if kind in ("text", "other") and (element.role == "combobox" or element.has_popup in ("listbox", "true")):
        return "select"
    return kind


def _category(adapter: AtsAdapter, element: RawElement) -> FieldCategory:
    keys = _normalized_keys(element)
    if any(key in EEO_KEYS for key in keys):
        return "eeo"
    if any(key in adapter.standard_keys for key in keys) or element.autocomplete.lower() in _STANDARD_AUTOCOMPLETE:
        return "standard"
    return "custom"


def _custom_kind(first: RawElement, kind: FieldType) -> Literal["combobox", "listbox"] | None:
    """A custom dropdown autofill may use: an explicit ``combobox`` / ``listbox`` role, single-select, with an ``id``."""
    if kind != "select" or first.tag == "select" or first.multiple or not first.id:
        return None
    return first.role if first.role in ("combobox", "listbox") else None  # type: ignore[return-value]


def _detect_adapter(page_url: str, frames: Iterable[RawFrame]) -> AtsAdapter:
    for adapter in ADAPTERS:
        if adapter.matches_url(page_url):
            return adapter
        for frame in frames:
            if adapter.matches_url(frame.frame_url) or set(frame.matched_selectors) & set(adapter.form_selectors):
                return adapter
    return UNKNOWN


def _options(members: list[RawElement], kind: FieldType, notes: list[str], label: str) -> list[FieldOption]:
    if kind in ("radio", "checkbox"):
        if len(members) < 2 and kind == "checkbox":
            return []
        return [FieldOption(label=m.label or m.choice_value or "", value=m.choice_value) for m in members]
    if kind == "select":
        first = members[0]
        listed = [o for o in first.options if o.value != "" and o.label]
        if len(listed) > MAX_OPTIONS:
            notes.append(f"“{label}” has {len(listed)} choices; only the first {MAX_OPTIONS} are listed.")
            listed = listed[:MAX_OPTIONS]
        return [FieldOption(label=o.label, value=o.value) for o in listed]
    return []


def build_inspection(
    frames: list[RawFrame],
    *,
    requested_url: str,
    page_url: str,
    page_title: str | None,
    opened_new_tab: bool,
    located: list[tuple[FormField, int, RawElement]] | None = None,
) -> ApplicationInspection:
    """Turn what the page script collected into the structured result. Pure: no browser needed.

    When ``located`` is given, each field is also appended to it as ``(field, frame index,
    first raw element)``, so a caller that must find the field again in the live page (assisted
    autofill) knows which frame it came from. The result itself is unchanged.
    """
    adapter = _detect_adapter(page_url, frames)
    notes: list[str] = []
    sign_in_page = False

    # Walk the controls in page order, grouping radio buttons and checkboxes that share a name.
    entries: list[list[tuple[int, RawElement]]] = []
    groups: dict[tuple[int, int, str, str], list[tuple[int, RawElement]]] = {}
    for frame_index, frame in enumerate(frames):
        for element in frame.elements:
            if element.type == "password":
                sign_in_page = True
            kind = _kind(element)
            if kind is None:
                continue
            member = (frame_index, element)
            if kind in ("radio", "checkbox") and element.name:
                key = (frame_index, element.form, element.type, element.name)
                if key in groups:
                    groups[key].append(member)
                    continue
                groups[key] = [member]
                entries.append(groups[key])
            else:
                entries.append([member])

    fields: list[FormField] = []
    dropdowns_not_opened = 0
    for members in entries:
        elements = [m[1] for m in members]
        first = elements[0]
        kind = _kind(first)
        assert kind is not None  # filtered out above
        grouped = kind in ("radio", "checkbox") and len(elements) > 1

        if kind == "radio" or grouped:
            raw_label = first.question or _humanize(first.name)
        elif kind == "checkbox":
            raw_label = first.label or first.question or _humanize(first.name or first.id)
        elif kind == "file" and first.question and _UPLOAD_VERB.match(first.label):
            raw_label = first.question  # the label is just the button's text ("Attach"); the question names the file
        else:
            raw_label = first.label or first.question or first.placeholder or _humanize(first.name or first.id)
        label, marked = _strip_required_marker(raw_label)
        label = label or "(unlabelled field)"
        required = marked or any(e.required or e.aria_required for e in elements)

        options = _options(elements, kind, notes, label)
        unavailable = kind == "select" and first.tag != "select" and not (first.role == "listbox" and options)
        dropdowns_not_opened += unavailable
        placeholder = first.placeholder if kind in ("text", "email", "phone", "url", "number", "textarea") else ""
        fields.append(
            FormField(
                label=label[:MAX_LABEL],
                type=kind,
                required=required,
                category=_category(adapter, first),
                id=None if grouped else first.id or None,  # a group is identified by its name
                name=first.name or None,
                options=options,
                options_unavailable=unavailable,
                multiple=(kind == "checkbox" and grouped) or (kind in ("select", "file") and first.multiple),
                custom=_custom_kind(first, kind),
                placeholder=placeholder if placeholder and placeholder != label else None,
                description=first.description or None,
                accept=first.accept or None if kind == "file" else None,
            )
        )
        if located is not None:
            located.append((fields[-1], members[0][0], first))

    if len(fields) > MAX_FIELDS:
        notes.append(f"The page has more than {MAX_FIELDS} fields; only the first {MAX_FIELDS} are listed.")
        fields = fields[:MAX_FIELDS]
        if located is not None:
            del located[MAX_FIELDS:]
    if any(frame.truncated for frame in frames):
        notes.append("The page has a very large number of controls; only the first ones were read.")
    if sign_in_page:
        notes.append(
            "The page has a password field, so it may be a sign-in page rather than the application form. "
            "Sign in in the browser window, then inspect again."
        )
    if dropdowns_not_opened:
        notes.append(
            f"{dropdowns_not_opened} dropdown(s) only load their choices when opened. Inspection never opens "
            "or clicks anything, so those choices are not listed."
        )
    if fields:
        if adapter is UNKNOWN:
            notes.append("This page was not recognised as a Greenhouse form, so its fields are read generically.")
        if any(frame.scope == "document" for frame in frames if frame.elements):
            notes.append("No <form> element was found, so every visible field on the page is listed.")
    elif not sign_in_page:
        notes.append(
            "No application form fields were found. The page may need you to sign in, the form may not have "
            "finished loading, or the application may be on another page (look for an “Apply” button). "
            "Check the browser window, then inspect again."
        )

    return ApplicationInspection(
        url=requested_url,
        page_url=page_url,
        page_title=page_title or None,
        ats=adapter.name,
        opened_new_tab=opened_new_tab,
        form_found=bool(fields),
        fields=fields,
        notes=notes,
        inspected_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )


# ----------------------------------------------------------------------------- reading a live page


def _closed_or(exc: Exception, message: str) -> Exception:
    if is_browser_closed_error(exc):
        return BrowserClosedError("The browser window was closed.")
    first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return InspectionError(f"{message}: {first}")


def _check_inspectable(url: str) -> None:
    scheme = urlsplit(url).scheme.lower()
    if url.startswith("chrome-error:"):
        raise InspectionError("The application page did not load (the browser is showing an error page).")
    if scheme not in ("http", "https", "about"):
        raise InspectionError(
            f"The tab is showing a {scheme or 'non-web'} page, which can't be inspected. "
            "Open the application page again and retry."
        )


def collect_frame_pairs(page: Any) -> list[tuple[Any, RawFrame]]:
    """Run the read-only collector in the page's main frame and in embedded ATS frames only.

    Returns each page frame with what was read from it. A frame that could not be read is left
    out, so a position in this list is not a position in ``page.frames``: keep the pairs together.
    """
    main = page.main_frame
    targets = [main] + [f for f in page.frames if f is not main and _adapter_for_url(f.url) is not None]
    frames: list[tuple[Any, RawFrame]] = []
    for frame in targets:
        try:
            payload = frame.evaluate(COLLECTOR_JS, {"scopeSelectors": _all_scope_selectors()})
            frames.append((frame, RawFrame.model_validate(payload)))
        except ValidationError:
            if frame is main:
                raise InspectionError("The page returned data that could not be read.") from None
        except Exception as exc:
            if frame is main or is_browser_closed_error(exc):
                raise _closed_or(exc, "The page could not be inspected") from exc
            # an embedded frame that went away mid-read is simply skipped
    return frames


def collect_frames(page: Any) -> list[RawFrame]:
    return [raw for _, raw in collect_frame_pairs(page)]


def inspect_page(page: Any, *, requested_url: str, opened_new_tab: bool) -> ApplicationInspection:
    """Inspect ``page`` (a tab this program opened) without changing it.

    Raises ``BrowserClosedError`` if the browser was closed and ``InspectionError`` if the page
    could not be read. A page with no form is a normal (empty) result, not an error.
    """
    try:
        _check_inspectable(page.url)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=LOAD_TIMEOUT_MS)
        except Exception as exc:
            if is_browser_closed_error(exc):
                raise
            # a page that is slow to finish loading is read as it is
        frames = collect_frames(page)
        # Single-page apps render forms late: wait until fields appear and stop changing.
        previous = -1
        for _ in range(SETTLE_POLLS):
            count = sum(len(f.elements) for f in frames)
            if count and count == previous:
                break
            previous = count
            page.wait_for_timeout(POLL_MS)
            frames = collect_frames(page)
        page_url = page.url
        _check_inspectable(page_url)
        try:
            title = page.title()
        except Exception:
            title = ""
    except BrowserError:
        raise
    except Exception as exc:
        raise _closed_or(exc, "The page could not be inspected") from exc
    return build_inspection(
        frames,
        requested_url=requested_url,
        page_url=page_url,
        page_title=_text(title, MAX_LABEL) or None,
        opened_new_tab=opened_new_tab,
    )
