"""Tests for the answer mapper, the approval rules, and their SQLite persistence.

Everything here is pure or uses a temporary database: no browser, no network, no real
profile. The profile used throughout is synthetic.
"""

from __future__ import annotations

import ast
import inspect
import sqlite3
from pathlib import Path

import pytest

import src.answer_generation as answer_generation
import src.application_answers as answers_module
from src.application_answers import (
    AnswerNotFoundError,
    AnswerRuleError,
    AnswerUpdate,
    AnswerValidationError,
    ApplicationAnswer,
    GeneratedAnswer,
    apply_generated,
    apply_update,
    build_proposals,
    check_generation_allowed,
    field_key,
    propose_answer,
)
from src.browser.inspection import FieldOption, FormField
from src.models import (
    ApprovedAnswer,
    CandidateProfile,
    Education,
    Employment,
    JobCreate,
    PersonalInfo,
    Project,
)
from src.storage import SQLiteStorage

NOW = "2026-11-20T10:00:00+00:00"
LATER = "2026-11-20T11:00:00+00:00"


def make_profile(**overrides: object) -> CandidateProfile:
    data: dict = {
        "personal": PersonalInfo(
            full_name="Alex Rivera",
            email="alex@example.test",
            phone="+1 555 0100",
            location="Springfield, IL",
            linkedin_url="https://www.linkedin.com/in/alex-example",
            website_url=None,
        ),
        "education": [
            Education(
                institution="Example University",
                degree="Bachelor of Arts",
                field_of_study="History",
                start_date="2019-08",
                end_date="2023-05",
            )
        ],
        "employment": [
            Employment(company="Beta Corp", title="Support Engineer", start_date="2023-06", end_date="2024-09"),
            Employment(
                company="Acme Inc",
                title="Software Engineer",
                location="Remote",
                start_date="2024-09",
                current=True,
                technologies=["Python", "Go"],
            ),
        ],
        "projects": [Project(name="Tool", description="A tool", technologies=["Rust", "python"])],
        "technical_skills": ["Python", "SQL", "Docker"],
    }
    data.update(overrides)
    return CandidateProfile(**data)


def field(label: str, type: str = "text", **kw: object) -> FormField:
    kw.setdefault("required", False)
    kw.setdefault("category", "custom")
    return FormField(label=label, type=type, **kw)  # type: ignore[arg-type]


def choices(*labels: str) -> list[FieldOption]:
    return [FieldOption(label=label, value=str(i)) for i, label in enumerate(labels)]


def answer_for(label: str, type: str = "text", profile: CandidateProfile | None = None, **kw: object):
    return propose_answer(field(label, type, **kw), profile or make_profile())


# ----------------------------------------------------------------------------- direct profile matches


@pytest.mark.parametrize(
    ("label", "type", "expected", "detail"),
    [
        ("Email", "email", "alex@example.test", "personal.email"),
        ("Your email address *", "text", "alex@example.test", "personal.email"),
        ("Phone", "phone", "+1 555 0100", "personal.phone"),
        ("Mobile number", "text", "+1 555 0100", "personal.phone"),
        ("Location (City)", "text", "Springfield, IL", "personal.location"),
        ("Current location", "text", "Springfield, IL", "personal.location"),
        ("LinkedIn Profile", "url", "https://www.linkedin.com/in/alex-example", "personal.linkedin_url"),
        ("LinkedIn URL", "text", "https://www.linkedin.com/in/alex-example", "personal.linkedin_url"),
        ("Full name", "text", "Alex Rivera", "personal.full_name"),
        ("First Name", "text", "Alex", "personal.full_name (first word)"),
        ("Last Name", "text", "Rivera", "personal.full_name (last word)"),
    ],
)
def test_personal_fields_are_copied_from_the_profile(label: str, type: str, expected: str, detail: str) -> None:
    proposal = answer_for(label, type)
    assert (proposal.answer, proposal.source, proposal.detail) == (expected, "profile", detail)
    assert proposal.reason is None


def test_an_email_input_type_is_matched_even_with_an_odd_label() -> None:
    assert answer_for("Where can we reach you?", "email").answer == "alex@example.test"


def test_the_pages_field_name_identifies_a_field_with_no_helpful_label() -> None:
    proposal = propose_answer(field("Contact", name="job_application[first_name]"), make_profile())
    assert proposal.answer == "Alex"


@pytest.mark.parametrize(
    ("full_name", "first", "last"),
    [("Alex Rivera", "Alex", "Rivera"), ("Madonna", "Madonna", None)],
)
def test_name_splitting_only_when_unambiguous(full_name: str, first: str, last: str | None) -> None:
    profile = make_profile(personal=PersonalInfo(full_name=full_name))
    assert answer_for("First name", profile=profile).answer == first
    last_proposal = answer_for("Last name", profile=profile)
    assert last_proposal.answer == (last or "")
    if last is None:
        assert "single word" in (last_proposal.reason or "")


