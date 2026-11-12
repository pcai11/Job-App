"""Candidate profile and job preference endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException

from src.api.deps import preferences_path, profile_path
from src.models import CandidateProfile, JobPreferences
from src.profile import load_preferences, load_profile, save_model

router = APIRouter(prefix="/api", tags=["configuration"])


def _require_file(path: Path, label: str) -> None:
    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"{label} file not found. Run `python -m src.main init-config`.",
        )


@router.get("/profile", response_model=CandidateProfile)
def get_profile() -> CandidateProfile:
    _require_file(profile_path(), "Profile")
    return load_profile(profile_path())


@router.put("/profile", response_model=CandidateProfile)
def put_profile(profile: CandidateProfile) -> CandidateProfile:
    save_model(profile_path(), profile)
    return load_profile(profile_path())


@router.get("/preferences", response_model=JobPreferences)
def get_preferences() -> JobPreferences:
    _require_file(preferences_path(), "Preferences")
    return load_preferences(preferences_path())


@router.put("/preferences", response_model=JobPreferences)
def put_preferences(preferences: JobPreferences) -> JobPreferences:
    save_model(preferences_path(), preferences)
    return load_preferences(preferences_path())
