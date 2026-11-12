from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openai import OpenAI

from src.matcher import MatchResponseError, OpenAIJobMatcher, calculate_score
from src.models import (
    ApplicationStatus,
    CandidateProfile,
    JobPreferences,
    JobRecord,
    MatchAssessment,
    QualificationAssessment,
    QualificationKind,
    QualificationStatus,
    RecommendationCategory,
    ScoringConfig,
)


@pytest.fixture
def job() -> JobRecord:
    now = datetime.now(timezone.utc).isoformat()
    return JobRecord(
        id=1,
        company="Example Co",
        title="Backend Engineer",
        description="Requires Python; prefers cloud experience.",
        status=ApplicationStatus.DISCOVERED,
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def assessment() -> MatchAssessment:
    return MatchAssessment(
        required_qualifications_score=9,
        skills_score=8,
        experience_score=7,
        preferences_score=10,
        qualifications=[
            QualificationAssessment(
                qualification="Python experience",
                kind=QualificationKind.REQUIRED,
                status=QualificationStatus.MET,
                evidence="Built a Python service.",
            ),
            QualificationAssessment(
                qualification="Cloud experience",
                kind=QualificationKind.PREFERRED,
                status=QualificationStatus.NOT_STATED,
                evidence="",
            ),
        ],
        matching_skills=["Python"],
        relevant_experience=["Built a Python service."],
        strengths=["Relevant backend experience."],
        missing_qualifications=["Cloud experience is not stated."],
        potential_concerns=["Cloud experience is not stated."],
        evidence=["Employment: Built a Python service."],
        scoring_explanation="The required Python experience is supported by the profile.",
    )


def test_score_uses_configurable_weights_and_thresholds(
    assessment: MatchAssessment,
) -> None:
    score, recommendation = calculate_score(assessment, ScoringConfig())

    assert score == 8.4
    assert recommendation == RecommendationCategory.STRONG_MATCH


def test_matcher_uses_structured_response_and_returns_result(
    job: JobRecord, assessment: MatchAssessment
) -> None:
    client = OpenAI(api_key="test-key")
    parse = Mock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(parsed=assessment))]
        )
    )
    client.chat.completions.parse = parse
    try:
        result = OpenAIJobMatcher(client).score(
            job, CandidateProfile(technical_skills=["Python"]), JobPreferences()
        )
    finally:
        client.close()

    assert result.job_id == job.id
    assert result.compatibility_score == 8.4
    assert result.recommendation == RecommendationCategory.STRONG_MATCH
    assert result.qualifications[1].kind == QualificationKind.PREFERRED
    assert result.evidence == ["Employment: Built a Python service."]
    assert "weighted average" in result.scoring_explanation
    call = parse.call_args.kwargs
    assert call["response_format"] is MatchAssessment
    assert call["temperature"] == 0
    assert "Never invent qualifications" in call["messages"][0]["content"]


def test_matcher_rejects_missing_structured_assessment(job: JobRecord) -> None:
    client = OpenAI(api_key="test-key")
    client.chat.completions.parse = Mock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(parsed=None))]
        )
    )
    try:
        with pytest.raises(MatchResponseError, match="valid structured assessment"):
            OpenAIJobMatcher(client).score(
                job, CandidateProfile(), JobPreferences()
            )
    finally:
        client.close()


def test_matcher_reports_empty_model_response(job: JobRecord) -> None:
    client = OpenAI(api_key="test-key")
    client.chat.completions.parse = Mock(return_value=SimpleNamespace(choices=[]))
    try:
        with pytest.raises(MatchResponseError, match="no matching assessment"):
            OpenAIJobMatcher(client).score(
                job, CandidateProfile(), JobPreferences()
            )
    finally:
        client.close()
