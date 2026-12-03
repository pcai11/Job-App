"""Tests for finding and validating the resume (``src.documents``). Only temporary files are used."""

from __future__ import annotations

import hashlib
import io
import os
import sys
import zipfile
from pathlib import Path

import pytest

from src import documents
from src.documents import (
    MAX_RESUME_BYTES,
    RESUME_TYPES,
    ResumeError,
    load_resume,
    resolve_resume_path,
    safe_name,
    sniff_type,
)

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def docx_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<w:document/>")
    return buffer.getvalue()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    directory = tmp_path / "resume"
    directory.mkdir()
    return directory


def write(folder: Path, name: str, content: bytes) -> Path:
    path = folder / name
    path.write_bytes(content)
    return path


def error_of(master_resume: str | None, folder: Path, **kw: object) -> ResumeError:
    with pytest.raises(ResumeError) as caught:
        load_resume(master_resume, [folder], **kw)  # type: ignore[arg-type]
    return caught.value


def can_symlink(tmp_path: Path) -> bool:
    target = tmp_path / "probe-target"
    target.write_text("x")
    try:
        (tmp_path / "probe-link").symlink_to(target)
    except (OSError, NotImplementedError):
        return False
    return True


# ----------------------------------------------------------------------------- a valid resume


def test_a_valid_pdf_is_loaded_with_its_name_size_type_and_hash(folder: Path) -> None:
    path = write(folder, "Alex Rivera Resume.pdf", PDF_BYTES)

    resume = load_resume(str(path), [folder])

    assert resume.info.name == "Alex Rivera Resume.pdf"
    assert (resume.info.size, resume.info.mime_type) == (len(PDF_BYTES), "application/pdf")
    assert resume.info.sha256 == hashlib.sha256(PDF_BYTES).hexdigest() and resume.content == PDF_BYTES


@pytest.mark.parametrize(
    ("name", "content", "mime"),
    [
        ("r.docx", docx_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("r.doc", bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 50, "application/msword"),
        ("r.rtf", b"{\\rtf1\\ansi Hello}", "application/rtf"),
        ("r.txt", "Plain résumé text\n".encode(), "text/plain"),
        ("R.PDF", PDF_BYTES, "application/pdf"),  # the extension is case-insensitive
    ],
)
def test_every_allowed_type_is_accepted_when_the_contents_match(folder: Path, name: str, content: bytes, mime: str) -> None:
    assert load_resume(str(write(folder, name, content)), [folder]).info.mime_type == mime


def test_a_relative_path_is_resolved_like_the_other_config_paths(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(folder, "me.pdf", PDF_BYTES)
    monkeypatch.chdir(folder.parent)

    assert load_resume("resume/me.pdf", ["resume"]).info.name == "me.pdf"
    assert load_resume("resume\\me.pdf", ["resume"]).info.name == "me.pdf" or os.sep == "/"


def test_the_allowed_extensions_are_exactly_these() -> None:
    assert sorted(RESUME_TYPES) == [".doc", ".docx", ".pdf", ".rtf", ".txt"]


# ----------------------------------------------------------------------------- missing configuration and files


@pytest.mark.parametrize("value", [None, "", "   "])
def test_a_profile_without_a_resume_is_reported(folder: Path, value: str | None) -> None:
    assert error_of(value, folder).code == "not_configured"


def test_a_missing_file_is_reported_without_its_path(folder: Path) -> None:
    error = error_of(str(folder / "nope.pdf"), folder)

    assert error.code == "not_found" and str(folder) not in error.message and "nope" not in error.message


def test_a_directory_is_not_a_file(folder: Path) -> None:
    (folder / "sub.pdf").mkdir()

    assert error_of(str(folder / "sub.pdf"), folder).code == "not_a_file"


def test_the_approved_folder_itself_is_not_a_resume(folder: Path) -> None:
    assert error_of(str(folder), folder).code == "outside_allowed_directory"


# ----------------------------------------------------------------------------- type and size


@pytest.mark.parametrize("name", ["resume.exe", "resume.html", "resume.pdf.exe", "resume", "resume.zip", ".pdf.js"])
def test_other_extensions_are_rejected(folder: Path, name: str) -> None:
    assert error_of(str(write(folder, name, PDF_BYTES)), folder).code == "bad_extension"


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("fake.pdf", b"MZ\x90\x00 not a pdf"),  # a program renamed to .pdf
        ("fake.pdf", docx_bytes()),  # another document type
        ("fake.docx", PDF_BYTES),
        ("fake.docx", b"PK\x03\x04 truncated"),  # not a real zip
        ("fake.docx", b"PK\x05\x06" + b"\x00" * 18),  # an empty zip
        ("fake.doc", PDF_BYTES),
        ("fake.rtf", b"plain text"),
        ("fake.txt", b"has a \x00 null byte"),
        ("fake.txt", b"\xff\xfe\x00\x80 not utf-8"),
    ],
)
def test_a_file_whose_contents_do_not_match_its_extension_is_rejected(folder: Path, name: str, content: bytes) -> None:
    error = error_of(str(write(folder, name, content)), folder)

    assert error.code == "type_mismatch"
    assert "contents" in error.message