def test_a_name_with_three_parts_is_not_guessed() -> None:
    profile = make_profile(personal=PersonalInfo(full_name="Mary Ann Smith"))
    for label in ("First name", "Last name"):
        proposal = answer_for(label, profile=profile)
        assert proposal.answer == "" and proposal.source == "none"
        assert "more than two parts" in proposal.reason
    assert answer_for("Full name", profile=profile).answer == "Mary Ann Smith"


# ----------------------------------------------------------------------------- education and employment


def test_education_fields() -> None:
    assert answer_for("School").answer == "Example University"
    assert answer_for("University").detail == "education.institution"
    assert answer_for("Degree").answer == "Bachelor of Arts"
    assert answer_for("Discipline").answer == "History"
    assert answer_for("Field of study").answer == "History"
    assert answer_for("Graduation year").answer == "2023"
    assert answer_for("Graduation date").answer == "2023-05"


def test_the_most_recent_education_is_used_and_the_user_is_told() -> None:
    profile = make_profile(
        education=[
            Education(institution="Old College", degree="Associate", end_date="2019-05"),
            Education(institution="New University", degree="Master", end_date="2024-05"),
        ]
    )
    proposal = answer_for("School", profile=profile)
    assert proposal.answer == "New University"
    assert "most recent education entry" in proposal.reason and "has 2" in proposal.reason


def test_education_history_is_formatted_from_the_profile_only() -> None:
    proposal = answer_for("Education", "textarea")
    assert proposal.answer == "Bachelor of Arts in History, Example University (2019-08 – 2023-05)"
    assert proposal.detail == "education" and proposal.source == "profile"


def test_a_degree_dropdown_gets_the_matching_choice_or_nothing() -> None:
    options = choices("Bachelor of Arts", "Master of Science")
    ok = answer_for("Degree", "select", options=options)
    assert ok.answer == "Bachelor of Arts"
    # The profile's wording is not among the form's choices: nothing is guessed.
    mismatch = answer_for("Degree", "select", options=choices("Bachelor's degree", "Master's degree"))
    assert mismatch.answer == "" and mismatch.source == "none"
    assert "isn't one of the choices" in mismatch.reason and "Bachelor of Arts" in mismatch.reason


def test_a_dropdown_whose_choices_were_not_read_keeps_the_answer_with_a_warning() -> None:
    proposal = answer_for("Degree", "select", options_unavailable=True)
    assert proposal.answer == "Bachelor of Arts"
    assert "choices could not be read" in proposal.reason


def test_current_employer_and_title() -> None:
    assert answer_for("Current Company").answer == "Acme Inc"
    assert answer_for("Current employer").answer == "Acme Inc"
    assert answer_for("Current Job Title").answer == "Software Engineer"
    assert answer_for("Current position").detail == "employment.title"


def test_previous_and_most_recent_employer() -> None:
    assert answer_for("Previous employer").answer == "Beta Corp"
    assert answer_for("Most recent company").answer == "Acme Inc"
    assert answer_for("Previous job title").answer == "Support Engineer"


def test_there_is_no_current_employer_when_no_job_is_marked_current() -> None:
    profile = make_profile(employment=[Employment(company="Beta Corp", title="Eng", end_date="2024-09")])
    proposal = answer_for("Current company", profile=profile)
    assert proposal.answer == "" and "marked as current" in proposal.reason
    assert answer_for("Most recent company", profile=profile).answer == "Beta Corp"


def test_several_current_jobs_use_the_latest_start_and_say_so() -> None:
    profile = make_profile(
        employment=[
            Employment(company="First", title="A", start_date="2020-01", current=True),
            Employment(company="Second", title="B", start_date="2022-01", current=True),
        ]
    )
    proposal = answer_for("Current company", profile=profile)
    assert proposal.answer == "Second" and "marks 2 jobs as current" in proposal.reason


def test_employment_history_lists_every_job_newest_first() -> None:
    proposal = answer_for("Employment history", "textarea")
    assert proposal.answer.splitlines() == [
        "Software Engineer, Acme Inc, Remote (2024-09 – present)",
        "Support Engineer, Beta Corp (2023-06 – 2024-09)",
    ]


def test_skills_and_technologies() -> None:
    assert answer_for("Technical skills", "textarea").answer == "Python, SQL, Docker"
    skills = answer_for("Skills", "textarea")
    assert (skills.detail, skills.source) == ("technical_skills", "profile")
    technologies = answer_for("Technologies", "textarea").answer
    # skills + employment + project technologies, de-duplicated ignoring case
    assert technologies == "Python, SQL, Docker, Go, Rust"


