"""Assisted resume upload: attach the user's resume to a standard file input of the open application.

This is the only place in the project that uploads a file, and it does exactly one thing:
``locator.set_input_files`` on one ``<input type="file">``, once per explicit request. It never
clicks, types, selects, checks, navigates or submits, and it never opens a file dialog.

* The caller (the API) supplies the file: a resume it validated (``src.documents``) and read
  once. This module is handed the file's *bytes and name*, never a path, so nothing on the page can
  choose what is uploaded and no local path reaches the browser. The page sees only the file name.
* It acts on one field, named by the caller, that the user confirmed for this upload. Approving an
  answer, inspecting, or ordinary autofill never reaches this code.
* The page is re-read first with the same read-only collector as inspection. If the form is not
  exactly the form the answers were prepared for, or the page moved on, nothing is uploaded.
* The field must be a real file input that is (still) the one that was inspected: same label and
  type, same ``accept`` list and ``multiple`` setting, in the same form, enabled, not a directory
  picker, found by its own ``id`` or ``name`` with exactly one match, and it must be a *resume*
  field. A cover-letter or other document field is never given the resume. The resume's type must
  be allowed by the field's ``accept`` list.
* A field that already holds a file is left alone unless the caller names it for replacement. Only
  the number of files is read in the page (never their names or contents).
* Afterwards the field is read back inside the page (name and size compared, nothing returned) and
  the result says whether the page kept the file. A page that clears the input after reading it is
  reported as "unconfirmed", not as uploaded.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from src.browser.autofill import (
    FILL_TIMEOUT_MS,
    AutofillRefusedError,
    _attribute_clause,
    _Live,
    same_page,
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
from src.application_answers import field_key
from src.models import StrictModel

# Run inside the page on the one file input a field resolved to. READ-ONLY: it reports facts about
# the element and how many files it holds; it never returns a file's name, type or contents.
FILE_STATE_JS = r"""
(el) => {
  const isVisible = (node) => {
    try {
      if (typeof node.checkVisibility === 'function') {
        return node.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true });
      }
    } catch (e) { /* fall through to the layout check */ }
    return !!(node.offsetWidth || node.offsetHeight || node.getClientRects().length);
  };
  const tag = el.tagName.toLowerCase();
  const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
  // Styled file pickers hide the real input behind a button or label; count one whose wrapper is shown.
  let counted = el.getAttribute('aria-hidden') !== 'true';
  if (counted && !isVisible(el)) {
    counted = (!!el.labels && Array.from(el.labels).some(isVisible))
      || (!!el.parentElement && isVisible(el.parentElement));
  }
  return {
    tag,
    type,
    accept: el.getAttribute('accept') || '',
    multiple: el.multiple === true,
    directory: el.hasAttribute('webkitdirectory') || el.hasAttribute('directory'),
    disabled: el.disabled === true,
    counted,
    form: Array.from(document.forms).indexOf(el.closest('form')),
    file_count: el.files ? el.files.length : 0,
  };
}
"""

# Run after the upload. Compares the input's first file with the expected name and size inside the
# page and returns one word, never the name.
FILE_VERIFY_JS = r"""
(el, expected) => {
  const files = el.files;
  if (!files || files.length === 0) return 'empty';
  return files.length === 1 && files[0].name === expected.name && files[0].size === expected.size
    ? 'equal' : 'different';
}
"""

#: Every script this module runs in a page (a test checks each for anything that could change one).
PAGE_SCRIPTS = (FILE_STATE_JS, FILE_VERIFY_JS)

#: A live input must be at least this recent an inspection to be trusted (the API enforces it).
INSPECTION_MAX_AGE_SECONDS = 30 * 60

DocumentKind = Literal["resume", "cover_letter", "other"]
UploadStatus = Literal["uploaded", "unconfirmed", "skipped"]
UploadCode = Literal[
    "field_missing",
    "ambiguous",
    "changed",
    "not_resume_field",
    "accept_mismatch",
    "not_uploadable",
    "existing_attachment",
    "navigated",
    "unconfirmed",
    "failed",
]


class UploadRefusedError(AutofillRefusedError):
    """The upload did not start because it would not be safe (the page or form changed, no tab...)."""


# ----------------------------------------------------------------------------- what a field is for

_COVER_LETTER = re.compile(r"\bcover\s*letter\b|\bletter\s+of\s+(interest|motivation)\b", re.IGNORECASE)
_RESUME = re.compile(r"\b(resume|résumé|cv|curriculum\s+vitae)\b", re.IGNORECASE)
_KEY_WORDS = re.compile(r"[^a-z0-9]+")


def classify_upload(field_: FormField) -> DocumentKind:
    """What a file field is for: ``resume``, ``cover_letter`` or ``other`` (including ambiguous).

    From its label and its id/name only. A field that mentions both a resume and a cover letter is
    ``other``: it is never guessed.
    """
    texts = [field_.label, field_.description or ""]
    keys = [_KEY_WORDS.sub(" ", (value or "").lower()).strip() for value in (field_.id, field_.name)]
    text = " ".join([*texts, *keys])
    cover, resume = bool(_COVER_LETTER.search(text)), bool(_RESUME.search(text))
    if cover and resume:
        return "other"
    if cover:
        return "cover_letter"
    return "resume" if resume else "other"


_ACCEPT_TOKEN = re.compile(r"^(\.[a-z0-9][a-z0-9.+_-]*|[a-z]+/([a-z0-9.+_-]+|\*))$")


def _accept_tokens(accept: str | None) -> list[str]:
    tokens = [token.strip().lower() for token in (accept or "").split(",")]
    return [token for token in tokens if _ACCEPT_TOKEN.match(token)]


def normalize_accept(accept: str | None) -> str:
    """The valid tokens of an ``accept`` list, lower-cased and sorted, for comparing two lists."""
    return ",".join(sorted(set(_accept_tokens(accept))))


def accept_allows(accept: str | None, file_name: str, mime_type: str) -> bool:
    """True when a file input with this ``accept`` list takes this file (as the browser would).

    No valid token means no restriction. A token is an extension (``.pdf``), a MIME type
    (``application/pdf``) or a MIME family (``application/*``, ``*/*``).
    """
    tokens = _accept_tokens(accept)
    if not tokens:
        return True
    name, mime = file_name.lower(), mime_type.lower()
    for token in tokens:
        if token.startswith("."):
            if name.endswith(token):
                return True
        elif token == "*/*" or token == mime or (token.endswith("/*") and mime.startswith(token[:-1])):
            return True
    return False


def describe_accept(accept: str | None) -> str | None:
    tokens = _accept_tokens(accept)
    return ", ".join(tokens) if tokens else None


# ----------------------------------------------------------------------------- models


class UploadRequest(StrictModel):
    """The user's explicit go-ahead to upload the resume to one named field."""

    #: Must be true: the request is refused unless it says the user confirmed this upload.
    confirm: Literal[True]
    #: The field to upload to, by its key (from the upload plan). One field per request.
    field_key: str
    #: The file the user reviewed. A file that has changed since is not uploaded.
    file_name: str
    file_size: int
    file_sha256: str
    #: The user agreed to replace a file the field already holds.
    replace_existing: bool = False


