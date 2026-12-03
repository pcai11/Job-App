"""Validated domain models shared by configuration, storage, and services."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class WorkArrangement(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"


class ApplicationStatus(StrEnum):
    DISCOVERED = "DISCOVERED"
    SHORTLISTED = "SHORTLISTED"
    PREPARING = "PREPARING"
    READY_TO_APPLY = "READY_TO_APPLY"
    APPLIED = "APPLIED"
    OA = "OA"
    INTERVIEW = "INTERVIEW"
    REJECTED = "REJECTED"
    OFFER = "OFFER"
    WITHDRAWN = "WITHDRAWN"


class RecommendationCategory(StrEnum):
    STRONG_MATCH = "STRONG_MATCH"
    MATCH = "MATCH"
    MAYBE = "MAYBE"
    POOR_MATCH = "POOR_MATCH"


class QualificationKind(StrEnum):
    REQUIRED = "required"
    PREFERRED = "preferred"


class QualificationStatus(StrEnum):
    MET = "met"
    PARTIAL = "partial"
    MISSING = "missing"
    NOT_STATED = "not_stated"


class PersonalInfo(StrictModel):
    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    linkedin_url: str | None = None
    website_url: str | None = None


class Education(StrictModel):
    institution: str
    degree: str | None = None
    field_of_study: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    details: str | None = None


class Employment(StrictModel):
    company: str
    title: str
    location: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    current: bool = False
    responsibilities: list[str] = Field(default_factory=list)
    accomplishments: list[str] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)


class Project(StrictModel):
    name: str
    description: str
    url: str | None = None
    technologies: list[str] = Field(default_factory=list)
    accomplishments: list[str] = Field(default_factory=list)


class BehavioralStory(StrictModel):
    title: str
    situation: str
    task: str
    action: str
    result: str
    skills_demonstrated: list[str] = Field(default_factory=list)


class ApprovedAnswer(StrictModel):
    question: str
    answer: str
    context: str | None = None


class CandidateProfile(StrictModel):
    personal: PersonalInfo = Field(default_factory=PersonalInfo)
    education: list[Education] = Field(default_factory=list)
    employment: list[Employment] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    technical_skills: list[str] = Field(default_factory=list)
    accomplishments: list[str] = Field(default_factory=list)
    master_resume: str | None = None
    behavioral_stories: list[BehavioralStory] = Field(default_factory=list)
    approved_answers: list[ApprovedAnswer] = Field(default_factory=list)


class ScoringConfig(StrictModel):
    required_qualifications_weight: float = Field(default=0.4, ge=0, le=1)
    skills_weight: float = Field(default=0.25, ge=0, le=1)
    experience_weight: float = Field(default=0.25, ge=0, le=1)
    preferences_weight: float = Field(default=0.1, ge=0, le=1)
    strong_match_threshold: float = Field(default=8.0, ge=1, le=10)
    match_threshold: float = Field(default=6.0, ge=1, le=10)
    maybe_threshold: float = Field(default=4.0, ge=1, le=10)

    @model_validator(mode="after")
    def validate_weights_and_thresholds(self) -> Self:
        weights = (
            self.required_qualifications_weight,
            self.skills_weight,
            self.experience_weight,
            self.preferences_weight,
        )
        if abs(sum(weights) - 1.0) > 0.001:
            raise ValueError("scoring weights must sum to 1.0")
        if not (
            self.strong_match_threshold
            > self.match_threshold
            > self.maybe_threshold
        ):
            raise ValueError(
                "scoring thresholds must descend from strong match to maybe"
            )
        return self


class JobPreferences(StrictModel):
    job_titles: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    work_arrangements: list[WorkArrangement] = Field(default_factory=list)
    minimum_salary: int | None = Field(default=None, ge=0)
    salary_currency: str = "USD"
    preferred_technologies: list[str] = Field(default_factory=list)
    preferred_companies: list[str] = Field(default_factory=list)
    excluded_companies: list[str] = Field(default_factory=list)
    seniority: list[str] = Field(default_factory=list)
    exclusion_criteria: list[str] = Field(default_factory=list)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)


class GreenhouseConfig(StrictModel):
    #: Greenhouse board tokens: the slug in boards.greenhouse.io/<token>.
    boards: list[str] = Field(default_factory=list)

    @field_validator("boards")
    @classmethod
    def boards_must_not_be_blank(cls, boards: list[str]) -> list[str]:
        if any(not board for board in boards):
            raise ValueError("board tokens cannot be blank")
        return boards


class LeverConfig(StrictModel):
    #: Lever site names: the slug in jobs.lever.co/<site>. Only companies you list are ever checked.
    sites: list[str] = Field(default_factory=list)

    @field_validator("sites")
    @classmethod
    def sites_must_be_valid_slugs(cls, sites: list[str]) -> list[str]:
        for site in sites:
            if not isinstance(site, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", site):
                raise ValueError(
                    f"{site!r} is not a valid Lever site name (letters, digits, '.', '_' or '-', "
                    "as in jobs.lever.co/<site>)"
                )
        return sites


class AshbyConfig(StrictModel):
    #: Ashby job board names: the slug in jobs.ashbyhq.com/<board>. Only companies you list are ever checked.
    boards: list[str] = Field(default_factory=list)

    @field_validator("boards")
    @classmethod
    def boards_must_be_valid_slugs(cls, boards: list[str]) -> list[str]:
        for board in boards:
            if not isinstance(board, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", board):
                raise ValueError(
                    f"{board!r} is not a valid Ashby board name (letters, digits, '.', '_' or '-', "
                    "as in jobs.ashbyhq.com/<board>)"
                )
        return boards


class DiscoveryConfig(StrictModel):
    """Where automated job discovery looks (config/discovery.json)."""

    greenhouse: GreenhouseConfig = Field(default_factory=GreenhouseConfig)
    lever: LeverConfig = Field(default_factory=LeverConfig)
    ashby: AshbyConfig = Field(default_factory=AshbyConfig)


class SourceHealthRecord(StrictModel):
    """What is remembered about the last real discovery run of one source (or of one of its boards).

    ``board`` is empty for the source as a whole. Only counts, statuses, times and a short sanitized error are kept:
    never job data, credentials or configuration contents.
    """

    source: str
    board: str = ""
    last_attempt_at: str
    #: When the source (or board) last finished a run with status ``success``; kept across later failures.
    last_success_at: str | None = None
    last_status: str
    #: How many postings the last attempt retrieved (None when it retrieved nothing because it failed).
    last_retrieved: int | None = None
    last_error: str | None = None


class JobCreate(StrictModel):
    company: str = Field(min_length=1)
    title: str = Field(min_length=1)
    url: str | None = None
    location: str | None = None
    salary_text: str | None = None
    description: str = Field(min_length=1)
    notes: str | None = None


class JobUpdate(StrictModel):
    company: str | None = Field(default=None, min_length=1)
    title: str | None = Field(default=None, min_length=1)
    url: str | None = None
    location: str | None = None
    salary_text: str | None = None
    description: str | None = Field(default=None, min_length=1)
    notes: str | None = None

    @model_validator(mode="after")
    def required_fields_cannot_be_cleared(self) -> Self:
        for name in ("company", "title", "description"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be cleared")
        return self


class JobRecord(JobCreate):
    id: int
    status: ApplicationStatus
    application_date: str | None = None
    created_at: str
    updated_at: str
    #: Set only for automatically discovered jobs (None for manual ones).
    source: str | None = None
    external_id: str | None = None
    #: When the source says the posting was first published (UTC ISO-8601).
    posted_at: str | None = None


class QualificationAssessment(StrictModel):
    qualification: str
    kind: QualificationKind
    status: QualificationStatus
    evidence: str = Field(
        description="Direct evidence from the candidate profile, or empty if none."
    )


class MatchAssessment(StrictModel):
    required_qualifications_score: float = Field(ge=0, le=10)
    skills_score: float = Field(ge=0, le=10)
    experience_score: float = Field(ge=0, le=10)
    preferences_score: float = Field(ge=0, le=10)
    qualifications: list[QualificationAssessment]
    matching_skills: list[str]
    relevant_experience: list[str]
    strengths: list[str]
    missing_qualifications: list[str]
    potential_concerns: list[str]
    evidence: list[str]
    scoring_explanation: str


class MatchResult(StrictModel):
    job_id: int
    compatibility_score: float = Field(ge=1, le=10)
    recommendation: RecommendationCategory
    matching_skills: list[str]
    relevant_experience: list[str]
    strengths: list[str]
    qualifications: list[QualificationAssessment]
    missing_qualifications: list[str]
    potential_concerns: list[str]
    evidence: list[str]
    scoring_explanation: str
    model: str
    scored_at: str