def test_skills_are_not_proposed_for_a_long_open_question_or_a_choice_field() -> None:
    long_question = "Describe how you would apply your skills to our infrastructure problems"
    assert answer_for(long_question, "textarea").source == "none"
    assert answer_for("Skills", "checkbox", options=choices("Python", "Java")).source == "none"


def test_a_question_that_merely_mentions_a_word_is_not_mistaken_for_the_field() -> None:
    for label in (
        "Why do you want to join our company?",
        "Tell us about your current company culture",
        "What is your title for this role?",
        "Where would you like your career to go?",
    ):
        for type in ("text", "textarea"):
            assert answer_for(label, type).source == "none", (label, type)
    assert answer_for("What do you like about our company", "text").source == "none"


# ----------------------------------------------------------------------------- missing and unmatched


def test_missing_profile_information_leaves_the_answer_blank_and_explains() -> None:
    profile = make_profile(personal=PersonalInfo(full_name="Alex Rivera"), education=[], employment=[], technical_skills=[])
    for label, type, what in [
        ("Email", "email", "email address"),
        ("Phone", "phone", "phone number"),
        ("Location", "text", "location"),
        ("LinkedIn", "url", "LinkedIn URL"),
        ("Website", "url", "website"),
        ("School", "text", "education"),
        ("Current company", "text", "employment history"),
        ("Skills", "textarea", "technical skills"),
    ]:
        proposal = answer_for(label, type, profile=profile)
        assert proposal.answer == "" and proposal.source == "none", label
        assert f"has no {what}" in proposal.reason, label


def test_an_empty_example_profile_proposes_nothing_at_all() -> None:
    empty = CandidateProfile()
    labels = [
        ("Full name", "text"), ("First name", "text"), ("Email", "email"), ("Phone", "phone"), ("Location", "text"),
        ("LinkedIn", "url"), ("School", "text"), ("Degree", "text"), ("Current company", "text"),
        ("Current job title", "text"), ("Skills", "textarea"), ("Employment history", "textarea"),
        ("Why do you want to work here?", "textarea"),
    ]  # fmt: skip
    for label, type in labels:
        proposal = answer_for(label, type, profile=empty)
        assert proposal.answer == "" and proposal.source == "none", label
        assert proposal.reason, label


def test_a_custom_question_is_unmatched_not_invented() -> None:
    for label in ("Why do you want to work here?", "How many years of Python experience do you have?", "Salary expectations"):
        proposal = answer_for(label, "textarea")
        assert proposal.answer == "" and proposal.source == "none"
        assert proposal.reason == "Nothing in your profile answers this question."


def test_file_uploads_and_consent_checkboxes_are_never_answered() -> None:
    upload = answer_for("Resume/CV", "file")
    assert upload.answer == "" and "File uploads" in upload.reason
    consent = answer_for("I agree to the privacy policy", "checkbox")
    assert consent.answer == "" and "never answered automatically" in consent.reason


# ----------------------------------------------------------------------------- EEO and sensitive questions


def test_self_identification_questions_are_excluded_and_never_answered() -> None:
    by_category = propose_answer(field("Gender", "select", category="eeo", options=choices("Male", "Female")), make_profile())
    assert by_category.eeo and by_category.answer == "" and by_category.source == "none"
    for label in ("Are you a protected veteran?", "Please describe your gender identity", "Do you have a disability?",
                  "Race/Ethnicity", "What are your pronouns?", "Hispanic/Latino?"):  # fmt: skip
        assert answer_for(label, "text").eeo, label


def test_even_an_approved_answer_in_the_profile_is_not_used_for_a_self_identification_question() -> None:
    profile = make_profile(approved_answers=[ApprovedAnswer(question="Gender", answer="Non-binary")])
    proposal = propose_answer(field("Gender", category="eeo"), profile)
    assert proposal.eeo and proposal.answer == ""


def test_work_authorization_is_blank_unless_the_profile_has_that_exact_answer() -> None:
    for label in (
        "Are you legally authorized to work in the United States?",
        "Will you now or in the future require visa sponsorship?",
        "Are you a US citizen?",
        "Do you have an active security clearance?",
    ):
        proposal = answer_for(label, "select", options=choices("Yes", "No"))
        assert proposal.answer == "" and proposal.sensitive, label
        assert "legal or work-authorization" in proposal.reason, label


def test_work_authorization_uses_an_exact_approved_answer() -> None:
    question = "Are you legally authorized to work in the United States?"
    profile = make_profile(approved_answers=[ApprovedAnswer(question=question, answer="Yes", context="Citizen")])
    proposal = answer_for(question, "select", profile=profile, options=choices("Yes", "No"))
    assert (proposal.answer, proposal.source, proposal.detail, proposal.sensitive) == ("Yes", "profile", "approved_answers[0]", True)
    assert "Citizen" in proposal.reason
    # Punctuation and case do not matter for an exact match.
    assert answer_for(question.upper().rstrip("?"), "select", profile=profile, options=choices("Yes", "No")).answer == "Yes"


