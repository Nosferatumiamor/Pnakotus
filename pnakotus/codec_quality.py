"""Qualité / étoiles selon le codec — profils UI → paramètres d'encodage."""

from __future__ import annotations

from pnakotus.i18n import translated

from pnakotus.compression_profiles import (
    AGGRESSIVE_PROFILE_KEY,
    HIGH_FIDELITY_PROFILE_KEY,
    PER_FILE_PROFILE,
    normalize_profile,
    profile_label,
    visible_profile_keys,
)

QUALITY_CODECS: frozenset[str] = frozenset(
    {"TRACE-I", "TRACE-A", "TRACE-B", "TRACE-C", "TRACE-D", "TRACE-E", "TRACE-V"}   # TRACE-T : xz, sans réglage
)

# MOSS-Audio-Tokenizer-Nano kbps (TRACE-A, audio TRACE-V) — 0,125 kbps par dictionnaire, 2 kbps max
_AUDIO_BW: dict[str, float] = {
    "aggressive": 1.0,
    "compact": 1.0,
    "balanced": 1.5,
    "standard": 1.5,
    "quality": 1.5,
    "auto": 1.5,
    "high_fidelity": 2.0,
}

_AUDIO_LABELS: dict[str, str] = {
    "aggressive": "Ultra-compact (1 kbps)",
    "compact": "Compact (1 kbps)",
    "balanced": "Équilibré (1.5 kbps)",
    "standard": "Qualité (1.5 kbps)",
    "high_fidelity": "Max (2 kbps)",
}

_TRACE_D_LABELS: dict[str, str] = {
    "standard": "Recherche",
    "balanced": "Recherche",
    "compact": "Archive",
    "aggressive": "Archive max",
    "high_fidelity": "Recherche couleur",
}

# TRACE-B : en dessous d'« Équilibré », les illustrations au trait tournent à la bouillie
_TRACE_B_LABELS: dict[str, str] = {
    "high_fidelity": "Archive (max)",
    "standard": "HD",
    "balanced": "Équilibré",
}
_TRACE_B_HINTS: dict[str, str] = {
    "high_fidelity": "illustrations au plus près",
    "standard": "quasi identique",
    "balanced": "illustrations un peu adoucies",
}

_TRACE_E_FAST = "standard"
_TRACE_E_NEURAL = "compact"

# Calibrage Lovecraft (EPUB ~330 KB texte markup, encode Neural ~7 min, decode ~7 min)
_NACRITH_MIN_PER_100KB = 1.75  # minutes (encode seul)


TRACE_E_NEURAL_WARNING = (
    "Warning: Neural + arithmetic coding is slow. "
    "Use it wisely — it may consume a lot of time and energy. "
    "Rough guide: about 1–2 min per 100 KB of text to compress "
    "(~7 min for ~400 KB; decode takes about as long)."
)


def trace_e_neural_minutes_estimate(text_bytes: int, *, round_up: bool = True) -> float:
    """Estimation encode Neural (minutes) à partir du volume texte/markup."""
    if text_bytes <= 0:
        return 0.0
    kb = text_bytes / 1024
    minutes = (kb / 100.0) * _NACRITH_MIN_PER_100KB
    if round_up:
        return max(1.0, round(minutes + 0.49))
    return minutes


def trace_e_neural_time_hint(text_bytes: int) -> str:
    if text_bytes < 100 * 1024:
        return "Neural : court texte (<100 KB), souvent sous 2 min."
    est = trace_e_neural_minutes_estimate(text_bytes)
    kb = text_bytes // 1024
    return f"Neural : ~{est:.0f} min estimées pour ~{kb} KB de texte (×2 avec decode)."


def codec_supports_quality(codec: str | None) -> bool:
    return bool(codec and codec in QUALITY_CODECS)


def visible_profile_keys_for_codec(
    codec: str | None,
    *,
    aggressive_unlocked: bool = False,
    high_fidelity_unlocked: bool = False,
) -> list[str]:
    """Clés cyclables dans la colonne Quality pour un codec donné."""
    if not codec_supports_quality(codec):
        return []
    if codec == "TRACE-I":
        return ["low"] + visible_profile_keys(aggressive_unlocked, high_fidelity_unlocked)
    if codec == "TRACE-B":
        return ([HIGH_FIDELITY_PROFILE_KEY] if high_fidelity_unlocked else []) + ["standard", "balanced"]
    if codec == "TRACE-C":
        return visible_profile_keys(aggressive_unlocked, high_fidelity_unlocked)
    if codec == "TRACE-E":
        return [_TRACE_E_FAST]
    keys = ["standard", "balanced", "compact"]
    if codec in ("TRACE-A", "TRACE-V") and high_fidelity_unlocked:
        keys.insert(0, HIGH_FIDELITY_PROFILE_KEY)
    if codec in ("TRACE-A", "TRACE-V") and aggressive_unlocked:
        keys.append(AGGRESSIVE_PROFILE_KEY)
    if codec == "TRACE-D" and high_fidelity_unlocked:
        keys[0:0] = [HIGH_FIDELITY_PROFILE_KEY]
    return keys


