"""Tests for POST /api/jobs/{id}/validate-application (read-only application readiness validation).

The browser is a real ``BrowserManager`` over the fake Playwright (see ``test_upload_api.py`` for the shared setup): no browser
starts, and the fake page refuses and logs anything but reads. The real ``resume/`` folder, ``profile.json`` and ``jobs.db``
are never touched.
"""

from __future__ import annotations

import logging

import pytest

from test_upload_api import SECRET_MARKER, Env, env  # noqa: F401  (``env`` is the shared fixture)

PRIVATE = ("alex@example.test", "Rivera", "resume.pdf", "555 0100", SECRET_MARKER)


def validate(env: Env, job: dict | None = None, **kw: object):
    return env.client.post(f"/api/jobs/{(job or env.job)['id']}/validate-application", **kw)


def approve(env: Env, label: str) -> None:
    row = env.answers[label]
    response = env.client.patch(f"/api/jobs/{env.job['id']}/application-answers/{row['id']}", json={"status": "approved"})
    assert response.status_code == 200, response.text


def fields(report: dict) -> dict[str, dict]:
    return {f["label"]: f for f in report["fields"]}


def test_nothing_prepared_cannot_be_validated_and_no_browser_is_started(env: Env) -> None:
    env.job = env.create_job()

    response = validate(env)

    assert response.status_code == 200, response.text
    report = response.json()
    assert (report["status"], report["reason"], report["reinspection_required"]) == ("cannot_validate", "no_answers", True)
    assert env.rig.starts == 0 and report["submitted"] is False


def test_validation_follows_the_real_state_of_the_page_and_changes_nothing(env: Env) -> None:
    env.ready()
    approve(env, "First Name")
    approve(env, "Email")

    empty = validate(env).json()  # nothing filled yet
    assert empty["status"] == "needs_attention"
    assert fields(empty)["First Name"]["status"] == "missing" and fields(empty)["Resume/CV"]["status"] == "missing"

    assert env.client.post(f"/api/jobs/{env.job['id']}/autofill-application", json={"confirm": True}).status_code == 200
    assert env.upload().json()["status"] == "uploaded"
    events = len(env.rig.events)
    filled = list(env.context.filled)
    before = {t: env.rows(t) for t in ("application_answers", "jobs")}

    report = validate(env).json()

    assert report["status"] == "ready_for_review", report
    assert report["message"].startswith("Ready for your review")
    states = {label: f["status"] for label, f in fields(report).items()}
    assert states["First Name"] == states["Email"] == states["Resume/CV"] == "verified"
    assert states["Cover Letter"] == states["Portfolio"] == "skipped"
    assert report["counts"]["verified"] == 3 and report["required_unverified"] == 0
    # read-only: not one more page action, and nothing stored changed (approvals included)
    assert env.context.filled == filled and len(env.context.uploaded) == 1
    assert env.context.forbidden == [] and env.context.clicked == [] and env.page.visited == [env.page.visited[0]]
    assert all(not e.startswith(("fill", "select", "check", "upload", "click", "goto")) for e in env.rig.events[events:])
    assert {t: env.rows(t) for t in ("application_answers", "jobs")} == before  # approvals and everything else untouched
    answers = env.client.get(f"/api/jobs/{env.job['id']}/application-answers").json()["answers"]
    assert {a["field"]["label"]: a["status"] for a in answers if a["status"] == "approved"} == {"First Name": "approved", "Email": "approved"}


def test_a_value_the_user_changed_in_the_browser_is_reported_as_different(env: Env) -> None:
    env.ready()
    approve(env, "First Name")
    env.client.post(f"/api/jobs/{env.job['id']}/autofill-application", json={"confirm": True})
    frame = env.page.main_frame
    frame.values[(id(frame), "first_name")] = "Somebody Else"  # the user retyped it

    report = validate(env).json()

    assert fields(report)["First Name"]["status"] == "mismatch" and report["status"] == "needs_attention"
    assert "Somebody" not in str(report) and "Alex" not in str(report)


def test_no_personal_data_or_path_is_in_the_report_or_the_logs(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    env.ready()
    approve(env, "First Name")
    approve(env, "Email")
    env.client.post(f"/api/jobs/{env.job['id']}/autofill-application", json={"confirm": True})
    env.upload()
    with caplog.at_level(logging.DEBUG):
        response = validate(env)

    for private in (*PRIVATE, "Alex", str(env.docs), str(env.resume), ":\\"):
        assert private not in response.text, private
        assert private not in caplog.text, private


def test_a_closed_tab_or_a_changed_form_is_reported_not_raised(env: Env) -> None:
    env.ready()
    env.page.main_frame.responses[0]["elements"].append({"tag": "input", "type": "text", "id": "new", "name": "new", "label": "New"})

    changed = validate(env)
    assert changed.status_code == 200 and changed.json()["reason"] == "form_changed" and changed.json()["reinspection_required"] is True

    env.page.close_tab()
    closed = validate(env)
    assert closed.status_code == 200 and closed.json()["status"] == "cannot_validate" and closed.json()["reason"] == "tab_closed"
    assert env.context.forbidden == []


def test_an_unknown_job_and_a_foreign_website_are_refused(env: Env) -> None:
    env.ready()

    assert env.client.post("/api/jobs/9999/validate-application").status_code == 404
    assert validate(env, headers={"Origin": "https://evil.example"}).status_code == 403


def test_the_api_offers_no_way_to_submit_and_the_report_can_never_say_it_submitted() -> None:
    from src.api.app import create_app

    schema = create_app().openapi()
    report = schema["components"]["schemas"]["ReadinessReport"]["properties"]

    assert [p for p in schema["paths"] if "submit" in p.lower()] == []
    assert report["submitted"]["const"] is False and report["submission_supported"]["const"] is False
    assert report["read_only"]["const"] is True and report["manual_review_required"]["const"] is True
    assert set(schema["paths"]["/api/jobs/{job_id}/validate-application"]) == {"post"}