def test_a_similar_but_different_legal_question_is_not_matched_to_an_approved_answer() -> None:
    profile = make_profile(
        approved_answers=[ApprovedAnswer(question="Do you require visa sponsorship?", answer="No")]
    )
    for label in (
        "Do you not require visa sponsorship?",
        "Will you require visa sponsorship now or in the future?",
        "Do you require visa sponsorship to work in the United Kingdom?",
    ):
        proposal = answer_for(label, "text", profile=profile)
        assert proposal.answer == "" and proposal.sensitive, label


# ----------------------------------------------------------------------------- approved answers


def test_an_approved_answer_matches_the_same_question_in_other_words_of_the_same_meaning() -> None:
    profile = make_profile(approved_answers=[ApprovedAnswer(question="Are you willing to relocate?", answer="Yes, within the US")])
    exact = answer_for("Are you willing to relocate?", "text", profile=profile)
    assert (exact.answer, exact.source, exact.detail) == ("Yes, within the US", "profile", "approved_answers[0]")
    reworded = answer_for("Are you willing to relocate", "textarea", profile=profile)
    assert reworded.answer == "Yes, within the US"


def test_a_reworded_question_that_flips_the_meaning_is_not_matched() -> None:
    profile = make_profile(approved_answers=[ApprovedAnswer(question="Are you willing to relocate?", answer="Yes")])
    assert answer_for("Are you not willing to relocate?", "text", profile=profile).source == "none"
    # Long enough that the shared words alone would pass the similarity test: only the
    # negation tells the two questions apart.
    long_profile = make_profile(
        approved_answers=[ApprovedAnswer(question="Are you willing to relocate to our offices in the US?", answer="Yes")]
    )
    assert answer_for("Are you willing to relocate to our offices in the US?", "text", profile=long_profile).answer == "Yes"
    flipped = answer_for("Are you not willing to relocate to our offices in the US?", "text", profile=long_profile)
    assert flipped.answer == "" and flipped.source == "none"


def test_a_work_authorization_question_needs_the_exact_wording_even_when_it_is_nearly_the_same() -> None:
    profile = make_profile(
        approved_answers=[ApprovedAnswer(question="Are you legally authorized to work in the United States?", answer="Yes")]
    )
    # Same words in another order: fine for an ordinary question, not for a legal one.
    proposal = answer_for("Are you authorized to work legally in the United States?", "text", profile=profile)
    assert proposal.answer == "" and proposal.sensitive
    ordinary = make_profile(
        approved_answers=[ApprovedAnswer(question="Are you willing to work flexible hours in our offices?", answer="Yes")]
    )
    assert answer_for("Are you willing to work in our offices flexible hours?", "text", profile=ordinary).answer == "Yes"


def test_a_question_that_is_only_partly_similar_is_not_matched() -> None:
    profile = make_profile(approved_answers=[ApprovedAnswer(question="Why do you want to work at Acme?", answer="I like it")])
    assert answer_for("Why do you want to work here?", "textarea", profile=profile).source == "none"


def test_conflicting_approved_answers_are_not_guessed_between() -> None:
    profile = make_profile(
        approved_answers=[
            ApprovedAnswer(question="Preferred start date?", answer="Immediately"),
            ApprovedAnswer(question="Preferred start date", answer="In two months"),
        ]
    )
    proposal = answer_for("Preferred start date?", "text", profile=profile)
    assert proposal.answer == "" and "Several approved answers" in proposal.reason


def test_an_approved_answer_that_is_not_one_of_the_choices_is_not_used() -> None:
    profile = make_profile(approved_answers=[ApprovedAnswer(question="Work arrangement?", answer="Remote")])
    ok = answer_for("Work arrangement?", "select", profile=profile, options=choices("Remote", "Onsite"))
    assert ok.answer == "Remote"
    bad = answer_for("Work arrangement?", "select", profile=profile, options=choices("Hybrid", "Onsite"))
    assert bad.answer == "" and "isn't one of the choices" in bad.reason


def test_a_blank_approved_answer_is_ignored() -> None:
    profile = make_profile(approved_answers=[ApprovedAnswer(question="Favourite colour?", answer="   ")])
    assert answer_for("Favourite colour?", "text", profile=profile).source == "none"


# ----------------------------------------------------------------------------- keys


def test_field_keys_are_stable_and_unique_within_a_form() -> None:
    fields = [field("Email", id="email"), field("Notes"), field("Notes")]
    first = [key for key, _, _ in build_proposals(fields, make_profile())]
    second = [key for key, _, _ in build_proposals(fields, make_profile())]
    assert first == second and len(set(first)) == 3
    assert first[0] == "email|email"
    assert field_key(field("Notes"), set()) == "|notes"


# ----------------------------------------------------------------------------- the approval rules


