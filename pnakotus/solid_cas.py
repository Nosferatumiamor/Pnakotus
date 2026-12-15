"""PNAK-CHUNK — DORMANT (V2 expérimentale). Voir pnakotus/archive_experimental.py.

Chunk store content-addressed sur flux PNXF solid (motif refs / CDC).
Activé uniquement si archive_experimental + archive_solid_cas + archive_solid_deep.
"""

from __future__ import annotations

import hashlib
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

PNCH_MAGIC = b"PNCH"
PNCM_MAGIC = b"PNCM"
PNCH_HEADER = struct.Struct(">4sH I I")  # magic, version, n_refs, n_unique
PNCM_HEADER = struct.Struct(">4sH H I")  # magic, version, n_motifs, n_ops
CHUNK_HASH_LEN = 32

OP_REF = 0
OP_LIT = 1

_GEAR = bytes((i * 239017 + (i ^ 0x5A)) & 0xFF for i in range(256))


@dataclass
class CasStats:
    mode: str = "cdc"
    blob_bytes: int = 0
    chunk_count: int = 0
    unique_chunks: int = 0
    dedup_bytes: int = 0
    refs_bytes: int = 0
    store_bytes: int = 0
    bundle_bytes: int = 0
    literal_bytes: int = 0
    avg_chunk_bytes: float = 0.0
    catalog_segments: int = 0
    extra: dict = field(default_factory=dict)


@dataclass
class CasBundle:
    refs: list[bytes]
    store: dict[bytes, bytes]
    stats: CasStats
    motif_catalog: list[bytes] | None = None
    motif_ops: list[tuple[str, int | bytes]] | None = None


def _cas_mode_from_cfg(cfg: dict | None) -> str:
    cfg = cfg or {}
    mode = str(cfg.get("archive_cas_mode", "motif")).lower()
    return mode if mode in ("motif", "cdc") else "motif"


def _chunk_params_from_cfg(cfg: dict | None) -> tuple[int, int, int]:
    cfg = cfg or {}
    min_kb = float(cfg.get("archive_cas_chunk_min_kb", 4))
    avg_kb = float(cfg.get("archive_cas_chunk_avg_kb", 16))
    max_kb = float(cfg.get("archive_cas_chunk_max_kb", 64))
    min_size = max(512, int(min_kb * 1024))
    avg_size = max(min_size + 512, int(avg_kb * 1024))
    max_size = max(avg_size + 512, int(max_kb * 1024))
    return min_size, avg_size, max_size


def _cdc_mask(avg_size: int) -> int:
    bits = max(8, int(math.log2(max(256, avg_size))))
    return (1 << bits) - 1


def cdc_chunk(
    data: bytes,
    *,
    min_size: int = 4096,
    avg_size: int = 16384,
    max_size: int = 65536,
) -> list[bytes]:
    if not data:
        return []
    n = len(data)
    if n <= min_size:
        return [data]

    mask = _cdc_mask(avg_size)
    gear = _GEAR
    chunks: list[bytes] = []
    pos = 0
    while pos < n:
        remaining = n - pos
        if remaining <= min_size:
            chunks.append(data[pos:])
            break
        start = pos
        end = min(start + max_size, n)
        cut = end
        h = 0
        for i in range(start + min_size, end):
            h = ((h << 1) + gear[data[i]]) & 0xFFFFFFFF
            if (h & mask) == 0:
                cut = i + 1
                break
        chunks.append(data[start:cut])
        pos = cut
    return chunks


def build_cdc_cas_from_blob(data: bytes, cfg: dict | None = None) -> CasBundle:
    min_size, avg_size, max_size = _chunk_params_from_cfg(cfg)
    raw_chunks = cdc_chunk(
        data,
        min_size=min_size,
        avg_size=avg_size,
        max_size=max_size,
    )
    refs: list[bytes] = []
    store: dict[bytes, bytes] = {}
    dedup = 0
    for chunk in raw_chunks:
        digest = hashlib.sha256(chunk).digest()
        refs.append(digest)
        if digest in store:
            dedup += len(chunk)
        else:
            store[digest] = chunk

    stats = CasStats(
        mode="cdc",
        blob_bytes=len(data),
        chunk_count=len(refs),
        unique_chunks=len(store),
        dedup_bytes=dedup,
        refs_bytes=len(refs) * CHUNK_HASH_LEN,
        store_bytes=sum(len(v) for v in store.values()),
        avg_chunk_bytes=(len(data) / len(refs)) if refs else 0.0,
    )
    return CasBundle(refs=refs, store=store, stats=stats)


