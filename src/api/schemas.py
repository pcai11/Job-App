"""Response/request schemas that extend the core domain models."""

from __future__ import annotations

from pydantic import field_validator

from src.discovery.filters import ReviewFlag
from src.models import (
    ApplicationStatus,
    JobRecord,
    MatchResult,
    RecommendationCategory,
    StrictModel,
)


class JobSummary(JobRecord):
    latest_score: float | None = None
    latest_recommendation: RecommendationCategory | None = None


class JobDetail(JobRecord):
    latest_match: MatchResult | None = None


class StatusUpdate(StrictModel):
    status: ApplicationStatus
    application_date: str | None = None


class OverviewJob(StrictModel):
    id: int
    company: str
    title: str
    status: ApplicationStatus
    latest_score: float | None = None
    latest_recommendation: RecommendationCategory | None = None


class Overview(StrictModel):
    total_jobs: int
    scored_jobs: int
    average_score: float | None
    status_counts: dict[str, int]
    recommendation_counts: dict[str, int]
    top_matches: list[OverviewJob]
    recent_jobs: list[OverviewJob]


class DiscoveryRunRequest(StrictModel):
    #: A dry run fetches and filters but saves nothing, so it is the safe default.
    dry_run: bool = True
    #: Check only this Greenhouse board token; omit to use the configured board list.
    board: str | None = None

    @field_validator("board")
    @classmethod
    def board_must_not_be_blank(cls, board: str | None) -> str | None:
        if board is not None and not board:
            raise ValueError("board cannot be blank")
        return board


class DiscoveryAddedJob(StrictModel):
    #: The saved job's id; null in a dry run, where nothing is saved.
    job_id: int | None
    company: str
    title: str
    url: str | None
    #: Things to double-check, e.g. "location_unconfirmed".
    review_flags: list[ReviewFlag]


class DiscoveryRunResponse(StrictModel):
    """Mirrors the discovery service's summary. Descriptions are deliberately omitted."""

    dry_run: bool
    #: The boards that were requested, in order.
    boards: list[str]
    boards_attempted: int
    boards_succeeded: int
    jobs_listed: int
    malformed_listings: int
    prefiltered_out: int
    prefilter_reasons: dict[str, int]
    duplicates_skipped: int
    details_fetched: int
    detail_failures: int
    filtered_after_details: int
    salary_filtered: int
    skipped_no_description: int
    #: Jobs saved (in a dry run: jobs that would have been saved).
    jobs_added: int
    added: list[DiscoveryAddedJob]
    #: Board- and job-level failures. They do not make the request fail.
    errors: list[str]
    warnings: list[str]


class OpenApplicationResponse(StrictModel):
    #: The address that was opened in the browser window.
    url: str
    #: Set when the browser opened but the page failed to load (e.g. the site is down).
    warning: str | None = None
