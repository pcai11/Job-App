"""Discovery service: job-source boards (Greenhouse, Lever) -> pure filters -> SQLite.

Everything is passed in explicitly (storage, preferences, client, board tokens);
nothing is read from config files or the environment here. A client is anything with
the ``JobSource`` shape below; the service never needs to know which source it is.

Per board the service lists jobs, pre-filters them on the cheap data in the listing
(title, location, company), skips jobs it already has (by the source's id or URL),
fetches full details only for what is left, applies the salary filter, and saves the
survivors as DISCOVERED. A failing board or job is recorded and skipped; the run
carries on. Errors that are not about a board or a job (for example a broken
database) are deliberately *not* swallowed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import ValidationError

from src.discovery.filters import DropReason, ReviewFlag, evaluate
from src.discovery.health import now_iso, sanitize_message, status_for
from src.discovery.models import (
    BoardListing,
    DiscoveredJob,
    JobListing,
    SourceError,
    SourceNotFoundError,
)
from src.models import JobCreate, JobPreferences
from src.storage import (
    DuplicateJobError,
    InvalidJobURLError,
    KnownJobKeys,
    SQLiteStorage,
)

logger = logging.getLogger(__name__)


class JobSource(Protocol):
    """What the service needs from a source client (``GreenhouseClient``, ``LeverClient``)."""

    #: Saved as each job's ``source`` and used to look up what is already known.
    source: str
    #: How the source is named for people ("Greenhouse"), what one of its boards is called ("board" / "site") and
    #: what its identifier is called ("board token" / "site name").
    label: str
    unit: str
    token_name: str

    def list_jobs(self, board_token: str) -> BoardListing: ...

    def get_job(self, board_token: str, job_id: int | str) -> DiscoveredJob: ...


@dataclass
class BoardRun:
    """What happened to one board / site in a run. ``retrieved`` is what the source returned; ``valid`` is the part of it
    that could be read (``retrieved`` = ``valid`` + ``malformed``)."""

    source: str
    board: str
    #: ``success``, ``partial_success`` (some jobs could not be read) or ``failed`` (the board could not be read at all).
    status: str
    started_at: str
    finished_at: str
    retrieved: int = 0
    valid: int = 0
    malformed: int = 0
    filtered_out: int = 0
    added: int = 0
    deduplicated: int = 0
    #: A short sanitized description of what went wrong, if anything did.
    error_summary: str | None = None


@dataclass
class SourceBreakdown:
    """One source's share of a run, so a run over several sources can say which found what."""

    boards_attempted: int = 0
    boards_succeeded: int = 0
    jobs_listed: int = 0
    #: Dropped by any filter (before or after details, salary included).
    filtered_out: int = 0
    duplicates_skipped: int = 0
    jobs_added: int = 0
    errors: int = 0
    #: ``success`` / ``partial_success`` / ``failed`` / ``skipped`` (a source that is not configured, or not run).
    status: str = "success"
    #: False for a source that is not configured (it was not run).
    configured: bool = True
    #: What the source returned, how much of it could be read, and how much could not.
    retrieved: int = 0
    valid: int = 0
    malformed: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    error_summary: str | None = None


@dataclass
class AddedJob:
    #: The new job's id, or None in a dry run (nothing was saved).
    job_id: int | None
    company: str
    title: str
    url: str | None
    review_flags: tuple[ReviewFlag, ...] = ()
    #: Which source found it (``greenhouse`` / ``lever``).
    source: str = ""