class UploadResult(StrictModel):
    """What happened to one upload. Never contains a path or any file content."""

    field_key: str
    label: str
    status: UploadStatus
    code: UploadCode | None = None
    reason: str | None = None
    file_name: str
    file_size: int
    #: True when the field already held a file and the user agreed to replace it.
    replaced: bool = False
    #: True when the field already held a file, so the user can choose to replace it.
    can_replace: bool = False
    #: Always true: the user must review the form themselves.
    manual_review_required: Literal[True] = True
    #: Always false: attaching a file is not submitting the application.
    submitted: Literal[False] = False


@dataclass(frozen=True)
class UploadFile:
    """The file to attach: its name and bytes. There is deliberately no path."""

    name: str
    mime_type: str
    content: bytes = field(repr=False)

    @property
    def size(self) -> int:
        return len(self.content)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


@dataclass(frozen=True)
class UploadTarget:
    """The one field to upload to (built from a stored file-field row by the caller)."""

    field_key: str
    field: FormField
    #: The user confirmed replacing a file the field already holds.
    replace_existing: bool = False


class _LiveFile(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tag: str = ""
    type: str = ""
    accept: str = ""
    multiple: bool = False
    directory: bool = False
    disabled: bool = False
    counted: bool = False
    form: int = -1
    file_count: int = 0


# ----------------------------------------------------------------------------- uploading


def file_selector(field_: FormField) -> str | None:
    """A CSS selector built from the field's own id (or name). None when it has neither."""
    if field_.id:
        return _attribute_clause("id", field_.id)
    clause = _attribute_clause("name", field_.name or "")
    return None if clause is None else f'input[type="file"]{clause}'


def _result(
    target: UploadTarget,
    file: UploadFile,
    status: UploadStatus,
    code: UploadCode | None = None,
    reason: str | None = None,
    *,
    replaced: bool = False,
    can_replace: bool = False,
) -> UploadResult:
    return UploadResult(
        field_key=target.field_key,
        label=target.field.label,
        status=status,
        code=code,
        reason=reason,
        file_name=file.name,
        file_size=file.size,
        replaced=replaced,
        can_replace=can_replace,
    )


def _skipped(target: UploadTarget, file: UploadFile, code: UploadCode, reason: str, **kw: bool) -> UploadResult:
    return _result(target, file, "skipped", code, reason, **kw)


def _upload_one(pairs: list[tuple[Any, Any]], live: dict[str, _Live], target: UploadTarget, file: UploadFile) -> UploadResult:
    found = live.get(target.field_key)
    if found is None:
        return _skipped(target, file, "field_missing", "This upload field is no longer on the page.")
    live_field, expected = found.field, target.field
    if live_field.type != "file" or expected.type != "file" or live_field.label != expected.label:
        return _skipped(target, file, "changed", "This field is not the same as when it was inspected.")
    if (live_field.multiple, normalize_accept(live_field.accept)) != (expected.multiple, normalize_accept(expected.accept)):
        return _skipped(target, file, "changed", "The field's accepted file types changed since it was inspected.")
    if classify_upload(live_field) != "resume" or classify_upload(expected) != "resume":
        return _skipped(
            target, file, "not_resume_field", "Only your resume can be uploaded, and only to a field that asks for a resume."
        )
    if not accept_allows(live_field.accept, file.name, file.mime_type):
        return _skipped(target, file, "accept_mismatch", "This field does not accept the resume's file type.")

    selector = file_selector(live_field)
    if selector is None:
        return _skipped(target, file, "ambiguous", "The field has no id or name, so it cannot be identified safely.")
    locator = pairs[found.frame_index][0].locator(selector)
    count = locator.count()
    if count != 1:
        return _skipped(
            target,
            file,
            "ambiguous" if count > 1 else "field_missing",
            "More than one element on the page matches this field." if count > 1 else "This upload field is no longer on the page.",
        )

    try:
        state = _LiveFile.model_validate(locator.evaluate(FILE_STATE_JS))
    except ValidationError:
        return _skipped(target, file, "changed", "The field on the page is not the kind of field that was inspected.")
    if state.tag != "input" or state.type != "file" or state.directory:
        return _skipped(target, file, "changed", "The field on the page is not a standard file input any more.")
    if state.form != found.raw.form:
        return _skipped(target, file, "changed", "The file input is not in the same form as when it was inspected.")
    if (state.multiple, normalize_accept(state.accept)) != (expected.multiple, normalize_accept(expected.accept)):
        return _skipped(target, file, "changed", "The field's accepted file types changed since it was inspected.")
    if not accept_allows(state.accept, file.name, file.mime_type):
        return _skipped(target, file, "accept_mismatch", "This field does not accept the resume's file type.")
    if state.disabled or not state.counted:
        return _skipped(target, file, "not_uploadable", "The file input is disabled or hidden.")

    existing = state.file_count > 0
    if existing and not target.replace_existing:
        return _skipped(
            target, file, "existing_attachment", "This field already has a file attached, so it was left as it is.", can_replace=True
        )

    locator.set_input_files(
        files={"name": file.name, "mimeType": file.mime_type, "buffer": file.content}, timeout=FILL_TIMEOUT_MS
    )

    try:
        outcome = locator.evaluate(FILE_VERIFY_JS, {"name": file.name, "size": file.size})
    except Exception as exc:
        if is_browser_closed_error(exc):
            raise
        return _result(target, file, "unconfirmed", "unconfirmed", "The file was given to the page but could not be checked afterwards. Check the form.", replaced=existing)
    if outcome == "equal":
        return _result(target, file, "uploaded", replaced=existing)
    if outcome == "empty":
        return _result(
            target, file, "unconfirmed", "unconfirmed",
            "The file was given to the page, but the page cleared the file input afterwards (some forms do that after "
            "reading the file). Check the form in the browser window to see whether the resume is attached.",
            replaced=existing,
        )  # fmt: skip
    return _result(
        target, file, "unconfirmed", "unconfirmed",
        "The page holds a different file in this field than the one that was uploaded. Check the form.", replaced=existing,
    )  # fmt: skip


def upload_to_page(
    page: Any,
    *,
    requested_url: str,
    inspected_page_url: str,
    target: UploadTarget,
    file: UploadFile,
    expected_keys: set[str],
    form_check: Callable[[ApplicationInspection], None] | None = None,
) -> UploadResult:
    """Upload ``file`` to the one field ``target`` of ``page``, a tab this program opened and inspected.

    ``form_check`` (the multi-step workflow's) is called with the freshly read form before anything is uploaded
    and may raise ``AutofillRefusedError`` to stop, for example when the form is not the step that was inspected.

    Raises ``UploadRefusedError`` (before anything is uploaded) if the page is not the inspected
    form any more, ``BrowserClosedError`` if the browser went away, and ``InspectionError`` if the
    page could not be read. A problem with the field itself is returned as a skipped result.
    """
    try:
        _check_inspectable(page.url)
        if not same_page(page.url, inspected_page_url):
            raise UploadRefusedError(
                "The page has moved on since it was inspected, so nothing was uploaded. "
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
            raise UploadRefusedError(
                "No application form was found on the page (it may need you to sign in, or it may be showing "
                "a verification challenge). Nothing was uploaded."
            )
        taken: set[str] = set()
        live = {field_key(f, taken): _Live(f, frame_index, raw) for f, frame_index, raw in located}
        if set(live) != expected_keys:
            added, removed = len(set(live) - expected_keys), len(expected_keys - set(live))
            raise UploadRefusedError(
                f"The application form has changed since it was inspected ({added} field(s) added, {removed} "
                "removed or renamed), so nothing was uploaded. Inspect the application again and refresh the answers."
            )
        if form_check is not None:
            form_check(inspection)
        if not same_page(page.url, inspected_page_url):  # the page moved while it was being read
            raise UploadRefusedError("The page changed while it was being read, so nothing was uploaded.")

        try:
            result = _upload_one(pairs, live, target, file)
        except Exception as exc:
            if is_browser_closed_error(exc):
                raise
            # A stale or detached element, or an input that stopped accepting files: record it.
            return _skipped(target, file, "failed", "The field changed or went away while the file was being attached.")
        if not same_page(page.url, inspected_page_url) and result.status != "skipped":
            return _result(
                target, file, "unconfirmed", "navigated",
                "The page moved on after the file was attached (it may have submitted or changed itself). "
                "Check the browser window.",
                replaced=result.replaced,
            )  # fmt: skip
        return result
    except BrowserError:
        raise
    except Exception as exc:
        if is_browser_closed_error(exc):
            raise BrowserClosedError("The browser window was closed.") from exc
        first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        raise InspectionError(f"The page could not be read for the upload: {first}") from exc
