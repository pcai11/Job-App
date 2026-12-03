"""Test-suite isolation: no test may touch the real database, private config, or API key.

Application modules call ``load_dotenv()`` at import time, and the project's
``.env`` defines JOB_AGENT_* paths and OPENAI_API_KEY. Without protection, a test
that forgot to override one of them would read or write the real data. So this
module (which pytest imports before any test module or ``src`` module):

1. disables ``load_dotenv`` for the whole test session,
2. points every JOB_AGENT_* variable at a throwaway directory and removes OpenAI
   settings, and
3. makes any attempt to open the real database or private config files fail.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

import dotenv
import pytest

dotenv.load_dotenv = lambda *args, **kwargs: False  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]
REAL_DATABASE = (ROOT / "data" / "jobs.db").resolve()
PRIVATE_CONFIG = {
    (ROOT / "config" / "profile.json").resolve(),
    (ROOT / "config" / "preferences.json").resolve(),
    (ROOT / "config" / "discovery.json").resolve(),
}

_SESSION_DIR = Path(tempfile.mkdtemp(prefix="job-agent-tests-"))
atexit.register(shutil.rmtree, _SESSION_DIR, ignore_errors=True)


def _isolated_environment(directory: Path) -> dict[str, str]:
    return {
        "JOB_AGENT_DATABASE": str(directory / "jobs.db"),
        # Deliberately nonexistent: a test that needs config must provide it.
        "JOB_AGENT_PROFILE": str(directory / "profile.json"),
        "JOB_AGENT_PREFERENCES": str(directory / "preferences.json"),
        "JOB_AGENT_DISCOVERY": str(directory / "discovery.json"),
        "JOB_AGENT_BROWSER_PROFILE": str(directory / "browser-profile"),
        # Deliberately not the real resume folder: a test that needs a resume must create one.
        "JOB_AGENT_DOCUMENT_DIRS": str(directory / "documents"),
    }


os.environ.update(_isolated_environment(_SESSION_DIR))
os.environ.pop("OPENAI_API_KEY", None)
os.environ.pop("OPENAI_MODEL", None)
os.environ.pop("JOB_AGENT_ALLOWED_HOSTS", None)


def _forbid_private_path(path: Path | str, what: str, forbidden: set[Path]) -> None:
    if Path(path).resolve() in forbidden:
        raise AssertionError(f"Test attempted to use the real {what}: {path}")


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name, value in _isolated_environment(tmp_path).items():
        monkeypatch.setenv(name, value)
    for name in ("OPENAI_API_KEY", "OPENAI_MODEL", "JOB_AGENT_ALLOWED_HOSTS"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def forbid_real_data(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.api.routers.config as config_router
    import src.profile as profile
    from src.storage import SQLiteStorage

    original_init = SQLiteStorage.__init__
    original_load = profile._load_model
    original_save = profile.save_model

    def guarded_init(self: SQLiteStorage, database_path: Path | str = "data/jobs.db") -> None:
        _forbid_private_path(database_path, "database", {REAL_DATABASE})
        original_init(self, database_path)

    def guarded_load(path: Path, model_type: type) -> object:
        _forbid_private_path(path, "private config", PRIVATE_CONFIG)
        return original_load(path, model_type)

    def guarded_save(path: Path, model: object) -> None:
        _forbid_private_path(path, "private config", PRIVATE_CONFIG)
        original_save(path, model)  # type: ignore[arg-type]

    monkeypatch.setattr(SQLiteStorage, "__init__", guarded_init)
    monkeypatch.setattr(profile, "_load_model", guarded_load)
    monkeypatch.setattr(profile, "save_model", guarded_save)
    monkeypatch.setattr(config_router, "save_model", guarded_save)


@pytest.fixture(autouse=True)
def forbid_real_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may read the real resume folder (``resume/``) or anything in it."""
    import src.documents as documents

    real_folder = (ROOT / "resume").resolve()
    original_read = documents._read_bytes

    def guarded_read(path: str, limit: int) -> bytes:
        resolved = Path(path).resolve()
        if resolved == real_folder or real_folder in resolved.parents:
            raise AssertionError(f"Test attempted to read the real resume folder: {path}")
        return original_read(path, limit)

    monkeypatch.setattr(documents, "_read_bytes", guarded_read)


@pytest.fixture(autouse=True)
def block_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may make a real HTTP request (e.g. to Greenhouse or OpenAI).

    Only httpx's real network transport is blocked; ``httpx.MockTransport`` and
    FastAPI's ``TestClient`` use other transports and are unaffected.
    """
    import httpx

    def refuse(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Test attempted a real network request: {request.method} {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)


@pytest.fixture(autouse=True)
def block_real_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may start a real browser or use the project's real browser profile."""
    import src.browser.session as browser_session

    def refuse_browser() -> None:
        raise AssertionError("Test attempted to start a real browser (Playwright)")

    original_prepare = browser_session.prepare_profile_dir
    real_profile = (ROOT / "data" / "browser-profile").resolve()

    def guarded_prepare(profile_dir: Path) -> Path:
        _forbid_private_path(profile_dir, "browser profile", {real_profile})
        return original_prepare(profile_dir)

    monkeypatch.setattr(browser_session, "_default_playwright_starter", refuse_browser)
    monkeypatch.setattr(browser_session, "prepare_profile_dir", guarded_prepare)
