"""Détection des notices TRACE-C album (.cpnak = ZIP + manifeste)."""

from __future__ import annotations

from pathlib import Path

_CPNAK_MAGIC = b"CPNK"
_ZIP_MAGIC = b"PK"


def is_trace_c_album_notice(path: Path | str) -> bool:
    """True si le fichier est un .cpnak album (ZIP), pas une planche CPNK binaire."""
    try:
        with open(path, "rb") as f:
            sig = f.read(4)
    except OSError:
        return False
    if sig == _CPNAK_MAGIC:
        return False
    return sig[:2] == _ZIP_MAGIC
