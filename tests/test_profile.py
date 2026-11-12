import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.models import JobPreferences
from src.profile import ConfigurationError, load_preferences, load_profile


ROOT = Path(__file__).parents[1]


def test_blank_candidate_profile_is_valid() -> None:
    profile = load_profile(ROOT / "config" / "profile.example.json")

    assert profile.personal.full_name is None
    assert profile.technical_skills == []
    assert profile.employment == []


def test_preferences_load_with_configurable_scoring() -> None:
    preferences = load_preferences(ROOT / "config" / "preferences.example.json")

    assert preferences.scoring.required_qualifications_weight == 0.4
    assert preferences.work_arrangements == []


def test_preferences_reject_weights_that_do_not_sum_to_one() -> None:
    with pytest.raises(ValidationError, match="weights must sum to 1.0"):
        JobPreferences.model_validate(
            {"scoring": {"required_qualifications_weight": 0.9}}
        )


def test_invalid_profile_json_reports_configuration_error(tmp_path: Path) -> None:
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(json.dumps({"unexpected": "field"}), encoding="utf-8")

    with pytest.raises(ConfigurationError, match="Invalid configuration"):
        load_profile(profile_path)


def test_missing_profile_reports_configuration_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="Cannot read configuration"):
        load_profile(tmp_path / "missing.json")
