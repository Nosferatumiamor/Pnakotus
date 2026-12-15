"""Extraction de notices depuis une archive .tar.zst (mode simple)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tarfile
import threading
from collections.abc import Callable
from pathlib import Path

from pnakotus.archive_simple import (
    ARCHIVE_SIMPLE_SUFFIX,
    CORPUS_NAME,
    MANIFEST_NAME,
    ZSTD_EXE,
    read_archive_manifest,
)
from pnakotus.paths import WORK, ensure_runtime_dirs
from pnakotus.solid_archive import ALIAS_FRAME, iter_solid_frames, sha256_file

_CREATE_NO_WINDOW = 0x08000000 if __import__("os").name == "nt" else 0
_CORPUS_INDEX: dict[str, dict[str, bytes]] = {}
_MANIFEST_RAM: dict[str, dict] = {}
_CACHE_LOCKS: dict[str, threading.Lock] = {}
_CACHE_LOCKS_GUARD = threading.Lock()


def _manifest_ram_key(archive_file: Path) -> str:
    archive_file = Path(archive_file).resolve()
    st = archive_file.stat()
    return f"{archive_file}|{st.st_size}|{st.st_mtime_ns}"


def _stream_manifest_json(
    archive_file: Path,
    *,
    log: Callable[[str, str], None] | None = None,
    timeout: int = 60,
) -> dict:
    """Lit manifest.json via zstd -c | tar (sans écrire le .tar sur disque)."""
    archive_file = Path(archive_file).resolve()
    if log:
        kb = archive_file.stat().st_size // 1024
        log("info", f"Archive — lecture manifeste en flux ({kb} Ko zstd)…")
    proc = subprocess.Popen(
        [ZSTD_EXE, "-d", "-c", "-q", str(archive_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_CREATE_NO_WINDOW,
    )
    if proc.stdout is None:
        raise RuntimeError("zstd flux indisponible")
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            for member in tar:
                if not member.isfile():
                    continue
                base = member.name.rsplit("/", 1)[-1]
                if base != MANIFEST_NAME:
                    continue
                f = tar.extractfile(member)
                if f is None:
                    raise RuntimeError(f"{MANIFEST_NAME} illisible dans l'archive")
                manifest = json.loads(f.read().decode("utf-8"))
                if log:
                    n = len(manifest.get("files") or [])
                    log("info", f"Archive — manifeste lu ({n} fichier(s))")
                return manifest
        raise RuntimeError(f"{MANIFEST_NAME} introuvable dans l'archive")
    finally:
        # le manifeste est en tête : le reste du flux ne sert à rien, zstd s'arrête tout de suite
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
        if proc.returncode not in (0, -9, 1, 9):
            err = b""
            if proc.stderr is not None:
                err = proc.stderr.read()
            msg = err.decode("utf-8", errors="replace").strip()
            if msg:
                raise RuntimeError(msg)


def _run_zstd(cmd: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            creationflags=_CREATE_NO_WINDOW,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"zstd timeout ({timeout}s) — archive trop lente ou bloquée") from exc


def _cache_dir_for(archive_file: Path) -> Path:
    archive_file = Path(archive_file).resolve()
    st = archive_file.stat()
    key = f"{st.st_size}-{int(st.st_mtime_ns)}"
    return WORK / "archive_cache" / key


def _decompress_tar(archive_file: Path, tar_path: Path, *, timeout: int = 120) -> None:
    proc = _run_zstd(
        [ZSTD_EXE, "-d", "-f", "-q", str(archive_file), "-o", str(tar_path)],
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "zstd unpack failed").strip()
        raise RuntimeError(err)


def _cache_lock_for(archive_file: Path) -> threading.Lock:
    key = str(Path(archive_file).resolve())
    with _CACHE_LOCKS_GUARD:
        if key not in _CACHE_LOCKS:
            _CACHE_LOCKS[key] = threading.Lock()
        return _CACHE_LOCKS[key]


def _tar_extract_member(tar: tarfile.TarFile, member: tarfile.TarInfo, path: Path) -> None:
    """Compat Python 3.10 (filter= ajouté en 3.12)."""
    if sys.version_info >= (3, 12):
        tar.extract(member, path, filter="data")
    else:
        tar.extract(member, path)


def _extract_members_from_archive(
    archive_file: Path,
    staging: Path,
    members: list[str],
    *,
    log: Callable[[str, str], None] | None = None,
    timeout: int = 120,
) -> None:
    archive_file = Path(archive_file).resolve()
    staging = Path(staging)
    staging.mkdir(parents=True, exist_ok=True)
    tar_path = staging / "_archive.tar"
    try:
        if log:
            kb = archive_file.stat().st_size // 1024
            log("info", f"Archive — zstd -> tar ({kb} Ko)…")
        _decompress_tar(archive_file, tar_path, timeout=timeout)
        if log:
            log("info", f"Archive — extraction {', '.join(members)}…")
        with tarfile.open(tar_path, "r") as tar:
            for arc_name in members:
                try:
                    member = tar.getmember(arc_name)
                except KeyError as exc:
                    raise RuntimeError(f"{arc_name} introuvable dans l'archive") from exc
                _tar_extract_member(tar, member, staging)
    finally:
        tar_path.unlink(missing_ok=True)


def peek_archive_manifest(
    archive_file: Path,
    *,
    log: Callable[[str, str], None] | None = None,
) -> dict | None:
    """Lit manifest.json sans extraire le corpus PNXF (liste inspecteur)."""
    archive_file = Path(archive_file).resolve()
    if not archive_file.is_file():
        return None

    ram_key = _manifest_ram_key(archive_file)
    if ram_key in _MANIFEST_RAM:
        if log:
            log("info", "Archive — manifeste (cache mémoire)")
        return _MANIFEST_RAM[ram_key]

    cache = _cache_dir_for(archive_file)
    mp = cache / MANIFEST_NAME
    if mp.is_file():
        try:
            manifest = json.loads(mp.read_text(encoding="utf-8"))
            _MANIFEST_RAM[ram_key] = manifest
            if log:
                log("info", "Archive — manifeste (cache disque)")
            return manifest
        except (OSError, json.JSONDecodeError):
            pass

    try:
        manifest = _stream_manifest_json(archive_file, log=log)
    except (OSError, RuntimeError, json.JSONDecodeError) as exc:
        if log:
            log("warn", f"Archive — flux manifeste échoué : {exc}")
        import tempfile

        ensure_runtime_dirs()
        cache_root = WORK / "archive_cache"
        cache_root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(dir=cache_root, prefix="peek_"))
        try:
            _extract_members_from_archive(archive_file, staging, [MANIFEST_NAME], log=log)
            if not (staging / MANIFEST_NAME).is_file():
                return None
            manifest = json.loads((staging / MANIFEST_NAME).read_text(encoding="utf-8"))
        except (OSError, RuntimeError, json.JSONDecodeError):
            return None
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    try:
        cache.mkdir(parents=True, exist_ok=True)
        mp.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    _MANIFEST_RAM[ram_key] = manifest
    return manifest


def unpack_archive_staging(
    archive_file: Path,
    staging: Path,
    *,
    log: Callable[[str, str], None] | None = None,
) -> dict:
    """Décompresse .tar.zst et extrait manifest + corpus PNXF dans staging."""
    staging = Path(staging)
    _extract_members_from_archive(archive_file, staging, [MANIFEST_NAME, CORPUS_NAME], log=log)
    manifest_path = staging / MANIFEST_NAME
    corpus_path = staging / CORPUS_NAME
    if not corpus_path.is_file():
        raise RuntimeError(f"{CORPUS_NAME} introuvable dans l'archive")
    manifest: dict = {}
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    return manifest


def ensure_archive_cache(
    archive_file: Path,
    *,
    log: Callable[[str, str], None] | None = None,
) -> Path:
    """Cache WORK pour inspection / previews (manifest + corpus déjà extraits)."""
    ensure_runtime_dirs()
    archive_file = Path(archive_file).resolve()
    cache = _cache_dir_for(archive_file)
    with _cache_lock_for(archive_file):
        if (cache / CORPUS_NAME).is_file() and (cache / MANIFEST_NAME).is_file():
            if log:
                log("info", f"Archive — cache réutilisé ({cache.name})")
            return cache
        if cache.is_dir():
            shutil.rmtree(cache, ignore_errors=True)
        _CORPUS_INDEX.pop(str(cache.resolve()), None)
        if log:
            log("info", f"Archive — décompression {archive_file.name}…")
        cache.mkdir(parents=True, exist_ok=True)
        unpack_archive_staging(archive_file, cache, log=log)
    return cache


def corpus_index(
    cache_dir: Path,
    *,
    log: Callable[[str, str], None] | None = None,
) -> dict[str, bytes]:
    """Index nom → bytes du corpus PNXF (lecture unique en mémoire)."""
    cache_dir = Path(cache_dir).resolve()
    key = str(cache_dir)
    if key not in _CORPUS_INDEX:
        if log:
            log("info", "Preview — lecture corpus.pnxf…")
        _CORPUS_INDEX[key] = iter_cached_notices(cache_dir, log=log)
    return _CORPUS_INDEX[key]


def iter_cached_notices(
    cache_dir: Path,
    *,
    log: Callable[[str, str], None] | None = None,
) -> dict[str, bytes]:
    """Lit toutes les notices du corpus PNXF en cache."""
    corpus = Path(cache_dir) / CORPUS_NAME
    blob = corpus.read_bytes()
    out: dict[str, bytes] = {}
    alias: dict[str, str] = {}
    for i, (name, _sz, _h, data) in enumerate(iter_solid_frames(blob), 1):
        if name == ALIAS_FRAME:  # notices dédupliquées : doublon → original
            alias = json.loads(data.decode("utf-8"))
            continue
        out[name] = data
        if log and (i == 1 or i % 25 == 0):
            log("info", f"Preview — corpus indexé {i} notice(s)…")
    for dup, orig in alias.items():
        if orig in out:
            out[dup] = out[orig]
    if log:
        log("info", f"Preview — corpus indexé ({len(out)} notice(s))")
    return out


def notice_bytes_from_cache(cache_dir: Path, staged_name: str) -> bytes | None:
    return corpus_index(cache_dir).get(staged_name)


def list_archive_entries(
    archive_file: Path,
    *,
    log: Callable[[str, str], None] | None = None,
) -> list[dict]:
    mf = peek_archive_manifest(archive_file, log=log)
    if not mf:
        return []
    return list(mf.get("files") or [])


def count_trace_i_preview_targets(entries: list[dict], notices: dict[str, bytes]) -> int:
    n = 0
    for entry in entries:
        if not _entry_is_trace_i_entry(entry):
            continue
        staged = str(entry.get("staged_name") or entry.get("source_name") or "")
        if staged and staged in notices:
            n += 1
    return n


def _entry_is_trace_i_entry(entry: dict) -> bool:
    codec = str(entry.get("codec") or "")
    staged = str(entry.get("staged_name") or entry.get("source_name") or "")
    return codec == "TRACE-I" or staged.lower().endswith(".pnak")


def unarchive_notices(archive_file: Path, output_dir: Path) -> dict:
    """Extrait chaque notice du manifeste vers output_dir (fichiers individuels)."""
    archive_file = Path(archive_file).resolve()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    mf = read_archive_manifest(archive_file)
    if not mf:
        return {"ok": 0, "fail": 1, "files": [], "error": "Manifeste illisible"}

    cache = ensure_archive_cache(archive_file)
    by_name = corpus_index(cache)
    ok = fail = 0
    written: list[dict] = []
    for entry in mf.get("files") or []:
        staged = str(entry.get("staged_name") or entry.get("source_name") or "")
        if not staged:
            fail += 1
            continue
        data = by_name.get(staged)
        if not data:
            fail += 1
            continue
        try:
            from pnakotus.safe_paths import safe_join

            out_path = safe_join(output_dir, staged)   # archive piégée : pas d'écriture hors du dossier
            out_path.write_bytes(data)
            ok += 1
            written.append({"name": staged, "path": str(out_path)})
        except (OSError, ValueError):
            fail += 1
    return {
        "ok": ok,
        "fail": fail,
        "files": written,
        "output_dir": str(output_dir),
        "archive_file": str(archive_file),
        "batch_id": mf.get("batch_id"),
    }


def is_unarchive_target(row: dict) -> bool:
    if row.get("batch_kind") == "archive":
        return True
    fp = str(row.get("full_path") or row.get("output_dir") or "")
    return fp.lower().endswith(ARCHIVE_SIMPLE_SUFFIX) or fp.lower().endswith(".pnakz")
