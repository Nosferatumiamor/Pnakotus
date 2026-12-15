"""Format corpus solid PNXF — flux binaire unique pour archives .pnakz."""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path
from typing import Iterator

PNXF_MAGIC = b"PNXF"
PNXF_HEADER = struct.Struct(">4sH Q 32s I")  # magic, name_len, orig_size, hash, data_len


def sha256_bytes(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _write_pnxf_frame(out, name: str, data: bytes) -> int:
    name_b = name.encode("utf-8")
    if len(name_b) > 65535:
        raise ValueError(f"Nom trop long pour PNXF : {name[:40]}…")
    orig_hash = sha256_bytes(data)
    header = PNXF_HEADER.pack(
        PNXF_MAGIC,
        len(name_b),
        len(data),
        orig_hash,
        len(data),
    )
    out.write(header)
    out.write(name_b)
    out.write(data)
    return len(header) + len(name_b) + len(data)


ALIAS_FRAME = "\x00alias"

# ── corpus v2 (PNX2) ────────────────────────────────────────────────────────────────────────────────────────
# en tête du corpus : b"PNX2" ; puis par notice :
#   kind (1o) · nom (varint + UTF-8) · taille d'origine (varint) · CRC32 de l'original (4o) · données (varint + octets)
# L'empreinte SHA-256 de chaque notice est déjà dans le manifeste : la trame ne garde qu'un CRC32 (4 octets au
# lieu de 32). kind 0 = octets d'origine ; kind 1 = notice TRACE-A recodée (pnakotus.codes_cm), relue à l'identique.
PNX2_MAGIC = b"PNX2"
KIND_RAW, KIND_PNKA_CM = 0, 1


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _read_varint(blob: bytes, pos: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        b = blob[pos]
        pos += 1
        n |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return n, pos


def _shrink(name: str, data: bytes) -> tuple[int, bytes]:
    """La forme la plus petite qui redonne exactement ``data``."""
    if name.lower().endswith(".ecdc") and data[:4] == b"PNKA":
        try:
            from pnakotus.codes_cm import pnka_shrink

            small = pnka_shrink(data)
            if small is not None:
                return KIND_PNKA_CM, small
        except Exception:  # noqa: BLE001 — en cas de doute, la notice est stockée telle quelle
            pass
    return KIND_RAW, data


def _expand(kind: int, data: bytes) -> bytes:
    if kind == KIND_RAW:
        return data
    if kind == KIND_PNKA_CM:
        from pnakotus.codes_cm import pnka_expand

        return pnka_expand(data)
    raise ValueError(f"Trame PNX2 de type inconnu : {kind}")


def _write_pnx2_frame(out, name: str, data: bytes, *, shrink: bool = True) -> int:
    import zlib

    kind, body = _shrink(name, data) if shrink else (KIND_RAW, data)
    nb = name.encode("utf-8")
    head = bytes([kind]) + _varint(len(nb)) + nb + _varint(len(data)) + struct.pack(">I", zlib.crc32(data)) + _varint(len(body))
    out.write(head)
    out.write(body)
    return len(head) + len(body)


def write_solid_corpus(entries: list[tuple[str, Path]], out_path: Path, *, shrink: bool = True) -> int:
    """
    Concatène des notices brutes en un flux PNXF.
    entries: (nom_logique, chemin_fichier)
    Retourne la taille du corpus non compressé.

    Déduplication : une notice identique octet pour octet à une précédente n'est stockée qu'une fois ; une
    trame finale ``ALIAS_FRAME`` (JSON doublon → original) permet à la lecture de la recréer.
    """
    import json as _json

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    seen: dict[bytes, str] = {}
    alias: dict[str, str] = {}
    with open(out_path, "wb") as out:
        out.write(PNX2_MAGIC)
        total += len(PNX2_MAGIC)
        for name, src in entries:
            data = Path(src).read_bytes()
            h = sha256_bytes(data)
            if h in seen:
                alias[name] = seen[h]
                continue
            seen[h] = name
            total += _write_pnx2_frame(out, name, data, shrink=shrink)
        if alias:
            total += _write_pnx2_frame(out, ALIAS_FRAME, _json.dumps(alias, ensure_ascii=False).encode("utf-8"), shrink=False)
    return total


def solid_index(blob: bytes) -> dict[str, bytes]:
    """nom → octets de toutes les notices du corpus, doublons dédupliqués compris."""
    import json as _json

    out: dict[str, bytes] = {}
    alias: dict[str, str] = {}
    for name, _sz, _h, data in iter_solid_frames(blob):
        if name == ALIAS_FRAME:
            alias = _json.loads(data.decode("utf-8"))
        else:
            out[name] = data
    for dup, orig in alias.items():
        if orig in out:
            out[dup] = out[orig]
    return out


def write_solid_corpus_bytes(frames: list[tuple[str, bytes]], out_path: Path) -> int:
    """Concatène des frames déjà en mémoire (soup normalisé, etc.)."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with open(out_path, "wb") as out:
        for name, data in frames:
            total += _write_pnxf_frame(out, name, data)
    return total


def iter_solid_frames(blob: bytes) -> Iterator[tuple[str, int, str, bytes]]:
    """Parse un corpus décompressé (PNX2, ou PNXF des archives plus anciennes) → (name, orig_size, hash_hex, data)."""
    if blob[:4] == PNX2_MAGIC:
        yield from _iter_pnx2(blob)
        return
    pos = 0
    n = len(blob)
    while pos + PNXF_HEADER.size <= n:
        magic, name_len, orig_size, orig_hash, data_len = PNXF_HEADER.unpack_from(blob, pos)
        pos += PNXF_HEADER.size
        if magic != PNXF_MAGIC:
            raise ValueError(f"Magic PNXF invalide à offset {pos - PNXF_HEADER.size}")
        if pos + name_len + data_len > n:
            raise ValueError("Frame PNXF tronquée")
        name = blob[pos : pos + name_len].decode("utf-8")
        pos += name_len
        data = blob[pos : pos + data_len]
        pos += data_len
        hash_hex = orig_hash.hex()
        if sha256_hex(data) != hash_hex:
            raise ValueError(f"Hash invalide pour {name}")
        if len(data) != orig_size:
            raise ValueError(f"Taille invalide pour {name}")
        yield name, orig_size, hash_hex, data


def count_solid_frames(blob: bytes) -> int:
    return sum(1 for _ in iter_solid_frames(blob))


def _iter_pnx2(blob: bytes) -> Iterator[tuple[str, int, str, bytes]]:
    import zlib

    pos, n = 4, len(blob)
    while pos < n:
        kind = blob[pos]
        pos += 1
        ln, pos = _read_varint(blob, pos)
        name = blob[pos : pos + ln].decode("utf-8")
        pos += ln
        size, pos = _read_varint(blob, pos)
        (crc,) = struct.unpack_from(">I", blob, pos)
        pos += 4
        dl, pos = _read_varint(blob, pos)
        if pos + dl > n:
            raise ValueError("Trame PNX2 tronquée")
        data = _expand(kind, blob[pos : pos + dl])
        pos += dl
        if len(data) != size or zlib.crc32(data) != crc:
            raise ValueError(f"Notice abîmée dans l'archive : {name}")
        yield name, size, sha256_hex(data), data
