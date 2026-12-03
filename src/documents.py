"""Find and validate the resume file that may be uploaded to an application.

Pure file handling: no browser, no network, no database. The only file ever offered for upload is
the profile's ``master_resume``, and only after every check below passes. The path comes from the
user's own configuration, and it is still *not* trusted:

* it must be a plain path (no control characters, no ``..`` part, no drive-relative or
  alternate-data-stream tricks, no network share);
* it must lie inside an approved documents folder (``JOB_AGENT_DOCUMENT_DIRS``, default ``resume``),
  checked on the path as written *and* after following links, and no folder or file on the way
  below that folder may be a symbolic link or junction;
* it must be a regular file with an allowed extension, between 1 byte and ``MAX_RESUME_BYTES``,
  whose first bytes really are what the extension says (a PDF must start like a PDF...).

Nothing here logs, and no error message contains the path, the folder or the file's contents. The
file name alone (which the application page will also see) is the only identifying detail returned.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from src.models import StrictModel

#: Largest resume that will be uploaded. Application sites typically cap uploads at 2-10 MB.
MAX_RESUME_BYTES = 10 * 1024 * 1024
MAX_PATH_LENGTH = 500
MAX_NAME_LENGTH = 200

PDF = "application/pdf"
DOC = "application/msword"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
RTF = "application/rtf"
TXT = "text/plain"

#: Allowed extensions and the one MIME type each stands for.
RESUME_TYPES: dict[str, str] = {".pdf": PDF, ".docx": DOCX, ".doc": DOC, ".rtf": RTF, ".txt": TXT}

ResumeProblemCode = str  # one of the codes raised below, listed for the API in RESUME_PROBLEMS
RESUME_PROBLEMS = (
    "not_configured",
    "invalid_path",
    "path_traversal",
    "outside_allowed_directory",
    "symlink",
    "not_found",
    "not_a_file",
    "bad_extension",
    "empty",
    "too_large",
    "type_mismatch",
    "unreadable",
)


class ResumeError(Exception):
    """The resume cannot be used. ``code`` says why; the message is safe to show (it has no path)."""

    def __init__(self, code: ResumeProblemCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ResumeInfo(StrictModel):
    """What the user is shown before uploading: the file's name, size and type. Never its path."""

    name: str
    size: int
    mime_type: str
    #: SHA-256 of the file, so a file that changed after it was reviewed is not uploaded.
    sha256: str


@dataclass(frozen=True)
class ResumeFile:
    """A validated resume, read once. ``content`` is exactly what will be uploaded."""

    info: ResumeInfo
    content: bytes = field(repr=False)


# ----------------------------------------------------------------------------- the path


def _read_bytes(path: str, limit: int) -> bytes:
    """Read at most ``limit`` bytes (a single place to read from, so tests can guard it)."""
    with open(path, "rb") as handle:
        return handle.read(limit)


def _within(path: str, root: str) -> bool:
    """True when ``path`` is strictly inside ``root`` (both absolute and normalised)."""
    path, root = os.path.normcase(path), os.path.normcase(root)
    try:
        return os.path.commonpath([path, root]) == root and path != root
    except ValueError:  # different drives
        return False


def _is_link(path: str) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def resolve_resume_path(master_resume: str | None, allowed_dirs: Sequence[Path | str]) -> str:
    """The absolute path of the resume, after every path check. Raises ``ResumeError``."""
    if master_resume is None or not master_resume.strip():
        raise ResumeError(
            "not_configured",
            "Your profile has no resume file. Set master_resume in your profile to a file in the approved resume folder.",
        )
    raw = master_resume.strip()
    if len(raw) > MAX_PATH_LENGTH or re.search(r"[\x00-\x1f\x7f]", raw):
        raise ResumeError("invalid_path", "The resume location in your profile is not a valid file path.")
    if raw.startswith(("\\\\", "//")):
        raise ResumeError("outside_allowed_directory", "A resume on a network share cannot be used.")
    after_drive = raw[2:] if re.match(r"^[A-Za-z]:", raw) else raw
    if ":" in after_drive or after_drive.startswith("~"):
        raise ResumeError("invalid_path", "The resume location in your profile is not a valid file path.")
    if re.match(r"^[A-Za-z]:(?![\\/])", raw):
        raise ResumeError("invalid_path", "The resume location in your profile is not a valid file path.")
    if any(part == ".." for part in re.split(r"[\\/]+", raw)):
        raise ResumeError("path_traversal", "The resume location must not contain “..”.")

    candidate = os.path.abspath(raw)  # relative paths are relative to the project folder, like the other config paths
    for directory in allowed_dirs:
        root = os.path.abspath(str(directory))
        if not _within(candidate, root):
            continue
        # no link on the way: not the file itself, and no folder between the approved folder and it
        current = root
        for part in Path(os.path.relpath(candidate, root)).parts:
            current = os.path.join(current, part)
            if _is_link(current):
                raise ResumeError("symlink", "The resume must not be, or be inside, a symbolic link.")
        if not _within(os.path.realpath(candidate), os.path.realpath(root)):
            raise ResumeError("outside_allowed_directory", "The resume must be inside the approved resume folder.")
        return candidate
    raise ResumeError("outside_allowed_directory", "The resume must be inside the approved resume folder.")


