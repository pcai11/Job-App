"""Dependencies resolved per request so tests and environments can override them."""

from __future__ import annotations

import os
import threading
from collections.abc import Generator
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from fastapi import Depends
from openai import OpenAI

from src.answer_generation import OpenAIAnswerGenerator
from src.application_answers import GeneratedAnswer
from src.browser.inspection import FormField
from src.browser.manager import BrowserManager
from src.discovery.ashby import AshbyClient
from src.discovery.greenhouse import GreenhouseClient
from src.discovery.lever import LeverClient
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


class AnswerGeneratorProtocol(Protocol):
    def generate(
        self, field: FormField, job: JobRecord, profile: CandidateProfile
    ) -> GeneratedAnswer: ...


def _path(variable: str, default: str) -> Path:
    return Path(os.environ.get(variable, default))


def profile_path() -> Path:
    return _path("JOB_AGENT_PROFILE", "config/profile.json")


def preferences_path() -> Path:
    return _path("JOB_AGENT_PREFERENCES", "config/preferences.json")


def discovery_path() -> Path:
    return _path("JOB_AGENT_DISCOVERY", "config/discovery.json")


def allowed_document_dirs() -> list[Path]:
    """The folders a resume may be uploaded from (``JOB_AGENT_DOCUMENT_DIRS``, separated like PATH)."""
    configured = os.environ.get("JOB_AGENT_DOCUMENT_DIRS", "resume")
    return [Path(part) for part in configured.split(os.pathsep) if part.strip()]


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


def get_answer_generator() -> Generator[AnswerGeneratorProtocol, None, None]:
    """The optional AI answer writer; tests override this with a fake. Needs OPENAI_API_KEY."""
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise MissingAPIKeyError(
            "Set OPENAI_API_KEY in .env or the environment before asking for AI suggestions."
        )
    client = OpenAI(api_key=api_key)
    try:
        yield OpenAIAnswerGenerator(client, os.environ.get("OPENAI_MODEL", "gpt-4o-mini"))
    finally:
        client.close()


def get_greenhouse_client() -> Generator[GreenhouseClient, None, None]:
    """A Greenhouse client per request; tests override this with a fake transport."""
    with GreenhouseClient() as client:
        yield client


def get_ashby_client() -> Generator[AshbyClient, None, None]:
    """An Ashby client per request; tests override this with a fake transport."""
    with AshbyClient() as client:
        yield client


def get_lever_client() -> Generator[LeverClient, None, None]:
    """A Lever client per request; tests override this with a fake transport."""
    with LeverClient() as client:
        yield client


_browser_manager: BrowserManager | None = None
_browser_manager_lock = threading.Lock()


def get_browser_manager() -> BrowserManager:
    """The process-wide browser manager. Created lazily: no browser starts until it is used."""
    global _browser_manager
    with _browser_manager_lock:
        if _browser_manager is None:
            _browser_manager = BrowserManager()
        return _browser_manager


def shutdown_browser_manager() -> None:
    """Close the managed browser, if one was ever started (called when the API stops)."""
    global _browser_manager
    with _browser_manager_lock:
        manager, _browser_manager = _browser_manager, None
    if manager is not None:
        manager.close()
