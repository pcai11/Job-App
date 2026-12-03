"""Tests for the resume upload endpoints (GET upload-plan, POST upload-resume).

The browser is a real ``BrowserManager`` over the fake Playwright: no browser starts, the fake page
records every upload (never the bytes) and refuses and logs everything else. The resume is a temporary
file in a temporary "approved folder"; the real ``resume/`` folder, ``profile.json`` and ``jobs.db`` are
never touched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fake_playwright import Rig
from src.api.app import create_app
from src.api.deps import get_answer_generator, get_browser_manager
from src.browser.manager import BrowserManager

JOB_URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"
OTHER_URL = "https://boards.greenhouse.io/example/jobs/2?gh_jid=2"
PDF = b"%PDF-1.4\n% synthetic resume used only by tests\n%%EOF\n"
SECRET_MARKER = "synthetic resume used only by tests"

PROFILE = {
    "personal": {"full_name": "Alex Rivera", "email": "alex@example.test", "phone": "+1 555 0100", "location": "Springfield, IL",
                 "linkedin_url": None, "website_url": None},
    "education": [], "employment": [], "technical_skills": ["Python"], "approved_answers": [],
}  # fmt: skip


def control(**kw: object) -> dict:
    return {"tag": "input", "type": "text", **kw}


def file_control(**kw: object) -> dict:
    return {"tag": "input", "type": "file", **kw}


def page_payload(url: str = JOB_URL, extra: list[dict] | None = None) -> dict:
    elements = [
        control(id="first_name", name="first_name", label="First Name *", required=True),
        control(id="email", name="email", type="email", label="Email *", required=True),
        file_control(id="resume", name="resume", label="Resume/CV *", required=True, accept=".pdf,.doc,.docx"),
        file_control(id="cover_letter", name="cover_letter", label="Cover Letter"),
        file_control(id="portfolio", name="portfolio", label="Portfolio", multiple=True),
        file_control(id="resume_docx", name="resume_docx", label="Resume (Word only)", accept=".docx"),
        *(extra or []),
    ]
    return {"frame_url": url, "title": "Apply", "scope": "selector", "matched_selectors": ["#application_form"],
            "truncated": False, "elements": elements}  # fmt: skip


class Env:
    def __init__(self, client: TestClient, rig: Rig, manager: BrowserManager, docs: Path, profile_path: Path) -> None:
        self.client, self.rig, self.manager, self.docs, self.profile_path = client, rig, manager, docs, profile_path
        self.context = rig.playwright.context
        self.database = Path(os.environ["JOB_AGENT_DATABASE"])
        self.job: dict = {}
        self.answers: dict[str, dict] = {}
        self.resume = docs / "resume.pdf"

    def set_profile(self, **changes: object) -> None:
        self.profile_path.write_text(json.dumps({**PROFILE, **changes}), encoding="utf-8")

    def create_job(self, url: str = JOB_URL) -> dict:
        response = self.client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer", "description": "d", "url": url})
        assert response.status_code == 201, response.text
        return response.json()

    def inspect(self, job: dict | None = None) -> dict:
        job = job or self.job
        assert self.client.post(f"/api/jobs/{job['id']}/open-application").status_code == 200
        response = self.client.post(f"/api/jobs/{job['id']}/inspect-application")
        assert response.status_code == 200, response.text
        return response.json()

    def prepare(self, inspection: dict, job: dict | None = None) -> None:
        job = job or self.job
        response = self.client.post(f"/api/jobs/{job['id']}/application-answers/prepare", json={"inspection": inspection})
        assert response.status_code == 200, response.text
        self.answers = {a["field"]["label"]: a for a in response.json()["answers"]}

    def ready(self) -> None:
        """Create the job, open and inspect its application and prepare its answers."""
        self.job = self.create_job()
        self.prepare(self.inspect())

    def key(self, label: str) -> str:
        return self.answers[label]["field_key"]

    def plan(self, job: dict | None = None, **kw: object):
        return self.client.get(f"/api/jobs/{(job or self.job)['id']}/upload-plan", **kw)

    def info(self) -> dict:
        data = self.resume.read_bytes()
        return {"file_name": self.resume.name, "file_size": len(data), "file_sha256": hashlib.sha256(data).hexdigest()}

    def upload(self, label: str = "Resume/CV", job: dict | None = None, **body: object):
        job = job or self.job
        payload = {"confirm": True, "field_key": self.key(label), **self.info(), **body}
        return self.client.post(f"/api/jobs/{job['id']}/upload-resume", json=payload)

    def rows(self, table: str) -> list[tuple]:
        with sqlite3.connect(self.database) as connection:
            return connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()

    @property
    def page(self):
        return self.context.pages[0]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    docs = tmp_path / "documents"
    docs.mkdir()
    (docs / "resume.pdf").write_bytes(PDF)
    monkeypatch.setenv("JOB_AGENT_DOCUMENT_DIRS", str(docs))
    rig = Rig(tmp_path / "work" / "browser-profile")
    rig.playwright.context.sites[JOB_URL] = {"title": "Apply", "main": page_payload()}
    rig.playwright.context.sites[OTHER_URL] = {"title": "Apply 2", "main": page_payload(OTHER_URL)}
    profile_path = Path(os.environ["JOB_AGENT_PROFILE"])
    profile_path.write_text(json.dumps({**PROFILE, "master_resume": str(docs / "resume.pdf")}), encoding="utf-8")
    manager = BrowserManager(lambda: rig.settings, starter=rig.starter, idle_check_seconds=30)
    app = create_app()
    app.dependency_overrides[get_browser_manager] = lambda: manager

    def no_ai():
        raise AssertionError("uploading must never ask the AI for anything")

    app.dependency_overrides[get_answer_generator] = no_ai
    try:
        with TestClient(app, base_url="http://localhost") as client:
            yield Env(client, rig, manager, docs, profile_path)
    finally:
        manager.close()


def by_label(plan: dict) -> dict[str, dict]:
    return {f["label"]: f for f in plan["fields"]}


# ----------------------------------------------------------------------------- the plan


def test_the_plan_shows_the_resume_and_each_file_field_without_any_path(env: Env) -> None:
    env.ready()

    response = env.plan()

    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["resume"] == {"name": "resume.pdf", "size": len(PDF), "mime_type": "application/pdf", "sha256": hashlib.sha256(PDF).hexdigest()}
    assert plan["resume_problem"] is None and plan["submitted"] is False and plan["max_resume_bytes"] == 10 * 1024 * 1024
    assert plan["allowed_extensions"] == [".doc", ".docx", ".pdf", ".rtf", ".txt"]
    fields = by_label(plan)
    assert list(fields) == ["Resume/CV", "Cover Letter", "Portfolio", "Resume (Word only)"]
    resume = fields["Resume/CV"]
    assert (resume["eligible"], resume["document"], resume["required"], resume["multiple"], resume["accept"]) == (True, "resume", True, False, ".pdf, .doc, .docx")
    assert (fields["Cover Letter"]["eligible"], fields["Cover Letter"]["code"], fields["Cover Letter"]["document"]) == (False, "not_resume_field", "cover_letter")
    assert "cover-letter" in fields["Cover Letter"]["reason"]
    assert (fields["Portfolio"]["eligible"], fields["Portfolio"]["document"], fields["Portfolio"]["multiple"]) == (False, "other", True)
    assert (fields["Resume (Word only)"]["eligible"], fields["Resume (Word only)"]["code"]) == (False, "accept_mismatch")
    assert ".docx" in fields["Resume (Word only)"]["reason"] and "PDF" in fields["Resume (Word only)"]["reason"]
    assert str(env.docs) not in response.text and "documents" not in response.text.replace("allowed_extensions", "")


def test_the_plan_reads_the_resume_but_opens_and_changes_nothing(env: Env) -> None:
    env.ready()
    events, tabs = list(env.rig.events), len(env.context.pages)
    answers, jobs = env.rows("application_answers"), env.rows("jobs")

    assert env.plan().status_code == 200

    assert list(env.rig.events) == events and len(env.context.pages) == tabs and env.context.uploaded == []
    assert env.rows("application_answers") == answers and env.rows("jobs") == jobs


def test_the_plan_is_empty_before_answers_are_prepared(env: Env) -> None:
    env.job = env.create_job()

    plan = env.plan().json()

    assert plan["fields"] == [] and plan["resume"]["name"] == "resume.pdf"


def test_a_field_that_left_the_form_is_listed_as_not_eligible(env: Env) -> None:
    env.ready()
    payload = page_payload()
    payload["elements"] = [e for e in payload["elements"] if e.get("id") != "resume_docx"]
    env.context.sites[JOB_URL] = {"title": "Apply", "main": payload}
    env.prepare(env.inspect())  # re-inspected: the Word-only field is gone, its row is kept but marked off-form

    gone = by_label(env.plan().json())["Resume (Word only)"]

    assert (gone["eligible"], gone["code"]) == (False, "off_form")


def test_the_plan_for_an_unknown_job_is_404_and_other_websites_are_refused(env: Env) -> None:
    env.ready()

    assert env.client.get("/api/jobs/9999/upload-plan").status_code == 404
    assert env.plan(headers={"Origin": "https://evil.example"}).status_code == 403
    assert env.plan(headers={"Origin": "http://localhost:5173"}).status_code == 200


# ----------------------------------------------------------------------------- resume problems (plan and upload)


def problem_cases(env: Env) -> list[tuple[str, object, str, int]]:
    """(name, how to break it, expected problem code, expected HTTP status for the upload)."""
    outside = env.docs.parent / "outside.pdf"
    outside.write_bytes(PDF)
    (env.docs / "folder.pdf").mkdir()
    (env.docs / "script.exe").write_bytes(PDF)
    (env.docs / "fake.pdf").write_bytes(b"MZ not a pdf")
    (env.docs / "empty.pdf").write_bytes(b"")
    (env.docs / "huge.pdf").write_bytes(PDF + b"0" * (10 * 1024 * 1024))
    return [
        ("not configured", {"master_resume": None}, "not_configured", 409),
        ("blank", {"master_resume": "  "}, "not_configured", 409),
        ("missing file", {"master_resume": str(env.docs / "nope.pdf")}, "not_found", 409),
        ("directory", {"master_resume": str(env.docs / "folder.pdf")}, "not_a_file", 422),
        ("extension", {"master_resume": str(env.docs / "script.exe")}, "bad_extension", 422),
        ("mime mismatch", {"master_resume": str(env.docs / "fake.pdf")}, "type_mismatch", 422),
        ("empty", {"master_resume": str(env.docs / "empty.pdf")}, "empty", 422),
        ("oversized", {"master_resume": str(env.docs / "huge.pdf")}, "too_large", 413),
        ("traversal", {"master_resume": str(env.docs / ".." / "outside.pdf")}, "path_traversal", 422),
        ("relative traversal", {"master_resume": "../outside.pdf"}, "path_traversal", 422),
        ("outside the folder", {"master_resume": str(outside)}, "outside_allowed_directory", 422),
        ("not a path", {"master_resume": "SECRET RESUME TEXT\nline two of my private history"}, "invalid_path", 422),
    ]


def test_every_resume_problem_is_reported_clearly_without_a_path(env: Env) -> None:
    env.ready()
    for name, change, code, _ in problem_cases(env):
        env.set_profile(**change)  # type: ignore[arg-type]

        response = env.plan()

        assert response.status_code == 200, name
        plan = response.json()
        assert plan["resume"] is None and plan["resume_problem"]["code"] == code, name
        message = plan["resume_problem"]["message"]
        assert str(env.docs) not in message and "SECRET" not in message and "private history" not in message, name
        assert all(f["eligible"] is False for f in plan["fields"] if f["document"] == "resume"), name
        assert by_label(plan)["Resume/CV"]["code"] == "resume_unavailable"


def test_an_upload_with_a_bad_resume_is_refused_with_the_right_status_and_nothing_is_uploaded(env: Env) -> None:
    env.ready()
    info = env.info()  # of the good file
    for name, change, code, status in problem_cases(env):
        env.set_profile(**change)  # type: ignore[arg-type]

        response = env.client.post(
            f"/api/jobs/{env.job['id']}/upload-resume", json={"confirm": True, "field_key": env.key("Resume/CV"), **info}
        )

        assert response.status_code == status, (name, response.text)
        assert str(env.docs) not in response.text and "SECRET" not in response.text, name
    assert env.context.uploaded == []


def test_a_missing_or_broken_profile_is_reported_without_its_path(env: Env) -> None:
    env.ready()
    info = env.info()
    env.profile_path.unlink()

    plan = env.plan().json()
    response = env.client.post(f"/api/jobs/{env.job['id']}/upload-resume", json={"confirm": True, "field_key": env.key("Resume/CV"), **info})

    assert plan["resume_problem"]["code"] == "profile_unavailable" and str(env.profile_path.parent) not in json.dumps(plan)
    assert response.status_code == 409 and str(env.profile_path.parent) not in response.text
    env.profile_path.write_text("{ not json", encoding="utf-8")
    assert env.plan().json()["resume_problem"]["code"] == "profile_unavailable"
    assert env.context.uploaded == []


def test_a_resume_reached_through_a_symlink_is_refused(env: Env, tmp_path: Path) -> None:
    env.ready()
    outside = tmp_path / "secret.pdf"
    outside.write_bytes(PDF)
    try:
        (env.docs / "link.pdf").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available here")
    env.set_profile(master_resume=str(env.docs / "link.pdf"))

    assert env.plan().json()["resume_problem"]["code"] == "symlink"


def test_a_relative_resume_path_is_resolved_against_the_project_folder(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.ready()
    monkeypatch.chdir(env.docs.parent)
    monkeypatch.setenv("JOB_AGENT_DOCUMENT_DIRS", "documents")
    env.set_profile(master_resume="documents/resume.pdf")

    assert env.plan().json()["resume"]["name"] == "resume.pdf"


# ----------------------------------------------------------------------------- uploading


def test_the_confirmed_resume_is_uploaded_to_the_named_field_and_nothing_else_happens(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    env.ready()
    after_inspection = list(env.rig.events)
    visited, tabs = list(env.page.visited), len(env.context.pages)
    answers, jobs = env.rows("application_answers"), env.rows("jobs")
    profile = hashlib.sha256(env.profile_path.read_bytes()).hexdigest()
    resume = hashlib.sha256(env.resume.read_bytes()).hexdigest()

    with caplog.at_level(logging.DEBUG):
        response = env.upload()

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["label"], body["file_name"], body["file_size"], body["submitted"]) == ("uploaded", "Resume/CV", "resume.pdf", len(PDF), False)
    assert env.context.uploaded == [(JOB_URL, '[id="resume"]', "resume.pdf", len(PDF), hashlib.sha256(PDF).hexdigest())]
    assert str(env.docs) not in response.text and SECRET_MARKER not in response.text
    assert env.context.forbidden == [] and env.context.filled == [] and env.context.selected == [] and env.context.checked == []
    assert [e for e in list(env.rig.events)[len(after_inspection):]] == ['upload [id="resume"]']
    assert env.page.visited == visited and len(env.context.pages) == tabs
    assert env.rows("application_answers") == answers and env.rows("jobs") == jobs  # no answer or approval changed
    assert hashlib.sha256(env.profile_path.read_bytes()).hexdigest() == profile
    assert hashlib.sha256(env.resume.read_bytes()).hexdigest() == resume  # the resume itself is untouched
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert str(env.docs) not in logged and SECRET_MARKER not in logged and "%PDF" not in logged


def test_the_request_must_carry_the_users_confirmation(env: Env) -> None:
    env.ready()
    url = f"/api/jobs/{env.job['id']}/upload-resume"
    full = {"field_key": env.key("Resume/CV"), **env.info()}

    assert env.client.post(url).status_code == 422
    assert env.client.post(url, json={}).status_code == 422
    assert env.client.post(url, json=full).status_code == 422  # no "confirm"
    assert env.client.post(url, json={"confirm": False, **full}).status_code == 422
    assert env.client.post(url, json={"confirm": "yes", **full}).status_code == 422
    assert env.client.post(url, json={"confirm": True, **full, "path": "C:/x.pdf"}).status_code == 422  # no path can be supplied
    assert env.client.post(url, json={"confirm": True, "field_key": full["field_key"]}).status_code == 422  # must name the reviewed file
    assert env.context.uploaded == []


def test_a_resume_that_changed_after_the_user_reviewed_it_is_not_uploaded(env: Env) -> None:
    env.ready()
    reviewed = env.info()
    env.resume.write_bytes(PDF + b"% edited after review\n")

    response = env.upload(**reviewed)

    assert response.status_code == 409 and "changed since you reviewed" in response.json()["detail"]
    assert env.context.uploaded == []


@pytest.mark.parametrize("wrong", [{"file_name": "other.pdf"}, {"file_size": 1}, {"file_sha256": "0" * 64}])
def test_the_reviewed_name_size_and_hash_must_all_match(env: Env, wrong: dict) -> None:
    env.ready()

    assert env.upload(**wrong).status_code == 409 and env.context.uploaded == []


def test_an_upload_to_a_field_that_is_not_an_upload_field_of_this_job_is_refused(env: Env) -> None:
    env.ready()
    url = f"/api/jobs/{env.job['id']}/upload-resume"

    for key in (env.key("First Name"), env.key("Email"), "resume|resume/cv", "nope", ""):
        response = env.client.post(url, json={"confirm": True, "field_key": key, **env.info()})
        assert response.status_code == 422 and "not an upload field" in response.json()["detail"], key
    assert env.context.uploaded == []


def test_a_field_of_another_job_cannot_be_used(env: Env) -> None:
    env.ready()
    first = env.job
    first_answers = env.answers
    other = env.create_job(url=OTHER_URL)
    env.prepare(env.inspect(other), job=other)
    other_key = env.key("Resume/CV")
    env.answers = first_answers

    # job B's tab is inspected and its resume field exists, but the key is only valid for its own job's rows
    response = env.client.post(f"/api/jobs/{other['id']}/upload-resume", json={"confirm": True, "field_key": "made-up", **env.info()})
    assert response.status_code == 422
    unknown_job = env.client.post("/api/jobs/9999/upload-resume", json={"confirm": True, "field_key": other_key, **env.info()})
    assert unknown_job.status_code == 404
    assert env.context.uploaded == []
    # the right job and key still work, and only in that job's own tab
    assert env.client.post(f"/api/jobs/{first['id']}/upload-resume", json={"confirm": True, "field_key": first_answers["Resume/CV"]["field_key"], **env.info()}).status_code == 200
    assert [u[0] for u in env.context.uploaded] == [JOB_URL]


def test_a_cover_letter_other_document_or_non_accepting_field_is_refused(env: Env) -> None:
    env.ready()

    for label, text in (("Cover Letter", "cover-letter"), ("Portfolio", "does not clearly ask"), ("Resume (Word only)", "accepts only")):
        response = env.upload(label)
        assert response.status_code == 422 and text in response.json()["detail"], label
    assert env.context.uploaded == []


def test_uploading_is_not_possible_for_a_field_that_left_the_form(env: Env) -> None:
    env.ready()
    payload = page_payload()
    payload["elements"] = [e for e in payload["elements"] if e.get("id") != "cover_letter"]
    env.context.sites[JOB_URL] = {"title": "Apply", "main": payload}
    stale = env.key("Cover Letter")
    env.prepare(env.inspect())

    response = env.client.post(f"/api/jobs/{env.job['id']}/upload-resume", json={"confirm": True, "field_key": stale, **env.info()})

    assert response.status_code == 422 and env.context.uploaded == []


def test_other_websites_cannot_trigger_an_upload(env: Env) -> None:
    env.ready()

    refused = env.client.post(
        f"/api/jobs/{env.job['id']}/upload-resume",
        json={"confirm": True, "field_key": env.key("Resume/CV"), **env.info()},
        headers={"Origin": "https://evil.example"},
    )
    allowed = env.client.post(
        f"/api/jobs/{env.job['id']}/upload-resume",
        json={"confirm": True, "field_key": env.key("Resume/CV"), **env.info()},
        headers={"Origin": "http://localhost:5173"},
    )

    assert refused.status_code == 403 and allowed.status_code == 200 and len(env.context.uploaded) == 1


def test_a_job_without_an_application_url_cannot_upload(env: Env) -> None:
    env.ready()
    no_url = env.client.post("/api/jobs", json={"company": "X", "title": "Y", "description": "d"}).json()

    response = env.client.post(f"/api/jobs/{no_url['id']}/upload-resume", json={"confirm": True, "field_key": "a", **env.info()})

    assert response.status_code == 422 and "no application URL" in response.json()["detail"]


# ----------------------------------------------------------------------------- existing attachments


def test_an_existing_attachment_is_preserved_until_the_user_separately_confirms_replacing_it(env: Env) -> None:
    env.ready()
    payload = page_payload()
    next(e for e in payload["elements"] if e.get("id") == "resume")["_file_count"] = 1
    env.page.main_frame.responses = [payload]

    kept = env.upload().json()

    assert (kept["status"], kept["code"], kept["can_replace"], kept["replaced"]) == ("skipped", "existing_attachment", True, False)
    assert env.context.uploaded == []

    replaced = env.upload(replace_existing=True).json()

    assert (replaced["status"], replaced["replaced"]) == ("uploaded", True) and len(env.context.uploaded) == 1


def test_uploading_twice_does_not_replace_the_first_upload_without_confirmation(env: Env) -> None:
    env.ready()
    assert env.upload().json()["status"] == "uploaded"

    second = env.upload().json()

    assert (second["status"], second["code"]) == ("skipped", "existing_attachment") and len(env.context.uploaded) == 1


# ----------------------------------------------------------------------------- approval is separate


def test_approving_answers_and_autofilling_never_upload(env: Env) -> None:
    env.ready()
    job_id = env.job["id"]
    email = env.answers["Email"]
    assert env.client.patch(f"/api/jobs/{job_id}/application-answers/{email['id']}", json={"status": "approved"}).status_code == 200
    resume_row = env.answers["Resume/CV"]
    refused = env.client.patch(f"/api/jobs/{job_id}/application-answers/{resume_row['id']}", json={"status": "approved", "answer": "resume.pdf"})
    assert refused.status_code == 409  # a file field can never be "approved" as an answer

    filled = env.client.post(f"/api/jobs/{job_id}/autofill-application", json={"confirm": True})

    assert filled.status_code == 200
    assert env.context.uploaded == [] and env.context.forbidden == []
    assert resume_row["eligible_for_autofill"] is False


def test_inspecting_and_preparing_and_reading_the_plan_never_upload(env: Env) -> None:
    env.ready()
    env.client.post(f"/api/jobs/{env.job['id']}/inspect-application")
    env.plan()
    env.client.delete(f"/api/jobs/{env.job['id']}/application-answers")

    assert env.context.uploaded == [] and env.context.forbidden == []


def test_the_ai_is_never_asked_during_an_upload(env: Env) -> None:
    env.ready()

    assert env.upload().status_code == 200  # the AI dependency in this fixture raises if it is ever resolved


# ----------------------------------------------------------------------------- the page, the form and the tab


def test_the_page_moving_away_stops_the_upload(env: Env) -> None:
    env.ready()
    env.page.url = "https://boards.greenhouse.io/example/jobs/1/confirmation"

    response = env.upload()

    assert response.status_code == 409 and "moved on" in response.json()["detail"] and env.context.uploaded == []


def test_a_form_that_changed_since_inspection_is_refused(env: Env) -> None:
    env.ready()
    env.page.main_frame.responses = [page_payload(extra=[control(id="new_q", label="A new question")])]

    response = env.upload()

    assert response.status_code == 409 and "changed since it was inspected" in response.json()["detail"]
    assert env.context.uploaded == []


def test_a_field_whose_accepted_types_changed_is_skipped_and_reported(env: Env) -> None:
    env.ready()
    payload = page_payload()
    next(e for e in payload["elements"] if e.get("id") == "resume")["accept"] = ".docx"
    env.page.main_frame.responses = [payload]

    body = env.upload().json()

    assert (body["status"], body["code"]) == ("skipped", "changed") and env.context.uploaded == []


def test_an_inspection_that_is_too_old_is_refused(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.browser.session as session_module

    clock = [500.0]
    monkeypatch.setattr(session_module, "_now", lambda: clock[0])
    env.ready()
    clock[0] += 31 * 60

    response = env.upload()

    assert response.status_code == 409 and "more than 30 minutes old" in response.json()["detail"] and env.context.uploaded == []


def test_without_an_open_browser_nothing_is_started(env: Env) -> None:
    env.job = env.create_job()
    inspection = {"url": JOB_URL, "page_url": JOB_URL, "ats": "greenhouse", "opened_new_tab": False, "form_found": True, "notes": [],
                  "inspected_at": "2026-11-20T10:00:00+00:00", "fields": [
                      {"label": "Resume/CV", "type": "file", "required": True, "category": "standard", "id": "resume", "name": "resume"}]}  # fmt: skip
    env.prepare(inspection)

    response = env.upload()

    assert response.status_code == 409 and "No application browser window is open" in response.json()["detail"]
    assert env.rig.starts == 0 and "launch" not in env.rig.events


def test_a_tab_that_was_opened_but_not_inspected_is_refused(env: Env) -> None:
    env.ready()
    env.client.post(f"/api/jobs/{env.job['id']}/open-application")  # a new tab for the same job: not inspected

    response = env.upload()

    assert response.status_code == 409 and "has not been inspected" in response.json()["detail"] and env.context.uploaded == []


def test_a_closed_tab_is_refused(env: Env) -> None:
    env.ready()
    env.page.close_tab()
    tabs = len(env.context.pages)

    response = env.upload()

    assert response.status_code == 409 and "not open any more" in response.json()["detail"]
    assert env.context.uploaded == [] and len(env.context.pages) == tabs


def test_a_closed_browser_window_is_refused(env: Env) -> None:
    env.ready()
    env.context.simulate_user_closing_the_window()
    response = env.upload()
    assert response.status_code == 409 and "window was closed" in response.json()["detail"]
    assert env.context.uploaded == []


def test_a_tab_the_user_opened_themselves_is_never_uploaded_to(env: Env) -> None:
    env.ready()
    mine = env.context.new_page()
    mine.url = JOB_URL
    mine.main_frame.responses = [page_payload()]

    assert env.upload().status_code == 200
    assert mine.main_frame.evaluations == [] and len(env.context.uploaded) == 1