@dataclass
class DiscoverySummary:
    dry_run: bool = False
    boards_attempted: int = 0
    boards_succeeded: int = 0
    jobs_listed: int = 0
    #: Listing entries too malformed to use.
    malformed_listings: int = 0
    #: Dropped using only the listing (title, location, company), before any detail request.
    prefiltered_out: int = 0
    #: ``prefiltered_out`` broken down by the first reason each job was dropped for.
    prefilter_reasons: dict[str, int] = field(default_factory=dict)
    #: Already saved (by Greenhouse id or URL). Includes any caught when saving.
    duplicates_skipped: int = 0
    details_fetched: int = 0
    detail_failures: int = 0
    #: Dropped after details arrived, for a reason other than salary.
    filtered_after_details: int = 0
    #: Dropped only because the stated salary maximum is below the minimum.
    salary_filtered: int = 0
    #: Had no description, which a saved job requires.
    skipped_no_description: int = 0
    #: Jobs saved (in a dry run: jobs that would have been saved).
    jobs_added: int = 0
    added: list[AddedJob] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: Each source's share of the run, by source name.
    per_source: dict[str, SourceBreakdown] = field(default_factory=dict)
    #: Each board / site that was attempted, in order, with its own status and counts.
    per_board: list[BoardRun] = field(default_factory=list)
    #: The run's overall status and when it started and finished (set by the runner).
    status: str = "success"
    started_at: str | None = None
    finished_at: str | None = None

    def breakdown(self) -> SourceBreakdown:
        partial = any(board.status != "success" for board in self.per_board)
        troubles = [board.error_summary for board in self.per_board if board.error_summary]
        return SourceBreakdown(
            boards_attempted=self.boards_attempted,
            boards_succeeded=self.boards_succeeded,
            jobs_listed=self.jobs_listed,
            filtered_out=self.prefiltered_out + self.filtered_after_details + self.salary_filtered,
            duplicates_skipped=self.duplicates_skipped,
            jobs_added=self.jobs_added,
            errors=len(self.errors),
            status=status_for(self.boards_attempted, self.boards_succeeded, partial),
            retrieved=self.jobs_listed + self.malformed_listings,
            valid=self.jobs_listed,
            malformed=self.malformed_listings,
            started_at=self.per_board[0].started_at if self.per_board else None,
            finished_at=self.per_board[-1].finished_at if self.per_board else None,
            error_summary=troubles[0] if troubles else None,
        )


_NUMERIC_FIELDS = (
    "boards_attempted", "boards_succeeded", "jobs_listed", "malformed_listings", "prefiltered_out",
    "duplicates_skipped", "details_fetched", "detail_failures", "filtered_after_details", "salary_filtered",
    "skipped_no_description", "jobs_added",
)  # fmt: skip


def merge_summaries(summaries: Iterable[DiscoverySummary], *, dry_run: bool) -> DiscoverySummary:
    """One summary for a run over several sources: counters added up, lists joined, ``per_source`` kept apart."""
    merged = DiscoverySummary(dry_run=dry_run)
    for summary in summaries:
        for name in _NUMERIC_FIELDS:
            setattr(merged, name, getattr(merged, name) + getattr(summary, name))
        for reason, count in summary.prefilter_reasons.items():
            merged.prefilter_reasons[reason] = merged.prefilter_reasons.get(reason, 0) + count
        merged.per_board.extend(summary.per_board)
        merged.added.extend(summary.added)
        merged.errors.extend(summary.errors)
        merged.warnings.extend(summary.warnings)
        merged.per_source.update(summary.per_source)
    return merged


def _normalized(url: str | None) -> str | None:
    try:
        return SQLiteStorage.normalize_url(url)
    except InvalidJobURLError:
        return None


_SOURCE_NAMES = {"greenhouse": ("Greenhouse", "board"), "lever": ("Lever", "site"), "ashby": ("Ashby", "board")}


def build_notes(job: DiscoveredJob, flags: tuple[ReviewFlag, ...]) -> str:
    """Provenance and review hints for the job's notes (nothing here is guessed)."""
    label, unit = _SOURCE_NAMES.get(job.source, (job.source, "board"))
    lines = [f"Discovered via {label} ({unit}: {job.board_token})."]
    if job.posted_at:
        lines.append(f"Originally posted {job.posted_at[:10]}.")
    if job.workplace_type:
        lines.append(f"Workplace type listed: {job.workplace_type}.")
    if job.employment_type:
        lines.append(f"Employment type listed: {job.employment_type}.")
    if ReviewFlag.LOCATION_UNCONFIRMED in flags:
        lines.append(
            f"Review: location unconfirmed ({job.location or 'none listed'}); "
            "check that it is US-eligible."
        )
    # A listing can stay up after the role is filled or paused.
    lines.append("Not verified as currently open; confirm on the posting before applying.")
    return "\n".join(lines)