@translated
def ui_profile_label(codec: str | None, profile_key: str) -> str:
    key = normalize_profile(profile_key)
    if key == PER_FILE_PROFILE:
        return "fichier par fichier"
    if codec in ("TRACE-A", "TRACE-V"):
        if codec == "TRACE-V":
            base = _AUDIO_LABELS.get(key, profile_label(key))
            return f"Audio · {base}"
        return _AUDIO_LABELS.get(key, profile_label(key))
    if codec == "TRACE-D":
        return _TRACE_D_LABELS.get(key, profile_label(key))
    if codec == "TRACE-B":
        return _TRACE_B_LABELS.get(key, profile_label(key))
    if codec in ("TRACE-E", "TRACE-T"):
        if key == _TRACE_E_FAST:
            return "Fast (XZ)"
    return profile_label(key)


@translated
def quality_ratio_hint(codec: str | None, profile_key: str) -> str:
    from pnakotus.compression_profiles import ratio_hint

    key = normalize_profile(profile_key)
    if codec in ("TRACE-A", "TRACE-V"):
        bw = audio_bandwidth(key)
        return f"{bw:g} kbps"
    if codec == "TRACE-D":
        if key in ("compact", "aggressive"):
            return "archive"
        if key == HIGH_FIDELITY_PROFILE_KEY:
            return "recherche + couleur"
        return "recherche"
    if codec in ("TRACE-E", "TRACE-T"):
        return "xz rapide" if key == _TRACE_E_FAST else "LLM + GPU"
    if codec == "TRACE-B":
        return _TRACE_B_HINTS.get(key, ratio_hint(key))
    if codec == "TRACE-V":
        return "proxy fixe"
    return ratio_hint(key)


@translated
def quality_detail_hint(codec: str | None) -> str:
    if codec == "TRACE-V":
        return "Vidéo : proxy AV1 fixe (÷3, CRF 38) — les ★ règlent l'audio seulement"
    if codec == "TRACE-A":
        return "Débit audio MOSS Nano selon le profil"
    if codec == "TRACE-B":
        return "Illustrations : Archive (max) · HD (défaut) · Équilibré (plus léger)"
    if codec == "TRACE-C":
        return "Haute fidélité (1.2×) recommandée pour BD — texte externalisé via tipex"
    if codec == "TRACE-T":
        return "Sans perte · xz"
    if codec == "TRACE-E":
        return "Texte xz d'un seul bloc · images TRACE-I"
    if codec == "TRACE-D":
        return "1★ archive · 3★ recherche (couleur si Haute fidélité débloquée)"
    return "Proxy TRACE-I selon le profil"


def audio_bandwidth(profile_key: str) -> float:
    key = normalize_profile(profile_key)
    return _AUDIO_BW.get(key, 1.5)


def trace_i_mode(profile_key: str) -> str:
    """Profil passé à TRACE-I / --img-mode TRACE-B."""
    return normalize_profile(profile_key)


def trace_e_uses_neural(profile_key: str) -> bool:
    return False          # Nacrith retiré de Pnakotus (gain trop faible pour le temps de calcul)


def is_trace_e_quality_codec(codec: str | None) -> bool:
    return codec == "TRACE-E"


def trace_e_default_profile() -> str:
    return _TRACE_E_FAST


def trace_e_neural_warning() -> str:
    return TRACE_E_NEURAL_WARNING


@translated
def trace_e_quality_hint(profile_key: str) -> str:
    base = quality_detail_hint("TRACE-E")
    if trace_e_uses_neural(profile_key):
        return f"{TRACE_E_NEURAL_WARNING}\n\n{base}"
    return base


def trace_d_uses_archive(profile_key: str) -> bool:
    key = normalize_profile(profile_key)
    return key in ("compact", "aggressive")


def trace_d_keep_color(profile_key: str) -> bool:
    return normalize_profile(profile_key) == HIGH_FIDELITY_PROFILE_KEY


def append_encode_cli_args(cmd: list[str], codec: str, profile_key: str) -> list[str]:
    """Ajoute les options qualité à une commande d'encodage déjà construite."""
    profile = normalize_profile(profile_key)
    out = list(cmd)
    if codec == "TRACE-I":
        if "--mode" not in out:
            out.extend(["--mode", trace_i_mode(profile)])
    elif codec == "TRACE-A":
        out.extend(["--bandwidth", str(audio_bandwidth(profile))])
    elif codec == "TRACE-V":
        out.extend(["--audio-bw", str(audio_bandwidth(profile))])
    elif codec == "TRACE-B":
        out.extend(["--img-mode", profile if profile in _TRACE_B_LABELS else "balanced"])
    elif codec == "TRACE-C":
        if "--mode" not in out:
            out.extend(["--mode", trace_i_mode(profile)])
    elif codec == "TRACE-E":
        if profile != _TRACE_E_FAST:
            profile = _TRACE_E_FAST
        out.extend(["--img-mode", "standard"])
    elif codec == "TRACE-D":
        if trace_d_keep_color(profile):
            out.append("--color")
        if trace_d_uses_archive(profile):
            out.append("--archive")
    return out