def make_answer(**overrides: object) -> ApplicationAnswer:
    data: dict = {
        "id": 1,
        "job_id": 1,
        "field_key": "k",
        "field": field("Email", "email"),
        "answer": "alex@example.test",
        "proposed_answer": "alex@example.test",
        "source": "profile",
        "source_detail": "personal.email",
        "reason": None,
        "status": "pending",
        "edited": False,
        "eeo": False,
        "sensitive": False,
        "on_form": True,
        "created_at": NOW,
        "updated_at": NOW,
        "approved_at": None,
    }
    data.update(overrides)
    return ApplicationAnswer(**data)


def test_nothing_is_approved_until_the_user_asks() -> None:
    for _, _, proposal in build_proposals([field("Email", "email"), field("Gender", category="eeo")], make_profile()):
        assert not hasattr(proposal, "status")  # a proposal has no approval state at all
    assert make_answer().status == "pending"
    assert not make_answer().eligible_for_autofill


def test_approving_records_the_time_and_makes_the_answer_eligible() -> None:
    approved = apply_update(make_answer(), answer=None, status="approved", now=LATER)
    assert (approved.status, approved.approved_at, approved.updated_at) == ("approved", LATER, LATER)
    assert approved.eligible_for_autofill


def test_approving_twice_changes_nothing() -> None:
    approved = apply_update(make_answer(), answer=None, status="approved", now=LATER)
    assert apply_update(approved, answer=None, status="approved", now="2027-01-01T00:00:00+00:00") is approved


def test_approval_can_be_revoked_and_rejection_undone() -> None:
    approved = apply_update(make_answer(), answer=None, status="approved", now=LATER)
    revoked = apply_update(approved, answer=None, status="pending", now=LATER)
    assert (revoked.status, revoked.approved_at, revoked.eligible_for_autofill) == ("pending", None, False)
    rejected = apply_update(approved, answer=None, status="rejected", now=LATER)
    assert (rejected.status, rejected.approved_at, rejected.eligible_for_autofill) == ("rejected", None, False)
    assert apply_update(rejected, answer=None, status="pending", now=LATER).status == "pending"


def test_a_rejected_answer_can_still_be_approved_later() -> None:
    rejected = apply_update(make_answer(), answer=None, status="rejected", now=LATER)
    assert apply_update(rejected, answer=None, status="approved", now=LATER).status == "approved"


def test_editing_an_approved_answer_revokes_the_approval() -> None:
    approved = apply_update(make_answer(), answer=None, status="approved", now=LATER)
    edited = apply_update(approved, answer="other@example.test", status=None, now=LATER)
    assert (edited.answer, edited.status, edited.approved_at, edited.edited) == ("other@example.test", "pending", None, True)
    assert not edited.eligible_for_autofill


def test_saving_the_same_text_does_not_revoke_the_approval() -> None:
    approved = apply_update(make_answer(), answer=None, status="approved", now=LATER)
    assert apply_update(approved, answer="  alex@example.test ", status=None, now=LATER) is approved


def test_edit_and_approve_in_one_step_approves_exactly_the_new_text() -> None:
    result = apply_update(make_answer(), answer="new@example.test", status="approved", now=LATER)
    assert (result.answer, result.status, result.edited) == ("new@example.test", "approved", True)
    again = apply_update(result, answer="third@example.test", status="approved", now="2026-11-20T12:00:00+00:00")
    assert again.answer == "third@example.test" and again.approved_at == "2026-11-20T12:00:00+00:00"


def test_restoring_the_suggestion_clears_the_edited_flag() -> None:
    edited = apply_update(make_answer(), answer="other", status=None, now=LATER)
    assert edited.edited
    assert not apply_update(edited, answer="alex@example.test", status=None, now=LATER).edited


def test_a_blank_answer_cannot_be_approved() -> None:
    with pytest.raises(AnswerValidationError, match="Write an answer"):
        apply_update(make_answer(answer="", proposed_answer="", source="none"), answer=None, status="approved", now=LATER)
    with pytest.raises(AnswerValidationError, match="Write an answer"):
        apply_update(make_answer(), answer="   ", status="approved", now=LATER)


def test_typing_an_answer_where_nothing_was_suggested_marks_it_as_written_by_the_user() -> None:
    blank = make_answer(answer="", proposed_answer="", source="none", source_detail=None, reason="Nothing in your profile")
    typed = apply_update(blank, answer="My own answer", status=None, now=LATER)
    assert (typed.source, typed.edited, typed.status) == ("manual", True, "pending")
    cleared = apply_update(typed, answer="", status=None, now=LATER)
    assert (cleared.source, cleared.edited) == ("none", False)


def test_an_overlong_answer_is_rejected() -> None:
    with pytest.raises(AnswerValidationError, match="too long"):
        apply_update(make_answer(), answer="x" * 5001, status=None, now=LATER)
    with pytest.raises(ValueError, match="too long"):
        AnswerUpdate(answer="x" * 5001)
    with pytest.raises(ValueError, match="Provide an answer"):
        AnswerUpdate()