def test_a_zip_that_is_not_a_word_document_is_rejected(folder: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notes.txt", "hello")

    assert error_of(str(write(folder, "x.docx", buffer.getvalue())), folder).code == "type_mismatch"


def test_an_empty_file_is_rejected(folder: Path) -> None:
    assert error_of(str(write(folder, "empty.pdf", b"")), folder).code == "empty"


def test_an_oversized_file_is_rejected_by_size_before_it_is_read(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write(folder, "big.pdf", PDF_BYTES + b"0" * 2000)
    monkeypatch.setattr(documents, "_read_bytes", lambda *a: pytest.fail("an oversized file must not be read"))

    error = error_of(str(path), folder, max_bytes=1000)

    assert error.code == "too_large" and "limit" in error.message


def test_the_default_limit_is_ten_megabytes_and_the_boundary_is_inclusive(folder: Path) -> None:
    assert MAX_RESUME_BYTES == 10 * 1024 * 1024
    exact = write(folder, "exact.pdf", PDF_BYTES + b"0" * (500 - len(PDF_BYTES)))

    assert load_resume(str(exact), [folder], max_bytes=500).info.size == 500
    assert error_of(str(write(folder, "over.pdf", PDF_BYTES + b"0" * (501 - len(PDF_BYTES)))), folder, max_bytes=500).code == "too_large"


def test_a_file_that_grows_while_it_is_read_is_rejected(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write(folder, "grow.pdf", PDF_BYTES)
    monkeypatch.setattr(documents, "_read_bytes", lambda p, limit: b"x" * limit)

    assert error_of(str(path), folder, max_bytes=len(PDF_BYTES) + 10).code == "too_large"


def test_a_read_error_is_reported_without_details(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write(folder, "locked.pdf", PDF_BYTES)

    def refuse(*args: object) -> bytes:
        raise PermissionError(f"secret detail about {path}")

    monkeypatch.setattr(documents, "_read_bytes", refuse)

    error = error_of(str(path), folder)

    assert error.code == "unreadable" and "secret" not in error.message and str(folder) not in error.message


# ----------------------------------------------------------------------------- where it may come from


@pytest.mark.parametrize(
    "value",
    [
        "../outside.pdf",
        "..\\outside.pdf",
        "resume/../../outside.pdf",
        "{folder}/../outside.pdf",
        "{folder}\\..\\outside.pdf",
        "{folder}/sub/../../outside.pdf",
        "..",
    ],
)
def test_path_traversal_is_rejected(folder: Path, value: str) -> None:
    write(folder.parent, "outside.pdf", PDF_BYTES)

    assert error_of(value.format(folder=folder), folder).code == "path_traversal"


def test_a_file_outside_the_approved_folder_is_rejected(folder: Path, tmp_path: Path) -> None:
    outside = write(tmp_path, "outside.pdf", PDF_BYTES)

    error = error_of(str(outside), folder)

    assert error.code == "outside_allowed_directory" and str(tmp_path) not in error.message


def test_a_sibling_folder_with_the_same_prefix_is_not_inside(folder: Path, tmp_path: Path) -> None:
    sibling = tmp_path / "resume-private"
    sibling.mkdir()

    assert error_of(str(write(sibling, "me.pdf", PDF_BYTES)), folder).code == "outside_allowed_directory"


def test_any_of_several_approved_folders_may_hold_the_resume(folder: Path, tmp_path: Path) -> None:
    other = tmp_path / "docs"
    other.mkdir()
    path = write(other, "me.pdf", PDF_BYTES)

    assert load_resume(str(path), [folder, other]).info.name == "me.pdf"
    assert error_of_dirs(str(path), []).code == "outside_allowed_directory"


def error_of_dirs(value: str, dirs: list[Path]) -> ResumeError:
    with pytest.raises(ResumeError) as caught:
        load_resume(value, dirs)
    return caught.value


@pytest.mark.parametrize(
    "value",
    [
        "\\\\server\\share\\me.pdf",
        "//server/share/me.pdf",
    ],
)
def test_network_paths_are_rejected(folder: Path, value: str) -> None:
    assert error_of(value, folder).code == "outside_allowed_directory"


@pytest.mark.parametrize("value", ["me.pdf:stream", "C:me.pdf", "~/me.pdf", "a\x00b.pdf", "a\nb.pdf", "x" * 600 + ".pdf", "C:\\x\\y.pdf:zone"])
def test_malformed_paths_are_rejected(folder: Path, value: str) -> None:
    assert error_of(value, folder).code == "invalid_path"


def test_text_that_is_not_a_path_never_leaks_into_the_error(folder: Path) -> None:
    error = error_of("SECRET RESUME TEXT\nWith several lines of private career history", folder)

    assert error.code == "invalid_path" and "SECRET" not in error.message


@pytest.mark.skipif(sys.platform != "win32", reason="Windows reserved/alternate names")
def test_windows_stream_names_are_rejected(folder: Path) -> None:
    assert error_of(str(folder / "me.pdf") + "::$DATA", folder).code == "invalid_path"


def test_a_symlink_to_a_file_outside_the_folder_is_rejected(folder: Path, tmp_path: Path) -> None:
    if not can_symlink(tmp_path):
        pytest.skip("symbolic links are not available here")
    outside = write(tmp_path, "secret.pdf", PDF_BYTES)
    (folder / "link.pdf").symlink_to(outside)

    assert error_of(str(folder / "link.pdf"), folder).code == "symlink"


def test_a_symlink_to_another_file_inside_the_folder_is_still_rejected(folder: Path, tmp_path: Path) -> None:
    if not can_symlink(tmp_path):
        pytest.skip("symbolic links are not available here")
    real = write(folder, "real.pdf", PDF_BYTES)
    (folder / "alias.pdf").symlink_to(real)

    assert error_of(str(folder / "alias.pdf"), folder).code == "symlink"


def test_a_file_inside_a_symlinked_subfolder_is_rejected(folder: Path, tmp_path: Path) -> None:
    if not can_symlink(tmp_path):
        pytest.skip("symbolic links are not available here")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    write(outside, "me.pdf", PDF_BYTES)
    (folder / "sub").symlink_to(outside, target_is_directory=True)

    assert error_of(str(folder / "sub" / "me.pdf"), folder).code == "symlink"


def test_an_approved_folder_that_is_itself_a_link_is_trusted_configuration(folder: Path, tmp_path: Path) -> None:
    if not can_symlink(tmp_path):
        pytest.skip("symbolic links are not available here")
    write(folder, "me.pdf", PDF_BYTES)
    link = tmp_path / "docs-link"
    link.symlink_to(folder, target_is_directory=True)

    assert load_resume(str(link / "me.pdf"), [link]).info.name == "me.pdf"


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows feature")
def test_a_junction_inside_the_folder_is_rejected(folder: Path, tmp_path: Path) -> None:
    import subprocess

    outside = tmp_path / "elsewhere"
    outside.mkdir()
    write(outside, "me.pdf", PDF_BYTES)
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(folder / "jct"), str(outside)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("junctions could not be created here")

    assert error_of(str(folder / "jct" / "me.pdf"), folder).code == "symlink"


# ----------------------------------------------------------------------------- helpers


def test_sniffing_is_strict_about_the_extension() -> None:
    assert sniff_type(PDF_BYTES, ".pdf") and not sniff_type(PDF_BYTES, ".docx") and not sniff_type(b"", ".pdf")
    assert not sniff_type(PDF_BYTES, ".exe")


def test_the_name_the_page_sees_is_the_files_own_name_without_control_characters() -> None:
    assert safe_name(str(Path("a") / "b" / "My\x07 Resume.pdf")) == "My Resume.pdf"
    assert len(safe_name("x" * 500 + ".pdf")) == 200


def test_resolving_a_path_returns_an_absolute_path_inside_the_folder(folder: Path) -> None:
    path = write(folder, "me.pdf", PDF_BYTES)

    assert Path(resolve_resume_path(str(path), [folder])) == path
    assert Path(resolve_resume_path(f"  {path}  ", [folder])) == path  # surrounding spaces are ignored


def test_the_resume_object_does_not_print_its_contents(folder: Path) -> None:
    resume = load_resume(str(write(folder, "me.pdf", PDF_BYTES)), [folder])

    assert "%PDF" not in repr(resume) and "%PDF" not in str(resume)
