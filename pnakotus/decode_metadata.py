"""Métadonnées decode : étoiles / qualité déduites du chemin ou de l'en-tête .pnak."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any

from pnakotus.compression_profiles import AGGRESSIVE_PROFILE_KEY, DEFAULT_PROFILE
from pnakotus.star_rating import (
    AGGRESSIVE_DIR_NAME,
    parse_tier_dir_name,
    profile_for_star_rating,
    star_for_profile,
)

PNKI_MAGIC = b"PNKI"

# Qualité MS-ILLM → profil (aligné sur codecs/trace_i/trace_i.py QUALITY_TO_PROFILE)
_QUALITY_PROFILES: dict[int, str] = {1: "aggressive", 2: "standard", 3: "high_fidelity"}


def _pnak_header_offset(data: bytes) -> int | None:
    """Offset après le bloc strings CompressAI, ou None si en-tête invalide."""
    if len(data) < 12 or data[:4] != PNKI_MAGIC:
        return None
    off = 5  # magic + version
    mn_len = data[off]
    off += 1 + mn_len + 1  # model name + quality byte
    if off + 13 > len(data):
        return None
    off += 12  # orig/proxy + shape
    n_groups = data[off]
    off += 1
    for _ in range(n_groups):
        if off >= len(data):
            return None
        n_items = data[off]
        off += 1
        for _ in range(n_items):
            if off + 4 > len(data):
                return None
            (length,) = struct.unpack_from("<I", data, off)
            off += 4 + length
    return off


def read_pnak_proxy_sizes(path: Path) -> tuple[int, int, int, int] | None:
    """Lit orig/proxy sans charger torch — en-tête binaire .pnak uniquement."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    off = 5  # magic + version
    if len(data) < 12 or data[:4] != PNKI_MAGIC:
        return None
    mn_len = data[off]
    off += 1 + mn_len + 1  # model name + quality byte
    if off + 12 > len(data):
        return None
    orig_w, orig_h, proxy_w, proxy_h, _, _ = struct.unpack_from("<HHHHHH", data, off)
    if proxy_w < 1 or proxy_h < 1 or orig_w < 1 or orig_h < 1:
        return None
    return orig_w, orig_h, proxy_w, proxy_h


def read_pnak_orig_name(path: Path) -> str | None:
    """Lit le nom fichier source embarqué dans un .pnak (sans torch)."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    off = _pnak_header_offset(data)
    if off is None or off + 2 > len(data):
        return None
    (name_len,) = struct.unpack_from("<H", data, off)
    off += 2
    if name_len < 1 or off + name_len > len(data):
        return None
    return data[off : off + name_len].decode("utf-8", errors="replace")


def trace_i_restore_suffix(orig_name: str) -> str:
    """Extension de restauration TRACE-I — aligné sur codecs/trace_i/trace_i.py."""
    ext = Path(orig_name).suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return ext
    if ext == ".png":
        return ".png"
    if ext == ".webp":
        return ".jpg"
    return ".jpg"


def read_pnak_quality(path: Path) -> int | None:
    """Octet qualité de l'en-tête .pnak (1..3 pour MS-ILLM), sans torch."""
    try:
        data = path.read_bytes()[:300]
    except OSError:
        return None
    if len(data) < 8 or data[:4] != PNKI_MAGIC:
        return None
    off = 6 + data[5]
    return data[off] if off < len(data) else None


def _tier_from_path(path: Path) -> dict[str, Any]:
    parts_lower = {p.lower() for p in path.parts}
    if AGGRESSIVE_DIR_NAME.lower() in parts_lower:
        return {"compression_profile": AGGRESSIVE_PROFILE_KEY}

    for part in path.parts:
        parsed = parse_tier_dir_name(part)
        if parsed is None:
            continue
        stars, profile = parsed
        return {"star_rating": stars, "compression_profile": profile}
    return {}


def infer_decode_metadata(path: Path, codec: str | None) -> dict[str, Any]:
    """Déduit star_rating et compression_profile pour une notice en decode."""
    path = path.resolve()
    from_path = _tier_from_path(path)
    if from_path:
        return from_path

    if codec != "TRACE-I" or path.suffix.lower() != ".pnak":
        return {}

    quality = read_pnak_quality(path)
    if quality is None:
        return {}
    profile = _QUALITY_PROFILES.get(quality, DEFAULT_PROFILE)
    fields: dict[str, Any] = {"compression_profile": profile}
    stars = star_for_profile(profile)
    if stars is not None:
        fields["star_rating"] = stars
    elif profile == AGGRESSIVE_PROFILE_KEY:
        fields.pop("star_rating", None)
    return fields or {"compression_profile": DEFAULT_PROFILE}
