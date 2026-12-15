"""Dict corpus — DORMANT (V2 expérimentale). Voir pnakotus/archive_experimental.py.

Préparation corpus d'entraînement dictionnaire zstd (archive deep / cover motifs).
"""

from __future__ import annotations

from pathlib import Path

# Plus le motif est court, plus il doit être vu dans de nombreux fichiers distincts.
DEFAULT_MOTIF_TIERS: tuple[tuple[int, int], ...] = (
    (32, 2),
    (30, 2),
    (28, 2),
    (26, 2),
    (24, 2),
    (22, 2),
    (20, 2),
    (18, 2),
    (16, 2),
    (14, 2),
    (12, 2),
    (10, 3),
    (8, 3),
    (6, 4),
    (4, 5),
)
MIN_MOTIF_LEN = 4


def motif_tiers_from_cfg(cfg: dict) -> list[tuple[int, int]]:
    """
    Palier (longueur octets, min fichiers distincts).
    Fusionne la config user avec DEFAULT_MOTIF_TIERS pour les longueurs manquantes
    (ex. paliers 18–32o ajoutés sans écraser ~/.pnakotus/config.json).
    """
    raw = cfg.get("archive_dict_motif_tiers")
    by_len: dict[int, int] = {length: min_occ for length, min_occ in DEFAULT_MOTIF_TIERS}
    if raw:
        for item in raw:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            length = max(MIN_MOTIF_LEN, int(item[0]))
            min_occ = max(2, int(item[1]))
            by_len[length] = min_occ
    if by_len:
        return sorted(by_len.items(), key=lambda x: -x[0])
    legacy_occ = max(2, int(cfg.get("archive_dict_min_segment_occurrences", 2)))
    legacy_len = max(MIN_MOTIF_LEN, int(cfg.get("archive_dict_motif_segment_len", 16)))
    return [(legacy_len, legacy_occ)]


def format_motif_tiers(tiers: list[tuple[int, int]]) -> str:
    return ", ".join(f"{length}o≥{min_occ}f" for length, min_occ in tiers)


def compute_dict_max_bytes(corpus_bytes: int, cfg: dict) -> tuple[int, dict]:
    """
    Calcule la taille max du dict zstd pour un lot.

    Mode « unleashed » (défaut deep) : cible jusqu'à ``archive_dict_corpus_pct_max`` %
    du corpus, plafonnée par ``archive_dict_max_mb``.
    """
    from pnakotus.config import default_config

    base = default_config()
    pct = float(cfg.get("archive_dict_corpus_pct", base["archive_dict_corpus_pct"]))
    pct_max = float(cfg.get("archive_dict_corpus_pct_max", base["archive_dict_corpus_pct_max"]))
    max_mb = float(cfg.get("archive_dict_max_mb", base["archive_dict_max_mb"]))
    min_kb = float(cfg.get("archive_dict_min_kb", base["archive_dict_min_kb"]))
    unleashed = bool(cfg.get("archive_dict_unleashed", base["archive_dict_unleashed"]))
    zstd_min = 4096

    cap = int(max_mb * 1024 * 1024)
    floor = max(zstd_min, int(min_kb * 1024))
    corpus = max(0, int(corpus_bytes))

    if corpus <= 0:
        return floor, {"pct_used": pct, "pct_max": pct_max, "unleashed": unleashed}

    if unleashed:
        pct_used = pct_max
        raw = int(corpus * pct_max / 100.0)
    else:
        pct_used = pct
        raw = int(corpus * pct / 100.0)

    target = min(cap, max(floor, raw))
    target = min(target, corpus)
    return target, {
        "pct_used": pct_used,
        "pct_max": pct_max,
        "unleashed": unleashed,
        "cap_bytes": cap,
        "floor_bytes": floor,
        "dict_max_initial": target,
    }