def test_self_identification_answers_start_excluded_and_need_an_explicit_include() -> None:
    eeo = make_answer(
        field=field("Gender", "select", category="eeo", options=choices("Male", "Female")),
        answer="", proposed_answer="", source="none", source_detail=None, status="excluded", eeo=True,
    )  # fmt: skip
    with pytest.raises(AnswerRuleError, match="excluded"):
        apply_update(eeo, answer=None, status="approved", now=LATER)
    with pytest.raises(AnswerRuleError, match="excluded"):
        apply_update(eeo, answer="Female", status=None, now=LATER)
    with pytest.raises(AnswerRuleError, match="excluded"):
        apply_update(eeo, answer=None, status="rejected", now=LATER)
    included = apply_update(eeo, answer=None, status="pending", now=LATER)
    assert included.status == "pending" and not included.eligible_for_autofill
    # Even after including it, approval still needs the user's own answer.
    with pytest.raises(AnswerValidationError):
        apply_update(included, answer=None, status="approved", now=LATER)
    final = apply_update(included, answer="Female", status="approved", now=LATER)
    assert final.status == "approved" and final.source == "manual"
    # ...and it can be excluded again.
    assert apply_update(final, answer=None, status="excluded", now=LATER).status == "excluded"


def test_only_self_identification_questions_can_be_excluded() -> None:
    with pytest.raises(AnswerRuleError, match="Only voluntary self-identification"):
        apply_update(make_answer(), answer=None, status="excluded", now=LATER)


def test_a_file_upload_field_cannot_hold_or_approve_an_answer() -> None:
    upload = make_answer(field=field("Resume", "file"), answer="", proposed_answer="", source="none", source_detail=None)
    with pytest.raises(AnswerRuleError, match="File uploads"):
        apply_update(upload, answer="resume.pdf", status=None, now=LATER)
    with pytest.raises(AnswerRuleError, match="File uploads"):
        apply_update(make_answer(field=field("Resume", "file")), answer=None, status="approved", now=LATER)
    assert not make_answer(field=field("Resume", "file"), status="approved").eligible_for_autofill


def test_approving_a_choice_field_requires_one_of_the_choices_and_uses_the_forms_spelling() -> None:
    select = field("Work arrangement", "select", options=choices("Remote", "On-site"))
    current = make_answer(field=select, answer="", proposed_answer="", source="none", source_detail=None)
    with pytest.raises(AnswerValidationError, match="one of the form's choices: Remote, On-site"):
        apply_update(current, answer="Hybrid", status="approved", now=LATER)
    result = apply_update(current, answer="remote", status="approved", now=LATER)
    assert result.answer == "Remote" and result.status == "approved"


def test_a_multi_choice_answer_is_checked_per_item() -> None:
    boxes = field("Languages", "checkbox", options=choices("Python", "Go", "Rust"), multiple=True)
    current = make_answer(field=boxes, answer="", proposed_answer="", source="none", source_detail=None)
    assert apply_update(current, answer="python; Go", status="approved", now=LATER).answer == "Python; Go"
    with pytest.raises(AnswerValidationError):
        apply_update(current, answer="Python; Java", status="approved", now=LATER)


def test_a_field_that_is_no_longer_on_the_form_is_not_eligible() -> None:
    assert not make_answer(status="approved", on_form=False).eligible_for_autofill
    assert make_answer(status="approved").eligible_for_autofill


# ----------------------------------------------------------------------------- generated answers


def custom(**overrides: object) -> ApplicationAnswer:
    base = dict(
        field=field("Why do you want to work here?", "textarea"),
        answer="", proposed_answer="", source="none", source_detail=None, reason="Nothing in your profile answers this question.",
    )  # fmt: skip
    base.update(overrides)
    return make_answer(**base)


def test_a_generated_answer_is_stored_unapproved_and_labelled() -> None:
    generated = GeneratedAnswer(can_answer=True, answer="I have built Python tools.", facts_used=["Built Tool in Rust"], reason="")
    result = apply_generated(custom(), generated, LATER)
    assert (result.answer, result.source, result.status, result.approved_at) == ("I have built Python tools.", "generated", "pending", None)
    assert "Built Tool in Rust" in result.source_detail and "not approved" in result.reason
    assert not result.eligible_for_autofill and not result.edited


def test_a_generated_answer_without_cited_facts_is_discarded() -> None:
    result = apply_generated(custom(), GeneratedAnswer(can_answer=True, answer="Sure!", facts_used=[" "], reason=""), LATER)
    assert result.answer == "" and result.source == "none" and result.status == "pending"
    assert "could not answer" in result.reason