def _motif_lookup(catalog: list[bytes]) -> dict[int, list[tuple[int, bytes]]]:
    by_first: dict[int, list[tuple[int, bytes]]] = {}
    for i, motif in enumerate(catalog):
        if not motif:
            continue
        by_first.setdefault(motif[0], []).append((i, motif))
    for key in by_first:
        by_first[key].sort(key=lambda x: -len(x[1]))
    return by_first


def _can_match_ref(
    data: bytes,
    pos: int,
    by_first: dict[int, list[tuple[int, bytes]]],
) -> tuple[int, bytes] | None:
    if pos >= len(data):
        return None
    candidates = by_first.get(data[pos])
    if not candidates:
        return None
    for mid, motif in candidates:
        mlen = len(motif)
        if pos + mlen <= len(data) and data[pos : pos + mlen] == motif:
            return mid, motif
    return None


def encode_motif_stream(
    data: bytes,
    catalog: list[bytes],
) -> tuple[list[tuple[str, int | bytes]], CasStats]:
    if not catalog:
        stats = CasStats(mode="motif", blob_bytes=len(data), literal_bytes=len(data))
        return ([("lit", data)] if data else []), stats

    by_first = _motif_lookup(catalog)
    ops: list[tuple[str, int | bytes]] = []
    pos = 0
    ref_hits = 0
    ref_bytes = 0
    lit_bytes = 0

    while pos < len(data):
        hit = _can_match_ref(data, pos, by_first)
        if hit:
            mid, motif = hit
            ops.append(("ref", mid))
            ref_hits += 1
            ref_bytes += len(motif)
            pos += len(motif)
            continue
        lit_start = pos
        pos += 1
        while pos < len(data) and _can_match_ref(data, pos, by_first) is None:
            pos += 1
        lit = data[lit_start:pos]
        ops.append(("lit", lit))
        lit_bytes += len(lit)

    op_bytes = ref_hits * 3 + sum(3 + len(op[1]) for op in ops if op[0] == "lit")
    catalog_bytes = sum(len(m) for m in catalog)
    stats = CasStats(
        mode="motif",
        blob_bytes=len(data),
        chunk_count=ref_hits,
        unique_chunks=len(catalog),
        catalog_segments=len(catalog),
        dedup_bytes=max(0, ref_bytes - ref_hits * 3),
        refs_bytes=ref_hits * 3,
        literal_bytes=lit_bytes,
        store_bytes=catalog_bytes,
        avg_chunk_bytes=(ref_bytes / ref_hits) if ref_hits else 0.0,
        extra={"op_stream_bytes": op_bytes, "net_vs_raw": len(data) - (catalog_bytes + op_bytes)},
    )
    return ops, stats


def serialize_motif_bundle(
    catalog: list[bytes],
    ops: list[tuple[str, int | bytes]],
) -> bytes:
    parts = [PNCM_HEADER.pack(PNCM_MAGIC, 1, len(catalog), len(ops))]
    for motif in catalog:
        mlen = len(motif)
        if mlen > 255 or mlen < 1:
            raise ValueError(f"motif longueur invalide : {mlen}")
        parts.append(struct.pack(">B", mlen))
        parts.append(motif)
    for op in ops:
        if op[0] == "ref":
            parts.append(struct.pack(">BH", OP_REF, int(op[1])))
        else:
            lit = bytes(op[1])
            if len(lit) > 65535:
                raise ValueError("literal trop long")
            parts.append(struct.pack(">BH", OP_LIT, len(lit)))
            parts.append(lit)
    return b"".join(parts)