# ----------------------------------------------------------------------------- the contents


def sniff_type(content: bytes, extension: str) -> bool:
    """True when the bytes look like what ``extension`` says the file is."""
    if extension == ".pdf":
        return b"%PDF-" in content[:1024]
    if extension == ".doc":
        return content[:8] == bytes.fromhex("D0CF11E0A1B11AE1")
    if extension == ".rtf":
        return content[:5] == b"{\\rtf"
    if extension == ".docx":
        if content[:4] != b"PK\x03\x04":
            return False
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                names = archive.namelist()
        except (zipfile.BadZipFile, OSError):
            return False
        return "[Content_Types].xml" in names and any(name.startswith("word/") for name in names)
    if extension == ".txt":
        if b"\x00" in content:
            return False
        try:
            content.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return True
    return False


def _megabytes(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MB"


def safe_name(path: str) -> str:
    """The file's own name with control characters removed (the page sees this name)."""
    name = re.sub(r"[\x00-\x1f\x7f]", "", os.path.basename(path)).strip()
    return name[:MAX_NAME_LENGTH]


def load_resume(
    master_resume: str | None,
    allowed_dirs: Sequence[Path | str],
    *,
    max_bytes: int = MAX_RESUME_BYTES,
) -> ResumeFile:
    """Validate ``master_resume`` and read it. Raises ``ResumeError`` with a user-safe message."""
    path = resolve_resume_path(master_resume, allowed_dirs)
    try:
        status = os.stat(path)
    except FileNotFoundError:
        raise ResumeError("not_found", "The resume file was not found in the approved resume folder.") from None
    except OSError:
        raise ResumeError("unreadable", "The resume file could not be read.") from None
    if not stat.S_ISREG(status.st_mode):
        raise ResumeError("not_a_file", "The resume location is not a regular file (it is a folder or a special file).")
    extension = os.path.splitext(path)[1].lower()
    if extension not in RESUME_TYPES:
        allowed = ", ".join(sorted(RESUME_TYPES))
        raise ResumeError("bad_extension", f"The resume must be one of these file types: {allowed}.")
    if status.st_size == 0:
        raise ResumeError("empty", "The resume file is empty.")
    if status.st_size > max_bytes:
        raise ResumeError(
            "too_large",
            f"The resume file is {_megabytes(status.st_size)}, which is over the {_megabytes(max_bytes)} limit.",
        )
    try:
        content = _read_bytes(path, max_bytes + 1)
    except OSError:
        raise ResumeError("unreadable", "The resume file could not be read.") from None
    if len(content) > max_bytes:  # it grew while it was being read
        raise ResumeError("too_large", f"The resume file is over the {_megabytes(max_bytes)} limit.")
    if not content:
        raise ResumeError("empty", "The resume file is empty.")
    if not sniff_type(content, extension):
        raise ResumeError(
            "type_mismatch",
            f"The resume's contents are not what its “{extension}” name says (it may be renamed or damaged).",
        )
    info = ResumeInfo(
        name=safe_name(path),
        size=len(content),
        mime_type=RESUME_TYPES[extension],
        sha256=hashlib.sha256(content).hexdigest(),
    )
    return ResumeFile(info=info, content=content)
