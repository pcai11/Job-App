"""Tests for the application-answer endpoints (prepare, review, approve, AI suggestion).

No browser is started and no real profile or database is used. The profile is a synthetic file in
the test's temp directory (``JOB_AGENT_PROFILE``); the AI is a fake.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openai import OpenAIError

from fake_playwright import Rig
from src.answer_generation import AnswerGenerationError
from src.api.app import create_app
from src.api.deps import get_answer_generator, get_browser_manager
from src.application_answers import GeneratedAnswer
from src.browser.inspection import ApplicationInspection, RawFrame, build_inspection
from src.browser.manager import BrowserManager

JOB_URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"

PROFILE = {
    "personal": {"full_name": "Alex Rivera", "email": "alex@example.test", "phone": "+1 555 0100", "location": "Springfield, IL",
                 "linkedin_url": "https://www.linkedin.com/in/alex-example", "website_url": None},
    "education": [{"institution": "Example University", "degree": "Bachelor of Arts", "field_of_study": "History",
                   "start_date": "2019-08", "end_date": "2023-05"}],
    "employment": [{"company": "Acme Inc", "title": "Software Engineer", "start_date": "2024-09", "current": True}],
    "technical_skills": ["Python", "SQL"],
    "approved_answers": [{"question": "Are you legally authorized to work in the US?", "answer": "Yes"}],
}  # fmt: skip

ELEMENTS = [
    {"tag": "input", "type": "text", "id": "first_name", "name": "first_name", "label": "First Name *", "required": True},
    {"tag": "input", "type": "text", "id": "last_name", "name": "last_name", "label": "Last Name *", "required": True},
    {"tag": "input", "type": "email", "id": "email", "name": "email", "label": "Email *", "required": True},
    {"tag": "input", "type": "text", "id": "website", "name": "website", "label": "Website"},
    {"tag": "input", "type": "file", "id": "resume", "label": "Resume/CV *", "required": True},
    {"tag": "textarea", "id": "question_1", "label": "Why do you want to work here?"},
    {"tag": "select", "id": "question_2", "label": "Are you legally authorized to work in the US? *", "required": True,
     "options": [{"label": "Yes", "value": "1"}, {"label": "No", "value": "0"}]},
    {"tag": "select", "id": "question_3", "label": "Will you require visa sponsorship? *", "required": True,
     "options": [{"label": "Yes", "value": "1"}, {"label": "No", "value": "0"}]},
    {"tag": "select", "id": "gender", "name": "gender", "label": "Gender", "options": [{"label": "Male", "value": "1"}, {"label": "Female", "value": "2"}]},
]  # fmt: skip


def make_inspection(url: str = JOB_URL, elements: list[dict] | None = None) -> ApplicationInspection:
    frame = RawFrame.model_validate(
        {"frame_url": url, "scope": "selector", "matched_selectors": ["#application_form"], "elements": ELEMENTS if elements is None else elements}
    )
    return build_inspection([frame], requested_url=url, page_url=url, page_title="Apply", opened_new_tab=False)


class ForbiddenBrowser:
    """A browser manager that fails the test if anything at all asks for it."""

    def __getattr__(self, name: str):
        raise AssertionError(f"The answer endpoints must never use the browser (asked for {name})")


class FakeGenerator:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.result = GeneratedAnswer(
            can_answer=True,
            answer="I build Python tools at Acme Inc.",
            facts_used=["Software Engineer at Acme Inc", "Python"],
            reason="",
        )
        self.error: Exception | None = None

    def generate(self, field, job, profile) -> GeneratedAnswer:
        self.calls.append(field.label)
        if self.error:
            raise self.error
        return self.result


class Api:
    def __init__(self, client: TestClient, generator: FakeGenerator, profile_path: Path) -> None:
        self.client, self.generator, self.profile_path = client, generator, profile_path
        self.database = Path(os.environ["JOB_AGENT_DATABASE"])

    def create_job(self, **overrides: object) -> dict:
        payload = {"company": "Example Co", "title": "Software Engineer", "description": "d", "url": JOB_URL}
        payload.update(overrides)
        response = self.client.post("/api/jobs", json=payload)
        assert response.status_code == 201, response.text
        return response.json()

    def prepare(self, job_id: int, inspection: ApplicationInspection | None = None, **kwargs: object):
        body = {"inspection": (inspection or make_inspection()).model_dump(mode="json")}
        return self.client.post(f"/api/jobs/{job_id}/application-answers/prepare", json=body, **kwargs)

    def answers(self, job_id: int) -> dict[str, dict]:
        response = self.client.get(f"/api/jobs/{job_id}/application-answers")
        assert response.status_code == 200, response.text
        return {a["field"]["label"]: a for a in response.json()["answers"]}

    def patch(self, job_id: int, answer_id: int, **body: object):
        return self.client.patch(f"/api/jobs/{job_id}/application-answers/{answer_id}", json=body)

    def generate(self, job_id: int, answer_id: int, **kwargs: object):
        return self.client.post(f"/api/jobs/{job_id}/application-answers/{answer_id}/generate", **kwargs)

    def digest(self, path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def table_rows(self, table: str) -> list[tuple]:
        with sqlite3.connect(self.database) as connection:
            return connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()


@pytest.fixture
def api(tmp_path: Path) -> Api:
    profile_path = Path(os.environ["JOB_AGENT_PROFILE"])
    profile_path.write_text(json.dumps(PROFILE), encoding="utf-8")
    generator = FakeGenerator()
    app = create_app()
    app.dependency_overrides[get_browser_manager] = lambda: ForbiddenBrowser()
    app.dependency_overrides[get_answer_generator] = lambda: generator
    with TestClient(app, base_url="http://localhost") as client:
        yield Api(client, generator, profile_path)


# ----------------------------------------------------------------------------- prepare


def test_prepare_matches_fields_to_the_profile_and_approves_nothing(api: Api) -> None:
    job = api.create_job()
    response = api.prepare(job["id"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["job_id"] == job["id"]
    answers = {a["field"]["label"]: a for a in body["answers"]}

    assert [a["field"]["label"] for a in body["answers"]][:3] == ["First Name", "Last Name", "Email"]  # page order
    assert (answers["First Name"]["answer"], answers["First Name"]["source"]) == ("Alex", "profile")
    assert answers["Last Name"]["answer"] == "Rivera"
    assert (answers["Email"]["answer"], answers["Email"]["source_detail"]) == ("alex@example.test", "personal.email")
    # missing from the profile: blank, with a reason
    assert (answers["Website"]["answer"], answers["Website"]["source"]) == ("", "none")
    assert "no website" in answers["Website"]["reason"]
    # unmatched custom question
    assert answers["Why do you want to work here?"]["source"] == "none"
    # work authorization comes only from the exact approved answer in the profile
    authorised = answers["Are you legally authorized to work in the US?"]
    assert (authorised["answer"], authorised["source_detail"], authorised["sensitive"]) == ("Yes", "approved_answers[0]", True)
    sponsorship = answers["Will you require visa sponsorship?"]
    assert (sponsorship["answer"], sponsorship["sensitive"]) == ("", True)
    # self-identification: excluded
    assert (answers["Gender"]["status"], answers["Gender"]["eeo"], answers["Gender"]["answer"]) == ("excluded", True, "")
    # a file upload has nothing to answer
    assert answers["Resume/CV"]["answer"] == "" and "File uploads" in answers["Resume/CV"]["reason"]

    assert {a["status"] for a in body["answers"]} == {"pending", "excluded"}
    assert not any(a["eligible_for_autofill"] or a["approved_at"] for a in body["answers"])


def test_prepare_never_changes_the_profile_or_other_tables(api: Api) -> None:
    job = api.create_job()
    before_profile = api.digest(api.profile_path)
    jobs_before, matches_before = api.table_rows("jobs"), api.table_rows("matching_results")
    assert api.prepare(job["id"]).status_code == 200
    first = api.answers(job["id"])
    api.patch(job["id"], first["Email"]["id"], status="approved")
    api.client.delete(f"/api/jobs/{job['id']}/application-answers")
    assert api.digest(api.profile_path) == before_profile
    assert not api.profile_path.with_suffix(".json.bak").exists()
    assert api.table_rows("jobs") == jobs_before and api.table_rows("matching_results") == matches_before


def test_saved_answers_can_be_read_back_without_a_browser_or_a_new_inspection(api: Api) -> None:
    job = api.create_job()
    assert api.client.get(f"/api/jobs/{job['id']}/application-answers").json() == {"job_id": job["id"], "answers": []}
    api.prepare(job["id"])
    assert len(api.answers(job["id"])) == len(ELEMENTS)


def test_preparing_again_keeps_approvals_and_edits(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    answers = api.answers(job["id"])
    api.patch(job["id"], answers["Email"]["id"], status="approved")
    api.patch(job["id"], answers["Why do you want to work here?"]["id"], answer="Because.")
    api.patch(job["id"], answers["Website"]["id"], status="rejected")

    again = api.prepare(job["id"])
    assert again.status_code == 200
    after = api.answers(job["id"])
    assert after["Email"]["status"] == "approved" and after["Email"]["approved_at"]
    assert after["Why do you want to work here?"]["answer"] == "Because."
    assert after["Website"]["status"] == "rejected"
    assert [a["id"] for a in after.values()] == [a["id"] for a in answers.values()]


def test_prepare_marks_fields_that_vanished_from_the_form(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    api.prepare(job["id"], make_inspection(elements=ELEMENTS[:3]))
    after = api.answers(job["id"])
    assert after["First Name"]["on_form"] is True and after["Gender"]["on_form"] is False
    assert len(after) == len(ELEMENTS)


def test_prepare_validation_and_errors(api: Api) -> None:
    job = api.create_job()
    assert api.prepare(9999).status_code == 404
    empty = api.prepare(job["id"], make_inspection(elements=[]))
    assert empty.status_code == 422 and "no form fields" in empty.json()["detail"]
    other = api.prepare(job["id"], make_inspection(url="https://boards.greenhouse.io/other/jobs/2"))
    assert other.status_code == 422 and "not of this job's application page" in other.json()["detail"]
    assert api.client.post(f"/api/jobs/{job['id']}/application-answers/prepare", json={}).status_code == 422
    assert api.client.post(f"/api/jobs/{job['id']}/application-answers/prepare", json={"inspection": {"url": "x"}}).status_code == 422
    unknown_field = {"inspection": {**make_inspection().model_dump(mode="json"), "surprise": 1}}
    assert api.client.post(f"/api/jobs/{job['id']}/application-answers/prepare", json=unknown_field).status_code == 422
    assert api.answers(job["id"]) == {}


def test_prepare_for_a_job_without_a_url_is_refused(api: Api) -> None:
    job = api.create_job(url=None)
    response = api.prepare(job["id"])
    assert response.status_code == 422 and "not of this job's application page" in response.json()["detail"]


def test_prepare_without_a_profile_file_is_a_clear_404(api: Api) -> None:
    job = api.create_job()
    api.profile_path.unlink()
    response = api.prepare(job["id"])
    assert response.status_code == 404 and "init-config" in response.json()["detail"]


def test_prepare_with_an_invalid_profile_is_a_422_and_saves_nothing(api: Api) -> None:
    job = api.create_job()
    api.profile_path.write_text('{"personal": {"nickname": "x"}}', encoding="utf-8")
    response = api.prepare(job["id"])
    assert response.status_code == 422 and "Invalid configuration" in response.json()["detail"]
    assert api.answers(job["id"]) == {}


def test_a_job_with_a_bare_address_matches_its_normalised_inspection_url(api: Api) -> None:
    job = api.create_job(url="boards.greenhouse.io/example/jobs/1?gh_jid=1")
    assert api.prepare(job["id"]).status_code == 200


def test_the_empty_example_profile_proposes_nothing(api: Api) -> None:
    api.profile_path.write_text(Path("config/profile.example.json").read_text(encoding="utf-8"), encoding="utf-8")
    job = api.create_job()
    api.prepare(job["id"])
    assert all(a["answer"] == "" for a in api.answers(job["id"]).values())


# ----------------------------------------------------------------------------- approve, reject, revoke


def test_approve_edit_revoke_reject_flow(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    email = api.answers(job["id"])["Email"]

    approved = api.patch(job["id"], email["id"], status="approved")
    assert approved.status_code == 200
    assert (approved.json()["status"], approved.json()["eligible_for_autofill"]) == ("approved", True)
    assert approved.json()["approved_at"]
    assert api.answers(job["id"])["Email"]["status"] == "approved"  # persisted

    edited = api.patch(job["id"], email["id"], answer="other@example.test").json()
    assert (edited["status"], edited["edited"], edited["eligible_for_autofill"], edited["approved_at"]) == ("pending", True, False, None)

    both = api.patch(job["id"], email["id"], answer="third@example.test", status="approved").json()
    assert (both["answer"], both["status"]) == ("third@example.test", "approved")

    revoked = api.patch(job["id"], email["id"], status="pending").json()
    assert (revoked["status"], revoked["eligible_for_autofill"], revoked["approved_at"]) == ("pending", False, None)

    rejected = api.patch(job["id"], email["id"], status="rejected").json()
    assert rejected["status"] == "rejected" and rejected["answer"] == "third@example.test"


def test_nothing_is_approved_by_preparing_editing_or_generating(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    answers = api.answers(job["id"])
    api.patch(job["id"], answers["Website"]["id"], answer="https://example.test")
    api.generate(job["id"], answers["Why do you want to work here?"]["id"])
    api.prepare(job["id"])
    assert not [a for a in api.answers(job["id"]).values() if a["status"] == "approved"]


def test_a_blank_answer_cannot_be_approved(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    website = api.answers(job["id"])["Website"]
    response = api.patch(job["id"], website["id"], status="approved")
    assert response.status_code == 422 and "Write an answer" in response.json()["detail"]
    assert api.answers(job["id"])["Website"]["status"] == "pending"


def test_self_identification_is_excluded_until_the_user_includes_it(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    gender = api.answers(job["id"])["Gender"]
    for body in ({"status": "approved"}, {"answer": "Female"}, {"status": "rejected"}):
        response = api.patch(job["id"], gender["id"], **body)
        assert response.status_code == 409 and "excluded" in response.json()["detail"], body
    assert api.answers(job["id"])["Gender"]["status"] == "excluded"

    assert api.patch(job["id"], gender["id"], status="pending").json()["status"] == "pending"
    assert api.patch(job["id"], gender["id"], status="approved").status_code == 422  # still needs the user's own answer
    done = api.patch(job["id"], gender["id"], answer="Female", status="approved").json()
    assert (done["status"], done["source"]) == ("approved", "manual")


def test_a_choice_answer_must_be_one_of_the_forms_choices(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    sponsorship = api.answers(job["id"])["Will you require visa sponsorship?"]
    bad = api.patch(job["id"], sponsorship["id"], answer="Maybe", status="approved")
    assert bad.status_code == 422 and "one of the form's choices" in bad.json()["detail"]
    good = api.patch(job["id"], sponsorship["id"], answer="no", status="approved").json()
    assert (good["answer"], good["status"]) == ("No", "approved")


def test_file_upload_fields_cannot_be_answered_or_approved(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    resume = api.answers(job["id"])["Resume/CV"]
    assert api.patch(job["id"], resume["id"], answer="cv.pdf").status_code == 409
    assert api.patch(job["id"], resume["id"], status="approved").status_code == 409


def test_update_validation_and_not_found(api: Api) -> None:
    job, other = api.create_job(), api.create_job(url="https://example.test/other")
    api.prepare(job["id"])
    email = api.answers(job["id"])["Email"]
    assert api.patch(job["id"], email["id"]).status_code == 422  # nothing to change
    assert api.patch(job["id"], email["id"], status="auto-approved").status_code == 422
    assert api.patch(job["id"], email["id"], answer="x" * 5001).status_code == 422
    assert api.patch(job["id"], email["id"], approved_at="2026-01-01").status_code == 422  # not a settable field
    assert api.patch(job["id"], 99999, status="approved").status_code == 404
    assert api.patch(9999, email["id"], status="approved").status_code == 404
    assert api.patch(other["id"], email["id"], status="approved").status_code == 404  # another job's answer
    assert api.answers(job["id"])["Email"]["status"] == "pending"


def test_clearing_deletes_answers_and_approvals(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    assert api.client.delete(f"/api/jobs/{job['id']}/application-answers").status_code == 204
    assert api.answers(job["id"]) == {}
    assert api.client.delete("/api/jobs/9999/application-answers").status_code == 404


def test_deleting_a_job_deletes_its_answers(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    assert api.client.delete(f"/api/jobs/{job['id']}").status_code == 204
    assert api.table_rows("application_answers") == []


def test_other_websites_cannot_prepare_approve_generate_or_clear(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    email = api.answers(job["id"])["Email"]
    why = api.answers(job["id"])["Why do you want to work here?"]
    evil = {"Origin": "https://evil.example"}
    body = {"inspection": make_inspection().model_dump(mode="json")}
    prefix = f"/api/jobs/{job['id']}/application-answers"
    responses = [
        api.client.post(f"{prefix}/prepare", json=body, headers=evil),
        api.client.patch(f"{prefix}/{email['id']}", json={"status": "approved"}, headers=evil),
        api.client.post(f"{prefix}/{why['id']}/generate", headers=evil),
        api.client.delete(prefix, headers=evil),
    ]
    assert [r.status_code for r in responses] == [403, 403, 403, 403]
    assert api.generator.calls == []
    assert api.answers(job["id"])["Email"]["status"] == "pending"
    # the dashboard's own origin is fine
    local = api.client.patch(f"{prefix}/{email['id']}", json={"status": "approved"}, headers={"Origin": "http://localhost:5173"})
    assert local.status_code == 200


# ----------------------------------------------------------------------------- AI suggestions


def test_a_generated_answer_is_unapproved_and_marked_as_ai(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    why = api.answers(job["id"])["Why do you want to work here?"]
    response = api.generate(job["id"], why["id"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["answer"], body["source"], body["status"]) == ("I build Python tools at Acme Inc.", "generated", "pending")
    assert "Acme Inc" in body["source_detail"] and "not approved" in body["reason"]
    assert body["eligible_for_autofill"] is False and body["approved_at"] is None
    assert api.generator.calls == ["Why do you want to work here?"]
    assert api.answers(job["id"])["Why do you want to work here?"]["source"] == "generated"  # persisted
    # approving it is a separate, explicit act
    assert api.patch(job["id"], why["id"], status="approved").json()["status"] == "approved"


def test_the_ai_saying_it_cannot_answer_leaves_the_field_blank(api: Api) -> None:
    api.generator.result = GeneratedAnswer(can_answer=False, answer="", facts_used=[], reason="Nothing about this in your profile.")
    job = api.create_job()
    api.prepare(job["id"])
    why = api.answers(job["id"])["Why do you want to work here?"]
    body = api.generate(job["id"], why["id"]).json()
    assert (body["answer"], body["source"], body["reason"]) == ("", "none", "Nothing about this in your profile.")


def test_an_ai_answer_that_cites_no_profile_facts_is_discarded(api: Api) -> None:
    api.generator.result = GeneratedAnswer(can_answer=True, answer="I am passionate.", facts_used=[], reason="")
    job = api.create_job()
    api.prepare(job["id"])
    why = api.answers(job["id"])["Why do you want to work here?"]
    assert api.generate(job["id"], why["id"]).json()["answer"] == ""


def test_generation_is_refused_without_calling_the_ai_where_it_must_not_run(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    answers = api.answers(job["id"])
    refused = {
        "Gender": "Self-identification",  # excluded
        "Will you require visa sponsorship?": "work-authorization",
        "Are you legally authorized to work in the US?": "work-authorization",
        "First Name": "already has an answer",  # a plain text field that has a profile answer
        "Email": "free-text",  # an email input is not a free-text question
        "Resume/CV": "free-text",
    }
    for label, message in refused.items():
        response = api.generate(job["id"], answers[label]["id"])
        assert response.status_code == 409 and message in response.json()["detail"], label
    assert api.generator.calls == []


def test_regenerating_an_approved_answer_requires_revoking_first(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    why = api.answers(job["id"])["Why do you want to work here?"]
    api.generate(job["id"], why["id"])
    api.patch(job["id"], why["id"], status="approved")
    assert api.generate(job["id"], why["id"]).status_code == 409
    api.patch(job["id"], why["id"], status="pending")
    assert api.generate(job["id"], why["id"]).status_code == 200
    assert api.generator.calls == ["Why do you want to work here?"] * 2


def test_generation_without_an_api_key_is_a_503(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    why = api.answers(job["id"])["Why do you want to work here?"]
    api.client.app.dependency_overrides.pop(get_answer_generator)
    response = api.generate(job["id"], why["id"])
    assert response.status_code == 503 and "OPENAI_API_KEY" in response.json()["detail"]


def test_ai_failures_are_gateway_errors_and_change_nothing(api: Api) -> None:
    job = api.create_job()
    api.prepare(job["id"])
    why = api.answers(job["id"])["Why do you want to work here?"]
    for error in (OpenAIError("quota exceeded"), AnswerGenerationError("The AI returned no answer.")):
        api.generator.error = error
        response = api.generate(job["id"], why["id"])
        assert response.status_code == 502 and "AI answer suggestion failed" in response.json()["detail"]
    assert api.answers(job["id"])["Why do you want to work here?"]["answer"] == ""


def test_generation_for_an_unknown_answer_or_job_is_a_404(api: Api) -> None:
    job = api.create_job()
    assert api.generate(job["id"], 12345).status_code == 404
    assert api.generate(9999, 1).status_code == 404


def test_the_ai_is_never_sent_contact_details_or_the_resume_text() -> None:
    from src.answer_generation import OpenAIAnswerGenerator
    from src.browser.inspection import FormField
    from src.models import CandidateProfile, JobRecord

    sent: dict = {}

    class Client:
        class chat:
            class completions:
                @staticmethod
                def parse(**kwargs):
                    sent.update(kwargs)

                    class Message:
                        parsed = GeneratedAnswer(can_answer=False, answer="", facts_used=[], reason="no")

                    class Choice:
                        message = Message()

                    class Response:
                        choices = [Choice()]

                    return Response()

    profile = CandidateProfile.model_validate({**PROFILE, "master_resume": "SECRET RESUME TEXT"})
    job = JobRecord(id=1, company="C", title="T", description="d", status="DISCOVERED", created_at="x", updated_at="x")
    OpenAIAnswerGenerator(Client()).generate(FormField(label="Why?", type="textarea", required=False, category="custom"), job, profile)
    prompt = json.dumps(sent["messages"])
    assert "Acme Inc" in prompt and "Why?" in prompt
    for private in ("alex@example.test", "+1 555 0100", "Springfield", "SECRET RESUME TEXT", "alex-example"):
        assert private not in prompt


# ----------------------------------------------------------------------------- never touches the browser


def test_the_whole_review_flow_never_uses_the_browser(api: Api) -> None:
    """The browser manager in these tests raises if anything so much as looks at it."""
    job = api.create_job()
    api.prepare(job["id"])
    answers = api.answers(job["id"])
    api.patch(job["id"], answers["Email"]["id"], status="approved")
    api.patch(job["id"], answers["Email"]["id"], status="pending")
    api.generate(job["id"], answers["Why do you want to work here?"]["id"])
    api.client.delete(f"/api/jobs/{job['id']}/application-answers")
    # reaching here without ForbiddenBrowser raising is the assertion; also check the generic API still works
    assert api.client.get("/api/health").status_code == 200


def test_after_a_real_inspection_the_answer_endpoints_add_no_browser_activity(tmp_path: Path) -> None:
    """A real BrowserManager over a fake Playwright: inspect once, then review and approve."""
    rig = Rig(tmp_path / "work" / "browser-profile")
    page = {"frame_url": JOB_URL, "title": "t", "scope": "selector", "matched_selectors": ["#application_form"], "truncated": False,
            "elements": ELEMENTS}  # fmt: skip
    rig.playwright.context.sites[JOB_URL] = {"title": "Apply", "main": page}
    manager = BrowserManager(lambda: rig.settings, starter=rig.starter, idle_check_seconds=30)
    Path(os.environ["JOB_AGENT_PROFILE"]).write_text(json.dumps(PROFILE), encoding="utf-8")
    app = create_app()
    app.dependency_overrides[get_browser_manager] = lambda: manager
    app.dependency_overrides[get_answer_generator] = lambda: FakeGenerator()
    try:
        with TestClient(app, base_url="http://localhost") as client:
            job = client.post("/api/jobs", json={"company": "C", "title": "T", "description": "d", "url": JOB_URL}).json()
            inspected = client.post(f"/api/jobs/{job['id']}/inspect-application")
            assert inspected.status_code == 200
            with sqlite3.connect(os.environ["JOB_AGENT_DATABASE"]) as connection:  # inspecting alone saves no answers
                assert connection.execute("SELECT COUNT(*) FROM application_answers").fetchone()[0] == 0
            events_after_inspection = list(rig.events)
            pages = len(rig.playwright.context.pages)

            prepared = client.post(f"/api/jobs/{job['id']}/application-answers/prepare", json={"inspection": inspected.json()})
            assert prepared.status_code == 200, prepared.text
            by_label = {a["field"]["label"]: a for a in prepared.json()["answers"]}
            prefix = f"/api/jobs/{job['id']}/application-answers"
            assert client.patch(f"{prefix}/{by_label['Email']['id']}", json={"status": "approved"}).status_code == 200
            assert client.post(f"{prefix}/{by_label['Why do you want to work here?']['id']}/generate").status_code == 200
            assert client.patch(f"{prefix}/{by_label['Email']['id']}", json={"status": "pending"}).status_code == 200
            assert client.delete(prefix).status_code == 204

            assert list(rig.events) == events_after_inspection  # no browser call of any kind
            assert len(rig.playwright.context.pages) == pages
            assert rig.playwright.context.forbidden == []  # no fill/click/upload/submit attempted
    finally:
        manager.close()