class DiscoveryService:
    def __init__(
        self,
        storage: SQLiteStorage,
        preferences: JobPreferences,
        client: JobSource,
        *,
        delay_seconds: float = 0.0,
    ) -> None:
        self.storage = storage
        self.preferences = preferences
        self.client = client
        #: Pause before each request, to be gentle with the API.
        self.delay_seconds = delay_seconds

    def run(
        self,
        board_tokens: Iterable[str],
        *,
        dry_run: bool = False,
        shared_urls: set[str] | None = None,
    ) -> DiscoverySummary:
        """Check ``board_tokens``. ``shared_urls`` (optional) is a set of addresses several runs share, so that a
        job found by one source is not counted again by the next even when nothing is saved (a dry run)."""
        client = self.client
        summary = DiscoverySummary(dry_run=dry_run)
        known = self.storage.get_known_job_keys(client.source)
        if shared_urls is not None:
            known.normalized_urls.update(shared_urls)
        seen_boards: set[str] = set()

        for token in board_tokens:
            key = token.strip().lower() if isinstance(token, str) else ""
            if key and key in seen_boards:
                summary.warnings.append(f"Board '{token}' was listed more than once; skipped.")
                continue
            seen_boards.add(key)

            summary.boards_attempted += 1
            self._pause()
            unit = client.unit.capitalize()
            started = now_iso()
            before = self._counters(summary)
            try:
                board = client.list_jobs(token)
            except SourceNotFoundError:
                message = f"{unit} '{token}' was not found; check the {client.token_name}."
                summary.errors.append(message)
                summary.per_board.append(self._failed_board(client.source, token, started, message))
                continue
            except SourceError as exc:
                message = f"{unit} '{token}': {exc}"
                summary.errors.append(message)
                summary.per_board.append(self._failed_board(client.source, token, started, message))
                continue
            self._process_board(board, known, summary, dry_run)
            summary.per_board.append(self._finished_board(client.source, board.board_token, started, before, summary))
        if shared_urls is not None:
            shared_urls.update(known.normalized_urls)
        return summary

    # ------------------------------------------------------------------ internals

    @staticmethod
    def _counters(summary: DiscoverySummary) -> tuple[int, ...]:
        return (
            summary.jobs_listed,
            summary.malformed_listings,
            summary.prefiltered_out + summary.filtered_after_details + summary.salary_filtered,
            summary.jobs_added,
            summary.duplicates_skipped,
            len(summary.errors),
        )

    @staticmethod
    def _failed_board(source: str, board: str, started: str, message: str) -> BoardRun:
        return BoardRun(
            source=source, board=board, status="failed", started_at=started, finished_at=now_iso(),
            error_summary=sanitize_message(message),
        )  # fmt: skip

    def _finished_board(
        self, source: str, board: str, started: str, before: tuple[int, ...], summary: DiscoverySummary
    ) -> BoardRun:
        """The board's own counts: what the run's counters gained while it was processed."""
        listed, malformed, filtered, added, duplicates, errors = (
            now - was for now, was in zip(self._counters(summary), before, strict=True)
        )
        problems = summary.errors[len(summary.errors) - errors :] if errors else []
        return BoardRun(
            source=source,
            board=board,
            status="partial_success" if errors else "success",
            started_at=started,
            finished_at=now_iso(),
            retrieved=listed + malformed,
            valid=listed,
            malformed=malformed,
            filtered_out=filtered,
            added=added,
            deduplicated=duplicates,
            error_summary=(
                sanitize_message(f"{errors} job(s) could not be read; first: {problems[0]}") if errors else None
            ),
        )

    def _process_board(
        self, board: BoardListing, known: KnownJobKeys, summary: DiscoverySummary, dry_run: bool
    ) -> None:
        summary.boards_succeeded += 1
        summary.jobs_listed += len(board.jobs)
        if board.skipped:
            summary.malformed_listings += board.skipped
            summary.warnings.append(
                f"{self.client.unit.capitalize()} '{board.board_token}': {board.skipped} malformed listing entries ignored."
            )
        for listing in board.jobs:
            self._process_listing(listing, known, summary, dry_run)

    def _process_listing(
        self, listing: JobListing, known: KnownJobKeys, summary: DiscoverySummary, dry_run: bool
    ) -> None:
        # 1. Cheap filters on listing data only.
        early = evaluate(listing.to_filter_candidate(), self.preferences)
        if not early.keep:
            summary.prefiltered_out += 1
            reason = early.reasons[0].value
            summary.prefilter_reasons[reason] = summary.prefilter_reasons.get(reason, 0) + 1
            return

        # 2. Skip what we already have, before spending a detail request on it.
        if self._is_known(listing.external_id, listing.url, known):
            summary.duplicates_skipped += 1
            return

        # 3. Full details, only for survivors.
        label = f"{listing.board_token}/{listing.external_id} ({listing.title})"
        self._pause()
        try:
            job = self.client.get_job(listing.board_token, listing.external_id)
        except SourceError as exc:
            summary.detail_failures += 1
            summary.errors.append(f"Job {label}: {exc}")
            return
        summary.details_fetched += 1

        # 4. Filters again with the richer data (salary, offices).
        final = evaluate(job.to_filter_candidate(), self.preferences)
        if not final.keep:
            if final.reasons == (DropReason.SALARY_BELOW_MINIMUM,):
                summary.salary_filtered += 1
            else:
                summary.filtered_after_details += 1
            return

        # 5. Save.
        if not job.description:
            summary.skipped_no_description += 1
            summary.warnings.append(f"Job {label} has no description and was not saved.")
            return
        try:
            create = JobCreate(
                company=job.company or job.board_token,
                title=job.title,
                url=job.url,
                location=job.location or ", ".join(job.offices) or None,
                salary_text=job.salary_text,
                description=job.description,
                notes=build_notes(job, final.flags),
            )
            job_id = None
            if not dry_run:
                job_id = self.storage.add_job(
                    create,
                    source=job.source,
                    external_id=job.external_id,
                    posted_at=job.posted_at,
                ).id
        except DuplicateJobError:
            # Another process saved it since we looked; the database is the final guard.
            summary.duplicates_skipped += 1
            self._remember(known, job.external_id, job.url)
            return
        except (InvalidJobURLError, ValidationError) as exc:
            summary.errors.append(f"Job {label} could not be saved: {exc}")
            return

        self._remember(known, job.external_id, job.url)
        self._remember(known, job.external_id, listing.url)
        summary.jobs_added += 1
        summary.added.append(
            AddedJob(
                job_id=job_id,
                company=create.company,
                title=create.title,
                url=create.url,
                review_flags=final.flags,
                source=job.source,
            )
        )

    @staticmethod
    def _is_known(external_id: str, url: str | None, known: KnownJobKeys) -> bool:
        if external_id in known.external_ids:
            return True
        normalized = _normalized(url)
        return normalized is not None and normalized in known.normalized_urls

    @staticmethod
    def _remember(known: KnownJobKeys, external_id: str, url: str | None) -> None:
        """Track what this run has seen so the same job on two boards is saved once."""
        known.external_ids.add(external_id)
        normalized = _normalized(url)
        if normalized is not None:
            known.normalized_urls.add(normalized)

    def _pause(self) -> None:
        if self.delay_seconds > 0:
            time.sleep(self.delay_seconds)
