"""Scratch d'encodage (data/work) — repartir de zéro et vider le cache en fin de batch."""

from __future__ import annotations

import shutil
from pathlib import Path

from pnakotus.paths import ENCODED, WORK, ensure_runtime_dirs

TRACE_C_WORK = WORK / "trace_c"
TRACE_C_OUT = WORK / "trace_c_out"
TRACE_C_TEXT_SCRATCH = TRACE_C_WORK / "_text"


def encode_stems(src: Path, notice_stem: str) -> list[str]:
    seen: list[str] = []
    for raw in (src.stem, notice_stem):
        s = (raw or "").strip()
        if s and s not in seen:
            seen.append(s)
    return seen


def trace_c_text_scratch_dir(src: Path) -> Path:
    ensure_runtime_dirs()
    return TRACE_C_TEXT_SCRATCH / src.stem


def _rmtree(path: Path) -> bool:
    if not path.exists():
        return False
    shutil.rmtree(path, ignore_errors=True)
    return True


def _unlink(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        path.unlink()
    except OSError:
        return False
    return True


def _prune_empty_dir(path: Path) -> None:
    try:
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    except OSError:
        pass


def reset_encode_scratch(
    src: Path,
    codec: str,
    *,
    notice_stem: str = "",
    out_dir: Path | None = None,
) -> int:
    """Efface le travail intermédiaire d'un encodage précédent pour ce fichier."""
    ensure_runtime_dirs()
    removed = 0
    stems = encode_stems(src, notice_stem or src.stem)

    if codec == "TRACE-C":
        if TRACE_C_WORK.is_dir():
            for stem in stems:
                for work_dir in TRACE_C_WORK.glob(f"enc_{stem}_*"):
                    if _rmtree(work_dir):
                        removed += 1
                album_work = TRACE_C_WORK / f"album_{stem}"
                if _rmtree(album_work):
                    removed += 1
                scratch = TRACE_C_TEXT_SCRATCH / stem
                if _rmtree(scratch):
                    removed += 1
        for base in (ENCODED / "text_extract", (out_dir / "text_extract") if out_dir else None):
            if base is None or not base.is_dir():
                continue
            for stem in stems:
                if _unlink(base / f"{stem}_text.json"):
                    removed += 1
            _prune_empty_dir(base)

    elif codec == "TRACE-E":
        for stem in stems:
            if _rmtree(WORK / "trace_e" / f"enc_{stem}"):
                removed += 1

    elif codec == "TRACE-D":
        te = WORK / "trace_d"
        for stem in stems:
            for prefix in ("enc_", "arc_"):
                if _rmtree(te / f"{prefix}{stem}"):
                    removed += 1

    elif codec == "TRACE-B":
        if _rmtree(WORK / "trace_b"):
            removed += 1

    elif codec == "TRACE-V":
        if _rmtree(WORK / "trace_v" / "encode_work"):
            removed += 1

    return removed


def flush_encode_work_cache() -> int:
    """Vide les caches d'encodage après un batch (ne touche pas aux dec_* decode)."""
    ensure_runtime_dirs()
    removed = 0

    if TRACE_C_WORK.is_dir():
        for entry in list(TRACE_C_WORK.iterdir()):
            if entry.is_dir() and (
                entry.name.startswith("enc_")
                or entry.name.startswith("album_")
                or entry.name == "_text"
            ):
                if _rmtree(entry):
                    removed += 1

    if TRACE_C_OUT.is_dir():
        shutil.rmtree(TRACE_C_OUT, ignore_errors=True)
        TRACE_C_OUT.mkdir(parents=True, exist_ok=True)
        removed += 1

    te = WORK / "trace_e"
    if te.is_dir():
        for entry in list(te.iterdir()):
            if entry.is_dir() and entry.name.startswith("enc_"):
                if _rmtree(entry):
                    removed += 1

    td = WORK / "trace_d"
    if td.is_dir():
        for entry in list(td.iterdir()):
            if entry.is_dir() and (
                entry.name.startswith("enc_") or entry.name.startswith("arc_")
            ):
                if _rmtree(entry):
                    removed += 1

    if _rmtree(WORK / "trace_b"):
        removed += 1

    if _rmtree(WORK / "trace_v" / "encode_work"):
        removed += 1

    legacy_text = ENCODED / "text_extract"
    if _rmtree(legacy_text):
        removed += 1

    for out_dir in (WORK / "trace_e_out", WORK / "trace_d_out", WORK / "trace_b_out"):
        if out_dir.is_dir():
            shutil.rmtree(out_dir, ignore_errors=True)
            out_dir.mkdir(parents=True, exist_ok=True)
            removed += 1

    return removed
