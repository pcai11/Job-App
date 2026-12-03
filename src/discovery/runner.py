"""Shared wiring for running discovery, used by both the CLI and the HTTP API.

This is plumbing only (which database to use, which boards to check, how to build the
service); the discovery rules themselves live in ``service`` and ``filters``.
"""

from __future__ import annotations

import logging
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from src.discovery.greenhouse import GreenhouseClient
from src.discovery.ashby import BOARD_PATTERN as ASHBY_BOARD_PATTERN
from src.discovery.lever import SITE_PATTERN
from src.discovery.health import now_iso, overall_status, sanitize_message, unexpected_error_summary
from src.discovery.service import (
    DiscoveryService,
    DiscoverySummary,
    JobSource,
    SourceBreakdown,
    merge_summaries,
)
from src.models import JobPreferences, SourceHealthRecord
from src.profile import ConfigurationError, load_discovery_config
from src.storage import SQLiteStorage

logger = logging.getLogger(__name__)

# Pause between live Greenhouse requests, to be gentle with the public API.
DISCOVERY_DELAY_SECONDS = 0.3


class MissingDiscoveryConfigError(ConfigurationError):
    """config/discovery.json does not exist."""

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(
            f"No discovery configuration found at {path}. Copy "
            "config/discovery.example.json to config/discovery.json and edit the list "
            "of boards, or name a single board."
        )


def resolve_boards(board: str | None, config_path: Path) -> tuple[list[str], str]:
    """The boards to check, and a label for where they came from.

    An explicit ``board`` wins and needs no config file. Otherwise the boards come
    from the discovery config. Raises ``ConfigurationError`` (or its
    ``MissingDiscoveryConfigError`` subclass) when there is nothing usable.
    """
    if board is not None:
        token = board.strip()
        if not token:
            raise ConfigurationError("A Greenhouse board token is required.")
        return [token], "--board"

    if not config_path.is_file():
        raise MissingDiscoveryConfigError(config_path)
    config = load_discovery_config(config_path)
    if not config.greenhouse.boards:
        raise ConfigurationError(f"No Greenhouse boards are listed in {config_path}.")
    return config.greenhouse.boards, str(config_path)


def resolve_sites(site: str | None, config_path: Path) -> tuple[list[str], str]:
    """The Lever sites to check, and a label for where they came from.

    An explicit ``site`` wins and needs no config file. Otherwise the sites come from the discovery config's
    ``lever.sites``. Raises ``ConfigurationError`` when there is nothing usable.
    """
    if site is not None:
        name = site.strip()
        if not SITE_PATTERN.match(name):
            raise ConfigurationError(f"{site!r} is not a valid Lever site name (the slug in jobs.lever.co/<site>).")
        return [name], "--site"

    if not config_path.is_file():
        raise MissingDiscoveryConfigError(config_path)
    config = load_discovery_config(config_path)
    if not config.lever.sites:
        raise ConfigurationError(
            f"No Lever sites are listed in {config_path}. Add them under \"lever\": {{\"sites\": [...]}}."
        )
    return config.lever.sites, str(config_path)


def resolve_ashby_boards(board: str | None, config_path: Path) -> tuple[list[str], str]:
    """The Ashby job boards to check, and a label for where they came from.

    An explicit ``board`` wins and needs no config file. Otherwise the boards come from the discovery config's
    ``ashby.boards``. Raises ``ConfigurationError`` when there is nothing usable.
    """
    if board is not None:
        name = board.strip()
        if not ASHBY_BOARD_PATTERN.match(name):
            raise ConfigurationError(f"{board!r} is not a valid Ashby board name (the slug in jobs.ashbyhq.com/<board>).")
        return [name], "--board"

    if not config_path.is_file():
        raise MissingDiscoveryConfigError(config_path)
    config = load_discovery_config(config_path)
    if not config.ashby.boards:
        raise ConfigurationError(
            f"No Ashby boards are listed in {config_path}. Add them under \"ashby\": {{\"boards\": [...]}}."
        )
    return config.ashby.boards, str(config_path)


@contextmanager
def discovery_storage(path: Path, dry_run: bool) -> Iterator[SQLiteStorage]:
    """The database discovery works on.

    A dry run must write nothing, but opening SQLiteStorage creates or upgrades the
    schema. So a dry run works on a throwaway snapshot (a read-only copy made with
    SQLite's backup API, or an empty database if none exists yet): duplicates are
    still detected, and the real file is never created, upgraded, or written.
    """
    if not dry_run:
        yield SQLiteStorage(path)
        return
    with tempfile.TemporaryDirectory(prefix="job-agent-dry-run-") as directory:
        snapshot = Path(directory) / "snapshot.db"
        if path.is_file():
            source = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
            target = sqlite3.connect(snapshot)
            try:
                source.backup(target)
            finally:
                target.close()
                source.close()
        yield SQLiteStorage(snapshot)


