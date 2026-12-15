"""Notes étoiles (1–3) — classement des sorties encodées + lien qualité TRACE-I."""

from __future__ import annotations

import re
from pathlib import Path

DEFAULT_STAR_RATING = 2

# Anciens noms (encore reconnus au decode)
LEGACY_STAR_TIER_DIRS: dict[int, str] = {
    1: "1 star UNIMPORTANT",
    2: "2 star MODERATE",
    3: "3 stars GOOD",
}

AGGRESSIVE_DIR_NAME = "aggressive"
VIDEO_DIR_NAME = "video"

_TIER_DIR_RE = re.compile(r"^([1-3])star(?:[\s_-]+(.+))?$", re.I)

# 3★ Qualité · 2★ Équilibré · 1★ Compact
PROFILE_FOR_STAR: dict[int, str] = {
    3: "standard",
    2: "balanced",
    1: "compact",
}

STAR_FOR_PROFILE: dict[str, int] = {
    "standard": 3,
    "balanced": 2,
    "compact": 1,
    "quality": 3,
    "auto": 3,
    "high_fidelity": 3,
}


def normalize_star_rating(value: object) -> int:
    try:
        n = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_STAR_RATING
    return max(1, min(3, n))


def star_tier_name(stars: int, profile: str | None = None) -> str:
    """Nom du dossier encoded, ex. ``3star standard``."""
    stars = normalize_star_rating(stars)
    pk = profile or profile_for_star_rating(stars)
    return f"{stars}star {pk}"


def parse_tier_dir_name(name: str) -> tuple[int, str] | None:
    """Parse un segment de chemin tier (nouveau ou legacy)."""
    from pnakotus.compression_profiles import normalize_profile

    raw = name.strip()
    lowered = raw.lower()
    for stars, legacy in LEGACY_STAR_TIER_DIRS.items():
        if lowered == legacy.lower():
            return stars, profile_for_star_rating(stars)

    m = _TIER_DIR_RE.match(raw)
    if not m:
        return None
    stars = normalize_star_rating(m.group(1))
    tail = (m.group(2) or "").strip().lower()
    if tail:
        profile = normalize_profile(tail.replace("-", "_").replace(" ", "_"))
    else:
        profile = profile_for_star_rating(stars)
    return stars, profile


def encode_tier_dir(stars: int, profile: str | None = None) -> Path:
    from pnakotus.paths import ENCODED, ensure_runtime_dirs

    ensure_runtime_dirs()
    path = ENCODED / star_tier_name(stars, profile)
    path.mkdir(parents=True, exist_ok=True)
    return path


def encode_aggressive_dir() -> Path:
    from pnakotus.paths import ENCODED, ensure_runtime_dirs

    ensure_runtime_dirs()
    path = ENCODED / AGGRESSIVE_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def encode_video_dir() -> Path:
    from pnakotus.paths import ENCODED, ensure_runtime_dirs
    from pnakotus.queue import MODE_ENCODE, get_active_job

    ensure_runtime_dirs()
    job = get_active_job(MODE_ENCODE)
    if job and job.get("batch_dir"):
        path = Path(str(job["batch_dir"]))
        path.mkdir(parents=True, exist_ok=True)
        return path
    return ENCODED


def encode_output_dir(file_row: dict, all_files: list[dict], profile: str) -> Path:
    """Dossier de sortie : un dossier par session d'encodage (onglet ENCODED), sans sous-dossiers."""
    from pnakotus.paths import ENCODED, ensure_runtime_dirs
    from pnakotus.queue import MODE_ENCODE, get_active_job

    job = get_active_job(MODE_ENCODE)
    if job and job.get("batch_dir"):
        path = Path(str(job["batch_dir"]))
        path.mkdir(parents=True, exist_ok=True)
        return path
    ensure_runtime_dirs()
    return ENCODED


def effective_star_rating(file_row: dict, all_files: list[dict]) -> int:
    if file_row.get("state") == "done":
        if file_row.get("star_rating") is not None:
            return normalize_star_rating(file_row["star_rating"])
        derived = star_for_profile(file_row.get("compression_profile"))
        if derived is not None:
            return derived
    pid = file_row.get("parent_id")
    if pid is not None:
        parent = next((f for f in all_files if f.get("id") == pid), None)
        if parent and parent.get("entry_kind") == "folder":
            from pnakotus.compression_profiles import (
                DEFAULT_PROFILE,
                PER_FILE_PROFILE,
                normalize_profile,
            )

            fp = normalize_profile(parent.get("compression_profile", DEFAULT_PROFILE))
            if fp != PER_FILE_PROFILE:
                return normalize_star_rating(parent.get("star_rating", DEFAULT_STAR_RATING))
    return normalize_star_rating(file_row.get("star_rating", DEFAULT_STAR_RATING))


def profile_for_star_rating(stars: int) -> str:
    return PROFILE_FOR_STAR.get(normalize_star_rating(stars), "standard")


def star_for_profile(profile_key: str | None) -> int | None:
    if not profile_key:
        return None
    from pnakotus.compression_profiles import (
        AGGRESSIVE_PROFILE_KEY,
        PER_FILE_PROFILE,
        normalize_profile,
    )

    key = normalize_profile(profile_key)
    if key in (PER_FILE_PROFILE, AGGRESSIVE_PROFILE_KEY):
        return None
    return STAR_FOR_PROFILE.get(key)
