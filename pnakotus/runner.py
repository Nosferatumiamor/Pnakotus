"""Lancement des codecs — encode / decode avec logs streamés."""

from __future__ import annotations

from pnakotus.i18n import tr

import json
import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

from pnakotus.job_workers import cuda_available, resolve_worker_count
from pnakotus.notice_locate import (
    allocate_notice_path,
    allocate_restored_path,
    missing_notice_hint,
    resolve_decode_input_path,
    resolve_encode_output_path,
)
from pnakotus.notices import ENCODE_NOTICE_SUFFIXES
from pnakotus.queue import (
    MODE_ARCHIVE,
    MODE_DECODE,
    MODE_ENCODE,
    ENTRY_FOLDER,
    attach_job_batch_folder,
    repin_batch_folders,
    effective_compression_profile,
    get_active_job,
    increment_active_job_done,
    list_files,
    prepare_job_start,
    reconcile_encode_outputs,
    reset_working_files,
    sort_file_ids_by_display,
    set_active_job,
    update_file,
)
from pnakotus.codec_quality import append_encode_cli_args, trace_e_neural_warning, trace_e_uses_neural
from pnakotus.compression_profiles import normalize_profile
from pnakotus.cpnak_album import is_trace_c_album_notice
from pnakotus.encode_cleanup import flush_encode_work_cache, reset_encode_scratch, trace_c_text_scratch_dir
from pnakotus.paths import ARCHIVED, DECODED, ENCODED, WORK, codec_script, ensure_runtime_dirs, python_exe, tool
from pnakotus.star_rating import encode_output_dir, encode_video_dir, effective_star_rating, star_for_profile
from pnakotus.output_batches import BATCH_KIND_LOT, BATCH_KIND_SELECTED

LogFn = Callable[[str, str], None]

_stop_flag = threading.Event()
_pause_flag = threading.Event()
_pause_flag.set()
_log_lock = threading.Lock()
_proc_lock = threading.Lock()
_active_procs: set[subprocess.Popen] = set()
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def request_stop() -> None:
    _stop_flag.set()
    _pause_flag.set()
    terminate_active_processes()


def clear_stop() -> None:
    _stop_flag.clear()
    _pause_flag.set()


def request_pause() -> None:
    _pause_flag.clear()


def request_resume() -> None:
    _pause_flag.set()


def clear_pause() -> None:
    _pause_flag.set()


def is_job_paused() -> bool:
    return not _pause_flag.is_set()


def wait_if_running() -> bool:
    """Bloque tant que pause ; False si abort demandé."""
    import time

    while not _pause_flag.is_set():
        if _stop_flag.is_set():
            return False
        time.sleep(0.2)
    return not _stop_flag.is_set()


def terminate_active_processes() -> None:
    with _proc_lock:
        procs = list(_active_procs)
    for proc in procs:
        try:
            proc.terminate()
        except OSError:
            pass


def abort_job(queue_mode: str, log: LogFn | None = None) -> None:
    """Annule le traitement en cours et remet les fichiers work en queue."""
    request_stop()
    n = reset_working_files(queue_mode)
    if n and log:
        _log(log, "warn", tr('Opération annulée — {0} fichier(s) remis en attente').format(n))


def rotate_encode_batch(queue_mode: str, log: LogFn | None = None) -> dict | None:
    """Clôture le lot Pnaks… en cours et ouvre le suivant pour la suite de l'encode."""
    if queue_mode != MODE_ENCODE:
        return None
    from pnakotus.output_batches import make_encode_batch_dir

    job = get_active_job(MODE_ENCODE)
    if not job or not job.get("batch_dir"):
        _log(log, "warn", tr("Aucun lot encode actif à clôturer"))
        return None

    batch_dir = Path(str(job["batch_dir"]))
    batch_id = str(job.get("batch_id") or batch_dir.name)
    batch_kind = str(job.get("batch_kind") or BATCH_KIND_LOT)
    work_ids = {int(x) for x in (job.get("file_ids") or [])}

    done_ids: list[int] = []
    batch_resolved = batch_dir.resolve()
    for f in list_files(MODE_ENCODE):
        fid = f.get("id")
        if fid is None or int(fid) not in work_ids:
            continue
        if f.get("state") != "done":
            continue
        out = f.get("output_dir")
        if not out:
            continue
        try:
            out_path = Path(str(out)).resolve()
            if batch_resolved in out_path.parents or out_path.parent == batch_resolved:
                done_ids.append(int(fid))
        except OSError:
            continue

    if done_ids:
        _, folder_id = attach_job_batch_folder(
            MODE_ENCODE, batch_dir, done_ids, batch_kind=batch_kind,
        )
        _log(log, "ok", tr('Lot clôturé : {0}/ ({1} fichier(s))').format(batch_id, len(done_ids)))
    else:
        folder_id = None
        _log(log, "info", tr('Aucun fichier terminé dans {0}/').format(batch_id))

    new_dir, new_id = make_encode_batch_dir(ENCODED, kind=batch_kind)
    job = dict(job)
    job["batch_dir"] = str(new_dir)
    job["batch_id"] = new_id
    set_active_job(job, mode=MODE_ENCODE)
    _log(log, "info", tr("Suite de l'encode → {0}/").format(new_id))
    return {
        "old_batch": batch_id,
        "new_batch": new_id,
        "closed": len(done_ids),
        "folder_id": folder_id if done_ids else None,
        "folder_ids": [folder_id] if done_ids and folder_id else [],
    }


def file_idle_done_batches(queue_mode: str, log: LogFn | None = None) -> dict | None:
    """Regroupe les fichiers done (non classés) sous des dossiers lot dans la liste."""
    if queue_mode != MODE_ENCODE:
        return None
    groups, batch_kinds = _group_unfiled_done_by_batch(MODE_ENCODE)
    return _apply_done_batch_groups(queue_mode, groups, batch_kinds, log=log)


def file_done_batches_for_ids(
    queue_mode: str,
    file_ids: list[int],
    log: LogFn | None = None,
) -> dict | None:
    """Regroupe une sélection de fichiers done sous des dossiers lot."""
    if queue_mode != MODE_ENCODE:
        return None
    id_set = {int(i) for i in file_ids}
    if not id_set:
        return None
    groups, batch_kinds = _group_unfiled_done_by_batch(
        MODE_ENCODE,
        only_ids=id_set,
    )
    if not groups:
        _log(log, "warn", tr("Aucun fichier done à classer dans la sélection"))
        return None
    return _apply_done_batch_groups(queue_mode, groups, batch_kinds, log=log)


def _group_unfiled_done_by_batch(
    queue_mode: str,
    *,
    only_ids: set[int] | None = None,
) -> tuple[dict[str, list[int]], dict[str, str]]:
    from collections import defaultdict

    from pnakotus.output_batches import (
        BATCH_KIND_LOT,
        BATCH_KIND_SELECTED,
        classify_batch_dir_name,
        resolve_encode_batch_dir,
    )

    groups: dict[str, list[int]] = defaultdict(list)
    batch_kinds: dict[str, str] = {}

    for f in list_files(queue_mode):
        if f.get("entry_kind") == ENTRY_FOLDER:
            continue
        if f.get("parent_id") is not None:
            continue
        if f.get("state") != "done":
            continue
        out = f.get("output_dir")
        fid = f.get("id")
        if not out or fid is None:
            continue
        if only_ids is not None and int(fid) not in only_ids:
            continue
        batch_dir = resolve_encode_batch_dir(str(out))
        if batch_dir is not None:
            key = str(batch_dir.resolve())
            info = classify_batch_dir_name(batch_dir.name)
            batch_kinds[key] = (
                BATCH_KIND_SELECTED if info and info[0] == "selected" else BATCH_KIND_LOT
            )
        else:
            key = str(Path(str(out)).resolve().parent)
            batch_kinds[key] = BATCH_KIND_LOT
        groups[key].append(int(fid))
    return groups, batch_kinds