def deserialize_motif_bundle(data: bytes) -> tuple[list[bytes], list[tuple[str, int | bytes]]]:
    if len(data) < PNCM_HEADER.size:
        raise ValueError("Bundle PNCM trop court")
    magic, version, n_motifs, n_ops = PNCM_HEADER.unpack_from(data, 0)
    if magic != PNCM_MAGIC:
        raise ValueError(f"Magic PNCM attendu, got {magic!r}")
    if version != 1:
        raise ValueError(f"Version PNCM {version} non supportée")

    pos = PNCM_HEADER.size
    catalog: list[bytes] = []
    for _ in range(n_motifs):
        if pos >= len(data):
            raise ValueError("Catalogue PNCM tronqué")
        (mlen,) = struct.unpack_from(">B", data, pos)
        pos += 1
        if pos + mlen > len(data):
            raise ValueError("Motif PNCM tronqué")
        catalog.append(data[pos : pos + mlen])
        pos += mlen

    ops: list[tuple[str, int | bytes]] = []
    for _ in range(n_ops):
        if pos + 3 > len(data):
            raise ValueError("Ops PNCM tronquées")
        op_type, value = struct.unpack_from(">BH", data, pos)
        pos += 3
        if op_type == OP_REF:
            if value >= len(catalog):
                raise ValueError(f"Ref motif invalide : {value}")
            ops.append(("ref", value))
        elif op_type == OP_LIT:
            if pos + value > len(data):
                raise ValueError("Literal PNCM tronqué")
            ops.append(("lit", data[pos : pos + value]))
            pos += value
        else:
            raise ValueError(f"Opcode PNCM inconnu : {op_type}")

    if pos != len(data):
        raise ValueError("Octets résiduels après bundle PNCM")
    return catalog, ops


def reassemble_motif_blob(
    catalog: list[bytes],
    ops: list[tuple[str, int | bytes]],
) -> bytes:
    parts: list[bytes] = []
    for op in ops:
        if op[0] == "ref":
            parts.append(catalog[int(op[1])])
        else:
            parts.append(bytes(op[1]))
    return b"".join(parts)


def build_motif_cas_from_blob(
    data: bytes,
    catalog: list[bytes],
    *,
    catalog_stats: dict | None = None,
) -> CasBundle:
    ops, stats = encode_motif_stream(data, catalog)
    if catalog_stats:
        stats.extra["catalog_scan"] = catalog_stats
    return CasBundle(
        refs=[],
        store={},
        stats=stats,
        motif_catalog=list(catalog),
        motif_ops=ops,
    )


def build_cas_from_blob(
    data: bytes,
    cfg: dict | None = None,
    *,
    motif_catalog: list[bytes] | None = None,
    motif_catalog_stats: dict | None = None,
    motif_files: list[Path] | None = None,
) -> CasBundle | None:
    mode = _cas_mode_from_cfg(cfg)
    if mode == "motif":
        catalog: list[bytes] = []
        cat_stats: dict | None = None
        optimize = bool((cfg or {}).get("archive_cas_motif_optimize", True))
        if optimize and (motif_files or data):
            from pnakotus.motif_lab import optimized_motif_catalog

            catalog, cat_stats = optimized_motif_catalog(
                list(motif_files or []),
                cfg=cfg,
                stream=data,
            )
        elif not optimize and motif_files:
            from pnakotus.dict_corpus import collect_motif_catalog

            catalog, cat_stats = collect_motif_catalog(motif_files, cfg=cfg)
        if not catalog and motif_catalog:
            catalog = list(motif_catalog)
            cat_stats = motif_catalog_stats
        if not catalog:
            return None
        return build_motif_cas_from_blob(
            data,
            catalog,
            catalog_stats=cat_stats or motif_catalog_stats,
        )
    return build_cdc_cas_from_blob(data, cfg)


def serialize_cas_bundle(bundle: CasBundle) -> bytes:
    if bundle.motif_catalog is not None and bundle.motif_ops is not None:
        blob = serialize_motif_bundle(bundle.motif_catalog, bundle.motif_ops)
        bundle.stats.bundle_bytes = len(blob)
        return blob

    refs = bundle.refs
    store = bundle.store
    unique_hashes = sorted(store.keys())
    parts = [PNCH_HEADER.pack(PNCH_MAGIC, 1, len(refs), len(unique_hashes))]
    for h in refs:
        parts.append(h)
    for h in unique_hashes:
        chunk = store[h]
        parts.append(struct.pack(">I", len(chunk)))
        parts.append(chunk)
    blob = b"".join(parts)
    bundle.stats.bundle_bytes = len(blob)
    return blob


