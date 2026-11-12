"""Automated job discovery endpoint."""

from __future__ import annotations

import dataclasses
import logging
import threading

from fastapi import APIRouter, Depends, HTTPException

from src.api.deps import (
    database_path,
    discovery_path,
    get_greenhouse_client,
    preferences_path,
)
from src.api.schemas import DiscoveryRunRequest, DiscoveryRunResponse
from src.discovery.greenhouse import GreenhouseClient
from src.discovery.runner import resolve_boards, run_discovery
from src.profile import load_preferences

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/discovery", tags=["discovery"])

# A run can take a while (it paces its requests); refuse a second one rather than
# let a double click make duplicate work against Greenhouse.
_run_lock = threading.Lock()


@router.post("/run", response_model=DiscoveryRunResponse)
def run_discovery_endpoint(
    request: DiscoveryRunRequest = DiscoveryRunRequest(),
    client: GreenhouseClient = Depends(get_greenhouse_client),
) -> DiscoveryRunResponse:
    """Find jobs on Greenhouse boards. A dry run (the default) saves nothing.

    Missing or invalid configuration is a 422 (via the app's ConfigurationError
    handler). Boards or jobs that fail are reported in ``errors`` and do not fail the
    request. Anything unexpected is a generic 500; details go to the server log only.
    """
    preferences = load_preferences(preferences_path())
    boards, _ = resolve_boards(request.board, discovery_path())

    if not _run_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A discovery run is already in progress.")
    try:
        summary = run_discovery(
            database_path(), preferences, boards, client, dry_run=request.dry_run
        )
    except Exception:
        logger.exception("Discovery run failed")
        raise HTTPException(
            status_code=500,
            detail="Discovery failed unexpectedly. See the server log for details.",
        ) from None
    finally:
        _run_lock.release()

    return DiscoveryRunResponse(boards=boards, **dataclasses.asdict(summary))