def _apply_done_batch_groups(
    queue_mode: str,
    groups: dict[str, list[int]],
    batch_kinds: dict[str, str],
    *,
    log: LogFn | None = None,
) -> dict | None:
    from pnakotus.output_batches import BATCH_KIND_LOT

    if not groups:
        folder_ids = repin_batch_folders(queue_mode)
        if folder_ids:
            paths = []
            for f in list_files(queue_mode):
                if f.get("id") in folder_ids:
                    paths.append(str(f.get("full_path") or ""))
            _log(log, "info", tr("Lots déjà classés — affichés en tête de liste"))
            if paths:
                _log(log, "info", tr('Dossier disque : {0}').format(paths[0]))
            return {
                "folders": len(folder_ids),
                "filed": 0,
                "names": [],
                "folder_ids": folder_ids,
                "paths": paths,
                "repinned": True,
            }
        _log(log, "info", tr("Aucun fichier terminé à classer"))
        return None

    total = 0
    names: list[str] = []
    folder_ids: list[int] = []
    paths: list[str] = []
    for key, ids in groups.items():
        batch_dir = Path(key)
        kind = batch_kinds.get(key, BATCH_KIND_LOT)
        n, folder_id = attach_job_batch_folder(queue_mode, batch_dir, ids, batch_kind=kind)
        total += n
        names.append(batch_dir.name)
        paths.append(str(batch_dir))
        if folder_id is not None:
            folder_ids.append(folder_id)

    suffix = f" (+{len(names) - 3})" if len(names) > 3 else ""
    _log(
        log, "ok",
        tr('{0} fichier(s) classé(s) dans {1} lot(s) : {2}{3}').format(total, len(names), ', '.join(names[:3]), suffix),
    )
    if paths:
        _log(log, "info", tr('Dossier disque : {0}').format(paths[0]))
    return {
        "folders": len(names),
        "filed": total,
        "names": names,
        "folder_ids": folder_ids,
        "paths": paths,
    }


def _log(log: LogFn | None, level: str, msg: str) -> None:
    if not log or not msg:
        return
    with _log_lock:
        log(level, msg)


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


def _log_gpu_status(log: LogFn | None) -> None:
    try:
        import torch

        if torch.cuda.is_available():
            name = torch.cuda.get_device_name(0)
            _log(log, "info", tr('PyTorch CUDA : {0}').format(name))
        else:
            _log(
                log, "warn",
                tr("PyTorch CUDA indisponible — TRACE-I / SAM2 sur CPU (decode BD très lent). "
                "Réinstallez torch GPU : scripts\\install-torch-gpu.ps1"),
            )
    except ImportError:
        _log(log, "warn", tr("PyTorch absent — installez les dépendances TRACE-I"))


def _run_trace_c_status(log: LogFn | None) -> None:
    py = python_exe()
    cmd = [py, str(codec_script("trace_c", "trace_c.py")), "status"]
    _log(log, "info", tr("TRACE-C — état backend :"))
    _run_stream(cmd, log=log)


def _run_trace_c_info(notice: Path, log: LogFn | None) -> None:
    py = python_exe()
    cmd = [py, str(codec_script("trace_c", "trace_c.py")), "info", str(notice)]
    _run_stream(cmd, log=log)


def _resolve_trace_c_output(out_dir: Path, stem: str) -> Path:
    for pattern in (
        f"{stem}_restored.pdf",
        f"{stem}_overlay.*",
        f"{stem}_page.*",
        f"{stem}_restored.*",
    ):
        matches = sorted(
            out_dir.glob(pattern),
            key=lambda p: p.stat().st_mtime if p.is_file() else 0,
            reverse=True,
        )
        for path in matches:
            if path.is_file():
                return path
    return out_dir


def _run_stream(cmd: list[str], log: LogFn | None = None, cwd: Path | None = None) -> tuple[int, str]:
    """Exécute une commande et streame stdout/stderr vers le journal UI."""
    tail: list[str] = []
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_env(),
            creationflags=CREATE_NO_WINDOW,
        )
        with _proc_lock:
            _active_procs.add(proc)
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                if _stop_flag.is_set():
                    proc.terminate()
                    tail.append("annulé")
                    break
                s = line.rstrip()
                if s:
                    tail.append(s)
                    if len(tail) > 30:
                        tail.pop(0)
                    _log(log, "info", s)
            code = proc.wait()
            if _stop_flag.is_set() and code != 0:
                return 130, "\n".join(tail)
            return code, "\n".join(tail)
        finally:
            with _proc_lock:
                _active_procs.discard(proc)
    except Exception as exc:
        _log(log, "warn", str(exc))
        return 1, str(exc)


def _encode_out_dir(file_row: dict, all_files: list[dict], profile: str, codec: str) -> Path:
    if codec == "TRACE-V":
        return encode_video_dir()
    return encode_output_dir(file_row, all_files, profile)


def _expected_encode_output(src: Path, codec: str, out_dir: Path) -> Path:
    suffix = ENCODE_NOTICE_SUFFIXES.get(codec, "")
    if codec == "TRACE-A":
        return out_dir / f"{src.stem}.ecdc"
    if suffix:
        return out_dir / f"{src.stem}{suffix}"
    return out_dir / src.stem


def _decode_tier_subdir(src: Path, codec: str, file_row: dict) -> str | None:
    """Sous-dossier qualité dans un lot decode (étoiles / aggressive)."""
    from pnakotus.decode_metadata import infer_decode_metadata
    from pnakotus.compression_profiles import AGGRESSIVE_PROFILE_KEY, normalize_profile
    from pnakotus.star_rating import AGGRESSIVE_DIR_NAME, star_tier_name

    meta = infer_decode_metadata(src, codec)
    profile = normalize_profile(meta.get("compression_profile") or file_row.get("compression_profile"))
    if profile == AGGRESSIVE_PROFILE_KEY:
        return AGGRESSIVE_DIR_NAME
    stars = meta.get("star_rating") or file_row.get("star_rating")
    if stars:
        return star_tier_name(int(stars), profile)
    return None


def _decode_out_dir(file_row: dict, src: Path, codec: str) -> Path:
    from pnakotus.queue import get_active_job

    ensure_runtime_dirs()
    job = get_active_job(MODE_DECODE)
    if job and job.get("batch_dir"):
        out = Path(str(job["batch_dir"]))  # un dossier par session (onglet DECODED), sans sous-dossiers
    else:
        out = DECODED
    out.mkdir(parents=True, exist_ok=True)
    return out


def _expected_decode_output(
    notice: Path,
    codec: str,
    *,
    output_format: str | None = None,
    out_base: Path | None = None,
) -> Path:
    stem = notice.stem
    base = out_base or DECODED
    trace_i_ext = ".jpg"
    if codec == "TRACE-I" and notice.suffix.lower() == ".pnak":
        from pnakotus.decode_metadata import read_pnak_orig_name, trace_i_restore_suffix

        orig_name = read_pnak_orig_name(notice)
        if orig_name:
            trace_i_ext = trace_i_restore_suffix(orig_name)
    ext_map = {
        "TRACE-I": f"{stem}_restored{trace_i_ext}",
        "TRACE-A": f"{stem}_restored.wav",
        "TRACE-C": f"{stem}_restored.png",
        "TRACE-V": f"{stem}_restored.mp4",
    }
    if codec in ("TRACE-B", "TRACE-E"):
        fmt = output_format or "epub"
        book_ext = "pdf" if fmt in ("pdf", "both") else "epub"
        ext_map[codec] = f"{stem}_restored.{book_ext}"
    elif codec == "TRACE-D":
        fmt = output_format or "pdf"
        ext_map["TRACE-D"] = f"{stem}_restored.{fmt}"
    elif codec == "TRACE-T":
        try:                                    # le nom d'origine est dans la notice
            import importlib.util

            spec = importlib.util.spec_from_file_location("trace_t_rt", codec_script("trace_t", "trace_t.py"))
            tt = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(tt)
            orig = Path(tt._read(notice)[0]["name"])
            ext_map["TRACE-T"] = f"{orig.stem}_restored{orig.suffix}"
        except Exception:  # noqa: BLE001
            pass
    name = ext_map.get(codec)
    if name:
        return base / name
    return base / stem


