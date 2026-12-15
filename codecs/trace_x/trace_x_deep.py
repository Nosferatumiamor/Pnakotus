"""
TRACE-X deep — DORMANT (V2 expérimentale). Voir pnakotus/archive_experimental.py.

Archive solid avec dict zstd « débridé » + soup PNKI (.pnak).
Activée uniquement si archive_experimental + archive_solid_deep.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Callable

LogFn = Callable[[str], None]
StopFn = Callable[[], bool]

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pnakotus.config import load_config  # noqa: E402
from pnakotus.dict_corpus import (  # noqa: E402
    build_min_occurrence_train_files,
    compute_dict_max_bytes,
    cover_train_args,
    format_motif_tiers,
    motif_tiers_from_cfg,
    refine_dict_max_bytes,
)
from pnakotus.pnak_soup import (  # noqa: E402
    PnakSoupError,
    can_normalize_path,
    normalize_pnak_path,
)
from pnakotus.solid_archive import write_solid_corpus_bytes  # noqa: E402

import importlib.util

_tx_path = Path(__file__).resolve().parent / "trace_x.py"
_spec = importlib.util.spec_from_file_location("trace_x_runtime_deep", _tx_path)
assert _spec and _spec.loader
trace_x = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trace_x)

DICT_MIN_SIZE = trace_x.DICT_MIN_SIZE
_pick_solid_payload = trace_x._pick_solid_payload
_stage_notice_files = trace_x._stage_notice_files
_tx_log = trace_x._tx_log
fmt_size = trace_x.fmt_size
get_troncs_dir = trace_x.get_troncs_dir
now_iso = trace_x.now_iso
sha256_file = trace_x.sha256_file
short_id = trace_x.short_id
_run_zstd = trace_x._run_zstd
ZSTD_EXE = trace_x.ZSTD_EXE
ZSTD_LEVEL = trace_x.ZSTD_LEVEL

SOLID_PROFILE_DEEP = "deep"
SOLID_PROFILE_DEEP_CAS = "deep-cas"


def _probe_plain_payload_size(solid_raw: Path, output_dir: Path) -> int:
    """Taille du flux PNXF compressé en zstd sans dictionnaire (sonde)."""
    out = output_dir / "_payload_plain_probe.zst"
    cmd = [ZSTD_EXE, f"-{ZSTD_LEVEL}", "-f", "-q", str(solid_raw), "-o", str(out)]
    proc = _run_zstd(cmd)
    try:
        if proc.returncode == 0 and out.is_file():
            return out.stat().st_size
    finally:
        out.unlink(missing_ok=True)
    return solid_raw.stat().st_size if solid_raw.is_file() else 0


def compute_deep_maxdict(corpus_bytes: int, cfg: dict | None = None) -> int:
    """Taille max dict — délégué à dict_corpus (pct / unleashed / plafond Mo)."""
    size, _info = compute_dict_max_bytes(corpus_bytes, cfg or load_config())
    return size


def train_dict_deep(
    files: list[Path],
    dict_path: Path,
    *,
    maxdict: int,
    train_dir: Path,
    cfg: dict | None = None,
    log: LogFn | None = None,
) -> tuple[bool, dict]:
    """Entraîne un dict zstd (cover + motifs ≥ N occurrences)."""
    cfg = cfg or load_config()
    if not files or maxdict < DICT_MIN_SIZE:
        return False, {}

    tiers = motif_tiers_from_cfg(cfg)
    train_files, occ_stats = build_min_occurrence_train_files(
        files,
        train_dir,
        cfg=cfg,
        tiers=tiers,
    )
    tier_line = format_motif_tiers(tiers)
    if occ_stats.get("segments_qualifying", 0):
        _tx_log(
            log,
            f"  Motifs qualifiés ({tier_line}) : "
            f"{occ_stats['segments_qualifying']} segments "
            f"({occ_stats.get('qualifying_bytes', 0) // 1024} Ko)",
        )
        for ts in occ_stats.get("tier_stats") or []:
            added = int(ts.get("segments_added") or ts.get("segments_qualifying") or 0)
            seg_len = ts.get("segment_len")
            min_f = ts.get("min_occurrences")
            if added:
                _tx_log(
                    log,
                    f"    · {seg_len}o≥{min_f}f : +{added} ({ts.get('qualifying_bytes', 0)} o)",
                )
            elif seg_len and int(seg_len) >= 18:
                _tx_log(log, f"    · {seg_len}o≥{min_f}f : 0 (latents — pas de répétition exacte)")
        pruned = int(occ_stats.get("segments_pruned_subsumed") or 0)
        if pruned:
            before = int(occ_stats.get("segments_before_prune") or 0)
            _tx_log(
                log,
                f"  Élagage motifs emboîtés : {before} → {occ_stats.get('segments_qualifying', 0)} "
                f"(−{pruned} sous-motifs redondants, dict/CAS)",
            )
    else:
        _tx_log(
            log,
            f"  Aucun motif qualifié ({tier_line}) — entraînement sur corpus brut",
        )

    use_cover = bool(cfg.get("archive_dict_train_cover", True))
    if use_cover:
        cover = cover_train_args(cfg)
        cmd = [
            ZSTD_EXE,
            f"--train-cover={cover}",
            f"--maxdict={maxdict}",
            "-o",
            str(dict_path),
        ] + [str(f) for f in train_files]
        algo = f"cover ({cover})"
    else:
        cmd = [
            ZSTD_EXE,
            "--train",
            f"--maxdict={maxdict}",
            "-o",
            str(dict_path),
        ] + [str(f) for f in train_files]
        algo = "legacy --train"

    try:
        result = _run_zstd(cmd)
    except OSError as exc:
        _tx_log(log, f"  ⚠️  zstd introuvable ({ZSTD_EXE}) : {exc}")
        return False, occ_stats
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        _tx_log(log, f"  ⚠️  Entraînement dictionnaire : {err}")
        return False, occ_stats

    meta = {
        **occ_stats,
        "train_algo": algo,
        "train_files": len(train_files),
        "maxdict_bytes": maxdict,
        "motif_tiers_rule": format_motif_tiers(tiers),
    }
    if dict_path.is_file():
        meta["dict_size_bytes"] = dict_path.stat().st_size
    return dict_path.is_file(), meta


def _prepare_frame(
    src: Path,
    train_dir: Path,
) -> tuple[str, bytes, Path, dict | None, int]:
    """
    Retourne (name, frame_bytes, train_sample_path, soup_meta|None, original_size).
    """
    name = src.name
    orig_size = src.stat().st_size
    if can_normalize_path(src):
        try:
            soup, meta = normalize_pnak_path(src)
        except (OSError, PnakSoupError) as exc:
            raise PnakSoupError(f"{name} : {exc}") from exc
        sample = train_dir / name
        sample.write_bytes(soup)
        return name, soup, sample, meta, orig_size
    sample = train_dir / name
    shutil.copy2(src, sample)
    return name, sample.read_bytes(), sample, None, orig_size


def momify_solid_deep(
    source_dir: Path,
    output_dir: Path | None = None,
    force: bool = False,
    *,
    use_cas: bool | None = None,
    log: LogFn | None = None,
    should_stop: StopFn | None = None,
) -> dict:
    """
    Momification solid deep :
    - soup PNKI pour les .pnak (nom fichier hors flux)
    - dict zstd calé sur % du poids corpus (pas le plafond 112 Ko)
    - entraînement actif même sur notices TRACE déjà compressées
    """
    source_dir = Path(source_dir)
    cfg = load_config()

    files = [
        f for f in source_dir.rglob("*")
        if f.is_file()
        and f.suffix.lower() not in {".meta", ".zstd", ".bin", ".xpnak", ".zst"}
        and ".tracex" not in str(f)
    ]
    if not files:
        _tx_log(log, "Aucun fichier à momifier (deep).")
        return {"ok": 0, "fail": 0, "files": [], "format": "solid", "solid_profile": SOLID_PROFILE_DEEP}

    total_size = sum(f.stat().st_size for f in files)
    maxdict_initial, dict_plan = compute_dict_max_bytes(total_size, cfg)

    _tx_log(log, f"\nTRACE-X MOMIFY SOLID [DEEP]")
    _tx_log(log, f"  Source   : {source_dir}")
    _tx_log(log, f"  Fichiers : {len(files)}")
    _tx_log(log, f"  Taille   : {fmt_size(total_size)}")
    tiers = motif_tiers_from_cfg(cfg)
    if bool(cfg.get("archive_dict_train_cover", True)):
        _tx_log(
            log,
            f"  Entraînement : zstd cover + motifs paliers ({format_motif_tiers(tiers)})",
        )

    if output_dir is None:
        output_dir = source_dir.parent / f"{source_dir.name}.momified"
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    train_dir = output_dir / "_deep_train"
    if train_dir.is_dir():
        shutil.rmtree(train_dir, ignore_errors=True)
    train_dir.mkdir(parents=True, exist_ok=True)

    tronc_id = "00000000"
    dict_path: Path | None = None
    tronc_dir: Path | None = None
    corpus = sorted(files, key=lambda p: p.name.lower())

    if should_stop and should_stop():
        shutil.rmtree(train_dir, ignore_errors=True)
        return {"ok": 0, "fail": 0, "cancelled": True, "files": [], "format": "solid", "solid_profile": SOLID_PROFILE_DEEP}

    frames: list[tuple[str, bytes]] = []
    train_samples: list[Path] = []
    results: list[dict] = []
    n_fail = 0

    for src in corpus:
        if should_stop and should_stop():
            break
        try:
            name, frame_bytes, sample_path, soup_meta, orig_size = _prepare_frame(src, train_dir)
        except PnakSoupError as exc:
            _tx_log(log, f"  ✗ {exc}")
            n_fail += 1
            results.append({
                "original": src.name,
                "ok": False,
                "error": str(exc),
            })
            continue
        frames.append((name, frame_bytes))
        train_samples.append(sample_path)
        orig_hash = sha256_file(src)
        entry: dict = {
            "original": src.name,
            "original_size": orig_size,
            "original_hash": orig_hash,
            "ok": True,
        }
        if soup_meta:
            entry["soup"] = soup_meta
        results.append(entry)

    if not frames:
        shutil.rmtree(train_dir, ignore_errors=True)
        return {"ok": 0, "fail": n_fail, "files": results, "format": "solid", "solid_profile": SOLID_PROFILE_DEEP}

    solid_raw = output_dir / "solid_corpus_deep.bin"
    _tx_log(log, f"\n  Construction flux PNXF deep ({len(frames)} frames)...")
    try:
        raw_size = write_solid_corpus_bytes(frames, solid_raw)
    except (OSError, ValueError) as exc:
        shutil.rmtree(train_dir, ignore_errors=True)
        _tx_log(log, f"  ✗ Corpus deep : {exc}")
        return {"ok": 0, "fail": len(files), "error": str(exc), "files": [], "format": "solid", "solid_profile": SOLID_PROFILE_DEEP}

    payload_plain = _probe_plain_payload_size(solid_raw, output_dir)
    maxdict, dict_plan = refine_dict_max_bytes(
        maxdict_initial,
        total_size,
        cfg,
        payload_plain_bytes=payload_plain,
        pnx_raw_bytes=raw_size,
        plan=dict_plan,
    )
    _tx_log(
        log,
        f"  Payload plain (sonde zstd) : {fmt_size(payload_plain)} "
        f"← flux PNXF {fmt_size(raw_size)}",
    )
    _tx_log(
        log,
        f"  Dict max   : {fmt_size(maxdict)} "
        f"(initial {fmt_size(maxdict_initial)}"
        + (
            f" — {', '.join(dict_plan.get('limits_applied', []))}"
            if dict_plan.get("limits_applied")
            else ""
        )
        + ")",
    )

    train_meta: dict = {}
    if len(train_samples) >= 5:
        tronc_id = short_id()
        tronc_dir = get_troncs_dir() / tronc_id
        tronc_dir.mkdir(parents=True, exist_ok=True)
        dict_path = tronc_dir / "dict.zstd"
        _tx_log(log, f"\n  Entraînement tronc deep {tronc_id} ({len(train_samples)} échantillons)...")
        ok_train, train_meta = train_dict_deep(
            train_samples,
            dict_path,
            maxdict=maxdict,
            train_dir=train_dir,
            cfg=cfg,
            log=log,
        )
        if not ok_train:
            _tx_log(log, "  Entraînement échoué — compression sans dictionnaire.")
            dict_path = None
            tronc_id = "00000000"
            train_meta = {}
            shutil.rmtree(tronc_dir, ignore_errors=True)
            tronc_dir = None
    else:
        _tx_log(log, f"  ⚠️  Corpus < 5 fichiers — dict deep désactivé.")
        train_meta = {}

    solid_profile = SOLID_PROFILE_DEEP
    cas_meta: dict | None = None

    if (use_cas if use_cas is not None else bool(cfg.get("archive_solid_cas"))):
        from pnakotus.solid_cas import pick_cas_or_plain_payload

        _tx_log(log, "\n  PNAK-CHUNK — motifs refs/literals (paliers dict)…")
        (
            payload_path,
            comp_size,
            payload_arc,
            payload_codec,
            codebook_used,
            solid_profile,
            cas_meta,
        ) = pick_cas_or_plain_payload(
            solid_raw,
            output_dir,
            dict_path,
            pick_plain_fn=_pick_solid_payload,
            run_zstd=_run_zstd,
            zstd_exe=ZSTD_EXE,
            zstd_level=ZSTD_LEVEL,
            log=log,
            cfg=cfg,
            motif_files=train_samples,
        )
    else:
        payload_path, comp_size, payload_arc, payload_codec, codebook_used = _pick_solid_payload(
            solid_raw, output_dir, dict_path, log,
        )

    solid_raw.unlink(missing_ok=True)
    shutil.rmtree(train_dir, ignore_errors=True)

    if codebook_used and dict_path and dict_path.exists() and tronc_dir:
        codebook_dir = output_dir / "codebook"
        codebook_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dict_path, codebook_dir / "dict.zstd")
        actual_dict = dict_path.stat().st_size
        tronc_meta = {
            "id": tronc_id,
            "created_at": now_iso(),
            "dict_size": actual_dict,
            "dict_max_bytes": maxdict,
            "dict_plan": dict_plan,
            "dict_train": train_meta,
            "corpus_files": len(corpus),
            "corpus_size": total_size,
            "solid_profile": solid_profile,
        }
        (tronc_dir / "meta.json").write_text(
            json.dumps(tronc_meta, indent=2, ensure_ascii=False), encoding="utf-8",
        )
    elif tronc_dir and tronc_dir.is_dir() and not codebook_used:
        shutil.rmtree(tronc_dir, ignore_errors=True)
        tronc_id = "00000000"

    ratio_global = comp_size / total_size * 100 if total_size > 0 else 0
    global_ratio = comp_size / total_size * 100 if total_size > 0 else 100.0
    for entry in results:
        if entry.get("ok"):
            entry["ratio"] = global_ratio
            entry["momified_at"] = now_iso()

    n_ok = sum(1 for r in results if r.get("ok"))
    profile_label = "DEEP-CAS" if solid_profile == SOLID_PROFILE_DEEP_CAS else "DEEP"
    _tx_log(log, f"\n  Original   : {fmt_size(total_size)}")
    _tx_log(log, f"  Flux PNXF  : {fmt_size(raw_size)}")
    _tx_log(log, f"  Payload    : {fmt_size(comp_size)} ({ratio_global:.1f}%) [{payload_codec}]")
    if cas_meta:
        _tx_log(
            log,
            f"  CAS        : {cas_meta.get('unique_chunks')} uniques / "
            f"{cas_meta.get('chunk_count')} chunks "
            f"(dedup {cas_meta.get('dedup_bytes', 0) // 1024} Ko)",
        )
    if codebook_used and dict_path:
        _tx_log(log, f"  Dict       : {fmt_size(dict_path.stat().st_size)} (max {fmt_size(maxdict)})")
    _tx_log(log, f"\nTRACE-X MOMIFY SOLID [{profile_label}] TERMINÉ ✓")

    out: dict = {
        "ok": n_ok,
        "fail": n_fail,
        "output_dir": str(output_dir),
        "tronc_id": tronc_id if codebook_used else None,
        "files": results,
        "total_orig": total_size,
        "total_comp": comp_size,
        "solid_raw_bytes": raw_size,
        "payload_path": str(payload_path),
        "payload_arc": payload_arc,
        "payload_codec": payload_codec,
        "codebook_used": codebook_used,
        "format": "solid",
        "solid_profile": solid_profile,
        "dict_max_bytes": maxdict,
        "dict_size_bytes": dict_path.stat().st_size if dict_path and dict_path.is_file() else 0,
        "dict_plan": dict_plan,
        "dict_train": train_meta,
    }
    if cas_meta:
        out["cas"] = cas_meta
    return out


def momify_files_solid_deep(
    file_paths: list[Path],
    output_dir: Path | None = None,
    *,
    force: bool = True,
    log: LogFn | None = None,
    should_stop: StopFn | None = None,
) -> dict:
    """API programme — liste de notices → solid deep."""
    from pnakotus.paths import WORK, ensure_runtime_dirs

    ensure_runtime_dirs()
    paths = [Path(p).resolve() for p in file_paths if Path(p).is_file()]
    if not paths:
        return {"ok": 0, "fail": 0, "files": [], "error": "Aucun fichier", "format": "solid", "solid_profile": SOLID_PROFILE_DEEP}

    staging = WORK / "archive_staging_deep" / short_id()
    try:
        staged, source_map = _stage_notice_files(paths, staging)
        if not staged:
            return {"ok": 0, "fail": 0, "files": [], "error": "Staging vide", "format": "solid", "solid_profile": SOLID_PROFILE_DEEP}
        result = momify_solid_deep(
            staging,
            output_dir=output_dir,
            force=force,
            log=log,
            should_stop=should_stop,
        )
        result["source_map"] = source_map
        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def momify_files_solid_auto(
    file_paths: list[Path],
    output_dir: Path | None = None,
    *,
    deep: bool = False,
    force: bool = True,
    log: LogFn | None = None,
    should_stop: StopFn | None = None,
) -> dict:
    """Route vers standard ou deep selon le flag."""
    if deep:
        return momify_files_solid_deep(
            file_paths,
            output_dir=output_dir,
            force=force,
            log=log,
            should_stop=should_stop,
        )
    return trace_x.momify_files_solid(
        file_paths,
        output_dir=output_dir,
        force=force,
        log=log,
        should_stop=should_stop,
    )