def run_discovery(
    database: Path,
    preferences: JobPreferences,
    boards: Iterable[str],
    client: JobSource,
    *,
    dry_run: bool,
) -> DiscoverySummary:
    """Run discovery over ``boards`` of one source. The caller owns (and closes) ``client``."""
    return run_discovery_sources(database, preferences, [(client, boards)], dry_run=dry_run)


def _health_records(source: str, summary: DiscoverySummary, breakdown: SourceBreakdown) -> list[SourceHealthRecord]:
    """What a finished real run remembers: the source as a whole, and each board it attempted."""
    attempt = breakdown.finished_at or now_iso()
    records = [
        SourceHealthRecord(
            source=source,
            last_attempt_at=attempt,
            last_success_at=attempt if breakdown.status == "success" else None,
            last_status=breakdown.status,
            last_retrieved=breakdown.retrieved if breakdown.boards_succeeded else None,
            last_error=breakdown.error_summary,
        )
    ]
    for board in summary.per_board:
        records.append(
            SourceHealthRecord(
                source=source,
                board=board.board,
                last_attempt_at=board.finished_at,
                last_success_at=board.finished_at if board.status == "success" else None,
                last_status=board.status,
                last_retrieved=None if board.status == "failed" else board.retrieved,
                last_error=board.error_summary,
            )
        )
    return records


def _crashed(source: str, boards: list[str], exc: Exception, dry_run: bool) -> DiscoverySummary:
    """A source that failed in a way nobody planned for: reported (never swallowed) without a trace or a path."""
    message = unexpected_error_summary(source, exc)
    now = now_iso()
    summary = DiscoverySummary(dry_run=dry_run, boards_attempted=len(boards), errors=[message])
    summary.per_source[source] = SourceBreakdown(
        boards_attempted=len(boards), errors=1, status="failed", started_at=now, finished_at=now, error_summary=message
    )
    return summary


def run_discovery_sources(
    database: Path,
    preferences: JobPreferences,
    plans: Iterable[tuple[JobSource, Iterable[str]]],
    *,
    dry_run: bool,
    not_configured: Iterable[str] = (),
) -> DiscoverySummary:
    """Run discovery over several sources, one after another, on one database.

    The sources share what has been seen (the database, and in a dry run the addresses found so far), so a job listed by
    two of them is counted once. With several sources each one is isolated: a source that fails, even unexpectedly, is
    reported as ``failed`` (with a short sanitized message; the details go to the log) and the others carry on. With a
    single source an unexpected error propagates, as it always has. ``not_configured`` names sources that were asked for
    but have nothing configured: they are reported as ``skipped``. The caller owns (and closes) the clients.

    A real run also remembers each source's and board's outcome (``discovery_source_health``); a dry run writes nothing.
    The result adds the sources up, keeps each one's share in ``per_source`` and each board's in ``per_board``, and says
    when the run started and finished.
    """
    plans = [(client, list(boards)) for client, boards in plans]
    skipped = list(not_configured)
    started = now_iso()
    isolate = len(plans) > 1
    shared_urls: set[str] | None = set() if isolate else None  # one source: nothing to share
    summaries: list[DiscoverySummary] = []
    with discovery_storage(database, dry_run) as storage:
        for client, boards in plans:
            service = DiscoveryService(storage, preferences, client, delay_seconds=DISCOVERY_DELAY_SECONDS)
            try:
                summary = (
                    service.run(boards, dry_run=dry_run)
                    if shared_urls is None
                    else service.run(boards, dry_run=dry_run, shared_urls=shared_urls)
                )
                summary.per_source[client.source] = summary.breakdown()
            except Exception as exc:
                if not isolate:
                    raise
                logger.warning("Discovery source %s failed: %s", client.source, sanitize_message(exc), exc_info=logger.isEnabledFor(logging.DEBUG))
                summary = _crashed(client.source, boards, exc, dry_run)
            summaries.append(summary)
            if not dry_run:
                try:
                    storage.record_discovery_health(_health_records(client.source, summary, summary.per_source[client.source]))
                except Exception as exc:  # the jobs are saved; say that the history was not, rather than hide it
                    logger.warning("Could not record discovery health for %s: %s", client.source, sanitize_message(exc))
                    summary.warnings.append(f"The {client.source} run could not be recorded in the source health history.")
    result = summaries[0] if len(summaries) == 1 and not skipped else merge_summaries(summaries, dry_run=dry_run)
    for name in skipped:
        result.per_source[name] = SourceBreakdown(status="skipped", configured=False)
    result.status = overall_status([part.status for part in result.per_source.values()])
    result.started_at, result.finished_at = started, now_iso()
    return result