def _fail(file_id: int, msg: str, log: LogFn | None, mode: str) -> bool:
    _log(log, "warn", msg)
    update_file(file_id, mode=mode, state="error", prog=0, error=msg[:500])
    return False


def _trace_c_vlm_cli_args(log: LogFn | None) -> list[str]:
    """Arguments --vlm-* pour trace_c / trace_c_text (après ensure_vlm)."""
    from pnakotus.config import load_config

    cfg = load_config()

    def _vlm_log(level: str, msg: str) -> None:
        if log:
            log(level, msg)

    try:
        from pnakotus.vlm_service import ensure_vlm, get_vlm_settings, vlm_installed, vlm_status

        if vlm_installed():
            from pnakotus.backend_readiness import BackendPhase, PHASE_VLM, get_backend_phase

            if get_backend_phase(PHASE_VLM) == BackendPhase.PENDING:
                _log(log, "info", tr("TRACE-C texte : attente démarrage VLM (Gemma)…"))

        if ensure_vlm(cfg, log=_vlm_log if log else None):
            vlm = get_vlm_settings(cfg)
            st = vlm_status()
            if st.get("model_resolved"):
                vlm = {**vlm, "model": st["model_resolved"]}
        else:
            st = vlm_status()
            if log:
                if not st.get("installed"):
                    log("warn", tr("VLM absent — scripts\\setup_vlm.ps1 (EasyOCR seul)"))
                else:
                    log("warn", tr('VLM injoignable — voir {0}').format(st.get('log_file', 'data/logs/vlm_server.log')))
            vlm = get_vlm_settings(cfg)
    except ImportError:
        vlm = {"base_url": "http://127.0.0.1:1234/v1", "model": "google/gemma-4-e2b"}

    return ["--vlm-base-url", vlm["base_url"], "--vlm-model", vlm["model"]]


def _trace_c_text_dir(src: Path, out_dir: Path, log: LogFn | None) -> Path | None:
    """JSON texte pour tipex : fichier utilisateur à côté de l'image ou extraction fraîche."""
    from pnakotus.config import load_config

    def _surya_import_ok() -> bool:
        try:
            from surya.detection import DetectionPredictor  # noqa: F401
            return True
        except ModuleNotFoundError as exc:
            if "pydantic" in str(exc):
                _log(
                    log, "warn",
                    tr("Surya indisponible (pydantic incompatible). Corrigez avec :\n"
                    '  .venv\\Scripts\\pip install "pydantic>=2.10,<3"'),
                )
            else:
                _log(log, "warn", tr('Surya indisponible : {0}').format(exc))
            return False
        except ImportError as exc:
            _log(log, "warn", tr('Surya indisponible : {0}').format(exc))
            return False

    cfg = load_config()
    user_json = src.parent / f"{src.stem}_text.json"
    if user_json.is_file() and not cfg.get("trace_c_force_text_refresh"):
        _log(log, "info", tr('TRACE-C texte : {0} (fichier utilisateur)').format(user_json.name))
        return user_json.parent

    if not cfg.get("trace_c_auto_extract", True):
        return None

    if not _surya_import_ok():
        return None

    text_out = trace_c_text_scratch_dir(src)
    text_out.mkdir(parents=True, exist_ok=True)
    target = text_out / f"{src.stem}_text.json"

    py = python_exe()
    cmd = [
        py, str(codec_script("trace_c", "trace_c_text.py")), "extract", str(src),
        "--out", str(text_out),
        *_trace_c_vlm_cli_args(log),
    ]
    _log(log, "info", tr('TRACE-C texte : extraction {0}').format(src.name))
    code, output = _run_stream(cmd, log=log)
    if code != 0:
        _log(log, "warn", tr('Extraction texte échouée ({0}) — encode sans tipex').format(src.name))
        return None
    if target.is_file():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            vlm_n = int((data.get("stats") or {}).get("vlm_calls") or 0)
            zones = int((data.get("stats") or {}).get("zones_with_text") or 0)
            _log(log, "ok", tr('TRACE-C texte : {0} — {1} zone(s), {2} appel(s) VLM').format(target.name, zones, vlm_n))
        except (json.JSONDecodeError, OSError):
            pass
        return text_out
    return None


