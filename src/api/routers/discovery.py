"""Automated job discovery endpoint."""

from __future__ import annotations

import dataclasses
import logging
import threading

from fastapi import APIRouter, Depends, HTTPException

from src.api.deps import (
    database_path,
    discovery_path,
    get_ashby_client,
    get_greenhouse_client,
    get_lever_client,
    get_storage,
    preferences_path,
)
from src.api.schemas import DiscoveryHealthResponse, DiscoveryRunRequest, DiscoveryRunResponse
from src.discovery.ashby import AshbyClient
from src.discovery.greenhouse import GreenhouseClient
from src.discovery.health import SOURCES, build_health, sanitize_message
from src.discovery.lever import LeverClient
from src.discovery.runner import (
    MissingDiscoveryConfigError,
    resolve_ashby_boards,
    resolve_boards,
    resolve_sites,
    run_discovery,
    run_discovery_sources,
)
from src.discovery.service import JobSource
from src.profile import ConfigurationError, load_discovery_config, load_preferences
from src.storage import SQLiteStorage

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/discovery", tags=["discovery"])

# A run can take a while (it paces its requests); refuse a second one rather than
# let a double click make duplicate work against Greenhouse.
_run_lock = threading.Lock()


def _plans(
    request: DiscoveryRunRequest, greenhouse: GreenhouseClient, lever: LeverClient, ashby: AshbyClient
) -> tuple[list[tuple[JobSource, list[str]]], list[str], list[str]]:
    """Which clients check which boards / sites, the requested identifiers for the response, and (for ``all``) the
    sources that have nothing configured."""
    if request.source == "all":
        if request.board is not None or request.site is not None:
            raise ConfigurationError("'board' and 'site' narrow one source; leave them out to run every source.")
        config_path = discovery_path()
        if not config_path.is_file():
            raise MissingDiscoveryConfigError(config_path)  # a 422, like every other configuration problem
        config = load_discovery_config(config_path)
        plans: list[tuple[JobSource, list[str]]] = []
        names: list[str] = []
        not_configured = [
            name
            for name, listed in (("greenhouse", config.greenhouse.boards), ("lever", config.lever.sites), ("ashby", config.ashby.boards))
            if not listed
        ]
        if config.greenhouse.boards:
            plans.append((greenhouse, config.greenhouse.boards))
            names += [f"greenhouse:{name}" for name in config.greenhouse.boards]
        if config.lever.sites:
            plans.append((lever, config.lever.sites))
            names += [f"lever:{name}" for name in config.lever.sites]
        if config.ashby.boards:
            plans.append((ashby, config.ashby.boards))
            names += [f"ashby:{name}" for name in config.ashby.boards]
        if not plans:
            raise ConfigurationError(f"No Greenhouse boards, Lever sites or Ashby boards are listed in {config_path}.")
        return plans, names, not_configured
    if request.source == "lever":
        if request.board is not None:
            raise ConfigurationError("'board' is a Greenhouse option; use 'site' for Lever.")
        sites, _ = resolve_sites(request.site, discovery_path())
        return [(lever, sites)], sites, []
    if request.site is not None:
        raise ConfigurationError("'site' is a Lever option; use 'board' for Greenhouse.")
    if request.source == "ashby":
        ashby_boards, _ = resolve_ashby_boards(request.board, discovery_path())
        return [(ashby, ashby_boards)], ashby_boards, []
    boards, _ = resolve_boards(request.board, discovery_path())
    return [(greenhouse, boards)], boards, []


@router.post("/run", response_model=DiscoveryRunResponse)
def run_discovery_endpoint(
    request: DiscoveryRunRequest = DiscoveryRunRequest(),
    client: GreenhouseClient = Depends(get_greenhouse_client),
    lever: LeverClient = Depends(get_lever_client),
    ashby: AshbyClient = Depends(get_ashby_client),
) -> DiscoveryRunResponse:
    """Find jobs on Greenhouse boards, Lever sites, Ashby boards, or every configured source. A dry run (the default) saves nothing.

    ``source`` picks Greenhouse (the default), Lever, Ashby or ``all``; ``board`` (Greenhouse / Ashby) / ``site`` (Lever) narrow a single-source run to
    one board / site (and need no config file). Missing or invalid configuration is a 422 (via the app's
    ConfigurationError handler). Boards or jobs that fail are reported in ``errors`` and do not fail the request.
    Anything unexpected is a generic 500; details go to the server log only.
    """
    preferences = load_preferences(preferences_path())
    plans, boards, not_configured = _plans(request, client, lever, ashby)

    if not _run_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A discovery run is already in progress.")
    try:
        if len(plans) == 1 and not not_configured:
            summary = run_discovery(database_path(), preferences, plans[0][1], plans[0][0], dry_run=request.dry_run)
        else:
            summary = run_discovery_sources(
                database_path(), preferences, plans, dry_run=request.dry_run, not_configured=not_configured
            )
    except Exception:
        logger.exception("Discovery run failed")
        raise HTTPException(
            status_code=500,
            detail="Discovery failed unexpectedly. See the server log for details.",
        ) from None
    finally:
        _run_lock.release()

    data = dataclasses.asdict(summary)
    # Messages are shown in the browser: no local paths, secrets or traces, whatever produced them.
    data["errors"] = [sanitize_message(message, limit=500) for message in summary.errors]
    data["warnings"] = [sanitize_message(message, limit=500) for message in summary.warnings]
    return DiscoveryRunResponse(boards=boards, sources=[source.source for source, _ in plans], **data)


@router.get("/health", response_model=DiscoveryHealthResponse)
def discovery_health(storage: SQLiteStorage = Depends(get_storage)) -> DiscoveryHealthResponse:
    """Each source's configuration and what the last real run of it did (a dry run is not recorded). Fetches nothing."""
    config = None
    config_error = None
    path = discovery_path()
    if path.is_file():
        try:
            config = load_discovery_config(path)
        except ConfigurationError:
            config_error = "The discovery configuration could not be read. Check config/discovery.json."
    health = build_health(config, storage.list_discovery_health())
    assert [item.source for item in health] == list(SOURCES)
    return DiscoveryHealthResponse(sources=[dataclasses.asdict(item) for item in health], config_error=config_error)