def deserialize_cas_bundle(data: bytes) -> CasBundle:
    if len(data) >= 4 and data[:4] == PNCM_MAGIC:
        catalog, ops = deserialize_motif_bundle(data)
        stats = CasStats(
            mode="motif",
            catalog_segments=len(catalog),
            unique_chunks=len(catalog),
            chunk_count=sum(1 for op in ops if op[0] == "ref"),
            bundle_bytes=len(data),
            store_bytes=sum(len(m) for m in catalog),
        )
        return CasBundle(
            refs=[],
            store={},
            stats=stats,
            motif_catalog=catalog,
            motif_ops=ops,
        )

    min_len = PNCH_HEADER.size + CHUNK_HASH_LEN
    if len(data) < min_len:
        raise ValueError("Bundle CAS trop court")
    magic, version, n_refs, n_unique = PNCH_HEADER.unpack_from(data, 0)
    if magic != PNCH_MAGIC:
        raise ValueError(f"Magic CAS attendu, got {magic!r}")
    if version != 1:
        raise ValueError(f"Version PNCH {version} non supportée")

    pos = PNCH_HEADER.size
    refs: list[bytes] = []
    for _ in range(n_refs):
        refs.append(data[pos : pos + CHUNK_HASH_LEN])
        pos += CHUNK_HASH_LEN

    store: dict[bytes, bytes] = {}
    for _ in range(n_unique):
        (chunk_len,) = struct.unpack_from(">I", data, pos)
        pos += 4
        chunk = data[pos : pos + chunk_len]
        pos += chunk_len
        store[hashlib.sha256(chunk).digest()] = chunk

    if pos != len(data):
        raise ValueError("Octets résiduels après bundle PNCH")

    stats = CasStats(
        mode="cdc",
        chunk_count=len(refs),
        unique_chunks=len(store),
        refs_bytes=len(refs) * CHUNK_HASH_LEN,
        store_bytes=sum(len(v) for v in store.values()),
        bundle_bytes=len(data),
    )
    return CasBundle(refs=refs, store=store, stats=stats)


def reassemble_blob(bundle: CasBundle) -> bytes:
    if bundle.motif_catalog is not None and bundle.motif_ops is not None:
        blob = reassemble_motif_blob(bundle.motif_catalog, bundle.motif_ops)
        bundle.stats.blob_bytes = len(blob)
        return blob
    parts: list[bytes] = []
    for h in bundle.refs:
        chunk = bundle.store[h]
        parts.append(chunk)
    blob = b"".join(parts)
    bundle.stats.blob_bytes = len(blob)
    return blob


def cas_stats_dict(stats: CasStats) -> dict:
    out = {
        "mode": stats.mode,
        "chunk_count": stats.chunk_count,
        "unique_chunks": stats.unique_chunks,
        "dedup_bytes": stats.dedup_bytes,
        "refs_bytes": stats.refs_bytes,
        "literal_bytes": stats.literal_bytes,
        "store_bytes": stats.store_bytes,
        "bundle_bytes": stats.bundle_bytes,
        "avg_chunk_bytes": round(stats.avg_chunk_bytes, 1),
        "catalog_segments": stats.catalog_segments,
    }
    if stats.extra:
        out.update(stats.extra)
    return out


