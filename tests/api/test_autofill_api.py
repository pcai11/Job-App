"""Tests for POST /api/jobs/{id}/autofill-application (assisted autofill of approved answers).

The browser is a real ``BrowserManager`` over the fake Playwright: no browser starts, the fake
page records every fill and refuses (and logs) everything else, and the real browser profile,
profile.json and jobs.db are never touched.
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
from src.storage import SQLiteStorage

JOB_URL = "https://boards.greenhouse.io/example/jobs/1?gh_jid=1"
OTHER_URL = "https://boards.greenhouse.io/example/jobs/2?gh_jid=2"

PROFILE = {
    "personal": {"full_name": "Alex Rivera", "email": "alex@example.test", "phone": "+1 555 0100", "location": "Springfield, IL",
                 "linkedin_url": None, "website_url": None},
    "education": [], "employment": [], "technical_skills": ["Python"],
    "approved_answers": [{"question": "Are you legally authorized to work in the US?", "answer": "Yes"}],
}  # fmt: skip


def control(**kw: object) -> dict:
    return {"tag": "input", "type": "text", **kw}


def page_payload(url: str = JOB_URL, extra: list[dict] | None = None) -> dict:
    elements = [
        control(id="first_name", name="first_name", label="First Name *", required=True),
        control(id="last_name", name="last_name", label="Last Name *", required=True),
        control(id="email", name="email", type="email", label="Email *", required=True),
        control(id="phone", name="phone", type="tel", label="Phone"),
        control(id="website", name="website", type="url", label="Website"),
        {"tag": "textarea", "id": "why", "label": "Why do you want to work here?"},
        control(id="pronouns", label="What are your pronouns?"),
        control(id="legal", label="Are you legally authorized to work in the US? *", required=True),
        control(type="file", id="resume", label="Resume/CV *", required=True),
        {"tag": "select", "id": "country", "label": "Country",
         "options": [{"label": "Select...", "value": ""}, {"label": "US", "value": "us"}, {"label": "UK", "value": "uk"}]},
        {"tag": "select", "id": "gender", "name": "gender", "label": "Gender", "options": [{"label": "Male", "value": "1"}]},
        control(type="number", id="years", label="Years of experience"),
        *[{"tag": "input", "type": "radio", "id": f"relocate_{v}", "name": "relocate", "label": label, "choice_value": v,
           "question": "Willing to relocate?"} for label, v in (("Yes", "yes"), ("No", "no"))],
        *(extra or []),
    ]  # fmt: skip
    return {"frame_url": url, "title": "Apply", "scope": "selector", "matched_selectors": ["#application_form"],
            "truncated": False, "elements": elements}  # fmt: skip


class Env:
    def __init__(self, client: TestClient, rig: Rig, manager: BrowserManager, profile_path: Path) -> None:
        self.client, self.rig, self.manager, self.profile_path = client, rig, manager, profile_path
        self.context = rig.playwright.context
        self.database = Path(os.environ["JOB_AGENT_DATABASE"])
        self.job: dict = {}
        self.answers: dict[str, dict] = {}

    # ---- setup helpers
    def create_job(self, url: str = JOB_URL, **kw: object) -> dict:
        payload = {"company": "Example Co", "title": "Engineer", "description": "d", "url": url, **kw}
        response = self.client.post("/api/jobs", json=payload)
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

    def approve(self, label: str, answer: str | None = None, *, include: bool = False, job: dict | None = None) -> dict:
        job = job or self.job
        row = self.answers[label]
        url = f"/api/jobs/{job['id']}/application-answers/{row['id']}"
        if include:
            assert self.client.patch(url, json={"status": "pending"}).status_code == 200
        body: dict = {"status": "approved"}
        if answer is not None:
            body["answer"] = answer
        response = self.client.patch(url, json=body)
        assert response.status_code == 200, response.text
        self.answers[label] = response.json()
        return response.json()

    def ready(self, *labels: str) -> None:
        """Open, inspect, prepare and approve the named profile-matched answers."""
        self.job = self.create_job()
        self.prepare(self.inspect())
        for label in labels:
            self.approve(label)

    def fill(self, job: dict | None = None, **body: object):
        job = job or self.job
        return self.client.post(f"/api/jobs/{job['id']}/autofill-application", json={"confirm": True, **body})

    # ---- observations
    def typed(self) -> dict[str, str]:
        return {selector: text for _, selector, text in self.context.filled}

    def rows(self, table: str) -> list[tuple]:
        with sqlite3.connect(self.database) as connection:
            return connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()

    @property
    def page(self):
        return self.context.pages[0]


@pytest.fixture
def env(tmp_path: Path):
    rig = Rig(tmp_path / "work" / "browser-profile")
    rig.playwright.context.sites[JOB_URL] = {"title": "Apply", "main": page_payload()}
    rig.playwright.context.sites[OTHER_URL] = {"title": "Apply 2", "main": page_payload(OTHER_URL)}
    profile_path = Path(os.environ["JOB_AGENT_PROFILE"])
    profile_path.write_text(json.dumps(PROFILE), encoding="utf-8")
    manager = BrowserManager(lambda: rig.settings, starter=rig.starter, idle_check_seconds=30)
    app = create_app()
    app.dependency_overrides[get_browser_manager] = lambda: manager

    def no_ai():
        raise AssertionError("autofill must never ask the AI for anything")

    app.dependency_overrides[get_answer_generator] = no_ai
    try:
        with TestClient(app, base_url="http://localhost") as client:
            yield Env(client, rig, manager, profile_path)
    finally:
        manager.close()


# ----------------------------------------------------------------------------- the happy path


def test_only_approved_answers_are_filled_and_the_result_says_so(env: Env) -> None:
    env.ready("First Name", "Last Name", "Email")  # approved from the profile suggestions
    env.approve("Website", "https://alex.example.test")  # blank suggestion, typed by the user, approved
    # Phone has a suggestion from the profile but is NOT approved

    response = env.fill()

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["considered"], body["filled"], body["skipped"]) == (4, 4, 0)
    assert [(f["label"], f["status"]) for f in body["fields"]] == [
        ("First Name", "filled"), ("Last Name", "filled"), ("Email", "filled"), ("Website", "filled")
    ]  # fmt: skip
    assert body["manual_review_required"] is True and body["submitted"] is False
    assert env.typed() == {
        '[id="first_name"]': "Alex",
        '[id="last_name"]': "Rivera",
        '[id="email"]': "alex@example.test",
        '[id="website"]': "https://alex.example.test",
    }
    text = response.text
    assert "alex@example.test" not in text and "Rivera" not in text and "+1 555 0100" not in text  # no answers in the result


def test_a_suggestion_that_was_never_approved_is_never_typed(env: Env) -> None:
    env.ready("Email")
    assert env.answers["Phone"]["answer"] == "+1 555 0100" and env.answers["Phone"]["status"] == "pending"

    assert env.fill().status_code == 200

    assert list(env.typed()) == ['[id="email"]']


def test_nothing_is_filled_when_nothing_is_approved(env: Env) -> None:
    env.ready()

    response = env.fill()

    assert response.status_code == 409 and "no approved answers" in response.json()["detail"]
    assert env.context.filled == []


def test_rejected_revoked_and_edited_after_approval_answers_are_not_typed(env: Env) -> None:
    env.ready("First Name", "Last Name", "Email", "Phone")
    job_id = env.job["id"]
    patch = lambda label, **b: env.client.patch(f"/api/jobs/{job_id}/application-answers/{env.answers[label]['id']}", json=b)  # noqa: E731
    patch("First Name", status="rejected")
    patch("Last Name", status="pending")  # revoked
    patch("Email", answer="someone.else@example.test")  # an edit revokes the approval

    response = env.fill()

    assert response.status_code == 200 and response.json()["considered"] == 1
    assert env.typed() == {'[id="phone"]': "+1 555 0100"}


def test_the_user_edited_text_is_what_gets_typed(env: Env) -> None:
    env.ready()
    env.approve("Email", "edited@example.test")

    assert env.fill().status_code == 200
    assert env.typed() == {'[id="email"]': "edited@example.test"}


# ----------------------------------------------------------------------------- never-fill categories


def test_self_identification_is_never_typed_even_after_the_user_approved_their_own_answer(env: Env) -> None:
    env.ready("Email")
    approved = env.approve("What are your pronouns?", "she/her", include=True)  # allowed by the 9.4 safeguards
    assert approved["status"] == "approved" and approved["eligible_for_autofill"]

    body = env.fill().json()

    pronouns = next(f for f in body["fields"] if f["label"] == "What are your pronouns?")
    assert (pronouns["status"], pronouns["code"]) == ("skipped", "self_identification")
    assert list(env.typed()) == ['[id="email"]']


def test_unsupported_field_types_are_skipped_even_when_approved(env: Env) -> None:
    env.ready("Email")
    env.approve("Years of experience", "5")

    body = env.fill().json()

    years = next(f for f in body["fields"] if f["label"] == "Years of experience")
    assert (years["status"], years["code"]) == ("skipped", "unsupported_type")
    assert (body["considered"], body["filled"], body["skipped"]) == (2, 1, 1)
    assert list(env.typed()) == ['[id="email"]']


def test_a_legal_question_is_filled_only_because_the_user_approved_it_and_is_flagged(env: Env) -> None:
    env.ready()
    assert env.answers["Are you legally authorized to work in the US?"]["answer"] == "Yes"  # from the exact approved answer
    env.approve("Are you legally authorized to work in the US?")

    body = env.fill().json()

    assert body["filled"] == 1 and body["fields"][0]["sensitive"] is True
    assert env.typed() == {'[id="legal"]': "Yes"}


def test_an_unapproved_legal_answer_is_not_typed(env: Env) -> None:
    env.ready("Email")

    env.fill()

    assert '[id="legal"]' not in env.typed()


# ----------------------------------------------------------------------------- confirmation and validation


def test_the_request_must_confirm(env: Env) -> None:
    env.ready("Email")
    url = f"/api/jobs/{env.job['id']}/autofill-application"

    assert env.client.post(url).status_code == 422
    assert env.client.post(url, json={}).status_code == 422
    assert env.client.post(url, json={"confirm": False}).status_code == 422
    assert env.client.post(url, json={"confirm": True, "everything": True}).status_code == 422
    assert env.context.filled == []


def test_only_keys_limits_what_is_filled(env: Env) -> None:
    env.ready("First Name", "Email")

    body = env.fill(only_keys=[env.answers["Email"]["field_key"]]).json()

    assert body["considered"] == 1 and list(env.typed()) == ['[id="email"]']


def test_keys_without_an_approved_answer_are_refused(env: Env) -> None:
    env.ready("Email")
    phone = env.answers["Phone"]["field_key"]  # suggested, not approved

    for body in ({"only_keys": [phone]}, {"overwrite_keys": [phone]}, {"only_keys": ["nope"]}):
        response = env.fill(**body)
        assert response.status_code == 422 and "approved answer" in response.json()["detail"]
    assert env.fill(only_keys=[]).status_code == 409
    assert env.context.filled == []


def test_unknown_job_and_job_without_a_url(env: Env) -> None:
    assert env.client.post("/api/jobs/9999/autofill-application", json={"confirm": True}).status_code == 404
    no_url = env.create_job(url=None)
    response = env.client.post(f"/api/jobs/{no_url['id']}/autofill-application", json={"confirm": True})
    assert response.status_code == 422 and "no application URL" in response.json()["detail"]


def test_other_websites_cannot_trigger_autofill(env: Env) -> None:
    env.ready("Email")
    url = f"/api/jobs/{env.job['id']}/autofill-application"

    refused = env.client.post(url, json={"confirm": True}, headers={"Origin": "https://evil.example"})
    allowed = env.client.post(url, json={"confirm": True}, headers={"Origin": "http://localhost:5173"})

    assert refused.status_code == 403 and allowed.status_code == 200
    assert len(env.context.filled) == 1  # only the allowed request typed anything


# ----------------------------------------------------------------------------- existing text


def test_text_the_user_already_entered_is_preserved_until_they_confirm(env: Env) -> None:
    env.ready("First Name", "Email")
    page_with_text = page_payload()
    page_with_text["elements"][0]["_value"] = "Typed by me"
    env.page.main_frame.responses = [page_with_text]

    body = env.fill().json()

    first = next(f for f in body["fields"] if f["label"] == "First Name")
    assert (first["status"], first["code"], first["can_replace"]) == ("skipped", "existing_value", True)
    assert env.typed() == {'[id="email"]': "alex@example.test"}

    # the user confirms replacing just that field
    again = env.fill(only_keys=[first["field_key"]], overwrite_keys=[first["field_key"]]).json()

    assert again["filled"] == 1 and env.typed()['[id="first_name"]'] == "Alex"


# ----------------------------------------------------------------------------- the page or the form changed


def test_a_page_that_is_not_the_inspected_one_is_refused(env: Env) -> None:
    env.ready("Email")
    env.page.url = "https://boards.greenhouse.io/example/jobs/1/confirmation"

    response = env.fill()

    assert response.status_code == 409 and "moved on" in response.json()["detail"]
    assert env.context.filled == []


def test_a_form_that_changed_since_inspection_is_refused_until_it_is_inspected_again(env: Env) -> None:
    env.ready("Email")
    env.page.main_frame.responses = [page_payload(extra=[control(id="new_q", label="A new question")])]

    response = env.fill()

    assert response.status_code == 409 and "changed since it was inspected" in response.json()["detail"]
    assert env.context.filled == []

    # inspect again, refresh the answers from it, and autofill works on the new form
    env.prepare(env.inspect())
    assert env.fill().status_code == 200 and list(env.typed()) == ['[id="email"]']


def test_a_form_with_a_missing_field_is_refused(env: Env) -> None:
    env.ready("Email")
    payload = page_payload()
    del payload["elements"][3]  # the phone field disappears
    env.page.main_frame.responses = [payload]

    response = env.fill()

    assert response.status_code == 409 and "removed or renamed" in response.json()["detail"]
    assert env.context.filled == []


def test_a_job_whose_application_url_was_edited_is_not_filled_into_the_old_tab(env: Env) -> None:
    env.ready("Email")
    env.client.patch(f"/api/jobs/{env.job['id']}", json={"url": OTHER_URL})

    response = env.fill()

    assert response.status_code == 409 and "not open any more" in response.json()["detail"]  # no tab for the new address
    assert env.context.filled == []


# ----------------------------------------------------------------------------- the browser and its tabs


def test_without_an_open_browser_nothing_is_started(env: Env) -> None:
    env.job = env.create_job()
    # answers can be prepared from an inspection result without any browser running...
    inspection = {"url": JOB_URL, "page_url": JOB_URL, "ats": "greenhouse", "opened_new_tab": False, "form_found": True, "notes": [],
                  "inspected_at": "2026-11-20T10:00:00+00:00", "fields": [
                      {"label": "Email", "type": "email", "required": True, "category": "standard", "id": "email", "name": "email"}]}  # fmt: skip
    env.prepare(inspection)
    env.approve("Email")

    response = env.fill()

    assert response.status_code == 409 and "No application browser window is open" in response.json()["detail"]
    assert env.rig.starts == 0 and "launch" not in env.rig.events  # autofill does not start a browser


def test_a_tab_that_was_opened_but_not_inspected_is_refused(env: Env) -> None:
    env.job = env.create_job()
    inspection = env.inspect()  # opens and inspects...
    env.prepare(inspection)
    env.approve("Email")
    env.client.post(f"/api/jobs/{env.job['id']}/open-application")  # ...then the page is opened again in a new tab

    response = env.fill()

    assert response.status_code == 409 and "has not been inspected" in response.json()["detail"]
    assert env.context.filled == []


def test_a_closed_application_tab_is_refused_and_nothing_new_is_opened(env: Env) -> None:
    env.ready("Email")
    env.page.close_tab()
    tabs, events = len(env.context.pages), list(env.rig.events)

    response = env.fill()

    assert response.status_code == 409 and "not open any more" in response.json()["detail"]
    assert len(env.context.pages) == tabs and list(env.rig.events) == events


def test_a_closed_browser_window_is_refused(env: Env) -> None:
    env.ready("Email")
    env.context.simulate_user_closing_the_window()

    response = env.fill()

    assert response.status_code == 409 and "window was closed" in response.json()["detail"]
    assert env.context.filled == []


def test_a_tab_the_user_opened_themselves_is_never_filled(env: Env) -> None:
    env.ready("Email")
    mine = env.context.new_page()
    mine.url = JOB_URL
    mine.main_frame.responses = [page_payload()]

    assert env.fill().status_code == 200

    assert env.context.filled_pages == [env.page] and mine not in env.context.filled_pages


def test_answers_of_one_job_are_never_typed_into_another_jobs_tab(env: Env) -> None:
    env.ready("Email")
    other = env.create_job(url=OTHER_URL)
    env.prepare(env.inspect(other), job=other)  # the other job has a tab and answers, none approved

    response = env.fill(other)

    assert response.status_code == 409 and "no approved answers" in response.json()["detail"]
    assert env.context.filled == []
    assert env.fill().status_code == 200 and env.context.filled_pages == [env.page]


# ----------------------------------------------------------------------------- partial failures


def test_a_detached_field_is_skipped_and_the_others_are_filled(env: Env) -> None:
    env.ready("First Name", "Email", "Phone")
    payload = page_payload()
    payload["elements"][2]["_detached"] = True  # the email element is replaced by the page mid-fill
    env.page.main_frame.responses = [payload]

    response = env.fill()

    assert response.status_code == 200
    body = response.json()
    assert [(f["label"], f["status"], f["code"]) for f in body["fields"]] == [
        ("First Name", "filled", None), ("Email", "skipped", "failed"), ("Phone", "filled", None)
    ]  # fmt: skip
    assert (body["considered"], body["filled"], body["skipped"]) == (3, 2, 1)


def test_a_hidden_field_is_skipped_with_a_reason(env: Env) -> None:
    env.ready("First Name", "Email")
    payload = page_payload()
    payload["elements"][0]["visible"] = False
    env.page.main_frame.responses = [payload]

    body = env.fill().json()

    assert [(f["label"], f["code"]) for f in body["fields"] if f["status"] == "skipped"] == [("First Name", "not_fillable")]


# ----------------------------------------------------------------------------- only approved answers, from one place


def test_approved_answers_come_only_from_list_approved_answers(env: Env, monkeypatch) -> None:
    env.ready("Email")
    calls: list[int] = []
    original = SQLiteStorage.list_approved_answers

    def spy(self: SQLiteStorage, job_id: int):
        calls.append(job_id)
        return original(self, job_id)

    monkeypatch.setattr(SQLiteStorage, "list_approved_answers", spy)

    assert env.fill().status_code == 200
    assert calls == [env.job["id"]]


def test_the_profile_is_not_consulted_when_filling(env: Env, monkeypatch) -> None:
    env.ready("Email")
    env.profile_path.unlink()  # even with no profile at all, approved answers are typed

    def refuse(*args: object, **kwargs: object):
        raise AssertionError("autofill must not read the profile")

    monkeypatch.setattr("src.api.routers.answers.load_profile", refuse)
    monkeypatch.setattr("src.profile.load_profile", refuse)

    assert env.fill().status_code == 200 and env.typed() == {'[id="email"]': "alex@example.test"}


def test_filling_changes_no_answer_no_approval_and_no_job(env: Env) -> None:
    env.ready("First Name", "Email")
    answers, jobs = env.rows("application_answers"), env.rows("jobs")
    profile = hashlib.sha256(env.profile_path.read_bytes()).hexdigest()

    assert env.fill().status_code == 200

    assert env.rows("application_answers") == answers and env.rows("jobs") == jobs
    assert hashlib.sha256(env.profile_path.read_bytes()).hexdigest() == profile
    assert not env.profile_path.with_suffix(".json.bak").exists()


def test_the_ai_is_never_asked_during_autofill(env: Env) -> None:
    """The AI dependency in this fixture raises if it is ever resolved; filling works regardless."""
    env.ready("Email")

    assert env.fill().status_code == 200


# ----------------------------------------------------------------------------- no clicks, uploads, navigation or submission


def test_a_complete_run_clicks_uploads_navigates_and_submits_nothing(env: Env) -> None:
    env.ready("First Name", "Last Name", "Email", "Phone")
    env.approve("Country", "US")  # a dropdown the user approved
    after_inspection = list(env.rig.events)
    visited, tabs = list(env.page.visited), len(env.context.pages)

    response = env.fill()

    assert response.status_code == 200 and response.json()["submitted"] is False
    assert env.context.forbidden == []  # no click / press / upload / uncheck attempt of any kind
    new_events = list(env.rig.events)[len(after_inspection):]
    assert new_events and all(event.startswith(("fill ", "select ")) for event in new_events)  # fills and the one dropdown choice
    assert env.page.visited == visited and len(env.context.pages) == tabs  # no navigation, no new tab
    assert '[id="resume"]' not in env.typed() and env.context.selected == [(JOB_URL, '[id="country"]', "us")]


def test_filling_twice_does_not_overwrite_what_it_just_typed(env: Env) -> None:
    env.ready("Email")
    assert env.fill().json()["filled"] == 1

    second = env.fill().json()

    assert (second["filled"], second["skipped"]) == (0, 1) and second["fields"][0]["code"] == "existing_value"
    assert len(env.context.filled) == 1


def test_the_endpoint_is_the_only_one_that_ever_fills(env: Env) -> None:
    """Inspecting, preparing, approving and generating never type into the page."""
    env.ready("First Name", "Email", "Phone")
    env.client.post(f"/api/jobs/{env.job['id']}/inspect-application")
    env.client.delete(f"/api/jobs/{env.job['id']}/application-answers")

    assert env.context.filled == [] and env.context.forbidden == []


# ----------------------------------------------------------------------------- dropdowns and radio buttons (Step 9.6)


def mutate(env: Env, label: str, **changes: object) -> None:
    """Change one control of the page that is live in the browser now (not the inspected result)."""
    payload = page_payload()
    for element in payload["elements"]:
        if element.get("label", "").rstrip(" *") == label or element.get("question") == label:
            element.update(changes)
    env.page.main_frame.responses = [payload]


def test_an_approved_dropdown_and_radio_answer_are_chosen_and_reported_without_the_answers(env: Env) -> None:
    env.ready("Email")
    env.approve("Country", "UK")
    env.approve("Willing to relocate?", "No")

    response = env.fill()

    assert response.status_code == 200, response.text
    body = response.json()
    assert [(f["label"], f["field_type"], f["status"]) for f in body["fields"]] == [
        ("Email", "email", "filled"), ("Country", "select", "filled"), ("Willing to relocate?", "radio", "filled")
    ]  # fmt: skip
    assert env.context.selected == [(JOB_URL, '[id="country"]', "uk")]
    assert env.context.checked == [(JOB_URL, 'input[type="radio"][name="relocate"][id="relocate_no"]')]
    assert '"UK"' not in response.text and "relocate_no" not in response.text and body["submitted"] is False


def test_dropdown_and_radio_answers_that_were_not_approved_are_never_used(env: Env) -> None:
    env.ready("Email")
    env.approve("Country", "US")
    env.approve("Willing to relocate?", "Yes")
    job_id = env.job["id"]
    patch = lambda label, **b: env.client.patch(f"/api/jobs/{job_id}/application-answers/{env.answers[label]['id']}", json=b)  # noqa: E731
    patch("Country", status="pending")  # revoked
    patch("Willing to relocate?", answer="No")  # edited after approval: approval revoked

    body = env.fill().json()

    assert [f["label"] for f in body["fields"]] == ["Email"]
    assert env.context.selected == [] and env.context.checked == []


def test_self_identification_dropdowns_are_never_chosen_even_when_approved(env: Env) -> None:
    env.ready("Email")
    approved = env.approve("Gender", "Male", include=True)
    assert approved["status"] == "approved" and approved["eligible_for_autofill"]

    body = env.fill().json()

    gender = next(f for f in body["fields"] if f["label"] == "Gender")
    assert (gender["status"], gender["code"]) == ("skipped", "self_identification")
    assert env.context.selected == []


def test_an_existing_dropdown_selection_is_kept_and_replaced_only_for_the_field_the_user_names(env: Env) -> None:
    env.ready("Email")
    env.approve("Country", "UK")
    mutate(env, "Country", _selected=1)  # the user already chose US in the browser

    body = env.fill().json()

    country = next(f for f in body["fields"] if f["label"] == "Country")
    assert (country["status"], country["code"], country["can_replace"]) == ("skipped", "existing_selection", True)
    assert env.context.selected == []

    again = env.fill(only_keys=[country["field_key"]], overwrite_keys=[country["field_key"]]).json()

    assert again["filled"] == 1 and env.context.selected == [(JOB_URL, '[id="country"]', "uk")]
    assert [f["label"] for f in again["fields"]] == ["Country"]  # replacement is specific to that one field


def test_an_existing_radio_selection_is_kept_until_the_user_confirms_that_group(env: Env) -> None:
    env.ready("Email")
    env.approve("Willing to relocate?", "Yes")
    payload = page_payload()
    next(e for e in payload["elements"] if e.get("id") == "relocate_no")["_checked"] = True
    env.page.main_frame.responses = [payload]

    kept = env.fill().json()

    group = next(f for f in kept["fields"] if f["label"] == "Willing to relocate?")
    assert (group["status"], group["code"], group["can_replace"]) == ("skipped", "existing_selection", True)
    assert env.context.checked == []

    replaced = env.fill(only_keys=[group["field_key"]], overwrite_keys=[group["field_key"]]).json()

    assert replaced["filled"] == 1 and len(env.context.checked) == 1


def test_a_dropdown_whose_choices_changed_is_skipped_with_a_reason(env: Env) -> None:
    env.ready("Email")
    env.approve("Country", "UK")
    mutate(env, "Country", options=[{"label": "Select...", "value": ""}, {"label": "US", "value": "us"}, {"label": "UK", "value": "uk"}, {"label": "FR", "value": "fr"}])

    body = env.fill().json()

    country = next(f for f in body["fields"] if f["label"] == "Country")
    assert (country["status"], country["code"]) == ("skipped", "changed") and env.context.selected == []


def test_an_approved_answer_whose_only_matching_choice_is_disabled_is_skipped(env: Env) -> None:
    env.ready("Email")
    env.approve("Country", "UK")
    # the page now disables that choice (inspection does not see that, so the form still looks the same)
    mutate(env, "Country", options=[{"label": "Select...", "value": ""}, {"label": "US", "value": "us"}, {"label": "UK", "value": "uk", "disabled": True}])

    body = env.fill().json()

    country = next(f for f in body["fields"] if f["label"] == "Country")
    assert (country["status"], country["code"]) == ("skipped", "no_matching_option") and env.context.selected == []


def test_choosing_changes_no_answer_no_approval_and_no_job(env: Env) -> None:
    env.ready("Email")
    env.approve("Country", "UK")
    env.approve("Willing to relocate?", "Yes")
    answers, jobs = env.rows("application_answers"), env.rows("jobs")
    profile = hashlib.sha256(env.profile_path.read_bytes()).hexdigest()

    assert env.fill().status_code == 200 and env.context.selected and env.context.checked

    assert env.rows("application_answers") == answers and env.rows("jobs") == jobs
    assert hashlib.sha256(env.profile_path.read_bytes()).hexdigest() == profile


def test_choosing_twice_does_not_overwrite_what_it_just_chose(env: Env) -> None:
    env.ready()
    env.approve("Country", "UK")
    env.approve("Willing to relocate?", "Yes")
    assert env.fill().json()["filled"] == 2

    second = env.fill().json()

    assert (second["filled"], second["skipped"]) == (0, 2)
    assert [(f["code"], f["can_replace"]) for f in second["fields"]] == [("existing_selection", False)] * 2
    assert len(env.context.selected) == 1 and len(env.context.checked) == 1


def test_other_websites_cannot_trigger_a_dropdown_choice(env: Env) -> None:
    env.ready()
    env.approve("Country", "UK")
    url = f"/api/jobs/{env.job['id']}/autofill-application"

    refused = env.client.post(url, json={"confirm": True}, headers={"Origin": "https://evil.example"})

    assert refused.status_code == 403 and env.context.selected == []


# ----------------------------------------------------------------------------- checkboxes (Step 12.1)


def _boxes(name: str, question: str, choices: list[tuple[str, str]], **kw: object) -> list[dict]:
    return [{"tag": "input", "type": "checkbox", "id": f"{name}_{v}", "name": name, "label": label, "choice_value": v,
             "question": question, **kw} for label, v in choices]  # fmt: skip


def test_approved_checkbox_answers_are_ticked_and_legal_ones_never_are(env: Env) -> None:
    extra = [
        *_boxes("langs", "Languages", [("Python", "py"), ("Go", "go"), ("Rust", "rs")]),
        {"tag": "input", "type": "checkbox", "id": "relo", "name": "relo", "label": "Open to relocation", "choice_value": "1"},
        {"tag": "input", "type": "checkbox", "id": "terms", "name": "terms", "label": "I agree to the terms and conditions", "choice_value": "1"},
    ]
    env.rig.playwright.context.sites[JOB_URL] = {"title": "Apply", "main": page_payload(extra=extra)}
    env.ready("First Name")
    env.approve("Languages", "Python; Go")
    env.approve("Open to relocation", "Checked")
    env.approve("I agree to the terms and conditions", "Checked")  # approved, and still never ticked

    response = env.fill()

    assert response.status_code == 200, response.text
    by_label = {f["label"]: f for f in response.json()["fields"]}
    assert (by_label["Languages"]["status"], by_label["Languages"]["field_type"]) == ("filled", "checkbox")
    assert by_label["Open to relocation"]["status"] == "filled"
    assert (by_label["I agree to the terms and conditions"]["status"], by_label["I agree to the terms and conditions"]["code"]) == ("skipped", "consent")
    ticked = {box[0] for box in env.page.main_frame.ticked}
    assert ticked == {"langs_py", "langs_go", "relo"}  # Rust and the terms box untouched
    assert env.context.forbidden == [] and env.page.visited == [JOB_URL]
    dump = response.text
    assert "Python; Go" not in dump and "Checked" not in dump  # the result never quotes an answer


def test_an_unapproved_checkbox_answer_is_never_used(env: Env) -> None:
    extra = _boxes("langs", "Languages", [("Python", "py"), ("Go", "go")])
    env.rig.playwright.context.sites[JOB_URL] = {"title": "Apply", "main": page_payload(extra=extra)}
    env.ready("First Name")  # Languages was prepared (maybe suggested) but never approved

    response = env.fill()

    assert response.status_code == 200 and env.page.main_frame.ticked == set()
    assert "Languages" not in {f["label"] for f in response.json()["fields"]}
