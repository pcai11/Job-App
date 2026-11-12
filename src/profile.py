"""Load candidate profile and job preferences from local JSON files."""

from pathlib import Path
import os
import shutil
from typing import TypeVar

from pydantic import ValidationError
from pydantic import BaseModel

from src.models import CandidateProfile, DiscoveryConfig, JobPreferences


ModelT = TypeVar("ModelT", bound=BaseModel)


class ConfigurationError(Exception):
    """Raised when a local configuration file cannot be loaded or validated."""


def _load_model(path: Path, model_type: type[ModelT]) -> ModelT:
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigurationError(f"Cannot read configuration file '{path}': {exc}") from exc

    try:
        return model_type.model_validate_json(content)
    except ValidationError as exc:
        raise ConfigurationError(f"Invalid configuration in '{path}': {exc}") from exc


def load_profile(path: Path = Path("config/profile.json")) -> CandidateProfile:
    return _load_model(path, CandidateProfile)


def load_preferences(path: Path = Path("config/preferences.json")) -> JobPreferences:
    return _load_model(path, JobPreferences)


def load_discovery_config(path: Path = Path("config/discovery.json")) -> DiscoveryConfig:
    return _load_model(path, DiscoveryConfig)


def save_model(path: Path, model: BaseModel) -> None:
    """Atomically write a validated model, keeping the previous file as .bak."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            shutil.copyfile(path, path.with_suffix(path.suffix + ".bak"))
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(model.model_dump_json(indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    except OSError as exc:
        raise ConfigurationError(f"Cannot write configuration file '{path}': {exc}") from exc