def refine_dict_max_bytes(
    initial_max: int,
    corpus_bytes: int,
    cfg: dict,
    *,
    payload_plain_bytes: int | None = None,
    pnx_raw_bytes: int | None = None,
    plan: dict | None = None,
) -> tuple[int, dict]:
    """
    Plafond adaptatif pour petits lots / dict proportionné au payload zstd plain.

    - corpus < ``archive_dict_small_corpus_mb`` → max ``archive_dict_small_corpus_pct_max`` %
    - dict max ≤ ``archive_dict_max_payload_ratio`` × taille payload zstd sans dict
    """
    from pnakotus.config import default_config

    base = default_config()
    out = dict(plan or {})
    zstd_min = 4096
    target = max(zstd_min, int(initial_max))
    corpus = max(0, int(corpus_bytes))
    limits_applied: list[str] = []

    small_mb = float(cfg.get("archive_dict_small_corpus_mb", base["archive_dict_small_corpus_mb"]))
    if corpus > 0 and corpus < int(small_mb * 1024 * 1024):
        small_pct = float(
            cfg.get("archive_dict_small_corpus_pct_max", base["archive_dict_small_corpus_pct_max"])
        )
        small_cap = max(zstd_min, int(corpus * small_pct / 100.0))
        if small_cap < target:
            target = small_cap
            limits_applied.append(f"petit lot (<{small_mb:g} Mo) → {small_pct:g} % sources")
            out["small_corpus_cap"] = small_cap

    if payload_plain_bytes and int(payload_plain_bytes) > 0:
        ratio = float(cfg.get("archive_dict_max_payload_ratio", base["archive_dict_max_payload_ratio"]))
        payload_cap = max(zstd_min, int(int(payload_plain_bytes) * ratio))
        if payload_cap < target:
            target = payload_cap
            limits_applied.append(f"≤{ratio:.0%} payload plain zstd ({payload_plain_bytes // 1024} Ko)")
            out["payload_ratio_cap"] = payload_cap
            out["payload_plain_bytes"] = int(payload_plain_bytes)

    if pnx_raw_bytes:
        out["pnx_raw_bytes"] = int(pnx_raw_bytes)

    out["dict_max_initial"] = int(initial_max)
    out["dict_max_final"] = target
    out["limits_applied"] = limits_applied
    return target, out


