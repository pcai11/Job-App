"""Dependencies resolved per request so tests and environments can override them."""

from __future__ import annotations

import os
from collections.abc import Generator
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from fastapi import Depends
from openai import OpenAI

from src.discovery.greenhouse import GreenhouseClient
from src.job_service import JobService
from src.matcher import OpenAIJobMatcher
from src.models import CandidateProfile, JobPreferences, JobRecord, MatchResult
from src.storage import SQLiteStorage


class JobMatcher(Protocol):
    def score(
        self,
        job: JobRecord,
        profile: CandidateProfile,
        preferences: JobPreferences,
    ) -> MatchResult: ...


class MissingAPIKeyError(Exception):
    """Raised when scoring is requested without an OpenAI API key."""


def _path(variable: str, default: str) -> Path:
    return Path(os.environ.get(variable, default))


def profile_path() -> Path:
    return _path("JOB_AGENT_PROFILE", "config/profile.json")


def preferences_path() -> Path:
    return _path("JOB_AGENT_PREFERENCES", "config/preferences.json")


def discovery_path() -> Path:
    return _path("JOB_AGENT_DISCOVERY", "config/discovery.json")


def database_path() -> Path:
    return _path("JOB_AGENT_DATABASE", "data/jobs.db")


@lru_cache(maxsize=8)
def _storage_for(database_path: Path) -> SQLiteStorage:
    """Create (and initialize the schema of) one storage object per database.

    SQLiteStorage opens a short-lived connection per operation, so a shared
    instance is safe across request threads. The path is resolved by the caller
    so relative paths and a changed working directory map to distinct entries.
    """
    return SQLiteStorage(database_path)


def get_storage() -> SQLiteStorage:
    return _storage_for(_path("JOB_AGENT_DATABASE", "data/jobs.db").resolve())


def get_job_service(storage: SQLiteStorage = Depends(get_storage)) -> JobService:
    return JobService(storage)


def get_matcher() -> Generator[JobMatcher, None, None]:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise MissingAPIKeyError(
            "Set OPENAI_API_KEY in .env or the environment before scoring."
        )
    client = OpenAI(api_key=api_key)
    try:
        yield OpenAIJobMatcher(client, os.environ.get("OPENAI_MODEL", "gpt-4o-mini"))
    finally:
        client.close()


def get_greenhouse_client() -> Generator[GreenhouseClient, None, None]:
    """A Greenhouse client per request; tests override this with a fake transport."""
    with GreenhouseClient() as client:
        yield client