def pick_cas_or_plain_payload(
    solid_raw: Path,
    output_dir: Path,
    dict_path: Path | None,
    *,
    pick_plain_fn: Callable[..., tuple[Path, int, str, str, bool]],
    run_zstd: Callable[[list[str]], object],
    zstd_exe: str,
    zstd_level: int,
    log: Callable[[str], None] | None = None,
    cfg: dict | None = None,
    motif_files: list[Path] | None = None,
) -> tuple[Path, int, str, str, bool, str, dict | None]:
    output_dir = Path(output_dir)
    solid_raw = Path(solid_raw)
    raw_size = solid_raw.stat().st_size
    cfg = cfg or {}
    cas_mode = _cas_mode_from_cfg(cfg)

    def _log(msg: str) -> None:
        if log:
            log(msg)

    blob = solid_raw.read_bytes()
    bundle = build_cas_from_blob(blob, cfg, motif_files=motif_files)
    if bundle is None:
        if motif_files and bool(cfg.get("archive_cas_motif_optimize", True)):
            from pnakotus.motif_lab import analyze_motifs, format_motif_summary

            report = analyze_motifs(list(motif_files), cfg=cfg, optimize=True, stream=blob)
            _log(f"  {format_motif_summary(report)}")
        _log("  → CAS motif : aucun motif rentable — flux PNXF direct")
        plain_path, plain_size, plain_arc, plain_codec, plain_dict = pick_plain_fn(
            solid_raw, output_dir, dict_path, log,
        )
        return plain_path, plain_size, plain_arc, plain_codec, plain_dict, "deep", None

    cas_blob = serialize_cas_bundle(bundle)
    cas_meta = cas_stats_dict(bundle.stats)

    if bundle.stats.mode == "motif":
        lab = (bundle.stats.extra or {}).get("catalog_scan", {}).get("motif_lab", {})
        if lab:
            _log(
                f"  Motif lab PNXF : {lab.get('selected', 0)}/{lab.get('candidates', 0)} retenus, "
                f"net {lab.get('selected_net_bytes', 0):+d} o",
            )
        net = cas_meta.get("net_vs_raw")
        _log(
            f"  PNAK-CHUNK motif : {cas_meta.get('catalog_segments')} segments, "
            f"{bundle.stats.chunk_count} refs, "
            f"{bundle.stats.literal_bytes // 1024} Ko literals",
        )
        _log(
            f"  Bundle PNCM : {len(cas_blob) // 1024} Ko "
            f"(catalogue {bundle.stats.store_bytes} o"
            + (f", net brut {net:+d} o vs PNXF" if net is not None else "")
            + ")",
        )
    else:
        _log(
            f"  PNAK-CHUNK CDC : {bundle.stats.chunk_count} chunks "
            f"({bundle.stats.unique_chunks} uniques)",
        )

    plain_path, plain_size, plain_arc, plain_codec, plain_dict = pick_plain_fn(
        solid_raw, output_dir, dict_path, log,
    )

    cas_raw = output_dir / "_cas_bundle.bin"
    cas_raw.write_bytes(cas_blob)
    candidates: list[tuple[int, Path, str, bool, str]] = []

    def _try_cas(extra: list[str], use_dict: bool, out_name: str) -> None:
        out = output_dir / out_name
        cmd = [zstd_exe, f"-{zstd_level}", "-f", "-q", *extra, str(cas_raw), "-o", str(out)]
        proc = run_zstd(cmd)
        if proc.returncode != 0 or not out.is_file():
            out.unlink(missing_ok=True)
            return
        candidates.append((out.stat().st_size, out, "payload.cas.zst", use_dict, "cas-zstd"))

    if dict_path and dict_path.is_file():
        _try_cas(["-D", str(dict_path)], True, "_payload_cas_dict.zst")
    _try_cas([], False, "_payload_cas_plain.zst")
    cas_raw.unlink(missing_ok=True)

    best_cas = min(candidates, key=lambda c: c[0]) if candidates else None
    for cand in candidates:
        if best_cas and cand[1] != best_cas[1]:
            cand[1].unlink(missing_ok=True)

    if best_cas and best_cas[0] < plain_size:
        final = output_dir / "payload.cas.zst"
        if final.is_file():
            final.unlink()
        best_cas[1].rename(final)
        for junk in ("payload.zst", "payload.bin"):
            (output_dir / junk).unlink(missing_ok=True)
        for junk in output_dir.glob("_payload_*.zst"):
            junk.unlink(missing_ok=True)
        gain = (1.0 - best_cas[0] / raw_size) * 100.0 if raw_size else 0.0
        mode = "CAS zstd + dict" if best_cas[3] else "CAS zstd"
        _log(f"  Payload {mode} : {best_cas[0] // 1024} Ko (−{gain:.1f} % vs flux PNXF)")
        _log(f"  → CAS {cas_mode} retenu (plain {plain_size // 1024} Ko)")
        return (
            final,
            best_cas[0],
            "payload.cas.zst",
            "cas-zstd",
            best_cas[3],
            "deep-cas",
            cas_meta,
        )

    for cand in candidates:
        cand[1].unlink(missing_ok=True)
    if (output_dir / "payload.cas.zst").is_file():
        (output_dir / "payload.cas.zst").unlink()

    _log(
        f"  → Flux PNXF direct retenu ({plain_codec}, {plain_size // 1024} Ko "
        f"vs CAS {best_cas[0] // 1024 if best_cas else '?'})",
    )
    return plain_path, plain_size, plain_arc, plain_codec, plain_dict, "deep", None
