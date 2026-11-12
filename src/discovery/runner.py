"""Shared wiring for running discovery, used by both the CLI and the HTTP API.

This is plumbing only (which database to use, which boards to check, how to build the
service); the discovery rules themselves live in ``service`` and ``filters``.
"""

from __future__ import annotations

import sqlite3
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from src.discovery.greenhouse import GreenhouseClient
from src.discovery.service import DiscoveryService, DiscoverySummary
from src.models import JobPreferences
from src.profile import ConfigurationError, load_discovery_config
from src.storage import SQLiteStorage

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
    client: GreenhouseClient,
    *,
    dry_run: bool,
) -> DiscoverySummary:
    """Run discovery over ``boards``. The caller owns (and closes) ``client``."""
    with discovery_storage(database, dry_run) as storage:
        service = DiscoveryService(
            storage, preferences, client, delay_seconds=DISCOVERY_DELAY_SECONDS
        )
        return service.run(boards, dry_run=dry_run)