def encode_file(
    file_id: int,
    file_row: dict,
    log: LogFn | None = None,
    mode: str = MODE_ENCODE,
    reencode_log: list[dict] | None = None,
) -> bool:
    if not wait_if_running():
        return False
    if file_row.get("entry_kind") == ENTRY_FOLDER:
        return False
    if file_row.get("state") == "done":
        existing = resolve_encode_output_path(file_row)
        if existing and existing.is_file():
            return True
    src = Path(file_row.get("full_path") or file_row["path"])
    codec = file_row.get("codec", "")
    if codec in ("—", "B ou D", "B/D/C", ""):
        return _fail(file_id, tr('Codec non choisi pour {0}').format(src.name), log, mode)
    if file_row.get("state") == "choice":
        return _fail(file_id, tr('Choisissez le codec pour {0}').format(src.name), log, mode)

    update_file(file_id, mode=mode, state="work", prog=10, error=None)
    all_rows = list_files(mode)
    profile = effective_compression_profile(file_row, all_rows)
    out_dir = _encode_out_dir(file_row, all_rows, profile, codec)
    out_dir.mkdir(parents=True, exist_ok=True)
    alloc = allocate_notice_path(out_dir, src.stem, codec)
    notice_stem = alloc.path.stem
    if alloc.copy_index > 0 and alloc.existing is not None:
        entry = {
            "source_name": src.name,
            "notice_name": alloc.path.name,
            "notice_path": str(alloc.path),
            "existing_name": alloc.existing.name,
            "existing_path": str(alloc.existing),
            "copy_index": alloc.copy_index,
        }
        if reencode_log is not None:
            with _log_lock:
                reencode_log.append(entry)
        _log(
            log,
            "warn",
            tr('Copie ({0}) : {1} — pnak existant : {2}').format(alloc.copy_index, alloc.path.name, alloc.existing.name),
        )

    if reset_encode_scratch(src, codec, notice_stem=notice_stem, out_dir=out_dir):
        _log(log, "info", tr('Scratch encodage effacé — {0}').format(src.name))

    py = python_exe()
    trace_c_album = codec == "TRACE-C" and src.suffix.lower() == ".pdf"
    cmds: dict[str, list[str]] = {
        "TRACE-I": [
            py, str(codec_script("trace_i", "trace_i.py")), "encode", str(src),
            "--out", str(out_dir), "--notice-stem", notice_stem,
        ],
        "TRACE-A": [
            py, str(codec_script("trace_a", "trace_a.py")), "encode",
            str(src), str(alloc.path),
        ],
        "TRACE-V": [
            py, str(codec_script("trace_v", "trace_v.py")), "encode", str(src),
            "--out", str(out_dir), "--notice-stem", notice_stem,
        ],
        "TRACE-B": [
            py, str(codec_script("trace_b", "trace_b.py")), "encode", str(src),
            "--out", str(out_dir), "--notice-name", alloc.path.name,
        ],
        "TRACE-D": [
            py, str(codec_script("trace_d", "trace_d.py")), "encode", str(src),
            "--out", str(out_dir), "--notice-stem", notice_stem,
        ],
        "TRACE-C": [
            py, str(codec_script("trace_c", "trace_c.py")), "encode", str(src),
            "--out", str(out_dir), "--notice-stem", notice_stem,
        ],
        "TRACE-E": [
            py, str(codec_script("trace_e", "trace_e.py")), "encode", str(src),
            "--out", str(out_dir), "--notice-name", alloc.path.name,
        ],
        "TRACE-T": [
            py, str(codec_script("trace_t", "trace_t.py")), "encode", str(src),
            "--out", str(out_dir), "--notice-stem", notice_stem,
        ],
    }
    base = cmds.get(codec)
    if not base:
        return _fail(file_id, tr('Codec {0} non implémenté').format(codec), log, mode)
    cmd = list(base)
    if trace_c_album:
        album_work = WORK / "trace_c" / f"album_{notice_stem}"
        album_work.mkdir(parents=True, exist_ok=True)
        cmd = [
            py, str(codec_script("trace_c", "trace_c.py")), "encode-album", str(src),
            "--out", str(album_work),
            "--pack", str(alloc.path),
            *_trace_c_vlm_cli_args(log),
        ]
    if codec == "TRACE-C" and not trace_c_album:
        text_dir = _trace_c_text_dir(src, out_dir, log)
        if text_dir is None:
            _log(log, "info", tr('TRACE-C {0} : lettrage repéré et gardé sans perte sur un calque').format(src.name))
        else:
            cmd.extend(["--text-dir", str(text_dir)])
    elif codec == "TRACE-C" and trace_c_album:
        _log(
            log, "info",
            tr("TRACE-C album : rip → OCR/VLM par page → SAM2/LaMa → notice .cpnak (ZIP)"),
        )
    if codec == "TRACE-C":
        _log_gpu_status(log)
        _run_trace_c_status(log)
    cmd = append_encode_cli_args(cmd, codec, profile)

    if codec == "TRACE-E" and trace_e_uses_neural(profile):
        _log(log, "warn", trace_e_neural_warning())

    _log(log, "info", tr('ENCODE {0} ({1})').format(src.name, codec))
    code, output = _run_stream(cmd, log=log)

    if code != 0:
        err = _extract_error(output, code)
        return _fail(file_id, tr('Échec {0} : {1}').format(src.name, err), log, mode)

    if trace_c_album:
        notice_path = alloc.path
        if not notice_path.is_file():
            return _fail(file_id, tr('Notice album introuvable après encodage : {0}').format(src.name), log, mode)
        notice_size = notice_path.stat().st_size
        try:
            import zipfile

            with zipfile.ZipFile(notice_path) as zf:
                meta = json.loads(zf.read("album_manifest.json").decode("utf-8"))
            total_notice = int(meta.get("total_notice_bytes") or notice_size)
            total_src = int(meta.get("total_source_bytes") or 0)
            page_n = int(meta.get("page_count") or 0)
        except (OSError, json.JSONDecodeError, KeyError, zipfile.BadZipFile):
            total_notice = notice_size
            total_src = src.stat().st_size
            page_n = 0
        ratio = max(1, round(100 * total_notice / total_src)) if total_src and total_notice else None
        _log(log, "info", tr('TRACE-C album — {0} page(s), notice {1}').format(page_n, notice_path.name))
        _run_trace_c_info(notice_path, log)
    else:
        notice_path = alloc.path
        if not notice_path.is_file():
            return _fail(file_id, tr('Notice introuvable après encodage : {0}').format(src.name), log, mode)
        notice_size = notice_path.stat().st_size
        ratio = max(1, round(100 * notice_size / src.stat().st_size)) if src.stat().st_size and notice_size else None
        if codec == "TRACE-C":
            _log(log, "info", tr("TRACE-C — contenu de la notice :"))
            _run_trace_c_info(notice_path, log)
    profile_used = normalize_profile(profile)
    from pnakotus.router import fmt_size, fmt_size_mb

    done_fields: dict = {
        "state": "done",
        "prog": 100,
        "ratio": ratio,
        "notice": f"≈{_fmt(notice_size)}" if notice_size else "encodé",
        "output_dir": str(notice_path),
        "compression_profile": profile_used,
        # la ligne garde la taille de la source ; la notice a sa propre colonne
        "notice_size": fmt_size(notice_size) if notice_size else "—",
        "notice_bytes": int(notice_size or 0),
        "force_reencode": False,
    }
    stars_used = star_for_profile(profile_used)
    if stars_used is not None:
        done_fields["star_rating"] = stars_used
    update_file(file_id, mode=mode, **done_fields)
    _remember_source_size(notice_path, src)
    _log(log, "ok", tr('Terminé : {0}').format(src.name) + (tr(' (ratio {0}%)').format(ratio) if ratio else ""))
    return True


SOURCE_SIZES_FILE = ".sources.json"


def _remember_source_size(notice_path: Path, src: Path) -> None:
    """Note la taille de la source à côté des notices : ENCODED en tire le ratio, même la file vidée."""
    import json

    idx = notice_path.parent / SOURCE_SIZES_FILE
    try:
        data = json.loads(idx.read_text(encoding="utf-8")) if idx.is_file() else {}
        data[notice_path.name] = {"source_bytes": src.stat().st_size, "source_name": src.name,
                                  "source_path": str(src)}
        idx.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except (OSError, ValueError):
        pass


def decode_file(file_id: int, file_row: dict, log: LogFn | None = None, mode: str = MODE_DECODE) -> bool:
    if file_row.get("entry_kind") == ENTRY_FOLDER:
        return False
    name = file_row.get("name") or file_row.get("path") or "?"
    _log(log, "info", tr('DECODE début : {0}').format(name))
    stored = file_row.get("full_path") or file_row["path"]
    codec = file_row.get("codec", "")
    if file_row.get("state") == "reject":
        return _fail(file_id, file_row.get("error") or "Fichier non décodable", log, mode)
    src = resolve_decode_input_path(file_row)
    if src is None:
        hint = missing_notice_hint(str(stored))
        return _fail(file_id, tr('Fichier introuvable : {0}{1}').format(stored, hint), log, mode)

    update_file(file_id, mode=mode, state="work", prog=10, error=None)
    out_dir = _decode_out_dir(file_row, src, codec)
    py = python_exe()

    from pnakotus.config import load_config

    cfg = load_config()
    book_format = str(cfg.get("decode_book_format", "epub"))
    if codec == "TRACE-B":                      # TRACE-B a son propre réglage : PDF fac-similé + EPUB par défaut
        book_format = str(cfg.get("decode_trace_b_format", "both"))
    row_format = file_row.get("output_format")         # choix fait sur la ligne (colonne Output)
    if row_format and codec in ("TRACE-B", "TRACE-E"):
        book_format = str(row_format)
    elif row_format and codec == "TRACE-D":
        admin_format = str(row_format)
    admin_format = str(cfg.get("decode_admin_format", "pdf"))

    pre_out_path: Path | None = None
    if codec == "TRACE-I":
        from pnakotus.decode_metadata import read_pnak_orig_name, trace_i_restore_suffix

        ext = ".jpg"
        orig_name = read_pnak_orig_name(src) if src.suffix.lower() == ".pnak" else None
        if orig_name:
            ext = trace_i_restore_suffix(orig_name)
        restored_path = allocate_restored_path(out_dir, src.stem, ext)
        restore_stem = restored_path.stem
        if restore_stem.endswith("_restored"):
            restore_stem = restore_stem[: -len("_restored")]
        cmd = [
            py, str(codec_script("trace_i", "trace_i.py")), "decode", str(src),
            "--out", str(out_dir), "--stem", restore_stem,
        ]
        pre_out_path = restored_path
    elif codec == "TRACE-A":
        out_wav = out_dir / f"{src.stem}_restored.wav"
        cmd = [py, str(codec_script("trace_a", "trace_a.py")), "restore", str(src), str(out_wav)]
    elif codec == "TRACE-D":
        cmd = [
            py, str(codec_script("trace_d", "trace_d.py")), "decode", str(src),
            "--out", str(out_dir), "--format", admin_format,
        ]
    elif codec == "TRACE-C":
        if is_trace_c_album_notice(src):
            pdf_name = f"{src.stem}_restored.pdf"
            cmd = [
                py, str(codec_script("trace_c", "trace_c.py")), "decode-album", str(src),
                "--out", str(out_dir), "--pdf", pdf_name,
            ]
            _log(log, "info", tr('DECODE {0} (TRACE-C album) — {1}').format(src.name, pdf_name))
            _log(
                log, "info",
                tr("TRACE-C album : extraction ZIP → decode page par page → PDF reconstitué"),
            )
        else:
            cmd = [py, str(codec_script("trace_c", "trace_c.py")), "decode", str(src), "--out", str(out_dir)]
            _log(log, "info", tr('DECODE {0} (TRACE-C planche) — lancement…').format(src.name))
            _log(
                log, "info",
                tr("TRACE-C decode : TRACE-I (CompressAI+ESRGAN) → overlay si texte embarqué "
                "(CPU = plusieurs minutes, surveillez les lignes RUN ci-dessous)"),
            )
        _log_gpu_status(log)
    elif codec == "TRACE-B":
        cmd = [
            py, str(codec_script("trace_b", "trace_b.py")), "decode", str(src),
            "--out", str(out_dir), "--format", book_format,
        ]
    elif codec == "TRACE-E":
        cmd = [
            py, str(codec_script("trace_e", "trace_e.py")), "decode", str(src),
            "--out", str(out_dir), "--format", book_format,
        ]
        if cfg.get("decode_trace_e_cover_full"):
            cmd.append("--cover-full")
    elif codec == "TRACE-V":
        cmd = [py, str(codec_script("trace_v", "trace_v.py")), "decode", str(src), "--out", str(out_dir)]
    elif codec == "TRACE-X":
        cmd = [py, str(codec_script("trace_x", "trace_x.py")), "demomify", str(src), "--out", str(out_dir)]
    elif codec == "TRACE-T":
        cmd = [py, str(codec_script("trace_t", "trace_t.py")), "decode", str(src), "--out", str(out_dir)]
    else:
        return _fail(file_id, tr('Décodeur {0} non implémenté').format(codec), log, mode)

    _log(log, "info", tr('DECODE {0} ({1})').format(src.name, codec))
    _log(log, "info", tr('RUN: {0}').format(' '.join(cmd)))
    code, output = _run_stream(cmd, log=log)

    if code != 0:
        err = _extract_error(output, code)
        return _fail(file_id, tr('Échec {0} : {1}').format(src.name, err), log, mode)

    output_fmt: str | None = None
    if codec in ("TRACE-B", "TRACE-E"):
        output_fmt = book_format
    elif codec == "TRACE-D":
        output_fmt = admin_format
    if codec == "TRACE-C":
        if is_trace_c_album_notice(src):
            out_path = out_dir / f"{src.stem}_restored.pdf"
            if not out_path.is_file():
                out_path = _resolve_trace_c_output(out_dir, src.stem)
        else:
            out_path = _resolve_trace_c_output(out_dir, src.stem)
        if not out_path.is_file():
            out_path = out_dir
        if not is_trace_c_album_notice(src):
            for stale in out_dir.glob(f"{src.stem}_page.*"):
                try:
                    stale.unlink()
                except OSError:
                    pass
    elif codec == "TRACE-I" and pre_out_path is not None:
        out_path = pre_out_path if pre_out_path.is_file() else out_dir
    else:
        out_path = _expected_decode_output(
            src, codec, output_format=output_fmt, out_base=out_dir,
        )
        # nom pris par un fichier ouvert ailleurs : le codec a écrit « nom (2) », « nom (3) »… — le plus récent
        cands = [p for p in [out_path, *out_dir.glob(f"{out_path.stem} (*){out_path.suffix}")] if p.is_file()]
        out_path = max(cands, key=lambda p: p.stat().st_mtime) if cands else out_dir
    update_file(file_id, mode=mode, state="done", prog=100, output_dir=str(out_path))
    _log(log, "ok", tr('Restauré : {0} → {1}').format(src.name, out_path))
    return True