def test_when_the_ai_says_it_cannot_answer_the_field_stays_blank_with_its_reason() -> None:
    result = apply_generated(custom(), GeneratedAnswer(can_answer=False, answer="", facts_used=[], reason="No relevant experience listed."), LATER)
    assert result.answer == "" and result.reason == "No relevant experience listed."


def test_regenerating_replaces_a_previous_suggestion_but_never_approves() -> None:
    first = apply_generated(custom(), GeneratedAnswer(can_answer=True, answer="One", facts_used=["f"], reason=""), LATER)
    second = apply_generated(first, GeneratedAnswer(can_answer=True, answer="Two", facts_used=["f"], reason=""), LATER)
    assert second.answer == "Two" and second.status == "pending"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (dict(eeo=True, status="excluded"), "Self-identification"),
        (dict(sensitive=True), "work-authorization"),
        (dict(field=field("Country", "select", options=choices("A", "B"))), "free-text"),
        (dict(field=field("Resume", "file")), "free-text"),
        (dict(answer="mine", source="manual", edited=True), "already has an answer"),
        (dict(answer="x", source="profile"), "already has an answer"),
        (dict(status="approved", answer="x", source="generated"), "Revoke the approval"),
    ],
)
def test_generation_is_refused_where_it_must_not_run(overrides: dict, message: str) -> None:
    with pytest.raises(AnswerRuleError, match=message):
        check_generation_allowed(custom(**overrides))


# ----------------------------------------------------------------------------- the modules never touch a browser


def _imports(module: object) -> set[str]:
    tree = ast.parse(inspect.getsource(module))  # type: ignore[arg-type]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_the_answer_modules_have_no_way_to_reach_the_browser() -> None:
    import src.api.routers.answers as router

    for module in (answers_module, answer_generation, router):
        imports = _imports(module)
        assert not any("playwright" in name or "browser.manager" in name for name in imports), module.__name__
        assert not any(name.endswith(("get_browser_manager", "BrowserManager", "BrowserSession")) for name in imports)
        browser = {name for name in imports if name.startswith("src.browser")}
        # Only the inspection's data models and the URL helper: nothing that drives a page.
        assert browser <= {
            "src.browser.inspection.ApplicationInspection",
            "src.browser.inspection.FormField",
            "src.browser.session.normalize_start_url",
        }, (module.__name__, browser)


# ----------------------------------------------------------------------------- storage


@pytest.fixture
def storage(tmp_path: Path) -> SQLiteStorage:
    return SQLiteStorage(tmp_path / "answers.db")


@pytest.fixture
def job_id(storage: SQLiteStorage) -> int:
    return storage.add_job(JobCreate(company="C", title="T", description="d", url="https://example.test/job/1")).id


FORM = [
    field("Email", "email", id="email", required=True, category="standard"),
    field("Why us?", "textarea", id="q1"),
    field("Gender", "select", id="gender", category="eeo", options=choices("Male", "Female")),
    field("Resume", "file", id="resume", category="standard"),
]


def sync(storage: SQLiteStorage, job_id: int, fields: list[FormField] = FORM, profile: CandidateProfile | None = None):
    return storage.sync_application_answers(job_id, build_proposals(fields, profile or make_profile()))


def test_sync_stores_proposals_as_pending_and_self_identification_as_excluded(storage: SQLiteStorage, job_id: int) -> None:
    rows = sync(storage, job_id)
    assert [(r.field.label, r.status, r.source) for r in rows] == [
        ("Email", "pending", "profile"),
        ("Why us?", "pending", "none"),
        ("Gender", "excluded", "none"),
        ("Resume", "pending", "none"),
    ]
    assert all(r.approved_at is None and not r.eligible_for_autofill for r in rows)
    assert rows[0].answer == rows[0].proposed_answer == "alex@example.test" and rows[0].on_form
    assert rows[2].eeo and rows[2].answer == ""


def test_answers_persist_across_storage_instances(storage: SQLiteStorage, job_id: int) -> None:
    rows = sync(storage, job_id)
    approved = apply_update(rows[0], answer=None, status="approved", now=LATER)
    storage.save_application_answer(approved)
    reopened = SQLiteStorage(storage.database_path)
    loaded = reopened.list_application_answers(job_id)
    assert [r.status for r in loaded] == ["approved", "pending", "excluded", "pending"]
    assert loaded[0].approved_at == LATER and loaded[0].field == FORM[0]
    assert [r.id for r in reopened.list_approved_answers(job_id)] == [rows[0].id]


