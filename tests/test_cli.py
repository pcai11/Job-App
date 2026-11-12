from datetime import datetime, timezone
from pathlib import Path

from typer.testing import CliRunner

from src.main import app
from src.models import (
    MatchResult,
    RecommendationCategory,
)


ROOT = Path(__file__).parents[1]
runner = CliRunner()


def configure_cli(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JOB_AGENT_DATABASE", str(tmp_path / "jobs.db"))
    monkeypatch.setenv(
        "JOB_AGENT_PROFILE", str(ROOT / "config" / "profile.example.json")
    )
    monkeypatch.setenv(
        "JOB_AGENT_PREFERENCES", str(ROOT / "config" / "preferences.example.json")
    )


def add_example_job(monkeypatch, tmp_path: Path) -> int:
    configure_cli(monkeypatch, tmp_path)
    result = runner.invoke(
        app,
        [
            "add-job",
            "--company",
            "Example Co",
            "--title",
            "Software Engineer",
            "--description",
            "Python role description.",
            "--url",
            "example.com/jobs/1",
        ],
    )
    assert result.exit_code == 0, result.output
    return 1


def test_add_list_filter_and_show_job(monkeypatch, tmp_path: Path) -> None:
    job_id = add_example_job(monkeypatch, tmp_path)

    listed = runner.invoke(app, ["jobs"])
    assert listed.exit_code == 0
    assert "Example Co" in listed.output
    assert "DISCOVERED" in listed.output

    filtered = runner.invoke(app, ["jobs", "--status", "DISCOVERED"])
    assert filtered.exit_code == 0
    assert "Software Engineer" in filtered.output

    details = runner.invoke(app, ["show", str(job_id)])
    assert details.exit_code == 0
    assert "Python role description." in details.output


def test_import_job_description_from_file(
    monkeypatch, tmp_path: Path
) -> None:
    configure_cli(monkeypatch, tmp_path)
    description_file = tmp_path / "posting.txt"
    description_file.write_text("File-imported role.", encoding="utf-8")

    result = runner.invoke(
        app,
        [
            "add-job",
            "--company",
            "Example Co",
            "--title",
            "Engineer",
            "--description-file",
            str(description_file),
        ],
    )

    assert result.exit_code == 0, result.output
    details = runner.invoke(app, ["show", "1"])
    assert "File-imported role." in details.output


def test_duplicate_url_has_helpful_cli_error(monkeypatch, tmp_path: Path) -> None:
    add_example_job(monkeypatch, tmp_path)

    result = runner.invoke(
        app,
        [
            "add-job",
            "--company",
            "Other Co",
            "--title",
            "Other role",
            "--description",
            "Another role description.",
            "--url",
            "https://EXAMPLE.com/jobs/1/",
        ],
    )

    assert result.exit_code == 1
    assert "already saved" in result.output


def test_update_status_and_job_fields(monkeypatch, tmp_path: Path) -> None:
    job_id = add_example_job(monkeypatch, tmp_path)

    status_result = runner.invoke(
        app, ["update-status", str(job_id), "APPLIED"]
    )
    assert status_result.exit_code == 0, status_result.output
    assert "Application date:" in status_result.output

    update_result = runner.invoke(
        app,
        ["update-job", str(job_id), "--location", "Remote", "--salary", "$120k+"],
    )
    assert update_result.exit_code == 0, update_result.output
    details = runner.invoke(app, ["show", str(job_id)])
    assert "Remote" in details.output
    assert "$120k+" in details.output


def test_update_status_rejects_non_calendar_date(
    monkeypatch, tmp_path: Path
) -> None:
    job_id = add_example_job(monkeypatch, tmp_path)

    result = runner.invoke(
        app,
        ["update-status", str(job_id), "APPLIED", "--application-date", "2025-W11-1"],
    )

    assert result.exit_code == 1
    assert "YYYY-MM-DD" in result.output


def test_delete_and_missing_job_error(monkeypatch, tmp_path: Path) -> None:
    job_id = add_example_job(monkeypatch, tmp_path)

    deleted = runner.invoke(app, ["delete-job", str(job_id), "--yes"])
    assert deleted.exit_code == 0
    missing = runner.invoke(app, ["show", str(job_id)])
    assert missing.exit_code == 1
    assert f"Job {job_id} was not found" in missing.output


def test_config_validation_command(monkeypatch, tmp_path: Path) -> None:
    configure_cli(monkeypatch, tmp_path)

    result = runner.invoke(app, ["validate-config"])

    assert result.exit_code == 0
    assert "Profile and preferences are valid." in result.output


def test_init_config_creates_only_missing_files(
    monkeypatch, tmp_path: Path
) -> None:
    profile_path = tmp_path / "local" / "profile.json"
    preferences_path = tmp_path / "local" / "preferences.json"
    preferences_path.parent.mkdir(parents=True)
    preferences_path.write_text('{"job_titles": ["Existing"]}', encoding="utf-8")
    monkeypatch.setenv("JOB_AGENT_PROFILE", str(profile_path))
    monkeypatch.setenv("JOB_AGENT_PREFERENCES", str(preferences_path))
    monkeypatch.chdir(ROOT)

    result = runner.invoke(app, ["init-config"])

    assert result.exit_code == 0, result.output
    assert profile_path.is_file()
    assert "Existing" in preferences_path.read_text(encoding="utf-8")
    assert "Already exists; left unchanged" in result.output


def test_score_command_persists_mocked_match_result(
    monkeypatch, tmp_path: Path
) -> None:
    job_id = add_example_job(monkeypatch, tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    now = datetime.now(timezone.utc).isoformat()
    match = MatchResult(
        job_id=job_id,
        compatibility_score=8.5,
        recommendation=RecommendationCategory.STRONG_MATCH,
        matching_skills=["Python"],
        relevant_experience=["Built a Python service."],
        strengths=["Relevant backend work."],
        qualifications=[],
        missing_qualifications=[],
        potential_concerns=[],
        evidence=["Profile: Python service."],
        scoring_explanation="Strong evidence across required skills.",
        model="mock",
        scored_at=now,
    )

    class FakeMatcher:
        def __init__(self, _client, model: str) -> None:
            assert _client is not None
            self.model = model

        def score(self, _job, _profile, _preferences) -> MatchResult:
            assert _job.id == job_id
            assert _profile is not None
            assert _preferences is not None
            return match

    monkeypatch.setattr("src.main.OpenAIJobMatcher", FakeMatcher)

    result = runner.invoke(app, ["score", str(job_id)])

    assert result.exit_code == 0, result.output
    assert "8.5/10" in result.output
    details = runner.invoke(app, ["show", str(job_id)])
    assert details.exit_code == 0
    assert "Latest match" in details.output
    assert "Python" in details.output


def test_score_without_key_explains_setup(monkeypatch, tmp_path: Path) -> None:
    job_id = add_example_job(monkeypatch, tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    result = runner.invoke(app, ["score", str(job_id)])

    assert result.exit_code == 1
    assert "Set OPENAI_API_KEY" in result.output
