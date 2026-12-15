"""Lot ARCHIVE V2 — DORMANT. Voir pnakotus/archive_experimental.py.

Fichier unique .pnakz (tar+zstd) + codebook optionnel à côté.
Mode prod : archive_simple.py → .tar.zst sans dict embarqué.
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

from pnakotus.config import get_troncs_dir
from pnakotus.encode_stats import fmt_bytes
from pnakotus.output_batches import make_archive_batch_name
from pnakotus.paths import CODEBOOKS, WORK, ensure_runtime_dirs, tool

ARCHIVE_SUFFIX = ".pnakz"
ARCHIVE_FORMAT_SOLID = "pnakotus-archive-solid"
ARCHIVE_FORMAT_LEGACY = "pnakotus-archive"
CODEBOOK_SUFFIX = ".codebook.zstd"
CODEBOOK_META_SUFFIX = ".codebook.json"
ZSTD_LEVEL = 19

_ZSTD_LOCAL = tool("zstd", "zstd.exe")
ZSTD_EXE = str(_ZSTD_LOCAL) if _ZSTD_LOCAL.exists() else "zstd"
CREATE_NO_WINDOW = 0x08000000 if __import__("os").name == "nt" else 0


def make_archive_pack_paths(archived_root: Path) -> tuple[Path, str, Path]:
    """
    Prépare les chemins pour un lot archive :
    - fichier final ``Archive001-DD-MM-YY.pnakz`` (numéroté par jour)
    - dossier staging temporaire (notices/ pendant momify)
    """
    ensure_runtime_dirs()
    archived_root.mkdir(parents=True, exist_ok=True)
    batch_id = make_archive_batch_name(archived_root)
    archive_file = archived_root / f"{batch_id}{ARCHIVE_SUFFIX}"
    staging = WORK / "archive_pack" / batch_id
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "notices").mkdir(exist_ok=True)
    return archive_file, batch_id, staging


def _sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _dict_preview_hex(dict_path: Path, n: int = 64) -> str | None:
    if not dict_path.is_file():
        return None
    return dict_path.read_bytes()[:n].hex()


def _run_zstd(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
    )


def build_archive_manifest(
    *,
    batch_id: str,
    mom: dict,
    source_map: dict[str, str],
    pending_rows: list[dict] | None = None,
) -> dict:
    """Manifeste JSON embarqué dans le .pnakz (pas de fichiers éparpillés)."""
    by_src_lower: dict[str, dict] = {}
    for entry in mom.get("files", []):
        orig = str(entry.get("original", ""))
        staged = Path(orig).name
        src = source_map.get(staged) or source_map.get(orig)
        if src:
            by_src_lower[src.lower()] = entry

    pending_by_src: dict[str, dict] = {}
    if pending_rows:
        for row in pending_rows:
            fp = row.get("full_path")
            if fp:
                pending_by_src[str(fp).lower()] = row

    total_orig = int(mom.get("total_orig") or 0)
    total_comp = int(mom.get("total_comp") or 0)
    gain_pct = (1.0 - total_comp / total_orig) * 100.0 if total_orig > 0 else 0.0
    tronc_id = mom.get("tronc_id")
    is_solid = mom.get("format") == "solid" or bool(mom.get("payload_path"))

    files_out: list[dict] = []
    for i, entry in enumerate(mom.get("files", []), 1):
        if not entry.get("ok"):
            continue
        orig = str(entry.get("original", ""))
        staged = Path(orig).name
        src_path = source_map.get(staged) or source_map.get(orig) or ""
        row = pending_by_src.get(src_path.lower(), {})
        item = {
            "index": i,
            "source_path": src_path or row.get("full_path"),
            "source_name": row.get("name") or staged,
            "staged_name": staged,
            "original_hash": entry.get("original_hash"),
            "original_size": entry.get("original_size"),
            "tronc_id": entry.get("tronc_id") or tronc_id,
        }
        if is_solid:
            item["solid_frame"] = True
            if entry.get("soup"):
                item["soup"] = entry["soup"]
        else:
            xpnak_name = Path(str(entry.get("output", ""))).name
            item["xpnak_name"] = xpnak_name
            item["xpnak_arc"] = f"notices/{xpnak_name}" if xpnak_name else None
            item["compressed_size"] = entry.get("compressed_size")
            item["ratio_percent"] = round(float(entry.get("ratio") or 0), 2)
        files_out.append(item)

    base = {
        "batch_id": batch_id,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "tronc_id": tronc_id,
        "n_files": len(files_out),
        "total_original_bytes": total_orig,
        "total_compressed_bytes": total_comp,
        "gain_percent": round(gain_pct, 2),
        "files": files_out,
    }
    if is_solid:
        codebook_used = bool(mom.get("codebook_used"))
        payload_arc = str(mom.get("payload_arc") or "payload.zst")
        solid_manifest = {
            **base,
            "format": ARCHIVE_FORMAT_SOLID,
            "version": 3,
            "container": ARCHIVE_SUFFIX,
            "payload_arc": payload_arc,
            "payload_codec": str(mom.get("payload_codec") or "zstd"),
            "codebook_arc": "codebook/dict.zstd" if codebook_used else None,
            "codebook_used": codebook_used,
            "solid_uncompressed_bytes": int(mom.get("solid_raw_bytes") or 0),
            "extraction": "full_demomify_only",
            "tronc_id": tronc_id if codebook_used else None,
            "solid_profile": mom.get("solid_profile") or "standard",
            "dict_max_bytes": int(mom.get("dict_max_bytes") or 0),
            "dict_size_bytes": int(mom.get("dict_size_bytes") or 0),
            "dict_plan": mom.get("dict_plan"),
            "dict_train": mom.get("dict_train"),
        }
        if mom.get("cas"):
            solid_manifest["cas"] = mom["cas"]
        return solid_manifest
    return {
        **base,
        "format": ARCHIVE_FORMAT_LEGACY,
        "version": 2,
        "container": ARCHIVE_SUFFIX,
    }


def _resolve_dict_path(tronc_id: str | None) -> Path | None:
    if not tronc_id or tronc_id == "00000000":
        return None
    dict_path = get_troncs_dir() / str(tronc_id) / "dict.zstd"
    return dict_path if dict_path.is_file() else None


def pack_pnakz_archive(
    staging_dir: Path,
    manifest: dict,
    archive_file: Path,
    *,
    dict_path: Path | None = None,
) -> int:
    """Crée un .pnakz : manifest + payload solid ou notices legacy (tar puis zstd)."""
    staging_dir = Path(staging_dir)
    archive_file = Path(archive_file)
    archive_file.parent.mkdir(parents=True, exist_ok=True)
    is_solid = manifest.get("format") == ARCHIVE_FORMAT_SOLID

    tar_path = staging_dir / "_pack.tar"
    try:
        manifest_bytes = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")
        with tarfile.open(tar_path, "w") as tar:
            info = tarfile.TarInfo(name="manifest.json")
            info.size = len(manifest_bytes)
            tar.addfile(info, io.BytesIO(manifest_bytes))

            if is_solid:
                payload_arc = manifest.get("payload_arc") or "payload.zst"
                payload = staging_dir / payload_arc
                if not payload.is_file():
                    raise RuntimeError(f"{payload_arc} manquant pour archive solid")
                tar.add(payload, arcname=payload_arc)
                if manifest.get("codebook_used"):
                    embedded_dict = staging_dir / "codebook" / "dict.zstd"
                    if embedded_dict.is_file():
                        tar.add(embedded_dict, arcname="codebook/dict.zstd")
                    elif dict_path and dict_path.is_file():
                        tar.add(dict_path, arcname="codebook/dict.zstd")
            else:
                notices_dir = staging_dir / "notices"
                if notices_dir.is_dir():
                    for src in sorted(notices_dir.rglob("*")):
                        if not src.is_file():
                            continue
                        arc = "notices/" + src.relative_to(notices_dir).as_posix()
                        tar.add(src, arcname=arc)

        proc = _run_zstd([
            ZSTD_EXE, f"-{ZSTD_LEVEL}", "-f", "-q",
            str(tar_path), "-o", str(archive_file),
        ])
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "zstd pack failed").strip()
            raise RuntimeError(err)
        return archive_file.stat().st_size
    finally:
        tar_path.unlink(missing_ok=True)


def write_codebook_sidecar(
    archive_file: Path,
    manifest: dict,
    *,
    dict_path: Path | None = None,
) -> dict | None:
    """
    Copie optionnelle du dictionnaire + JSON léger pour recherche / inspection.
    ``archive_XXX.pnakz`` → ``archive_XXX.codebook.zstd`` + ``.codebook.json``
    """
    archive_file = Path(archive_file)
    tronc_id = manifest.get("tronc_id")
    if dict_path is None:
        dict_path = _resolve_dict_path(tronc_id)
    if not dict_path or not dict_path.is_file():
        return None

    stem = archive_file.with_suffix("")
    sidecar_dict = stem.with_suffix(CODEBOOK_SUFFIX)
    sidecar_meta = stem.with_suffix(CODEBOOK_META_SUFFIX)
    shutil.copy2(dict_path, sidecar_dict)

    meta = {
        "format": "pnakotus-codebook-sidecar",
        "version": 1,
        "batch_id": manifest.get("batch_id"),
        "archive_file": archive_file.name,
        "tronc_id": tronc_id,
        "dict_path": sidecar_dict.name,
        "dict_sha256": _sha256_file(dict_path),
        "dict_size_bytes": dict_path.stat().st_size,
        "dict_hex_prefix": _dict_preview_hex(dict_path),
        "n_notices": manifest.get("n_files"),
        "corpus_source_paths": [
            f.get("source_path") for f in manifest.get("files", []) if f.get("source_path")
        ],
        "created_at": manifest.get("created_at"),
    }
    if manifest.get("dict_plan"):
        meta["dict_plan"] = manifest.get("dict_plan")
    if manifest.get("dict_train"):
        meta["dict_train"] = manifest.get("dict_train")
    tronc_meta_path = get_troncs_dir() / str(tronc_id) / "meta.json"
    if tronc_meta_path.is_file():
        try:
            meta["tronc_meta"] = json.loads(tronc_meta_path.read_text(encoding="utf-8"))
            meta["zstd_level"] = meta["tronc_meta"].get("zstd_level")
        except json.JSONDecodeError:
            pass

    sidecar_meta.write_text(
        json.dumps(meta, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return {
        "codebook_dict": str(sidecar_dict),
        "codebook_meta": str(sidecar_meta),
    }


def finalize_archive_pack(
    staging_dir: Path,
    archive_file: Path,
    *,
    batch_id: str,
    mom: dict,
    source_map: dict[str, str],
    pending_rows: list[dict] | None = None,
) -> dict:
    """Manifeste → .pnakz + sidecar codebook ; nettoie le staging."""
    manifest = build_archive_manifest(
        batch_id=batch_id,
        mom=mom,
        source_map=source_map,
        pending_rows=pending_rows,
    )
    dict_path = _resolve_dict_path(manifest.get("tronc_id")) if manifest.get("codebook_used") else None
    pack_size = pack_pnakz_archive(staging_dir, manifest, archive_file, dict_path=dict_path)
    sidecar = (
        write_codebook_sidecar(archive_file, manifest, dict_path=dict_path)
        if manifest.get("codebook_used")
        else None
    )

    shutil.rmtree(staging_dir, ignore_errors=True)

    src_total = int(manifest.get("total_original_bytes") or 0)
    payload = int(manifest.get("total_compressed_bytes") or 0)
    dict_bytes = 0
    embedded = staging_dir / "codebook" / "dict.zstd"
    if embedded.is_file():
        dict_bytes = embedded.stat().st_size
    elif dict_path and dict_path.is_file():
        dict_bytes = dict_path.stat().st_size
    # Livrable self-contained : .pnakz inclut payload + dict embarqué
    container_gain = (1.0 - pack_size / src_total) * 100.0 if src_total > 0 else 0.0
    summary = {
        "batch_id": batch_id,
        "archive_file": str(archive_file),
        "archive_bytes": pack_size,
        "payload_bytes": payload,
        "source_bytes": src_total,
        "embedded_dict_bytes": dict_bytes,
        "codebook_embedded": bool(manifest.get("codebook_used")),
        "container_gain_percent": round(container_gain, 2),
        "payload_gain_percent": manifest.get("gain_percent", 0.0),
        "n_files": manifest.get("n_files", 0),
        "manifest_summary": (
            f"{manifest.get('n_files', 0)} notice(s)  ·  "
            f"{fmt_bytes(src_total)} → .pnakz {fmt_bytes(pack_size)}"
            + (f" (−{container_gain:.1f} %)" if container_gain > 0 else f" (+{abs(container_gain):.1f} %)")
            + (
                f"  ·  payload {fmt_bytes(payload)}"
                if manifest.get("format") == ARCHIVE_FORMAT_SOLID
                else ""
            )
        ),
    }
    if sidecar:
        summary.update(sidecar)
        if not summary.get("codebook_bytes") and dict_bytes:
            summary["codebook_bytes"] = dict_bytes
    return summary


def _safe_members(tar: tarfile.TarFile, dest_dir: Path) -> list[tarfile.TarInfo]:
    """Fichiers et dossiers qui restent sous dest_dir (une archive reçue ne doit rien écrire ailleurs)."""
    root = dest_dir.resolve()
    safe: list[tarfile.TarInfo] = []
    for m in tar.getmembers():
        if not (m.isfile() or m.isdir()):
            continue
        target = (root / m.name).resolve()
        if target != root and root not in target.parents:
            raise RuntimeError(f"Archive refusée : chemin hors du dossier ({m.name})")
        safe.append(m)
    return safe


def unpack_pnakz(archive_file: Path, dest_dir: Path) -> Path:
    """Décompresse un .pnakz vers dest_dir (manifest, notices/, codebook/)."""
    archive_file = Path(archive_file)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    tar_path = dest_dir / "_unpack.tar"
    try:
        proc = _run_zstd([ZSTD_EXE, "-d", "-f", "-q", str(archive_file), "-o", str(tar_path)])
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "zstd unpack failed").strip()
            raise RuntimeError(err)
        with tarfile.open(tar_path, "r") as tar:
            tar.extractall(dest_dir, members=_safe_members(tar, dest_dir))
    finally:
        tar_path.unlink(missing_ok=True)
    return dest_dir


def codebook_sidecar_path(archive_file: Path) -> Path:
    """``archive_foo.pnakz`` → ``archive_foo.codebook.zstd``."""
    archive_file = Path(archive_file)
    if archive_file.name.lower().endswith(ARCHIVE_SUFFIX):
        stem = archive_file.name[: -len(ARCHIVE_SUFFIX)]
    else:
        stem = archive_file.stem
    return archive_file.parent / f"{stem}{CODEBOOK_SUFFIX}"


def codebook_meta_sidecar_path(archive_file: Path) -> Path:
    """``archive_foo.pnakz`` → ``archive_foo.codebook.json``."""
    archive_file = Path(archive_file)
    if archive_file.name.lower().endswith(ARCHIVE_SUFFIX):
        stem = archive_file.name[: -len(ARCHIVE_SUFFIX)]
    else:
        stem = archive_file.stem
    return archive_file.parent / f"{stem}{CODEBOOK_META_SUFFIX}"


def publish_codebook_to_study(archive_file: Path) -> dict | None:
    """
    Copie le sidecar codebook (.codebook.zstd + .codebook.json) vers OUTPUTS/codebooks/
    pour recherche / entraînement de dictionnaires zstd généralistes.
    """
    archive_file = Path(archive_file)
    src_dict = codebook_sidecar_path(archive_file)
    if not src_dict.is_file():
        return None
    ensure_runtime_dirs()
    CODEBOOKS.mkdir(parents=True, exist_ok=True)
    dst_dict = CODEBOOKS / src_dict.name
    shutil.copy2(src_dict, dst_dict)
    out: dict = {"codebook_dict": str(dst_dict)}
    src_meta = codebook_meta_sidecar_path(archive_file)
    if src_meta.is_file():
        dst_meta = CODEBOOKS / src_meta.name
        shutil.copy2(src_meta, dst_meta)
        out["codebook_meta"] = str(dst_meta)
    return out


def install_codebook_for_archive(archive_file: Path, unpack_dir: Path) -> str | None:
    """Tronc depuis .pnakz embarqué, sidecar .codebook.zstd, ou TRONCS/ central."""
    tid = install_embedded_codebook(unpack_dir)
    if tid:
        return tid
    archive_file = Path(archive_file)
    sidecar = codebook_sidecar_path(archive_file)
    embedded = unpack_dir / "codebook" / "dict.zstd"
    manifest_path = unpack_dir / "manifest.json"
    tronc_id = None
    if manifest_path.is_file():
        try:
            tronc_id = json.loads(manifest_path.read_text(encoding="utf-8")).get("tronc_id")
        except json.JSONDecodeError:
            pass
    if sidecar.is_file() and tronc_id and tronc_id != "00000000":
        embedded.parent.mkdir(parents=True, exist_ok=True)
        if not embedded.is_file():
            shutil.copy2(sidecar, embedded)
        tronc_dir = get_troncs_dir() / str(tronc_id)
        tronc_dir.mkdir(parents=True, exist_ok=True)
        target = tronc_dir / "dict.zstd"
        if not target.is_file():
            shutil.copy2(sidecar, target)
        return str(tronc_id)
    return None


def install_embedded_codebook(unpack_dir: Path) -> str | None:
    """Installe codebook/dict.zstd du .pnakz dans TRONCS/ si le tronc manque."""
    unpack_dir = Path(unpack_dir)
    manifest_path = unpack_dir / "manifest.json"
    embedded = unpack_dir / "codebook" / "dict.zstd"
    if not manifest_path.is_file() or not embedded.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    tronc_id = manifest.get("tronc_id")
    if not tronc_id or tronc_id == "00000000":
        return None
    tronc_dir = get_troncs_dir() / str(tronc_id)
    tronc_dir.mkdir(parents=True, exist_ok=True)
    target = tronc_dir / "dict.zstd"
    if not target.is_file():
        shutil.copy2(embedded, target)
    return str(tronc_id)


# Compat ancien nom d'API
def make_archive_batch_dir(archived_root: Path) -> tuple[Path, str]:
    archive_file, batch_id, staging = make_archive_pack_paths(archived_root)
    return staging, batch_id


def write_archive_bundle(
    batch_dir: Path,
    *,
    batch_id: str,
    mom: dict,
    source_map: dict[str, str],
    pending_rows: list[dict] | None = None,
) -> dict:
    """API legacy — redirige vers finalize_archive_pack (batch_dir = staging)."""
    archived_root = Path(batch_dir).parent.parent / "archived"
    if not archived_root.is_dir():
        from pnakotus.paths import ARCHIVED

        archived_root = ARCHIVED
    archive_file = archived_root / f"{batch_id}{ARCHIVE_SUFFIX}"
    return finalize_archive_pack(
        Path(batch_dir),
        archive_file,
        batch_id=batch_id,
        mom=mom,
        source_map=source_map,
        pending_rows=pending_rows,
    )
