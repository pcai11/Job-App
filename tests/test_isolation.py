"""Guards proving the test suite cannot reach real data, config, or API keys."""

import os
from pathlib import Path

import pytest

import src.main  # noqa: F401  (import runs its load_dotenv() call)
from src.api.__main__ import _is_loopback, main
from src.profile import load_profile
from src.storage import SQLiteStorage

ROOT = Path(__file__).resolve().parents[1]


def test_environment_does_not_point_at_real_data() -> None:
    database = Path(os.environ["JOB_AGENT_DATABASE"]).resolve()
    assert ROOT not in database.parents
    for name in ("JOB_AGENT_PROFILE", "JOB_AGENT_PREFERENCES"):
        assert ROOT not in Path(os.environ[name]).resolve().parents


def test_dotenv_secrets_are_not_loaded() -> None:
    assert "OPENAI_API_KEY" not in os.environ
    assert "OPENAI_MODEL" not in os.environ


def test_real_database_and_private_config_are_blocked() -> None:
    with pytest.raises(AssertionError, match="real database"):
        SQLiteStorage(ROOT / "data" / "jobs.db")
    with pytest.raises(AssertionError, match="private config"):
        load_profile(ROOT / "config" / "profile.json")


def test_api_binds_to_loopback_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "src.api.__main__.uvicorn.run", lambda *args, **kwargs: calls.append(kwargs)
    )

    main([])

    assert calls == [{"host": "127.0.0.1", "port": 8000, "reload": False}]


def test_non_loopback_bind_warns(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("src.api.__main__.uvicorn.run", lambda *a, **k: None)

    main(["--host", "0.0.0.0"])

    assert "no authentication" in capsys.readouterr().err
    assert _is_loopback("localhost") and _is_loopback("::1") and _is_loopback("127.0.0.2")
    assert not _is_loopback("0.0.0.0") and not _is_loopback("192.168.1.5")


def test_real_network_requests_are_blocked() -> None:
    import httpx

    with pytest.raises(AssertionError, match="real network request"):
        httpx.Client().get("https://boards-api.greenhouse.io/v1/boards/example/jobs")
