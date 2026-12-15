"""
ARCHIVE production — concat PNXF + manifeste dans un tar, compressé en zstd.

Sortie : ``Archive001-DD-MM-YY.tar.zst`` (extension zstd standard pour tar compressé).
Pas d'entraînement de dictionnaire ; le but est de regrouper proprement les notices.
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import tarfile
from datetime import datetime
from pathlib import Path

from pnakotus.output_batches import make_archive_batch_name
from pnakotus.paths import WORK, ensure_runtime_dirs, tool
from pnakotus.solid_archive import sha256_file, write_solid_corpus

ARCHIVE_SIMPLE_SUFFIX = ".tar.zst"
ARCHIVE_SIMPLE_FORMAT = "pnakotus-archive-simple"
MANIFEST_NAME = "manifest.json"
CORPUS_NAME = "corpus.pnxf"

_ZSTD_LOCAL = tool("zstd", "zstd.exe")
ZSTD_EXE = str(_ZSTD_LOCAL) if _ZSTD_LOCAL.exists() else "zstd"
ZSTD_LEVEL = 19
CREATE_NO_WINDOW = 0x08000000 if __import__("os").name == "nt" else 0


def _run_zstd(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
    )


def make_simple_archive_paths(archived_root: Path) -> tuple[Path, str, Path]:
    ensure_runtime_dirs()
    archived_root = Path(archived_root)
    archived_root.mkdir(parents=True, exist_ok=True)
    batch_id = make_archive_batch_name(archived_root)
    archive_file = archived_root / f"{batch_id}{ARCHIVE_SIMPLE_SUFFIX}"
    staging = WORK / "archive_simple" / batch_id
    staging.mkdir(parents=True, exist_ok=True)
    return archive_file, batch_id, staging


def _zstd_size(path: Path) -> int:
    proc = subprocess.run([ZSTD_EXE, *_level_args(), "--long=27", "-c", "-q", str(path)],
                          capture_output=True, creationflags=CREATE_NO_WINDOW)
    return len(proc.stdout) if proc.returncode == 0 else 1 << 62


def _level_args() -> list[str]:
    """Niveau zstd choisi dans la page ARCHIVE (19 par défaut ; 22 demande --ultra)."""
    try:
        from pnakotus.config import load_config

        lvl = int(load_config().get("archive_zstd_level", ZSTD_LEVEL))
    except (ValueError, TypeError, OSError):
        lvl = ZSTD_LEVEL
    lvl = max(1, min(22, lvl))
    return ["--ultra", f"-{lvl}"] if lvl > 19 else [f"-{lvl}"]


def _source_image(notice: str) -> str | None:
    """L'image d'origine d'une notice encodée ici : l'aperçu d'une archive la montre sans rien décompresser."""
    try:
        p = Path(notice)
        idx = p.parent / ".sources.json"
        info = json.loads(idx.read_text(encoding="utf-8")).get(p.name, {}) if idx.is_file() else {}
        return str(info["source_path"]) if info.get("source_path") else None
    except (OSError, ValueError, KeyError):
        return None


def _stage_notice_files(paths: list[Path], staging: Path) -> tuple[list[Path], dict[str, str]]:
    staging = Path(staging)
    staging.mkdir(parents=True, exist_ok=True)
    staged: list[Path] = []
    source_map: dict[str, str] = {}
    for src in paths:
        src = Path(src).resolve()
        if not src.is_file():
            continue
        dst = staging / src.name
        if dst.resolve() != src:
            shutil.copy2(src, dst)
        staged.append(dst)
        source_map[dst.name] = str(src)
        source_map[str(src)] = str(src)
    return staged, source_map


def build_simple_manifest(
    *,
    batch_id: str,
    pending_rows: list[dict],
    source_map: dict[str, str],
    pnxf_bytes: int,
    archive_bytes: int,
) -> dict:
    files_out: list[dict] = []
    for i, row in enumerate(pending_rows, 1):
        src = str(row.get("full_path") or "")
        files_out.append({
            "index": i,
            "source_path": src,
            "source_name": row.get("name") or Path(src).name,
            "staged_name": Path(src).name,
            "codec": row.get("codec"),
            "type": row.get("type"),
            "star_rating": row.get("star_rating"),
            "original_hash": sha256_file(Path(src)) if src and Path(src).is_file() else None,
            "source_image": _source_image(src) if src else None,
            "original_size": int(row.get("sizeB") or 0) or (Path(src).stat().st_size if src and Path(src).is_file() else 0),
        })
    total_orig = sum(int(f.get("original_size") or 0) for f in files_out)
    return {
        "format": ARCHIVE_SIMPLE_FORMAT,
        "version": 1,
        "batch_id": batch_id,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "container": ARCHIVE_SIMPLE_SUFFIX,
        "payload_arc": CORPUS_NAME,
        "payload_codec": "pnxf+zstd",
        "codebook_used": False,
        "codebook_external": False,
        "n_files": len(files_out),
        "total_original_bytes": total_orig,
        "solid_uncompressed_bytes": pnxf_bytes,
        "total_compressed_bytes": archive_bytes,
        "files": files_out,
        "extraction": "full_demomify_only",
    }


