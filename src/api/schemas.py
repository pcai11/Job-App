"""Response/request schemas that extend the core domain models."""

from __future__ import annotations

from typing import Literal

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


class MarkAppliedRequest(StrictModel):
    """The user's own confirmation that they submitted this application on the employer's website."""

    #: Must be true: the request is refused unless it says the user confirmed.
    confirm: Literal[True]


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
    #: Which source to check: Greenhouse (the default, as before), Lever, Ashby, or every configured source.
    source: Literal["greenhouse", "lever", "ashby", "all"] = "greenhouse"
    #: Check only this Greenhouse board token (or, with source "ashby", this Ashby job board); omit to use the configured list.
    board: str | None = None
    #: Check only this Lever site name; omit to use the configured site list.
    site: str | None = None

    @field_validator("site")
    @classmethod
    def site_must_not_be_blank(cls, site: str | None) -> str | None:
        if site is not None and not site:
            raise ValueError("site cannot be blank")
        return site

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
    #: Which source found it: "greenhouse" or "lever".
    source: str = ""


class DiscoverySourceCounts(StrictModel):
    """One source's share of a run."""

    boards_attempted: int
    boards_succeeded: int
    jobs_listed: int
    #: Dropped by any filter (before or after details, salary included).
    filtered_out: int
    duplicates_skipped: int
    #: Jobs saved (in a dry run: jobs that would have been saved).
    jobs_added: int
    errors: int
    #: ``success``, ``partial_success``, ``failed`` or ``skipped`` (not configured, or not run).
    status: str = "success"
    configured: bool = True
    #: What the source returned, how much of it could be read, and how much could not (retrieved = valid + malformed).
    retrieved: int = 0
    valid: int = 0
    malformed: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    #: A short sanitized description of the first thing that went wrong, if anything did.
    error_summary: str | None = None


class DiscoveryBoardRun(StrictModel):
    """One board / site of a run."""

    source: str
    board: str
    status: str
    started_at: str
    finished_at: str
    retrieved: int
    valid: int
    malformed: int
    filtered_out: int
    added: int
    deduplicated: int
    error_summary: str | None = None


class DiscoveryRunResponse(StrictModel):
    """Mirrors the discovery service's summary. Descriptions are deliberately omitted."""

    dry_run: bool
    #: The boards / sites that were requested, in order (for every source, each as ``source:name``).
    boards: list[str]
    #: The sources that were checked.
    sources: list[str] = []
    #: Each source's share of the counters below (sources that are not configured appear as ``skipped``).
    per_source: dict[str, DiscoverySourceCounts] = {}
    #: Each board / site that was attempted, with its own status and counts.
    per_board: list[DiscoveryBoardRun] = []
    #: The run's overall status, and when it started and finished (UTC).
    status: str = "success"
    started_at: str | None = None
    finished_at: str | None = None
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


class DiscoveryBoardHealth(StrictModel):
    board: str
    last_attempt_at: str | None = None
    last_success_at: str | None = None
    last_status: str | None = None
    last_retrieved: int | None = None
    last_error: str | None = None


class DiscoverySourceHealth(StrictModel):
    source: str
    configured: bool
    #: What this provider's API says about a posting's age and closure (see the README).
    published: str
    updated: str
    closed: str
    last_attempt_at: str | None = None
    last_success_at: str | None = None
    last_status: str | None = None
    last_retrieved: int | None = None
    last_error: str | None = None
    boards: list[DiscoveryBoardHealth] = []


class DiscoveryHealthResponse(StrictModel):
    """Each source's configuration and last real run. Dry runs are not recorded."""

    sources: list[DiscoverySourceHealth]
    #: Set when the discovery configuration could not be read (never contains a path).
    config_error: str | None = None


class OpenApplicationResponse(StrictModel):
    #: The address that was opened in the browser window.
    url: str
    #: Set when the browser opened but the page failed to load (e.g. the site is down).
    warning: str | None = None
