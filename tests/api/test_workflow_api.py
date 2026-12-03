"""The multi-step workflow through the API (GET application-workflow, POST application-workflow/advance).

Like the other API tests, the browser is a real ``BrowserManager`` over the fake Playwright: no browser starts, the
fake tab records every click, fill and upload, and refuses (and logs) everything else. The real browser profile,
profile.json, resume folder and jobs.db are never touched. These tests check what carries over from one step to
the next, and what does not.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fake_playwright import Rig
from src.api.app import create_app
from src.api.deps import get_answer_generator, get_browser_manager
from src.browser.manager import BrowserManager
from wizard import BASE, Step, Wizard, button, element, next_button, review_step

PDF = b"%PDF-1.4\n% synthetic resume used only by tests\n%%EOF\n"

PROFILE = {
    "personal": {"full_name": "Alex Rivera", "email": "alex@example.test", "phone": "+1 555 0100", "location": "Springfield, IL",
                 "linkedin_url": None, "website_url": "https://alex.example.test"},
    "education": [], "employment": [], "technical_skills": ["Python"],
    "approved_answers": [
        {"question": "Are you legally authorized to work in the US?", "answer": "Yes"},
    ],
}  # fmt: skip


def personal() -> Step:
    return Step(
        BASE,
        [
            element(id="first_name", name="first_name", label="First Name *", required=True),
            element(id="last_name", name="last_name", label="Last Name *", required=True),
            element(id="email", name="email", type="email", label="Email *", required=True),
            element(id="resume", name="resume", type="file", label="Resume/CV *", required=True, accept=".pdf,.doc,.docx"),
            element(id="cover_letter", name="cover_letter", type="file", label="Cover Letter"),
        ],
        [button("Back", _to="-1"), next_button("Next")],
        title="Step 1",
        facts={"headings": ["Your details"], "step_markers": 1},
    )


def questions() -> Step:
    return Step(
        BASE + "#questions",
        [
            element(id="legal", name="legal", label="Are you legally authorized to work in the US? *", required=True),
            element(id="legal2", name="legal2", label="Are you legally authorized to work in the United States?"),
            element(id="first_name_2", name="first_name_2", label="First name (as on your passport)"),
            element(id="website", name="website", type="url", label="Website"),
            element(id="gender", name="gender", tag="select", type="", label="Gender",
                    options=[{"label": "Male", "value": "1"}, {"label": "Female", "value": "2"}]),
            element(id="cv2", name="cv2", type="file", label="Upload your CV"),
            *[element(id=f"consent_{v}", name="consent", type="radio", label=label, choice_value=v,
                      question="Do you consent to the processing of your personal data?") for label, v in (("Yes", "yes"), ("No", "no"))],
        ],
        [button("Back", _to="-1"), next_button("Continue")],
        title="Step 2",
        facts={"headings": ["Questions"], "step_markers": 1},
    )


class Env:
    def __init__(self, client: TestClient, rig: Rig, manager: BrowserManager, docs: Path) -> None:
        self.client, self.rig, self.manager, self.docs = client, rig, manager, docs
        self.context = rig.playwright.context
        self.database = Path(os.environ["JOB_AGENT_DATABASE"])
        self.wizard = Wizard([personal(), questions(), review_step()])
        self.job: dict = {}
        self.answers: dict[str, dict] = {}
        self.resume = docs / "resume.pdf"

    # ---- setup helpers
    def start(self) -> dict:
        """Create the job, open its application in the fake browser and inspect step 1."""
        response = self.client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer", "description": "d", "url": BASE})
        assert response.status_code == 201, response.text
        self.job = response.json()
        assert self.client.post(f"/api/jobs/{self.job['id']}/open-application").status_code == 200
        self.wizard.attach(self.context.pages[0])
        return self.inspect()

    @property
    def id(self) -> int:
        return self.job["id"]

    def inspect(self) -> dict:
        response = self.client.post(f"/api/jobs/{self.id}/inspect-application")
        assert response.status_code == 200, response.text
        return response.json()

    def workflow(self) -> dict:
        response = self.client.get(f"/api/jobs/{self.id}/application-workflow")
        assert response.status_code == 200, response.text
        return response.json()

    def prepare(self, inspection: dict) -> None:
        response = self.client.post(f"/api/jobs/{self.id}/application-answers/prepare", json={"inspection": inspection})
        assert response.status_code == 200, response.text
        self.answers = {a["field"]["label"]: a for a in response.json()["answers"]}

    def approve(self, label: str, answer: str | None = None, *, include: bool = False) -> dict:
        row = self.answers[label]
        url = f"/api/jobs/{self.id}/application-answers/{row['id']}"
        if include:
            assert self.client.patch(url, json={"status": "pending"}).status_code == 200
        body: dict = {"status": "approved"}
        if answer is not None:
            body["answer"] = answer
        response = self.client.patch(url, json=body)
        assert response.status_code == 200, response.text
        self.answers[label] = response.json()
        return response.json()

    def fill(self, **body: object):
        return self.client.post(f"/api/jobs/{self.id}/autofill-application", json={"confirm": True, **body})

    def upload(self, label: str = "Resume/CV", **body: object):
        data = self.resume.read_bytes()
        payload = {"confirm": True, "field_key": self.answers[label]["field_key"], "file_name": self.resume.name,
                   "file_size": len(data), "file_sha256": hashlib.sha256(data).hexdigest(), **body}  # fmt: skip
        return self.client.post(f"/api/jobs/{self.id}/upload-resume", json=payload)

    def advance(self, *, skip: bool = False, fingerprint: str | None = None, **extra: object):
        step = self.workflow()["current_step"]
        body = {"confirm": True, "step_fingerprint": fingerprint or step["fingerprint"], "skip_unprocessed": skip, **extra}
        return self.client.post(f"/api/jobs/{self.id}/application-workflow/advance", json=body)

    # ---- observations
    def typed(self) -> dict[str, str]:
        return {selector: text for _, selector, text in self.context.filled}

    def rows(self, table: str) -> list[tuple]:
        with sqlite3.connect(self.database) as connection:
            return connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()

    def clicked(self) -> list[str]:
        return [text for _, text in self.context.clicked]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    docs = tmp_path / "documents"
    docs.mkdir()
    (docs / "resume.pdf").write_bytes(PDF)
    monkeypatch.setenv("JOB_AGENT_DOCUMENT_DIRS", str(docs))
    rig = Rig(tmp_path / "work" / "browser-profile")
    profile_path = Path(os.environ["JOB_AGENT_PROFILE"])
    profile_path.write_text(json.dumps({**PROFILE, "master_resume": str(docs / "resume.pdf")}), encoding="utf-8")
    manager = BrowserManager(lambda: rig.settings, starter=rig.starter, idle_check_seconds=30)
    app = create_app()
    app.dependency_overrides[get_browser_manager] = lambda: manager

    def no_ai():
        raise AssertionError("the workflow must never ask the AI for anything")

    app.dependency_overrides[get_answer_generator] = no_ai
    try:
        with TestClient(app, base_url="http://localhost") as client:
            yield Env(client, rig, manager, docs)
    finally:
        manager.close()


# ----------------------------------------------------------------------------- the status


def test_the_status_of_an_application_nobody_opened_is_not_started_and_starts_no_browser(env: Env) -> None:
    job = env.client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer", "description": "d", "url": BASE}).json()

    response = env.client.get(f"/api/jobs/{job['id']}/application-workflow")

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["submitted"], body["can_advance"], body["steps"]) == ("not_started", False, False, [])
    assert env.rig.starts == 0 and env.context.clicked == []


def test_inspecting_starts_the_workflow_and_describes_the_current_step(env: Env) -> None:
    env.start()

    body = env.workflow()

    assert body["status"] == "in_progress" and body["job_id"] == env.id and body["application_url"] == BASE
    step = body["current_step"]
    assert (step["index"], step["state"], step["field_count"], step["required_count"]) == (1, "current", 5, 4)
    assert body["current_inspected"] is True and body["current_url"] == BASE and body["inspected_at"]
    assert body["next_control"] == {"status": "verified", "label": "Next", "reason": None}
    assert body["can_advance"] is True and body["final_review"] is None
    assert body["submitted"] is False and body["submission_supported"] is False and body["manual_review_required"] is True


def test_the_status_endpoint_clicks_and_changes_nothing(env: Env) -> None:
    env.start()
    before = env.rows("application_answers")

    for _ in range(3):
        env.workflow()

    assert env.context.clicked == [] and env.context.filled == [] and env.rows("application_answers") == before


def test_a_foreign_origin_cannot_read_or_advance_the_workflow(env: Env) -> None:
    env.start()
    headers = {"Origin": "https://evil.example.net"}

    assert env.client.get(f"/api/jobs/{env.id}/application-workflow", headers=headers).status_code == 403
    step = env.workflow()["current_step"]
    response = env.client.post(
        f"/api/jobs/{env.id}/application-workflow/advance",
        json={"confirm": True, "step_fingerprint": step["fingerprint"], "skip_unprocessed": True},
        headers=headers,
    )
    assert response.status_code == 403 and env.context.clicked == []


# ----------------------------------------------------------------------------- confirmation


@pytest.mark.parametrize("body", [{}, {"step_fingerprint": "x"}, {"confirm": False, "step_fingerprint": "x"}, {"confirm": "yes", "step_fingerprint": "x"}])
def test_advancing_needs_an_explicit_confirmation(env: Env, body: dict) -> None:
    env.start()

    response = env.client.post(f"/api/jobs/{env.id}/application-workflow/advance", json=body)

    assert response.status_code == 422 and env.context.clicked == []


def test_an_unknown_field_in_the_advance_request_is_refused(env: Env) -> None:
    env.start()
    step = env.workflow()["current_step"]

    response = env.client.post(
        f"/api/jobs/{env.id}/application-workflow/advance",
        json={"confirm": True, "step_fingerprint": step["fingerprint"], "submit": True},
    )

    assert response.status_code == 422 and env.context.clicked == []


def test_the_confirmation_names_the_step_and_a_different_step_is_refused(env: Env) -> None:
    env.start()

    response = env.advance(skip=True, fingerprint="0123456789abcdef")

    assert response.status_code == 409 and "step you confirmed" in response.json()["detail"]
    assert env.context.clicked == []


def test_a_step_with_nothing_done_needs_an_explicit_skip(env: Env) -> None:
    env.start()

    response = env.advance()

    assert response.status_code == 409 and "Nothing has been filled" in response.json()["detail"] and env.context.clicked == []


# ----------------------------------------------------------------------------- each step on its own


def test_every_step_is_inspected_prepared_filled_and_uploaded_on_its_own(env: Env) -> None:
    env.prepare(env.start())
    for label in ("First Name", "Last Name", "Email"):
        env.approve(label)
    assert env.fill().json()["filled"] == 3
    assert env.upload().json()["status"] == "uploaded"
    status = env.workflow()
    assert status["current_step"]["answers_filled"] == 3 and status["current_step"]["resume"] == "uploaded"

    response = env.advance()  # everything approved was filled and the resume is attached: no skip needed

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["advanced"] is True and body["submitted"] is False
    assert body["workflow"]["current_step"]["index"] == 2 and [s["state"] for s in body["workflow"]["steps"]] == ["completed", "current"]
    assert body["workflow"]["current_step"]["answers_filled"] == 0 and body["workflow"]["current_step"]["resume"] == "none"
    assert env.clicked() == ["Next"]

    env.prepare(body["inspection"])  # step 2 starts from the new inspection
    env.approve("Website")
    assert env.fill().json()["filled"] == 1
    assert env.typed() == {
        '[id="first_name"]': "Alex", '[id="last_name"]': "Rivera", '[id="email"]': "alex@example.test",
        '[id="website"]': "https://alex.example.test",
    }  # fmt: skip
    assert len(env.context.uploaded) == 1  # the resume was attached once, on step 1


def test_after_moving_on_nothing_is_filled_until_the_new_step_is_prepared(env: Env) -> None:
    env.prepare(env.start())
    env.approve("First Name")
    env.fill()
    assert env.advance(skip=True).status_code == 200  # the resume was not uploaded: skipped on purpose
    typed_before = dict(env.typed())

    response = env.fill()  # the saved answers are still step 1's

    assert response.status_code in (409, 422) and env.typed() == typed_before


def test_approved_answers_are_the_only_thing_filled_on_any_step(env: Env) -> None:
    env.prepare(env.start())
    env.approve("Email")  # First Name and Last Name have suggestions but are not approved
    env.fill()
    body = env.advance(skip=True).json()
    env.prepare(body["inspection"])  # step 2: the Website suggestion comes from the profile but is not approved
    assert env.answers["Website"]["answer"] == "https://alex.example.test" and env.answers["Website"]["status"] == "pending"

    response = env.fill()

    assert response.status_code == 409  # nothing approved on this step
    assert env.typed() == {'[id="email"]': "alex@example.test"}


def test_an_approval_is_never_carried_to_a_different_question_on_the_next_step(env: Env) -> None:
    env.prepare(env.start())
    env.approve("First Name")
    env.fill()
    body = env.advance(skip=True).json()

    env.prepare(body["inspection"])

    similar = env.answers["First name (as on your passport)"]  # looks like "First Name", is another question
    assert similar["status"] == "pending" and similar["eligible_for_autofill"] is False
    assert env.answers["Website"]["eligible_for_autofill"] is False
    approved_now = [a for a in env.client.get(f"/api/jobs/{env.id}/application-answers").json()["answers"] if a["eligible_for_autofill"]]
    assert approved_now == []  # step 1's approval is on a form that is not on the page


def test_the_legal_answer_is_used_only_for_the_exact_question(env: Env) -> None:
    env.prepare(env.start())
    body = env.advance(skip=True).json()

    env.prepare(body["inspection"])

    exact = env.answers["Are you legally authorized to work in the US?"]
    near = env.answers["Are you legally authorized to work in the United States?"]
    assert (exact["answer"], exact["sensitive"], exact["status"]) == ("Yes", True, "pending")
    assert near["answer"] == "" and near["sensitive"] is True and "exact question" in near["reason"]  # similar wording is not enough


def test_self_identification_questions_stay_excluded_and_unfilled_on_every_step(env: Env) -> None:
    env.prepare(env.start())
    body = env.advance(skip=True).json()
    env.prepare(body["inspection"])
    gender = env.answers["Gender"]

    assert gender["eeo"] is True and gender["status"] == "excluded" and gender["eligible_for_autofill"] is False
    assert env.client.patch(f"/api/jobs/{env.id}/application-answers/{gender['id']}", json={"status": "approved"}).status_code == 409
    env.approve("Website")
    env.fill()
    assert '[id="gender"]' not in env.typed() and env.context.selected == []


def test_a_consent_question_is_never_answered_even_when_the_user_approved_a_yes(env: Env) -> None:
    env.prepare(env.start())
    body = env.advance(skip=True).json()
    env.prepare(body["inspection"])
    consent = "Do you consent to the processing of your personal data?"
    env.approve(consent, "Yes")  # the user approved it, as autofill's own safeguard is the last line of defence

    result = env.fill().json()

    (field,) = [f for f in result["fields"] if f["label"] == consent]
    assert (field["status"], field["code"]) == ("skipped", "consent") and env.context.checked == []


def test_consent_checkboxes_on_the_review_page_are_never_touched(env: Env) -> None:
    env.prepare(env.start())
    env.advance(skip=True)
    body = env.advance(skip=True).json()

    assert body["workflow"]["status"] == "awaiting_review"
    env.prepare(body["inspection"])
    certify = env.answers["I certify that my answers are true"]
    assert certify["status"] != "approved" and certify["answer"] == ""
    assert env.context.checked == [] and env.context.filled == []


# ----------------------------------------------------------------------------- the resume across steps


def test_the_resume_goes_only_to_a_resume_field(env: Env) -> None:
    env.prepare(env.start())

    cover = env.upload("Cover Letter")

    assert cover.status_code == 422 and "cover-letter" in cover.json()["detail"] and env.context.uploaded == []


def test_an_attachment_is_not_replaced_by_a_second_upload(env: Env) -> None:
    env.prepare(env.start())
    assert env.upload().json()["status"] == "uploaded"

    second = env.upload().json()

    assert (second["status"], second["code"]) == ("skipped", "existing_attachment") and len(env.context.uploaded) == 1


def test_the_resume_is_never_uploaded_a_second_time_in_the_application_without_confirmation(env: Env) -> None:
    env.prepare(env.start())
    assert env.upload().json()["status"] == "uploaded"
    body = env.advance().json()
    assert body["workflow"]["resume_uploaded"] is True
    env.prepare(body["inspection"])  # step 2 has its own "Upload your CV" field

    refused = env.upload("Upload your CV")

    assert refused.status_code == 409 and "already attached" in refused.json()["detail"] and len(env.context.uploaded) == 1
    replaced = env.upload("Upload your CV", replace_existing=True)  # the user explicitly confirmed
    assert replaced.status_code == 200 and replaced.json()["status"] == "uploaded" and len(env.context.uploaded) == 2


def test_a_resume_that_is_still_waiting_must_be_uploaded_or_skipped_before_moving_on(env: Env) -> None:
    env.prepare(env.start())
    env.approve("Email")
    env.fill()

    status = env.workflow()
    refused = env.advance()

    assert status["pending_uploads"] == ["Resume/CV"] and status["pending_answers"] == []
    assert refused.status_code == 409 and "Resume/CV" in refused.json()["detail"] and env.context.clicked == []
    assert env.advance(skip=True).status_code == 200


# ----------------------------------------------------------------------------- nothing is assumed after navigation


def test_a_field_filled_on_a_step_is_not_assumed_to_still_be_filled_after_coming_back(env: Env) -> None:
    env.prepare(env.start())
    env.approve("First Name")
    env.fill()
    env.advance(skip=True)
    env.wizard.show(0)  # the user goes back to step 1 in the browser: the page was reset
    inspection = env.inspect()

    status = env.workflow()
    assert status["current_step"]["answers_filled"] == 0 and status["current_step"]["index"] == 1
    env.prepare(inspection)
    assert env.answers["First Name"]["status"] == "approved"  # the approval is the same question, kept
    assert env.fill().json()["filled"] == 1  # and the field is filled again, because the page was reset


def test_the_page_must_be_inspected_again_before_filling_after_it_changed_by_itself(env: Env) -> None:
    env.prepare(env.start())
    env.approve("First Name")
    env.wizard.show(1)  # the site moved to step 2 without this app doing anything

    response = env.fill()

    assert response.status_code == 409 and env.typed() == {}


# ----------------------------------------------------------------------------- the final review page


def test_the_application_stops_at_the_final_review_page_and_says_so(env: Env) -> None:
    env.prepare(env.start())
    env.advance(skip=True)
    response = env.advance(skip=True)

    body = response.json()
    assert response.status_code == 200 and body["advanced"] is True and body["submitted"] is False
    workflow = body["workflow"]
    assert workflow["status"] == "awaiting_review" and workflow["final_review"]["confidence"] == "likely"
    assert workflow["current_url"] == BASE + "#review" and workflow["can_advance"] is False
    assert [s["state"] for s in workflow["steps"]] == ["skipped", "skipped", "final_review"]
    assert "NOT been submitted" in body["message"] and "NOT been submitted" in workflow["message"]
    assert env.clicked() == ["Next", "Continue"]  # Submit application was never clicked

    again = env.advance(skip=True)
    assert again.status_code == 409 and "NOT been submitted" in again.json()["detail"]
    assert env.clicked() == ["Next", "Continue"]


# ----------------------------------------------------------------------------- nothing is submitted


def test_there_is_no_endpoint_that_submits_an_application(env: Env) -> None:
    paths = env.client.get("/openapi.json").json()["paths"]
    workflow_paths = sorted(p for p in paths if "workflow" in p)

    assert workflow_paths == ["/api/jobs/{job_id}/application-workflow", "/api/jobs/{job_id}/application-workflow/advance"]
    assert not [p for p in paths if "submit" in p.lower() or "apply" in p.lower().replace("application", "")]
    for path in ("/api/jobs/1/submit", "/api/jobs/1/submit-application", "/api/jobs/1/application-workflow/submit"):
        assert env.client.post(path).status_code in (404, 405)


def test_no_response_ever_says_the_application_was_submitted(env: Env) -> None:
    env.prepare(env.start())
    responses = [env.workflow(), env.advance(skip=True).json(), env.advance(skip=True).json(), env.workflow()]

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "submitted":
                    assert item is False
                yield from walk(item)
        elif isinstance(value, list):
            for item in value:
                yield from walk(item)
        else:
            yield value

    for response in responses:
        list(walk(response))
    schema = env.client.get("/openapi.json").json()["components"]["schemas"]
    assert schema["WorkflowStatus"]["properties"]["submitted"]["const"] is False
    assert "submitted" not in schema["WorkflowStatus"]["properties"]["status"]["enum"]


def test_moving_on_writes_nothing_to_the_database(env: Env) -> None:
    env.prepare(env.start())
    env.approve("First Name")
    env.fill()
    before = env.rows("application_answers"), env.rows("jobs")

    assert env.advance(skip=True).status_code == 200
    assert env.advance(skip=True).status_code == 200

    assert (env.rows("application_answers"), env.rows("jobs")) == before


def test_the_responses_never_contain_the_users_answers(env: Env) -> None:
    env.prepare(env.start())
    for label in ("First Name", "Last Name", "Email"):
        env.approve(label)
    env.fill()
    texts = [env.client.get(f"/api/jobs/{env.id}/application-workflow").text, env.advance().text]

    for text in texts:
        assert "alex@example.test" not in text and "Rivera" not in text and "+1 555 0100" not in text