def _stride_for_segment(segment_len: int, stride: int | None) -> int:
    if stride is not None:
        return max(1, int(stride))
    segment_len = max(MIN_MOTIF_LEN, int(segment_len))
    if segment_len >= 24:
        return max(1, segment_len // 8)
    if segment_len >= 12:
        return max(1, segment_len // 4)
    return max(2, segment_len // 2)


def _scan_motif_tier(
    files: list[Path],
    segment_len: int,
    min_occurrences: int,
    *,
    stride: int | None = None,
) -> tuple[list[bytes], dict]:
    segment_len = max(MIN_MOTIF_LEN, int(segment_len))
    min_occurrences = max(2, int(min_occurrences))
    step = _stride_for_segment(segment_len, stride)

    per_seg_files: dict[bytes, set[str]] = {}
    for fp in files:
        fp = Path(fp)
        if not fp.is_file():
            continue
        try:
            data = fp.read_bytes()
        except OSError:
            continue
        if len(data) < segment_len:
            continue
        seen: set[bytes] = set()
        for i in range(0, len(data) - segment_len + 1, step):
            seg = data[i : i + segment_len]
            if seg in seen:
                continue
            seen.add(seg)
            per_seg_files.setdefault(seg, set()).add(fp.name)

    qualifying = [seg for seg, names in per_seg_files.items() if len(names) >= min_occurrences]
    return qualifying, {
        "segment_len": segment_len,
        "min_occurrences": min_occurrences,
        "unique_segments_scanned": len(per_seg_files),
        "segments_qualifying": len(qualifying),
        "qualifying_bytes": sum(len(s) for s in qualifying),
        "scan_stride": step,
    }


def prune_subsumed_motifs(motifs: list[bytes]) -> tuple[list[bytes], int]:
    """
    Retire les motifs contenus dans un motif plus long déjà retenu.
    Évite l'explosion 32o/30o/28o… sur le même préfixe PNKI pour le dict.
    """
    unique = sorted(set(motifs), key=lambda m: (-len(m), m))
    kept: list[bytes] = []
    dropped = 0
    for motif in unique:
        if any(motif in longer for longer in kept):
            dropped += 1
            continue
        kept.append(motif)
    return kept, dropped


def collect_motif_catalog(
    files: list[Path],
    *,
    tiers: list[tuple[int, int]] | None = None,
    cfg: dict | None = None,
    stride: int | None = None,
) -> tuple[list[bytes], dict]:
    """
    Catalogue de motifs byte (paliers 16o, 12o, 8o…) vus dans ≥ N fichiers distincts.
    Même critère que l'entraînement dict — réutilisable pour CAS refs/literals.
    """
    if tiers is None:
        tiers = motif_tiers_from_cfg(cfg or {})

    collected: list[bytes] = []
    seen_exact: set[bytes] = set()
    tier_stats: list[dict] = []

    for length, min_occ in tiers:
        segs, tier_info = _scan_motif_tier(files, length, min_occ, stride=stride)
        added = 0
        for seg in segs:
            if seg in seen_exact:
                continue
            seen_exact.add(seg)
            collected.append(seg)
            added += 1
        tier_stats.append({**tier_info, "segments_added": added})

    stats = {
        "motif_tiers": [{"len": a, "min_files": b} for a, b in tiers],
        "tier_stats": tier_stats,
        "segments_qualifying": len(collected),
        "qualifying_bytes": sum(len(s) for s in collected),
    }
    cfg = cfg or {}
    if collected and bool(cfg.get("archive_dict_motif_prune_subsumed", True)):
        pruned, dropped = prune_subsumed_motifs(collected)
        stats["segments_before_prune"] = len(collected)
        stats["segments_pruned_subsumed"] = dropped
        collected = pruned
        stats["segments_qualifying"] = len(collected)
        stats["qualifying_bytes"] = sum(len(s) for s in collected)
    return collected, stats


def build_min_occurrence_train_files(
    files: list[Path],
    out_dir: Path,
    *,
    min_occurrences: int = 2,
    segment_len: int = 16,
    stride: int | None = None,
    tiers: list[tuple[int, int]] | None = None,
    cfg: dict | None = None,
) -> tuple[list[Path], dict]:
    """
    Motifs byte vus dans ≥ N **fichiers distincts**, avec paliers :
    plus le motif est court, plus N est élevé (anti-bruit).
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if tiers is None:
        if cfg is not None:
            tiers = motif_tiers_from_cfg(cfg)
        else:
            tiers = [(max(MIN_MOTIF_LEN, segment_len), max(2, min_occurrences))]

    collected, stats = collect_motif_catalog(files, tiers=tiers, stride=stride)

    motif_path = out_dir / "_repeated_motifs.bin"
    if collected:
        motif_path.write_bytes(b"".join(collected))
        train_files = list(files) + [motif_path]
        stats["motif_file"] = str(motif_path)
    else:
        motif_path.unlink(missing_ok=True)
        train_files = list(files)
        stats["motif_file"] = None

    return train_files, stats


def cover_train_args(cfg: dict) -> str:
    """Paramètres ``--train-cover=...`` pour zstd."""
    d = int(cfg.get("archive_dict_cover_d", 8))
    k = int(cfg.get("archive_dict_cover_k", 0))
    steps = int(cfg.get("archive_dict_cover_steps", 40))
    split = int(cfg.get("archive_dict_cover_split", 80))
    parts = [f"d={d}", f"steps={steps}", f"split={split}"]
    if k > 0:
        parts.insert(0, f"k={k}")
    return ",".join(parts)