def test_re_syncing_keeps_the_users_work_and_refreshes_only_untouched_suggestions(storage: SQLiteStorage, job_id: int) -> None:
    rows = sync(storage, job_id)
    email, why, gender, _ = rows
    storage.save_application_answer(apply_update(email, answer=None, status="approved", now=LATER))
    storage.save_application_answer(apply_update(why, answer="My own words", status=None, now=LATER))

    changed_profile = make_profile(personal=PersonalInfo(full_name="Alex Rivera", email="new@example.test"))
    again = sync(storage, job_id, profile=changed_profile)

    by_label = {r.field.label: r for r in again}
    assert by_label["Email"].answer == "alex@example.test" and by_label["Email"].status == "approved"  # approved: untouched
    assert by_label["Why us?"].answer == "My own words" and by_label["Why us?"].edited  # edited: untouched
    assert [r.id for r in again] == [r.id for r in rows]  # no duplicates

    # An untouched pending suggestion does follow the profile.
    storage.save_application_answer(apply_update(by_label["Email"], answer=None, status="pending", now=LATER))
    refreshed = {r.field.label: r for r in sync(storage, job_id, profile=changed_profile)}
    assert refreshed["Email"].answer == "new@example.test"


def test_re_syncing_never_changes_a_rejected_generated_or_excluded_answer(storage: SQLiteStorage, job_id: int) -> None:
    rows = sync(storage, job_id)
    generated = apply_generated(rows[1], GeneratedAnswer(can_answer=True, answer="AI text", facts_used=["f"], reason=""), LATER)
    storage.save_application_answer(generated)
    storage.save_application_answer(apply_update(rows[0], answer=None, status="rejected", now=LATER))
    again = {r.field.label: r for r in sync(storage, job_id)}
    assert again["Why us?"].answer == "AI text" and again["Why us?"].source == "generated"
    assert again["Email"].status == "rejected"
    assert again["Gender"].status == "excluded"


def test_fields_missing_from_a_new_inspection_are_kept_but_marked_and_not_eligible(storage: SQLiteStorage, job_id: int) -> None:
    rows = sync(storage, job_id)
    storage.save_application_answer(apply_update(rows[0], answer=None, status="approved", now=LATER))
    after = sync(storage, job_id, fields=[FORM[1], field("New question", "textarea", id="q9")])
    assert [(r.field.label, r.on_form) for r in after] == [
        ("Why us?", True),
        ("New question", True),
        ("Email", False),
        ("Gender", False),
        ("Resume", False),
    ]
    assert storage.list_approved_answers(job_id) == []  # approved, but its field is not on the form
    back = sync(storage, job_id)
    assert {r.field.label: r.on_form for r in back}["Email"] is True
    assert [r.field.label for r in storage.list_approved_answers(job_id)] == ["Email"]


def test_only_approved_non_blank_answers_are_listed_for_future_autofill(storage: SQLiteStorage, job_id: int) -> None:
    rows = sync(storage, job_id)
    assert storage.list_approved_answers(job_id) == []
    storage.save_application_answer(apply_update(rows[0], answer=None, status="approved", now=LATER))
    storage.save_application_answer(apply_update(rows[1], answer="Because", status="rejected", now=LATER))
    assert [a.field.label for a in storage.list_approved_answers(job_id)] == ["Email"]


def test_answers_are_deleted_with_their_job_and_can_be_cleared(storage: SQLiteStorage, job_id: int) -> None:
    other = storage.add_job(JobCreate(company="D", title="U", description="d", url="https://example.test/job/2")).id
    sync(storage, job_id)
    sync(storage, other)
    assert storage.clear_application_answers(other) == 4
    assert storage.list_application_answers(other) == []
    storage.delete_job(job_id)
    with sqlite3.connect(storage.database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM application_answers").fetchone()[0] == 0


def test_answer_lookups_are_scoped_to_the_job(storage: SQLiteStorage, job_id: int) -> None:
    other = storage.add_job(JobCreate(company="D", title="U", description="d", url="https://example.test/job/2")).id
    rows = sync(storage, job_id)
    with pytest.raises(AnswerNotFoundError):
        storage.get_application_answer(other, rows[0].id)
    with pytest.raises(AnswerNotFoundError):
        storage.get_application_answer(job_id, 9999)
    with pytest.raises(AnswerNotFoundError):
        storage.save_application_answer(rows[0].model_copy(update={"job_id": other}))


def test_the_table_is_added_to_an_existing_database_without_touching_its_data(tmp_path: Path) -> None:
    database = tmp_path / "old.db"
    SQLiteStorage(database).add_job(JobCreate(company="C", title="T", description="d"))
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TABLE application_answers")  # a database from before this milestone
    upgraded = SQLiteStorage(database)
    assert [j.company for j in upgraded.list_jobs()] == ["C"]
    assert upgraded.list_application_answers(1) == []
    SQLiteStorage(database)  # re-running the upgrade is harmless


def test_storage_rejects_invalid_states_at_the_database_level(storage: SQLiteStorage, job_id: int) -> None:
    sync(storage, job_id)
    with sqlite3.connect(storage.database_path) as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute("UPDATE application_answers SET status = 'auto-approved'")
