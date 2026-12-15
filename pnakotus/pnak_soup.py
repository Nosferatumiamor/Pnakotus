"""Normalisation TRACE-I (.pnak) pour archive solid « deep » — soup PNKI sans nom fichier."""

from __future__ import annotations

import io
import struct
from pathlib import Path

PNKI_MAGIC = b"PNKI"
PNKI_VERSION = 0x02
SOUP_FORMAT = "trace-i-pnki-soup-v1"


class PnakSoupError(ValueError):
    pass


def parse_pnki(data: bytes, *, require_orig_name: bool = True) -> dict:
    """Parse un .pnak TRACE-I (PNKI v2). Soup = require_orig_name=False."""
    buf = io.BytesIO(data)
    magic = buf.read(4)
    if magic != PNKI_MAGIC:
        raise PnakSoupError(f"Magic PNKI attendu, reçu {magic!r}")
    version = buf.read(1)
    if not version:
        raise PnakSoupError("Fichier tronqué (version)")
    if version[0] != PNKI_VERSION:
        raise PnakSoupError(f"Version PNKI {version[0]} non supportée")
    mn_len_b = buf.read(1)
    if not mn_len_b:
        raise PnakSoupError("Fichier tronqué (model_len)")
    mn_len = mn_len_b[0]
    model_name = buf.read(mn_len).decode("ascii")
    quality_b = buf.read(1)
    if not quality_b:
        raise PnakSoupError("Fichier tronqué (quality)")
    quality = quality_b[0]
    dims = buf.read(12)
    if len(dims) < 12:
        raise PnakSoupError("Fichier tronqué (dimensions)")
    orig_w, orig_h, proxy_w, proxy_h, sh_w, sh_h = struct.unpack("<HHHHHH", dims)
    n_groups_b = buf.read(1)
    if not n_groups_b:
        raise PnakSoupError("Fichier tronqué (n_groups)")
    n_groups = n_groups_b[0]
    strings: list[list[bytes]] = []
    for _ in range(n_groups):
        n_items_b = buf.read(1)
        if not n_items_b:
            raise PnakSoupError("Fichier tronqué (group)")
        n_items = n_items_b[0]
        group: list[bytes] = []
        for _ in range(n_items):
            len_b = buf.read(4)
            if len(len_b) < 4:
                raise PnakSoupError("Fichier tronqué (string length)")
            length = struct.unpack("<I", len_b)[0]
            chunk = buf.read(length)
            if len(chunk) < length:
                raise PnakSoupError("Fichier tronqué (string data)")
            group.append(chunk)
        strings.append(group)
    if require_orig_name:
        name_len_b = buf.read(2)
        if len(name_len_b) < 2:
            raise PnakSoupError("Fichier tronqué (orig_name length)")
        name_len = struct.unpack("<H", name_len_b)[0]
        orig_name = buf.read(name_len).decode("utf-8")
        if len(orig_name.encode("utf-8")) < name_len:
            raise PnakSoupError("Fichier tronqué (orig_name)")
        if buf.read(1):
            raise PnakSoupError("Octets résiduels après PNKI")
    else:
        if buf.read(1):
            raise PnakSoupError("Octets résiduels après soup PNKI")
        orig_name = ""
    return {
        "model_name": model_name,
        "quality": quality,
        "orig_w": orig_w,
        "orig_h": orig_h,
        "proxy_w": proxy_w,
        "proxy_h": proxy_h,
        "shape_w": sh_w,
        "shape_h": sh_h,
        "strings": strings,
        "orig_name": orig_name,
    }


def serialize_pnki(parsed: dict, *, include_orig_name: bool) -> bytes:
    buf = io.BytesIO()
    mn = parsed["model_name"].encode("ascii")
    buf.write(PNKI_MAGIC)
    buf.write(bytes([PNKI_VERSION, len(mn)]))
    buf.write(mn)
    buf.write(bytes([parsed["quality"]]))
    buf.write(
        struct.pack(
            "<HHHHHH",
            parsed["orig_w"],
            parsed["orig_h"],
            parsed["proxy_w"],
            parsed["proxy_h"],
            parsed["shape_w"],
            parsed["shape_h"],
        )
    )
    strings = parsed["strings"]
    buf.write(bytes([len(strings)]))
    for group in strings:
        buf.write(bytes([len(group)]))
        for chunk in group:
            buf.write(struct.pack("<I", len(chunk)))
            buf.write(chunk)
    if include_orig_name:
        nb = parsed["orig_name"].encode("utf-8")
        buf.write(struct.pack("<H", len(nb)))
        buf.write(nb)
    return buf.getvalue()


def normalize_pnak_bytes(data: bytes) -> tuple[bytes, dict]:
    """
    Retire le nom fichier original du PNKI (stocké dans le manifeste).
    Le reste (latents + métadonnées codec) forme le « soup » interfichiers.
    """
    parsed = parse_pnki(data)
    meta = {
        "format": SOUP_FORMAT,
        "orig_name": parsed["orig_name"],
    }
    soup = serialize_pnki(parsed, include_orig_name=False)
    return soup, meta


def denormalize_pnak_soup(soup: bytes, meta: dict) -> bytes:
    if meta.get("format") != SOUP_FORMAT:
        raise PnakSoupError(f"Format soup inconnu : {meta.get('format')!r}")
    parsed = parse_pnki(soup, require_orig_name=False)
    parsed["orig_name"] = str(meta.get("orig_name") or "restored.pnak")
    return serialize_pnki(parsed, include_orig_name=True)


def normalize_pnak_path(path: Path) -> tuple[bytes, dict]:
    return normalize_pnak_bytes(path.read_bytes())


def can_normalize_path(path: Path) -> bool:
    return path.suffix.lower() == ".pnak"


def soup_meta_from_manifest(manifest: dict) -> dict[str, dict]:
    """Index staged_name → meta soup pour démomify."""
    out: dict[str, dict] = {}
    for item in manifest.get("files") or []:
        soup = item.get("soup")
        if not soup:
            continue
        key = item.get("staged_name") or item.get("source_name")
        if key:
            out[str(key)] = soup
    return out