def _extract_error(output: str, code: int) -> str:
    lines = [ln for ln in output.strip().splitlines() if ln.strip()]
    for ln in lines:
        if "ModuleNotFoundError" in ln or "No module named" in ln or "Error" in ln:
            return ln.strip()
    return lines[-1] if lines else f"exit {code}"


def _failure_row(file_id: int, queue_mode: str) -> dict:
    f = next((r for r in list_files(queue_mode) if r.get("id") == file_id), None) or {}
    raw = f.get("full_path") or f.get("path") or ""
    loc = ""
    if raw:
        try:
            loc = str(Path(str(raw)).resolve())
        except OSError:
            loc = str(raw)
    return {
        "id": file_id,
        "name": f.get("name") or "?",
        "path": loc,
        "error": f.get("error") or "échec inconnu",
    }


def _record_failure(results: dict, file_id: int, queue_mode: str) -> None:
    results.setdefault("failures", []).append(_failure_row(file_id, queue_mode))


def _run_one_file(
    file_id: int,
    job_mode: str,
    queue_mode: str,
    log: LogFn | None,
    results: dict | None = None,
) -> bool:
    if _stop_flag.is_set():
        return False
    rows = {f["id"]: f for f in list_files(queue_mode)}
    f = rows.get(file_id)
    if not f:
        _log(log, "warn", tr('Fichier id={0} introuvable dans la queue').format(file_id))
        return False
    if f.get("entry_kind") == ENTRY_FOLDER:
        return False
    if job_mode == MODE_ENCODE:
        reencodes = results.setdefault("reencodes", []) if results is not None else None
        return encode_file(file_id, f, log=log, mode=queue_mode, reencode_log=reencodes)
    return decode_file(file_id, f, log=log, mode=queue_mode)


def process_archive(
    file_ids: list[int],
    queue_mode: str,
    log: LogFn | None = None,
    on_tick: Callable[[], None] | None = None,
) -> dict:
    """Archive un lot — mode simple (.tar.zst) ou expérimental V2 (voir archive_experimental)."""
    from pnakotus.archive_experimental import is_archive_experimental
    from pnakotus.config import load_config

    if is_archive_experimental(load_config()):
        return _process_archive_experimental(file_ids, queue_mode, log=log, on_tick=on_tick)
    return _process_archive_simple(file_ids, queue_mode, log=log, on_tick=on_tick)


