"""Profils TRACE-I exposés à l'interface (sans importer torch/compressai)."""

from __future__ import annotations

from pnakotus.i18n import translated

# UI standard : 3 profils ↔ 3 étoiles (aggressive = débloqué séparément)
TRACE_I_PROFILES: list[tuple[str, str, str]] = [
    ("standard", "Qualité", "Bon équilibre — proxy modéré, recommandé pour images importantes"),
    ("balanced", "Équilibré", "Compression modérée — qualité encore très acceptable"),
    ("compact", "Compact", "Compression forte — encore potable (1★)"),
]

AGGRESSIVE_PROFILE_KEY = "aggressive"
AGGRESSIVE_PROFILE: tuple[str, str, str] = (
    AGGRESSIVE_PROFILE_KEY,
    "Agressif",
    "Compression maximale — perte notable (dossier encoded/aggressive/)",
)

HIGH_FIDELITY_PROFILE_KEY = "high_fidelity"
HIGH_FIDELITY_PROFILE: tuple[str, str, str] = (
    HIGH_FIDELITY_PROFILE_KEY,
    "Haute fidélité",
    "Qualité maximale — proxy quasi master (dossier 3star high_fidelity/)",
)

# LOW (TRACE-I seulement) : fond très réduit, visages et mains gardés
LOW_PROFILE_KEY = "low"

DEFAULT_PROFILE = "standard"
PER_FILE_PROFILE = "per_file"
PER_FILE_LABEL = "—"

PROFILE_KEYS: list[str] = [p[0] for p in TRACE_I_PROFILES]
PROFILE_LABELS: dict[str, str] = {k: label for k, label, _ in TRACE_I_PROFILES}
PROFILE_LABELS[AGGRESSIVE_PROFILE_KEY] = AGGRESSIVE_PROFILE[1]
PROFILE_LABELS[HIGH_FIDELITY_PROFILE_KEY] = HIGH_FIDELITY_PROFILE[1]
PROFILE_LABELS[LOW_PROFILE_KEY] = "Low"
PROFILE_DESCRIPTIONS: dict[str, str] = {k: desc for k, _, desc in TRACE_I_PROFILES}
PROFILE_DESCRIPTIONS[AGGRESSIVE_PROFILE_KEY] = AGGRESSIVE_PROFILE[2]
PROFILE_DESCRIPTIONS[HIGH_FIDELITY_PROFILE_KEY] = HIGH_FIDELITY_PROFILE[2]

_LEGACY_LABELS: dict[str, str] = {
    "auto": "Auto (legacy)",
    "quality": "Qualité",
}


def visible_profile_keys(
    aggressive_unlocked: bool = False,
    high_fidelity_unlocked: bool = False,
) -> list[str]:
    keys = list(PROFILE_KEYS)
    if high_fidelity_unlocked:
        keys.insert(0, HIGH_FIDELITY_PROFILE_KEY)
    if aggressive_unlocked:
        keys.append(AGGRESSIVE_PROFILE_KEY)
    return keys


def visible_folder_profile_keys(
    aggressive_unlocked: bool = False,
    high_fidelity_unlocked: bool = False,
) -> list[str]:
    return [
        *visible_profile_keys(aggressive_unlocked, high_fidelity_unlocked),
        PER_FILE_PROFILE,
    ]


def is_aggressive_unlocked() -> bool:
    from pnakotus.config import load_config

    return bool(load_config().get("aggressive_unlocked", False))


def is_high_fidelity_unlocked() -> bool:
    from pnakotus.config import load_config

    return bool(load_config().get("high_fidelity_unlocked", False))


def ui_profile_key(key: str | None) -> str:
    """Clé affichée dans le menu simplifié."""
    key = normalize_profile(key)
    if key in PROFILE_LABELS:
        return key
    if key in ("quality", "auto"):
        return "standard"
    return DEFAULT_PROFILE


def normalize_profile(key: str | None) -> str:
    """Ramène une clé queue vers un profil UI ou codec valide."""
    if not key:
        return DEFAULT_PROFILE
    if key == PER_FILE_PROFILE:
        return PER_FILE_PROFILE
    if key == "quality":
        return "standard"
    if key == "auto":
        return "standard"
    if key in PROFILE_LABELS:
        return key
    if key in _LEGACY_LABELS:
        return key
    return DEFAULT_PROFILE


@translated
def profile_label(key: str) -> str:
    key = normalize_profile(key)
    if key == PER_FILE_PROFILE:
        return PER_FILE_LABEL
    if key in PROFILE_LABELS:
        return PROFILE_LABELS[key]
    return _LEGACY_LABELS.get(key, key)


@translated
def folder_profile_description(key: str) -> str:
    if key == PER_FILE_PROFILE:
        return "Aucune qualité imposée — réglage fichier par fichier dans le dossier"
    return profile_description(key)


@translated
def profile_description(key: str) -> str:
    key = normalize_profile(key)
    if key in PROFILE_DESCRIPTIONS:
        return PROFILE_DESCRIPTIONS[key]
    if key in _LEGACY_LABELS:
        return f"Profil codec « {key} » (réglage avancé, hors menu simplifié)"
    return ""


def ratio_hint(key: str) -> str:
    ratios = {
        "high_fidelity": "1.2×",
        "standard": "1.5×",
        "quality": "1.5×",
        "auto": "1.5×",
        "balanced": "1.8×",
        "compact": "2.0×",
        "aggressive": "2.5×",
    }
    key = normalize_profile(key)
    return ratios.get(key, "")
