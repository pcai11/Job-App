"""Normalized discovery data shared by every job source.

These are plain, immutable values with no I/O. Fields a source didn't provide stay
``None`` (or empty): nothing here is guessed or filled in.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.discovery.filters import (
    JobCandidate,
    LocationVerdict,
    ReviewFlag,
    SalaryRange,
)


class SourceError(Exception):
    """A request to a job source failed or returned something unusable (every source's errors derive from this)."""


class SourceNotFoundError(SourceError):
    """The source has no such board or site (HTTP 404)."""


@dataclass(frozen=True)
class BoardListing:
    """Every job a source listed for one board / site."""

    board_token: str
    jobs: tuple[JobListing, ...]
    #: Entries in the response that were too malformed to use (dropped individually).
    skipped: int = 0


def location_text(location: str | None, offices: tuple[str, ...] = ()) -> str | None:
    """One string for the location filters: the posting's location plus office names."""
    parts = [part for part in (location, *offices) if part]
    return "; ".join(parts) if parts else None


def format_salary(salary: SalaryRange) -> str | None:
    """Human-readable salary for the job's ``salary_text``, e.g. "$120,000 - $150,000 USD"."""
    low, high, currency = salary.minimum, salary.maximum, salary.currency
    symbol = "$" if currency == "USD" else ""

    def money(value: float) -> str:
        return f"{symbol}{value:,.0f}"

    if low is not None and high is not None:
        amount = money(low) if low == high else f"{money(low)} - {money(high)}"
    elif high is not None:
        amount = f"up to {money(high)}"
    elif low is not None:
        amount = f"from {money(low)}"
    else:
        return None
    return f"{amount} {currency}" if currency else amount


@dataclass(frozen=True)
class JobListing:
    """A job as seen in a source's index, before its full details are fetched."""

    source: str
    board_token: str
    external_id: str
    title: str
    company: str | None = None
    url: str | None = None
    location: str | None = None
    #: When the posting was first published, as UTC ISO-8601; None if unknown.
    posted_at: str | None = None
    updated_at: str | None = None

    def to_filter_candidate(self) -> JobCandidate:
        """For the cheap pre-filter (no salary or office data yet)."""
        return JobCandidate(
            company=self.company or self.board_token,
            title=self.title,
            location=self.location,
        )


@dataclass(frozen=True)
class DiscoveredJob:
    """A fully fetched job, ready to be filtered and (later) saved."""

    source: str
    #: The source's own stable id for the job, as a string.
    external_id: str
    board_token: str
    title: str
    company: str | None
    url: str | None
    location: str | None
    offices: tuple[str, ...]
    #: Plain-text description; None when the source returned none.
    description: str | None
    salary: SalaryRange | None
    #: Where ``salary`` came from: "pay_input_ranges" or "description"; None if unknown.
    salary_source: str | None
    salary_text: str | None
    posted_at: str | None
    updated_at: str | None
    #: Result of the pure location filter, plus the review flag it implies.
    location_verdict: LocationVerdict
    review_flags: tuple[ReviewFlag, ...]
    #: Only when the source states them: ``remote`` / ``hybrid`` / ``onsite``, and e.g. ``Full-time``. Never guessed.
    workplace_type: str | None = None
    employment_type: str | None = None

    def to_filter_candidate(self) -> JobCandidate:
        return JobCandidate(
            company=self.company or self.board_token,
            title=self.title,
            location=location_text(self.location, self.offices),
            salary=self.salary,
        )