def _process_archive_simple(
    file_ids: list[int],
    queue_mode: str,
    log: LogFn | None = None,
    on_tick: Callable[[], None] | None = None,
) -> dict:
    """Concat PNXF + manifeste → .tar.zst (pas de dict / codebook)."""
    from pnakotus.archive_simple import (
        ARCHIVE_SIMPLE_SUFFIX,
        build_simple_manifest,
        make_simple_archive_paths,
        momify_simple_concat,
        pack_simple_archive,
    )
    from pnakotus.queue import attach_archive_batch_file

    clear_stop()
    clear_pause()
    results: dict = {"ok": 0, "fail": 0, "skipped": 0, "failures": []}
    n_reset = prepare_job_start(queue_mode)
    if n_reset:
        _log(log, "info", tr('{0} fichier(s) remis en attente (état work résiduel)').format(n_reset))

    rows = {f["id"]: f for f in list_files(queue_mode)}
    file_ids = sort_file_ids_by_display(file_ids, queue_mode)
    pending = [
        rows[fid]
        for fid in file_ids
        if fid in rows and rows[fid].get("entry_kind") != ENTRY_FOLDER
    ]
    if not pending:
        _log(log, "info", tr("Aucun fichier sélectionné"))
        return results

    if not wait_if_running():
        results["aborted"] = True
        return results

    names = [f.get("name", "?") for f in pending[:4]]
    suffix = f" (+{len(pending) - 4})" if len(pending) > 4 else ""
    _log(log, "info", tr('ARCHIVE — {0} notice(s) : {1}{2}').format(len(pending), ', '.join(names), suffix))
    _log(log, "info", tr('Mode concaténation → flux PNXF dans un {0}').format(ARCHIVE_SIMPLE_SUFFIX))

    paths = [Path(str(f["full_path"])) for f in pending if f.get("full_path")]
    for f in pending:
        update_file(int(f["id"]), mode=queue_mode, state="work", prog=10, error=None)

    ensure_runtime_dirs()
    archive_file, batch_id, staging_dir = make_simple_archive_paths(ARCHIVED)
    set_active_job({"count": len(pending), "done": 0}, mode=queue_mode)

    import shutil

    if not shutil.which("zstd") and not (Path(tool("zstd", "zstd.exe"))).exists():
        err = "zstd introuvable — installez zstd ou placez zstd.exe dans tools/"
        _log(log, "warn", err)
        for f in pending:
            update_file(int(f["id"]), mode=queue_mode, state="error", prog=0, error=err)
            results["fail"] += 1
        set_active_job(None, mode=queue_mode)
        return results

    def _tx_log(msg: str) -> None:
        _log(log, "info", msg)

    try:
        mom = momify_simple_concat(paths, staging_dir, log=_tx_log)
    except Exception as exc:
        _log(log, "warn", tr('ARCHIVE : {0}').format(exc))
        for f in pending:
            update_file(int(f["id"]), mode=queue_mode, state="error", prog=0, error=str(exc))
            results["fail"] += 1
        shutil.rmtree(staging_dir, ignore_errors=True)
        set_active_job(None, mode=queue_mode)
        return results

    if mom.get("cancelled") or _stop_flag.is_set():
        reset_working_files(queue_mode)
        results["aborted"] = True
        shutil.rmtree(staging_dir, ignore_errors=True)
        set_active_job(None, mode=queue_mode)
        return results

    source_map: dict[str, str] = mom.get("source_map", {})
    by_src: dict[str, dict] = {}
    for entry in mom.get("files", []):
        orig = str(entry.get("original", ""))
        staged_name = Path(orig).name
        src = source_map.get(staged_name) or source_map.get(orig)
        if src:
            by_src[src.lower()] = entry

    corpus_path = Path(str(mom.get("corpus_path") or staging_dir / "corpus.pnxf"))
    pnxf_bytes = int(mom.get("pnxf_bytes") or mom.get("total_comp") or 0)
    bundle: dict = {}
    try:
        if not wait_if_running():
            results["aborted"] = True
            reset_working_files(queue_mode)
            return results
        manifest = build_simple_manifest(
            batch_id=batch_id,
            pending_rows=pending,
            source_map=source_map,
            pnxf_bytes=pnxf_bytes,
            archive_bytes=0,
        )
        (staging_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        pack_size = pack_simple_archive(
            staging_dir,
            manifest,
            archive_file,
            corpus_path=corpus_path,
        )
        manifest["total_compressed_bytes"] = pack_size
        bundle = {
            "archive_bytes": pack_size,
            "n_files": len(pending),
            "payload_bytes": pack_size,
            "codebook_embedded": False,
            "codebook_bytes": 0,
        }
        _log(log, "ok", tr('Archive : {0} ({1} Ko)').format(archive_file.name, pack_size // 1024))
    except (OSError, RuntimeError) as exc:
        _log(log, "warn", tr('Empaquetage archive échoué : {0}').format(exc))
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
        set_active_job(None, mode=queue_mode)

    src_total = int(mom.get("total_orig") or 0)
    arch_sz = int(bundle.get("archive_bytes") or 0)
    results["source_bytes"] = src_total
    results["archived_bytes"] = arch_sz
    results["payload_bytes"] = arch_sz
    results["codebook_bytes"] = 0
    results["codebook_embedded"] = True
    results["n_files"] = len(pending)
    results["deliverable_bytes"] = arch_sz
    if src_total > 0 and arch_sz > 0:
        results["deliverable_gain_percent"] = round((1.0 - arch_sz / src_total) * 100.0, 2)
    results["batch_id"] = batch_id
    results["batch_dir"] = str(archive_file)
    results["archive_file"] = str(archive_file)

    ok_ids: list[int] = []
    for f in pending:
        fid = int(f["id"])
        fp = str(f.get("full_path", "")).lower()
        entry = by_src.get(fp)
        if entry and entry.get("ok") and archive_file.is_file():
            update_file(
                fid,
                mode=queue_mode,
                state="done",
                prog=100,
                output_dir=str(archive_file),
                notice=archive_file.name,
            )
            results["ok"] += 1
            ok_ids.append(fid)
        else:
            err = (entry or {}).get("error") or "Échec archivage"
            update_file(fid, mode=queue_mode, state="error", prog=0, error=err)
            results["fail"] += 1
            results["failures"].append({"id": fid, "name": f.get("name", "?")})
        increment_active_job_done(1, mode=queue_mode)
        if on_tick:
            on_tick()

    # l'archive produite apparaît dans le bloc ARCHIVES de la page ; les notices restent dans la file, marquées
    # « done » avec le nom de l'archive (Clear done les retire)

    if _stop_flag.is_set():
        reset_working_files(queue_mode)
        results["aborted"] = True

    if results["ok"]:
        _log(
            log, "ok",
            tr('ARCHIVE terminé — {0} notice(s) → {1}').format(results['ok'], archive_file.name),
        )
    if results["fail"]:
        _log(log, "warn", tr('{0} échec(s)').format(results['fail']))

    return results


def process_unarchive(
    file_ids: list[int],
    queue_mode: str,
    log: LogFn | None = None,
    on_tick: Callable[[], None] | None = None,
) -> dict:
    """Extrait les notices d'une ou plusieurs archives .tar.zst."""
    from pnakotus.archive_extract import is_unarchive_target, unarchive_notices
    from pnakotus.paths import ARCHIVED

    clear_stop()
    results: dict = {"ok": 0, "fail": 0, "skipped": 0, "failures": [], "extracted_paths": []}
    rows = {f["id"]: f for f in list_files(queue_mode)}
    file_ids = sort_file_ids_by_display(file_ids, queue_mode)
    targets = [
        rows[fid] for fid in file_ids
        if fid in rows and is_unarchive_target(rows[fid])
    ]
    if not targets:
        _log(log, "info", tr("Aucune archive sélectionnée à extraire"))
        return results

    _log(log, "info", tr('UNZIP — {0} archive(s)').format(len(targets)))
    extract_root = ARCHIVED / "extracted"
    extract_root.mkdir(parents=True, exist_ok=True)

    for row in targets:
        if _stop_flag.is_set():
            results["aborted"] = True
            break
        archive_path = Path(str(row.get("full_path") or row.get("output_dir") or ""))
        if not archive_path.is_file():
            _log(log, "warn", tr('Archive introuvable : {0}').format(row.get('name', '?')))
            results["fail"] += 1
            continue
        out_dir = extract_root / archive_path.stem
        _log(log, "info", tr('Extraction {0} → {1}/').format(archive_path.name, out_dir.name))
        try:
            info = unarchive_notices(archive_path, out_dir)
        except (OSError, RuntimeError) as exc:
            _log(log, "warn", tr('Échec {0} : {1}').format(archive_path.name, exc))
            results["fail"] += 1
            results["failures"].append({"name": archive_path.name, "error": str(exc)})
            continue
        n_ok = int(info.get("ok") or 0)
        n_fail = int(info.get("fail") or 0)
        results["ok"] += n_ok
        results["fail"] += n_fail
        paths = [str(f["path"]) for f in info.get("files") or [] if f.get("path")]
        results["extracted_paths"].extend(paths)
        if paths:
            from pnakotus.queue import add_paths

            added = add_paths(paths, mode=queue_mode)
            _log(log, "ok", tr('{0} : {1} notice(s) extraites ({2} ajoutées à la liste)').format(archive_path.name, n_ok, len(added)))
        else:
            _log(log, "warn", tr('{0} : aucune notice extraite').format(archive_path.name))
        if on_tick:
            on_tick()

    return results


def _process_archive_experimental(
    file_ids: list[int],
    queue_mode: str,
    log: LogFn | None = None,
    on_tick: Callable[[], None] | None = None,
) -> dict:
    """TRACE-X V2 expérimental — momify deep/CAS, sortie .pnakz (dormant par défaut)."""
    import importlib.util
    from pnakotus.config import load_config
    from pnakotus.archive_bundle import (
        finalize_archive_pack,
        make_archive_pack_paths,
        publish_codebook_to_study,
    )

    spec = importlib.util.spec_from_file_location(
        "pnak_trace_x_runtime",
        codec_script("trace_x", "trace_x.py"),
    )
    if spec is None or spec.loader is None:
        raise ImportError("Module TRACE-X introuvable")
    trace_x = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(trace_x)

    cfg = load_config()
    archive_deep = bool(cfg.get("archive_solid_deep"))
    if archive_deep:
        spec_deep = importlib.util.spec_from_file_location(
            "pnak_trace_x_deep_runtime",
            codec_script("trace_x", "trace_x_deep.py"),
        )
        if spec_deep is None or spec_deep.loader is None:
            raise ImportError("Module TRACE-X deep introuvable")
        trace_x_deep = importlib.util.module_from_spec(spec_deep)
        spec_deep.loader.exec_module(trace_x_deep)
        momify_fn = trace_x_deep.momify_files_solid_deep
        if cfg.get("archive_solid_cas"):
            _log(log, "info", tr("PNAK-CHUNK actif — motifs refs/literals (paliers dict)"))
        _log(log, "info", tr("Mode ARCHIVE deep — dict zstd débridé + soup PNKI"))
    else:
        momify_fn = trace_x.momify_files_solid

    clear_stop()
    results: dict = {"ok": 0, "fail": 0, "skipped": 0, "failures": []}
    n_reset = prepare_job_start(queue_mode)
    if n_reset:
        _log(log, "info", tr('{0} fichier(s) remis en attente (état work résiduel)').format(n_reset))

    rows = {f["id"]: f for f in list_files(queue_mode)}
    file_ids = sort_file_ids_by_display(file_ids, queue_mode)
    pending = [
        rows[fid]
        for fid in file_ids
        if fid in rows and rows[fid].get("entry_kind") != ENTRY_FOLDER
    ]
    if not pending:
        _log(log, "info", tr("Aucun fichier sélectionné"))
        return results

    names = [f.get("name", "?") for f in pending[:4]]
    suffix = f" (+{len(pending) - 4})" if len(pending) > 4 else ""
    _log(log, "info", tr('ARCHIVE — {0} notice(s) : {1}{2}').format(len(pending), ', '.join(names), suffix))

    paths = [Path(str(f["full_path"])) for f in pending if f.get("full_path")]
    for f in pending:
        update_file(int(f["id"]), mode=queue_mode, state="work", prog=10, error=None)

    ensure_runtime_dirs()
    archive_file, batch_id, staging_dir = make_archive_pack_paths(ARCHIVED)
    set_active_job({"count": len(pending), "done": 0}, mode=queue_mode)

    def _tx_log(msg: str) -> None:
        _log(log, "info", msg)

    if not trace_x._ZSTD_LOCAL.exists() and not __import__("shutil").which("zstd"):
        err = f"zstd introuvable — placez zstd.exe dans {trace_x._ZSTD_LOCAL}"
        _log(log, "warn", err)
        for f in pending:
            update_file(int(f["id"]), mode=queue_mode, state="error", prog=0, error=err)
            results["fail"] += 1
        set_active_job(None, mode=queue_mode)
        return results

    try:
        mom = momify_fn(
            paths,
            output_dir=staging_dir,
            force=True,
            log=_tx_log,
            should_stop=lambda: _stop_flag.is_set(),
        )
    except Exception as exc:
        _log(log, "warn", tr('TRACE-X : {0}').format(exc))
        for f in pending:
            update_file(int(f["id"]), mode=queue_mode, state="error", prog=0, error=str(exc))
            results["fail"] += 1
        return results
    finally:
        set_active_job(None, mode=queue_mode)

    if mom.get("cancelled"):
        reset_working_files(queue_mode)
        results["aborted"] = True
        return results

    source_map: dict[str, str] = mom.get("source_map", {})
    by_src: dict[str, dict] = {}
    for entry in mom.get("files", []):
        orig = str(entry.get("original", ""))
        staged_name = Path(orig).name
        src = source_map.get(staged_name) or source_map.get(orig)
        if src:
            by_src[src.lower()] = entry

    tronc = mom.get("tronc_id")
    if tronc:
        _log(log, "ok", tr('Tronc partagé : {0}').format(tronc))

    bundle: dict = {}
    try:
        bundle = finalize_archive_pack(
            staging_dir,
            archive_file,
            batch_id=batch_id,
            mom=mom,
            source_map=source_map,
            pending_rows=pending,
        )
        _log(log, "ok", tr('Archive : {0}').format(archive_file.name))
        if bundle.get("codebook_dict"):
            _log(log, "info", tr('Codebook (recherche / portabilité) : {0}').format(Path(bundle['codebook_dict']).name))
        if load_config().get("archive_send_codebook_to_study"):
            published = publish_codebook_to_study(archive_file)
            if published:
                _log(
                    log,
                    "ok",
                    tr('Codebook → study/{0}').format(Path(published['codebook_dict']).name),
                )
                results["codebook_study"] = published
        src_total = int(mom.get("total_orig") or 0)
        arch_sz = int(bundle.get("archive_bytes") or 0)
        codebook_sz = int(
            bundle.get("codebook_bytes") or bundle.get("embedded_dict_bytes") or 0
        )
        deliverable = arch_sz
        if not bundle.get("codebook_embedded"):
            deliverable = arch_sz + codebook_sz
        n_files = int(bundle.get("n_files") or len(pending))
        if n_files < 100 and src_total > 0:
            _log(
                log, "info",
                tr('Lot modeste ({0} fich.) — le gain net apparaît surtout à partir de ~100–200 notices (dictionnaire amorti).').format(n_files),
            )
        if src_total > 0 and deliverable >= src_total:
            _log(
                log, "warn",
                tr('Livrable .pnakz ({0} Ko) ≥ sources ({1} Ko) — notices déjà compressées ; le .pnakz sert surtout à regrouper (manifeste + empaquetage).').format(deliverable // 1024, src_total // 1024),
            )
        elif bundle.get("payload_gain_percent") is not None:
            _log(
                log, "info",
                tr('Payload solid : {0} Ko (−{1:.1f} % vs .pnak sources)').format(int(mom.get('total_comp') or 0) // 1024, bundle.get('payload_gain_percent')),
            )
    except (OSError, RuntimeError) as exc:
        _log(log, "warn", tr('Empaquetage archive échoué : {0}').format(exc))

    results["source_bytes"] = int(mom.get("total_orig") or 0)
    results["archived_bytes"] = int(bundle.get("archive_bytes") or mom.get("total_comp") or 0)
    results["payload_bytes"] = int(mom.get("total_comp") or 0)
    results["codebook_bytes"] = int(
        bundle.get("codebook_bytes") or bundle.get("embedded_dict_bytes") or 0
    )
    results["n_files"] = int(bundle.get("n_files") or len(pending))
    results["codebook_embedded"] = bool(bundle.get("codebook_embedded"))
    deliverable = results["archived_bytes"] + (
        0 if results["codebook_embedded"] else results["codebook_bytes"]
    )
    src_total = results["source_bytes"]
    if src_total > 0 and deliverable > 0:
        results["deliverable_bytes"] = deliverable
        results["deliverable_gain_percent"] = round(
            (1.0 - deliverable / src_total) * 100.0, 2,
        )
        results["payload_gain_percent"] = bundle.get("payload_gain_percent")
    results["batch_id"] = batch_id
    results["batch_dir"] = str(archive_file)
    results["archive_file"] = str(archive_file)

    for f in pending:
        fid = int(f["id"])
        fp = str(f.get("full_path", "")).lower()
        entry = by_src.get(fp)
        if entry and entry.get("ok") and archive_file.is_file():
            ratio = entry.get("ratio")
            update_file(
                fid,
                mode=queue_mode,
                state="done",
                prog=100,
                output_dir=str(archive_file),
                notice=archive_file.name,
                ratio=round(float(ratio), 1) if ratio is not None else None,
            )
            results["ok"] += 1
        else:
            err = (entry or {}).get("error") or "Échec momification"
            update_file(fid, mode=queue_mode, state="error", prog=0, error=err)
            results["fail"] += 1
            results["failures"].append({"id": fid, "name": f.get("name", "?")})
        increment_active_job_done(1, mode=queue_mode)
        if on_tick:
            on_tick()

    ok_ids = [
        int(f["id"]) for f in pending
        if by_src.get(str(f.get("full_path", "")).lower(), {}).get("ok")
        and archive_file.is_file()
    ]
    if ok_ids:
        from pnakotus.queue import attach_archive_batch_file

        try:
            attached, folder_id = attach_archive_batch_file(queue_mode, archive_file, ok_ids)
            results["archive_folder_id"] = folder_id
        except Exception as exc:
            _log(log, "warn", tr('Regroupement archive : {0}').format(exc))

    if _stop_flag.is_set():
        reset_working_files(queue_mode)
        results["aborted"] = True

    n_ok = results["ok"]
    n_fail = results["fail"]
    if n_ok:
        src_total = int(results.get("source_bytes") or 0)
        deliverable = int(results.get("deliverable_bytes") or 0)
        payload = int(results.get("payload_bytes") or 0)
        if src_total > 0 and deliverable > 0:
            dg = results.get("deliverable_gain_percent")
            if dg is not None and dg >= 0:
                gain_s = f" (−{dg:.1f} % livrable vs sources"
            elif dg is not None:
                gain_s = f" (+{abs(dg):.1f} % livrable vs sources"
            else:
                gain_s = ""
            if payload > 0 and payload < src_total:
                pg = (1.0 - payload / src_total) * 100.0
                gain_s += f", payload momifié −{pg:.1f} %"
            gain_s += ")" if gain_s else ""
        else:
            gain_s = ""
        _log(log, "ok", tr('ARCHIVE terminé — {0} notice(s) → {1}{2}').format(n_ok, archive_file.name, gain_s))
    if n_fail:
        _log(log, "warn", tr('{0} échec(s)').format(n_fail))

    return results


def _bump_job_progress(
    queue_mode: str,
    on_tick: Callable[[], None] | None,
) -> None:
    increment_active_job_done(1, mode=queue_mode)
    if on_tick:
        on_tick()


def process_files(
    file_ids: list[int],
    job_mode: str,
    queue_mode: str,
    log: LogFn | None = None,
    on_tick: Callable[[], None] | None = None,
    max_workers: int | None = None,
    *,
    batch_kind: str = BATCH_KIND_LOT,
) -> dict:
    clear_stop()
    clear_pause()
    results: dict = {"ok": 0, "fail": 0, "skipped": 0, "failures": [], "reencodes": []}
    label = (
        "ENCODE" if job_mode == MODE_ENCODE
        else "DECODE" if job_mode == MODE_DECODE
        else "ARCHIVE"
    )
    n_reset = prepare_job_start(queue_mode)
    if n_reset:
        _log(log, "info", tr('{0} fichier(s) remis en attente (état work résiduel)').format(n_reset))
    if job_mode == MODE_ENCODE:
        n_rec = reconcile_encode_outputs(queue_mode)
        if n_rec:
            _log(log, "ok", tr('{0} notice(s) retrouvée(s) sur disque — reprise sans ré-encodage').format(n_rec))
    rows = {f["id"]: f for f in list_files(queue_mode)}
    file_ids = sort_file_ids_by_display(file_ids, queue_mode)
    pending = [rows[fid] for fid in file_ids if fid in rows]
    work_ids = [
        int(f["id"])
        for f in pending
        if f.get("entry_kind") != ENTRY_FOLDER
        and f.get("id") is not None
        and f.get("state") not in ("done", "reject")
    ]
    skipped_done = sum(
        1 for f in pending
        if f.get("entry_kind") != ENTRY_FOLDER and f.get("state") == "done"
    )
    if skipped_done:
        _log(log, "info", tr('{0} fichier(s) déjà encodé(s) — ignorés').format(skipped_done))

    if not work_ids:
        _log(log, "info", tr("Aucun fichier sélectionné"))
        return results

    names = [rows.get(fid, {}).get("name", "?") for fid in work_ids[:4]]
    suffix = f" (+{len(work_ids) - 4})" if len(work_ids) > 4 else ""
    _log(log, "info", tr('{0} — {1} fichier(s) : {2}{3}').format(label, len(work_ids), ', '.join(names), suffix))

    workers = resolve_worker_count(max_workers)
    if workers > 1:
        workers = min(workers, len(work_ids))

    batch_dir: Path | None = None
    batch_id: str | None = None
    if job_mode == MODE_ENCODE:
        from pnakotus.output_batches import make_encode_batch_dir

        batch_dir, batch_id = make_encode_batch_dir(ENCODED, kind=batch_kind)
        _log(log, "info", tr('Encode → {0}').format(batch_dir))
    elif job_mode == MODE_DECODE:
        from pnakotus.output_batches import make_decode_batch_dir

        batch_dir, batch_id = make_decode_batch_dir(DECODED, kind=batch_kind)
        _log(log, "info", tr('Decode → {0}').format(batch_dir))

    job_info: dict = {
        "count": len(work_ids),
        "done": 0,
        "batch_kind": batch_kind,
        "file_ids": work_ids,
    }
    if batch_dir is not None:
        job_info["batch_dir"] = str(batch_dir)
    if batch_id:
        job_info["batch_id"] = batch_id
    set_active_job(job_info, mode=queue_mode)
    try:
        if workers <= 1:
            for fid in work_ids:
                if _stop_flag.is_set():
                    results["skipped"] += 1
                    break
                if not wait_if_running():
                    results["skipped"] += 1
                    break
                ok = _run_one_file(fid, job_mode, queue_mode, log, results)
                if ok:
                    results["ok"] += 1
                else:
                    results["fail"] += 1
                    _record_failure(results, fid, queue_mode)
                _bump_job_progress(queue_mode, on_tick)
        else:
            gpu_note = " (CUDA)" if cuda_available() else ""
            _log(log, "info", tr('Parallèle : {0} worker(s){1}, {2} fichier(s)').format(workers, gpu_note, len(work_ids)))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {
                    pool.submit(_run_one_file, fid, job_mode, queue_mode, log, results): fid
                    for fid in work_ids
                }
                for fut in as_completed(futures):
                    if _stop_flag.is_set():
                        results["skipped"] += 1
                        for pending_fut in futures:
                            pending_fut.cancel()
                        break
                    if not wait_if_running():
                        results["skipped"] += 1
                        for pending_fut in futures:
                            pending_fut.cancel()
                        break
                    try:
                        ok = fut.result()
                    except Exception as exc:
                        _log(log, "warn", str(exc))
                        ok = False
                    if ok:
                        results["ok"] += 1
                    else:
                        results["fail"] += 1
                        _record_failure(results, futures[fut], queue_mode)
                    _bump_job_progress(queue_mode, on_tick)
    finally:
        if batch_dir is not None and batch_id and not _stop_flag.is_set():
            try:
                attach_job_batch_folder(
                    queue_mode, batch_dir, work_ids, batch_kind=batch_kind,
                )
            except Exception as exc:
                _log(log, "warn", tr('Regroupement lot {0} : {1}').format(batch_id, exc))
        set_active_job(None, mode=queue_mode)
        if batch_dir is not None:
            results["batch_dir"] = str(batch_dir)
            results["batch_id"] = batch_id
        if _stop_flag.is_set():
            reset_working_files(queue_mode)
            results["aborted"] = True
        if job_mode == MODE_ENCODE:
            if flush_encode_work_cache():
                _log(log, "info", tr("Cache encode vidé (notices .pnak conservées dans encoded/)"))

    return results


def _estimate_notice(out_dir: Path, stem: str) -> int:
    total = 0
    suffixes = set(ENCODE_NOTICE_SUFFIXES.values()) | {".xpnak", ".zst"}
    for ext in suffixes:
        p = out_dir / f"{stem}{ext}"
        if p.exists():
            total += p.stat().st_size
    if total:
        return total
    if out_dir.is_dir():
        for p in out_dir.iterdir():
            if p.is_file() and p.suffix.lower() in suffixes:
                total += p.stat().st_size
    return total


def _fmt(n: int) -> str:
    x = float(n)
    for u in ("B", "KB", "MB", "GB"):
        if x < 1024:
            return f"{int(x)} {u}" if u == "B" else f"{x:.0f} {u}"
        x /= 1024
    return f"{x:.1f} GB"