def pack_simple_archive(
    staging_dir: Path,
    manifest: dict,
    archive_file: Path,
    *,
    corpus_path: Path,
) -> int:
    staging_dir = Path(staging_dir)
    archive_file = Path(archive_file)
    archive_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_path = staging_dir / MANIFEST_NAME
    # dans l'archive : JSON compact (l'indentation coûtait de la place pour rien)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tar_path = staging_dir / "_pack.tar"
    try:
        with tarfile.open(tar_path, "w") as tar:
            tar.add(manifest_path, arcname=MANIFEST_NAME)
            tar.add(Path(corpus_path), arcname=CORPUS_NAME)
        proc = _run_zstd([
            ZSTD_EXE, *_level_args(), "--long=27", "-f", "-q",
            str(tar_path), "-o", str(archive_file),
        ])
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "zstd pack failed").strip()
            raise RuntimeError(err)
        return archive_file.stat().st_size
    finally:
        tar_path.unlink(missing_ok=True)


def momify_simple_concat(
    file_paths: list[Path],
    output_dir: Path,
    *,
    log=None,
) -> dict:
    """Concatène les notices en flux PNXF (sans soup / dict)."""
    paths = [Path(p).resolve() for p in file_paths if Path(p).is_file()]
    if not paths:
        return {"ok": 0, "fail": 0, "files": [], "error": "Aucun fichier", "format": "simple"}

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    staging = output_dir / "_stage"
    if staging.is_dir():
        shutil.rmtree(staging, ignore_errors=True)
    staged, source_map = _stage_notice_files(paths, staging)

    entries = [(p.name, p) for p in sorted(staged, key=lambda x: x.name.lower())]
    corpus_path = output_dir / CORPUS_NAME
    total_orig = sum(p.stat().st_size for p in staged)
    try:
        pnxf_bytes = write_solid_corpus(entries, corpus_path)
        if any(p.suffix.lower() == ".ecdc" for p in staged):
            # le recodage des sons TRACE-A gagne 1 à 3 % par notice, mais casse les longues répétitions entre
            # notices proches (même son à plusieurs débits) que zstd sait exploiter : on garde le corpus qui se
            # compresse le mieux
            plain = output_dir / "_plain.pnxf"
            plain_bytes = write_solid_corpus(entries, plain, shrink=False)
            if _zstd_size(plain) <= _zstd_size(corpus_path):
                plain.replace(corpus_path)
                pnxf_bytes = plain_bytes
                if log:
                    log("  Sons TRACE-A : gardés tels quels (mieux compressés ensemble)")
            else:
                plain.unlink(missing_ok=True)
                if log:
                    log("  Sons TRACE-A : codes recodés (mélange de contextes)")
    except (OSError, ValueError) as exc:
        shutil.rmtree(staging, ignore_errors=True)
        return {"ok": 0, "fail": len(paths), "error": str(exc), "files": [], "format": "simple"}

    results = []
    for p in staged:
        orig = source_map.get(p.name, str(p))
        results.append({
            "original": p.name,
            "original_size": p.stat().st_size,
            "original_hash": sha256_file(p),
            "ok": True,
        })

    if log:
        n_unique = len({r["original_hash"] for r in results})
        dup = f", {len(entries) - n_unique} doublon(s) stocké(s) une seule fois" if n_unique < len(entries) else ""
        log(f"  Flux PNXF : {pnxf_bytes // 1024} Ko ({len(entries)} notices{dup})")

    shutil.rmtree(staging, ignore_errors=True)
    return {
        "ok": len(results),
        "fail": 0,
        "files": results,
        "total_orig": total_orig,
        "total_comp": pnxf_bytes,
        "pnxf_bytes": pnxf_bytes,
        "corpus_path": str(corpus_path),
        "source_map": source_map,
        "format": "simple",
        "codebook_used": False,
    }


def _decompress_archive_tar(archive_file: Path, tar_path: Path) -> None:
    proc = _run_zstd([ZSTD_EXE, "-d", "-f", "-q", str(archive_file), "-o", str(tar_path)])
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "zstd unpack failed").strip()
        raise RuntimeError(err)


def read_archive_manifest(archive_file: Path) -> dict | None:
    """Lit manifest.json depuis .tar.zst ou .pnakz (legacy expérimental)."""
    archive_file = Path(archive_file)
    if not archive_file.is_file():
        return None
    name = archive_file.name.lower()
    if name.endswith(ARCHIVE_SIMPLE_SUFFIX):
        try:
            from pnakotus.archive_extract import peek_archive_manifest

            return peek_archive_manifest(archive_file)
        except (OSError, RuntimeError, json.JSONDecodeError):
            return None
    if name.endswith(".pnakz"):
        from pnakotus.archive_bundle import unpack_pnakz

        import tempfile

        tmp = Path(tempfile.mkdtemp(prefix="pnak_manifest_"))
        try:
            unpack_pnakz(archive_file, tmp)
            mp = tmp / MANIFEST_NAME
            if mp.is_file():
                return json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, RuntimeError, json.JSONDecodeError):
            return None
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return None


def list_archive_member_names(archive_file: Path) -> list[str]:
    mf = read_archive_manifest(archive_file)
    if not mf:
        return []
    return [
        str(item.get("source_name") or item.get("staged_name") or f"#{item.get('index')}")
        for item in mf.get("files") or []
    ]


def is_archive_container(path: Path) -> bool:
    p = Path(path)
    n = p.name.lower()
    return n.endswith(ARCHIVE_SIMPLE_SUFFIX) or n.endswith(".pnakz")
