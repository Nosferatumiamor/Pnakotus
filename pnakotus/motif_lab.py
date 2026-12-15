"""Analyse motifs — DORMANT (V2 expérimentale). Voir pnakotus/archive_experimental.py.

Gain net vs coût ref / catalogue ; utilisé par Motif lab et CAS motif.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from pnakotus.dict_corpus import MIN_MOTIF_LEN, motif_tiers_from_cfg


@dataclass
class MotifCandidate:
    segment: bytes
    length: int
    tier_min_files: int
    distinct_files: int
    stream_hits: int
    save_per_ref: int
    catalog_cost: int
    gross_net: int
    positions: list[int] = field(repr=False, default_factory=list)
    selected: bool = False
    overlap_skipped: int = 0

    @property
    def hex_preview(self) -> str:
        hx = self.segment.hex()
        return hx[:32] + ("…" if len(hx) > 32 else "")


def ref_cost_from_cfg(cfg: dict | None) -> int:
    cfg = cfg or {}
    return max(1, int(cfg.get("archive_motif_ref_cost_bytes", 3)))


def stream_stride_from_cfg(cfg: dict | None) -> int:
    cfg = cfg or {}
    return max(1, int(cfg.get("archive_motif_stream_stride", 2)))


def max_candidates_per_tier(cfg: dict | None) -> int:
    cfg = cfg or {}
    return max(8, int(cfg.get("archive_motif_max_candidates_per_tier", 48)))


def max_candidates_total(cfg: dict | None) -> int:
    cfg = cfg or {}
    return max(16, int(cfg.get("archive_motif_max_candidates", 300)))


def max_greedy_pool(cfg: dict | None) -> int:
    cfg = cfg or {}
    return max(8, int(cfg.get("archive_motif_max_greedy_pool", 120)))


def effective_stride(length: int, cfg: dict | None, *, for_stream: bool = True) -> int:
    """Stride adaptatif : plus le motif est long, plus on espace le scan."""
    cfg = cfg or {}
    base = stream_stride_from_cfg(cfg) if for_stream else max(1, length // 4)
    length = max(MIN_MOTIF_LEN, int(length))
    if not bool(cfg.get("archive_motif_stride_adaptive", True)):
        return base
    if length >= 24:
        scale = max(base, length // 4)
    elif length >= 12:
        scale = max(base, length // 6)
    elif length >= 8:
        scale = max(base, length // 8)
    else:
        scale = base
    return max(1, scale)


def catalog_entry_cost(segment_len: int) -> int:
    return 1 + segment_len


def save_per_ref(segment_len: int, ref_cost: int) -> int:
    return segment_len - ref_cost


def gross_net_save(hits: int, segment_len: int, ref_cost: int) -> int:
    if hits <= 0:
        return -catalog_entry_cost(segment_len)
    return hits * save_per_ref(segment_len, ref_cost) - catalog_entry_cost(segment_len)


def load_frame_payloads(files: list[Path]) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for fp in files:
        fp = Path(fp)
        data = read_frame_payload(fp)
        if data:
            out[fp.name] = data
    return out


def _scan_distinct_cached(
    payloads: dict[str, bytes],
    length: int,
    *,
    stride: int,
) -> dict[bytes, set[str]]:
    length = max(MIN_MOTIF_LEN, int(length))
    step = max(1, int(stride))
    per_seg: dict[bytes, set[str]] = {}
    for name, data in payloads.items():
        if len(data) < length:
            continue
        seen: set[bytes] = set()
        for i in range(0, len(data) - length + 1, step):
            seg = data[i : i + length]
            if seg in seen:
                continue
            seen.add(seg)
            per_seg.setdefault(seg, set()).add(name)
    return per_seg


def _count_stream_hits(
    stream: bytes,
    segments: set[bytes],
    length: int,
    *,
    stride: int,
) -> Counter[bytes]:
    """Une passe sur le flux — ne compte que les segments déjà qualifiés."""
    hits: Counter[bytes] = Counter()
    if not segments or len(stream) < length:
        return hits
    step = max(1, int(stride))
    seg_set = segments
    for i in range(0, len(stream) - length + 1, step):
        seg = stream[i : i + length]
        if seg in seg_set:
            hits[seg] += 1
    return hits


def _find_usable_positions(
    stream: bytes,
    segment: bytes,
    covered: bytearray,
    *,
    stride: int,
) -> list[int]:
    length = len(segment)
    if length <= 0 or len(stream) < length:
        return []
    step = max(1, int(stride))
    out: list[int] = []
    i = 0
    limit = len(stream) - length
    while i <= limit:
        if covered[i]:
            i += 1
            continue
        if stream[i : i + length] == segment:
            if not any(covered[i : i + length]):
                out.append(i)
            i += length
        else:
            i += step
    return out


def _mark_covered(covered: bytearray, positions: list[int], length: int) -> None:
    for p in positions:
        for j in range(p, p + length):
            covered[j] = 1


def read_frame_payload(path: Path) -> bytes | None:
    from pnakotus.pnak_soup import PnakSoupError, can_normalize_path, normalize_pnak_path

    path = Path(path)
    if not path.is_file():
        return None
    try:
        if can_normalize_path(path):
            soup, _meta = normalize_pnak_path(path)
            return soup
        return path.read_bytes()
    except (OSError, PnakSoupError):
        return None


def build_pnx_stream(files: list[Path]) -> tuple[bytes, dict]:
    import os
    import tempfile

    from pnakotus.pnak_soup import PnakSoupError, can_normalize_path, normalize_pnak_path
    from pnakotus.solid_archive import write_solid_corpus_bytes

    paths = sorted([Path(p) for p in files if Path(p).is_file()], key=lambda p: p.name.lower())
    frames: list[tuple[str, bytes]] = []
    errors: list[str] = []

    for src in paths:
        try:
            if can_normalize_path(src):
                soup, _meta = normalize_pnak_path(src)
                frames.append((src.name, soup))
            else:
                frames.append((src.name, src.read_bytes()))
        except (OSError, PnakSoupError) as exc:
            errors.append(f"{src.name}: {exc}")

    if not frames:
        return b"", {
            "stream_kind": "pnxf",
            "n_frames": 0,
            "payload_bytes": 0,
            "pnxf_overhead": 0,
            "errors": errors,
        }

    fd, tmp_name = tempfile.mkstemp(suffix=".pnxf")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        write_solid_corpus_bytes(frames, tmp)
        blob = tmp.read_bytes()
    finally:
        tmp.unlink(missing_ok=True)

    payload_bytes = sum(len(data) for _, data in frames)
    return blob, {
        "stream_kind": "pnxf",
        "n_frames": len(frames),
        "payload_bytes": payload_bytes,
        "pnxf_overhead": len(blob) - payload_bytes,
        "errors": errors,
    }


def read_corpus_stream(files: list[Path]) -> tuple[bytes, int]:
    parts: list[bytes] = []
    total = 0
    for fp in files:
        fp = Path(fp)
        if not fp.is_file():
            continue
        try:
            blob = fp.read_bytes()
        except OSError:
            continue
        parts.append(blob)
        total += len(blob)
    return b"".join(parts), total


def build_motif_candidates(
    files: list[Path],
    *,
    tiers: list[tuple[int, int]] | None = None,
    cfg: dict | None = None,
    stream: bytes | None = None,
    stream_kind: str = "pnxf",
    payloads: dict[str, bytes] | None = None,
) -> tuple[list[MotifCandidate], dict]:
    cfg = cfg or {}
    paths = [Path(p) for p in files if Path(p).is_file()]
    build_meta: dict = {}

    if stream is None:
        kind = str(cfg.get("archive_motif_lab_stream", stream_kind) or stream_kind).lower()
        if kind == "raw":
            stream, stream_bytes = read_corpus_stream(paths)
            build_meta = {"stream_kind": "raw_concat", "n_frames": len(paths)}
        else:
            stream, build_meta = build_pnx_stream(paths)
            stream_bytes = len(stream)
    else:
        stream_bytes = len(stream)
        kind = str(stream_kind or "pnxf").lower()
        build_meta = {"stream_kind": kind, "stream_provided": True}

    if payloads is None:
        payloads = load_frame_payloads(paths)

    tiers = tiers or motif_tiers_from_cfg(cfg)
    ref_cost = ref_cost_from_cfg(cfg)
    cap_tier = max_candidates_per_tier(cfg)
    cap_total = max_candidates_total(cfg)

    candidates: list[MotifCandidate] = []
    tier_stats: list[dict] = []

    for length, min_files in tiers:
        length = max(MIN_MOTIF_LEN, int(length))
        min_files = max(2, int(min_files))
        if ref_cost >= length:
            tier_stats.append({
                "segment_len": length,
                "min_occurrences": min_files,
                "segments_qualifying": 0,
                "skipped_ref_cost": True,
            })
            continue

        file_stride = effective_stride(length, cfg, for_stream=False)
        stream_stride = effective_stride(length, cfg, for_stream=True)
        per_file = _scan_distinct_cached(payloads, length, stride=file_stride)
        qualifying = {
            seg: names for seg, names in per_file.items() if len(names) >= min_files
        }
        if not qualifying:
            tier_stats.append({
                "segment_len": length,
                "min_occurrences": min_files,
                "segments_qualifying": 0,
                "qualifying_bytes": 0,
                "stream_stride": stream_stride,
            })
            continue

        hits = _count_stream_hits(
            stream,
            set(qualifying.keys()),
            length,
            stride=stream_stride,
        )
        tier_cands: list[MotifCandidate] = []
        spr = save_per_ref(length, ref_cost)
        cat = catalog_entry_cost(length)

        for seg, names in qualifying.items():
            n_hits = hits.get(seg, 0)
            if n_hits <= 0:
                continue
            net = n_hits * spr - cat
            tier_cands.append(
                MotifCandidate(
                    segment=seg,
                    length=length,
                    tier_min_files=min_files,
                    distinct_files=len(names),
                    stream_hits=n_hits,
                    save_per_ref=spr,
                    catalog_cost=cat,
                    gross_net=net,
                )
            )

        tier_cands.sort(key=lambda c: (-c.gross_net, -c.stream_hits, -c.length))
        if len(tier_cands) > cap_tier:
            tier_cands = tier_cands[:cap_tier]
        candidates.extend(tier_cands)
        tier_stats.append({
            "segment_len": length,
            "min_occurrences": min_files,
            "segments_qualifying": len(tier_cands),
            "qualifying_bytes": sum(c.length for c in tier_cands),
            "stream_stride": stream_stride,
            "file_stride": file_stride,
        })

    candidates.sort(key=lambda c: (-c.gross_net, -c.length, -c.stream_hits))
    if len(candidates) > cap_total:
        candidates = candidates[:cap_total]

    meta = {
        **build_meta,
        "stream_bytes": stream_bytes,
        "n_files": len(paths),
        "ref_cost_bytes": ref_cost,
        "tier_stats": tier_stats,
        "candidates": len(candidates),
        "positive_gross": sum(1 for c in candidates if c.gross_net > 0),
        "caps": {"per_tier": cap_tier, "total": cap_total},
    }
    return candidates, meta


def greedy_select_nonoverlapping(
    candidates: list[MotifCandidate],
    stream: bytes,
    *,
    cfg: dict | None = None,
    ref_cost: int | None = None,
) -> tuple[list[MotifCandidate], dict]:
    """
    Sélection gloutonne avec scan à la demande (pas de liste de positions pré-calculée).
    """
    cfg = cfg or {}
    ref_cost = ref_cost if ref_cost is not None else ref_cost_from_cfg(cfg)
    stream_len = len(stream)
    if stream_len <= 0:
        return [], {}

    pool = sorted(
        [c for c in candidates if c.save_per_ref > 0 and c.gross_net > 0],
        key=lambda c: (-c.gross_net, -c.length, -c.stream_hits),
    )[: max_greedy_pool(cfg)]

    covered = bytearray(stream_len)
    selected: list[MotifCandidate] = []
    remaining = list(pool)

    while remaining:
        best: MotifCandidate | None = None
        best_positions: list[int] = []
        best_net = 0

        for cand in remaining:
            stride = effective_stride(cand.length, cfg, for_stream=True)
            usable = _find_usable_positions(stream, cand.segment, covered, stride=stride)
            if not usable:
                continue
            net = len(usable) * cand.save_per_ref - cand.catalog_cost
            if net > best_net:
                best_net = net
                best = cand
                best_positions = usable

        if best is None or best_net <= 0:
            break

        picked = MotifCandidate(
            segment=best.segment,
            length=best.length,
            tier_min_files=best.tier_min_files,
            distinct_files=best.distinct_files,
            stream_hits=len(best_positions),
            save_per_ref=best.save_per_ref,
            catalog_cost=best.catalog_cost,
            gross_net=best_net,
            positions=list(best_positions),
            selected=True,
            overlap_skipped=max(0, best.stream_hits - len(best_positions)),
        )
        _mark_covered(covered, best_positions, picked.length)
        selected.append(picked)
        remaining = [c for c in remaining if c.segment != picked.segment]

    stats = {
        "selected": len(selected),
        "selected_catalog_bytes": sum(c.catalog_cost for c in selected),
        "selected_refs": sum(c.stream_hits for c in selected),
        "selected_net_bytes": sum(c.gross_net for c in selected),
        "coverage_bytes": sum(c.stream_hits * c.length for c in selected),
        "greedy_pool": len(pool),
    }
    return selected, stats


def analyze_motifs(
    files: list[Path],
    *,
    cfg: dict | None = None,
    optimize: bool = True,
    stream: bytes | None = None,
    payloads: dict[str, bytes] | None = None,
) -> dict:
    cfg = cfg or {}
    paths = [Path(p) for p in files if Path(p).is_file()]
    if payloads is None:
        payloads = load_frame_payloads(paths)

    if stream is None:
        kind = str(cfg.get("archive_motif_lab_stream", "pnxf") or "pnxf").lower()
        if kind == "raw":
            stream, _ = read_corpus_stream(paths)
        else:
            stream, _ = build_pnx_stream(paths)

    candidates, meta = build_motif_candidates(
        paths,
        cfg=cfg,
        stream=stream,
        payloads=payloads,
    )

    selected: list[MotifCandidate] = []
    opt_stats: dict = {}
    if optimize and stream and candidates:
        selected, opt_stats = greedy_select_nonoverlapping(
            candidates,
            stream,
            cfg=cfg,
            ref_cost=int(meta.get("ref_cost_bytes") or 3),
        )

    return {
        **meta,
        "optimize": optimize,
        "candidates": candidates,
        "selected": selected,
        "selection": opt_stats,
    }


def optimized_motif_catalog(
    files: list[Path],
    *,
    cfg: dict | None = None,
    stream: bytes | None = None,
) -> tuple[list[bytes], dict]:
    paths = [Path(p) for p in files if Path(p).is_file()]
    payloads = load_frame_payloads(paths)
    if stream is None:
        stream, _pnx_meta = build_pnx_stream(paths)
    report = analyze_motifs(
        paths,
        cfg=cfg,
        optimize=True,
        stream=stream,
        payloads=payloads,
    )
    catalog = [c.segment for c in report.get("selected", []) if c.gross_net > 0]
    stats = {
        "motif_lab": {
            "candidates": len(report.get("candidates", [])),
            "selected": len(catalog),
            "ref_cost_bytes": report.get("ref_cost_bytes"),
            "stream_kind": report.get("stream_kind"),
            "n_frames": report.get("n_frames"),
            "pnxf_overhead": report.get("pnxf_overhead"),
            **(report.get("selection") or {}),
        },
        "tier_stats": report.get("tier_stats"),
    }
    return catalog, stats


def format_motif_summary(report: dict) -> str:
    sel = report.get("selection") or {}
    net = int(sel.get("selected_net_bytes") or 0)
    refs = int(sel.get("selected_refs") or 0)
    n_sel = int(sel.get("selected") or 0)
    n_cand = len(report.get("candidates") or [])
    stream_kb = int(report.get("stream_bytes") or 0) // 1024
    ref_cost = int(report.get("ref_cost_bytes") or 3)
    kind = str(report.get("stream_kind") or "pnxf")
    frames = report.get("n_frames")
    kind_label = f"PNXF ({frames} frames)" if kind == "pnxf" and frames else kind
    overhead = report.get("pnxf_overhead")
    oh_s = f", overhead PNXF {overhead} o" if overhead else ""
    caps = report.get("caps") or {}
    cap_s = ""
    if caps:
        cap_s = f" (cap {caps.get('per_tier')}/{caps.get('total')})"
    return (
        f"Flux {kind_label} {stream_kb} Ko{oh_s} · {n_cand} candidats{cap_s} · "
        f"{n_sel} retenus ({refs} refs, net {net:+d} o, ref={ref_cost} o)"
    )
