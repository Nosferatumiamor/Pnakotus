"""Files d'attente encode / decode persistées."""

from __future__ import annotations

import json
import re
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from pnakotus.codec_quality import codec_supports_quality
from pnakotus.compression_profiles import DEFAULT_PROFILE, PER_FILE_PROFILE
from pnakotus.star_rating import DEFAULT_STAR_RATING, normalize_star_rating, profile_for_star_rating
from pnakotus.config import load_config
from pnakotus.paths import DATA, QUEUE_CORRUPT, ensure_runtime_dirs
from pnakotus.router import scan_paths

_lock = threading.Lock()
_legacy_corrupt_cleaned = False

# Sauvegardes JSON illisibles — conservées pour diagnostic, pas relues par l'app.
_QUEUE_CORRUPT_MAX_PER_MODE = 3

MODE_ENCODE = "encode"
MODE_DECODE = "decode"
MODE_ARCHIVE = "archive"

ENTRY_FILE = "file"
ENTRY_FOLDER = "folder"

_LEGACY = DATA / "queue.json"


def queue_file(mode: str) -> Path:
    ensure_runtime_dirs()
    if mode == MODE_ENCODE and _LEGACY.exists():
        target = DATA / "queue_encode.json"
        if not target.exists():
            shutil.copy2(_LEGACY, target)
    return DATA / f"queue_{mode}.json"


def _empty_state() -> dict[str, Any]:
    return {"files": [], "next_id": 0, "active_job": None}


def _queue_corrupt_dir() -> Path:
    ensure_runtime_dirs()
    QUEUE_CORRUPT.mkdir(parents=True, exist_ok=True)
    return QUEUE_CORRUPT


def _prune_corrupt_backups(mode: str) -> None:
    files = sorted(
        _queue_corrupt_dir().glob(f"queue_{mode}_*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in files[_QUEUE_CORRUPT_MAX_PER_MODE:]:
        try:
            old.unlink()
        except OSError:
            pass


def _backup_corrupt_queue(source: Path, mode: str, *, salvaged: bool) -> None:
    """Archive une queue illisible dans data/queue_corrupt/ (max N par mode)."""
    try:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        tag = "salvaged" if salvaged else "corrupt"
        dest = _queue_corrupt_dir() / f"queue_{mode}_{stamp}_{tag}.json"
        shutil.copy2(source, dest)
        _prune_corrupt_backups(mode)
    except OSError:
        pass


def _cleanup_legacy_corrupt_sidecars() -> None:
    """Retire les anciens *.corrupt.json à la racine de data/ (layout obsolète)."""
    global _legacy_corrupt_cleaned
    if _legacy_corrupt_cleaned:
        return
    _legacy_corrupt_cleaned = True
    for path in DATA.glob("queue_*.corrupt.json"):
        try:
            path.unlink()
        except OSError:
            pass


def _salvage_queue_json(raw: str) -> dict[str, Any] | None:
    """Tente de récupérer une queue tronquée (écriture interrompue)."""
    cut = raw.rfind("    },")
    if cut < 0:
        cut = raw.rfind("    }")
        if cut < 0:
            return None
        body = raw[: cut + len("    }")]
    else:
        body = raw[: cut + len("    }")]
    ids = [int(x) for x in re.findall(r'"id":\s*(\d+)', body)]
    next_id = (max(ids) + 1) if ids else 0
    try:
        return json.loads(
            f"{body}\n  ],\n  \"next_id\": {next_id},\n  \"active_job\": null\n}}"
        )
    except json.JSONDecodeError:
        return None


_BATCH_ROW_RE = re.compile(r"^(Pnaks|Decode|selected)\d+-\d{2}-\d{2}-\d{2}$", re.I)


def _drop_batch_rows(state: dict[str, Any], mode: str) -> bool:
    """Retire les anciennes lignes « lot » (Pnaks…, Decode…, selected…) : les fichiers redeviennent
    des lignes simples, sous leur nom d'origine. ENCODE et DECODE ne regroupent plus rien."""
    if mode not in (MODE_ENCODE, MODE_DECODE):
        return False
    files = state.get("files", [])
    lots = {f.get("id") for f in files
            if f.get("entry_kind") == ENTRY_FOLDER
            and (f.get("batch_kind") or _BATCH_ROW_RE.match(str(f.get("name") or "")))}
    if not lots:
        return False
    keep = []
    for f in files:
        if f.get("id") in lots:
            continue
        if f.get("parent_id") in lots:
            f["parent_id"] = None
            src = f.get("full_path")
            if src:
                f["name"] = Path(str(src)).name
        keep.append(f)
    state["files"] = keep
    return True


def _read_queue_file(mode: str = MODE_ENCODE) -> dict[str, Any]:
    ensure_runtime_dirs()
    _cleanup_legacy_corrupt_sidecars()
    path = queue_file(mode)
    if not path.exists():
        return _empty_state()
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    try:
        state = json.loads(raw)
        if _drop_batch_rows(state, mode):
            _write_queue_file(state, mode)
        return state
    except json.JSONDecodeError:
        salvaged = _salvage_queue_json(raw)
        if salvaged is None:
            _backup_corrupt_queue(path, mode, salvaged=False)
            return _empty_state()
        _backup_corrupt_queue(path, mode, salvaged=True)
        _write_queue_file(salvaged, mode)
        return salvaged


def _write_queue_file(state: dict[str, Any], mode: str = MODE_ENCODE) -> None:
    ensure_runtime_dirs()
    path = queue_file(mode)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    tmp.replace(path)


def load_queue(mode: str = MODE_ENCODE) -> dict[str, Any]:
    with _lock:
        return _read_queue_file(mode)


def save_queue(state: dict[str, Any], mode: str = MODE_ENCODE) -> None:
    with _lock:
        _write_queue_file(state, mode)


def list_files(mode: str = MODE_ENCODE) -> list[dict[str, Any]]:
    with _lock:
        return list(_read_queue_file(mode).get("files", []))


def _row_key(item: dict) -> str:
    kind = item.get("entry_kind", ENTRY_FILE)
    if kind == ENTRY_FOLDER:
        return f"folder:{item.get('full_path') or item.get('path')}".lower()
    return str(item.get("full_path") or item["path"]).lower()


def _next_id(state: dict) -> int:
    fid = state["next_id"]
    state["next_id"] = fid + 1
    return fid


def _sort_key(f: dict) -> tuple:
    return (f.get("queue_pos", f.get("id", 0)), (f.get("name") or "").lower())


def _is_top_level(f: dict) -> bool:
    return f.get("entry_kind") == ENTRY_FOLDER or f.get("parent_id") is None


def _next_queue_pos(state: dict, parent_id: int | None = None) -> int:
    files = state.get("files", [])
    if parent_id is None:
        pool = [f for f in files if _is_top_level(f)]
    else:
        pool = [f for f in files if f.get("parent_id") == parent_id]
    if not pool:
        return 0
    return max(f.get("queue_pos", f.get("id", 0)) for f in pool) + 1


def _append_row(state: dict, row: dict, existing: set[str], *, parent_id: int | None = None) -> dict | None:
    k = _row_key(row)
    if k in existing:
        return None
    fid = _next_id(state)
    row = {
        "id": fid,
        "checked": True,
        "entry_kind": ENTRY_FILE,
        "queue_pos": _next_queue_pos(state, parent_id),
        "star_rating": DEFAULT_STAR_RATING,
        **row,
    }
    state.setdefault("files", []).append(row)
    existing.add(k)
    return row


def effective_compression_profile(file_row: dict, all_files: list[dict]) -> str:
    from pnakotus.compression_profiles import normalize_profile

    if file_row.get("state") == "done":
        return normalize_profile(file_row.get("compression_profile", DEFAULT_PROFILE))
    pid = file_row.get("parent_id")
    if pid is not None:
        parent = next((f for f in all_files if f.get("id") == pid), None)
        if parent and parent.get("entry_kind") == ENTRY_FOLDER:
            fp = parent.get("compression_profile", DEFAULT_PROFILE)
            if fp != PER_FILE_PROFILE and codec_supports_quality(file_row.get("codec")):
                return normalize_profile(fp)
    return normalize_profile(file_row.get("compression_profile", DEFAULT_PROFILE))


def _row_size_bytes(f: dict) -> int:
    if f.get("state") == "done":
        out = f.get("output_dir")
        if out:
            try:
                return Path(str(out)).stat().st_size
            except OSError:
                pass
    fp = f.get("full_path")
    if fp:
        try:
            return Path(str(fp)).stat().st_size
        except OSError:
            pass
    try:
        return int(float(f.get("sizeB") or 0) * 1024 * 1024)
    except (TypeError, ValueError):
        return 0


def _display_sort_key(f: dict, sort_mode: str) -> tuple:
    if sort_mode == "codec":
        return (
            str(f.get("codec") or "").lower(),
            (f.get("name") or "").lower(),
            f.get("queue_pos", f.get("id", 0)),
        )
    if sort_mode == "size":
        return (
            _row_size_bytes(f),
            (f.get("name") or "").lower(),
            f.get("queue_pos", f.get("id", 0)),
        )
    return _sort_key(f)


def _sort_group(files: list[dict], *, sort_mode: str, sort_reverse: bool) -> list[dict]:
    if sort_mode == "import" and not sort_reverse:
        return sorted(files, key=_sort_key)
    return sorted(files, key=lambda f: _display_sort_key(f, sort_mode), reverse=sort_reverse)


def _promote_top_level_first(state: dict, entry_id: int) -> None:
    """Place une entrée racine (dossier lot) en tête de la liste."""
    files = state.get("files", [])
    cur = next((f for f in files if f.get("id") == entry_id), None)
    if cur is None or not _is_top_level(cur):
        return
    top = sorted([f for f in files if _is_top_level(f)], key=_sort_key)
    top = [cur] + [f for f in top if f.get("id") != entry_id]
    for i, f in enumerate(top):
        f["queue_pos"] = i


def _pin_selected_after_done_lots(state: dict) -> None:
    """
    Ordre racine encode : lots done (Pnaks…) → selected → fichiers queue/error.
    Le dossier selected descend quand de nouveaux lots s'empilent, reste au-dessus du reste.
    """
    from pnakotus.output_batches import BATCH_KIND_SELECTED

    files = state.get("files", [])
    top = sorted([f for f in files if _is_top_level(f)], key=_sort_key)
    batch_lots = [
        f for f in top
        if f.get("entry_kind") == ENTRY_FOLDER
        and f.get("batch_kind")
        and f.get("batch_kind") != BATCH_KIND_SELECTED
    ]
    selected_lots = [
        f for f in top
        if f.get("entry_kind") == ENTRY_FOLDER
        and f.get("batch_kind") == BATCH_KIND_SELECTED
    ]
    pinned_ids = {f.get("id") for f in batch_lots} | {f.get("id") for f in selected_lots}
    rest = [f for f in top if f.get("id") not in pinned_ids]
    for i, f in enumerate(batch_lots + selected_lots + rest):
        f["queue_pos"] = i


def display_rows(
    files: list[dict],
    *,
    respect_collapse: bool = True,
    sort_mode: str = "import",
    sort_reverse: bool = False,
) -> list[dict]:
    """Ordre d'affichage : éléments racine mélangés (dossiers + fichiers seuls), enfants repliables."""
    folders = [f for f in files if f.get("entry_kind") == ENTRY_FOLDER]
    by_parent: dict[int, list[dict]] = {}
    orphans: list[dict] = []
    for f in files:
        if f.get("entry_kind", ENTRY_FILE) != ENTRY_FILE:
            continue
        pid = f.get("parent_id")
        if pid is None:
            orphans.append(f)
        else:
            by_parent.setdefault(int(pid), []).append(f)

    from pnakotus.output_batches import BATCH_KIND_SELECTED

    top_level = _sort_group(folders + orphans, sort_mode=sort_mode, sort_reverse=sort_reverse)
    batch_lots = [
        f for f in top_level
        if f.get("entry_kind") == ENTRY_FOLDER
        and f.get("batch_kind")
        and f.get("batch_kind") != BATCH_KIND_SELECTED
    ]
    selected_lots = [
        f for f in top_level
        if f.get("entry_kind") == ENTRY_FOLDER
        and f.get("batch_kind") == BATCH_KIND_SELECTED
    ]
    pinned_ids = {f.get("id") for f in batch_lots} | {f.get("id") for f in selected_lots}
    if batch_lots or selected_lots:
        rest = [f for f in top_level if f.get("id") not in pinned_ids]
        batch_lots = sorted(batch_lots, key=_sort_key)
        selected_lots = sorted(selected_lots, key=_sort_key)
        top_level = batch_lots + selected_lots + rest

    rows: list[dict] = []
    for item in top_level:
        if item.get("entry_kind") == ENTRY_FOLDER:
            rows.append(item)
            show_children = not respect_collapse or not item.get("collapsed")
            if show_children:
                rows.extend(
                    _sort_group(
                        by_parent.get(int(item["id"]), []),
                        sort_mode=sort_mode,
                        sort_reverse=sort_reverse,
                    ),
                )
        else:
            rows.append(item)
    return rows


def display_order_index(mode: str = MODE_ENCODE) -> dict[int, int]:
    """Position d'affichage de chaque fichier (hors lignes dossier)."""
    order: dict[int, int] = {}
    for i, f in enumerate(display_rows(list_files(mode), respect_collapse=False)):
        if f.get("entry_kind") == ENTRY_FOLDER:
            continue
        fid = f.get("id")
        if fid is not None:
            order[int(fid)] = i
    return order


def set_all_checked(checked: bool, mode: str = MODE_ENCODE) -> int:
    """Coche ou décoche toutes les entrées de la file."""
    with _lock:
        state = _read_queue_file(mode)
        files = state.get("files", [])
        for f in files:
            f["checked"] = checked
        _write_queue_file(state, mode)
        return len(files)


def ordered_checked_file_ids(mode: str = MODE_ENCODE) -> list[int]:
    """IDs cochés dans l'ordre d'affichage (dossier → ses fichiers → suivants)."""
    ids: list[int] = []
    for f in display_rows(list_files(mode), respect_collapse=False):
        if f.get("entry_kind") == ENTRY_FOLDER:
            continue
        if f.get("checked") and f.get("id") is not None:
            ids.append(int(f["id"]))
    return ids


def sort_file_ids_by_display(file_ids: list[int], mode: str = MODE_ENCODE) -> list[int]:
    order = display_order_index(mode)
    return sorted(file_ids, key=lambda fid: order.get(fid, 10**9))


def _normalize_queue_positions(files: list[dict]) -> None:
    """Poses entières 0…n pour que monter/descendre reste fiable."""
    top = sorted([f for f in files if _is_top_level(f)], key=_sort_key)
    for i, f in enumerate(top):
        f["queue_pos"] = i

    by_parent: dict[int, list[dict]] = {}
    for f in files:
        if f.get("entry_kind", ENTRY_FILE) == ENTRY_FILE and f.get("parent_id") is not None:
            by_parent.setdefault(int(f["parent_id"]), []).append(f)
    for children in by_parent.values():
        for i, f in enumerate(sorted(children, key=_sort_key)):
            f["queue_pos"] = i


def move_queue_entry(entry_id: int, direction: int, mode: str = MODE_ENCODE) -> bool:
    """Monter (-1) ou descendre (+1) une entrée dans l'ordre d'affichage."""
    if direction not in (-1, 1):
        return False
    with _lock:
        state = _read_queue_file(mode)
        files = state.get("files", [])
        cur = next((f for f in files if f.get("id") == entry_id), None)
        if cur is None:
            return False

        _normalize_queue_positions(files)

        if _is_top_level(cur):
            group = sorted([f for f in files if _is_top_level(f)], key=_sort_key)
        else:
            pid = cur.get("parent_id")
            if pid is None:
                return False
            group = sorted(
                [f for f in files if f.get("parent_id") == pid],
                key=_sort_key,
            )

        idx = next((i for i, f in enumerate(group) if f.get("id") == entry_id), None)
        if idx is None:
            return False
        target = idx + direction
        if target < 0 or target >= len(group):
            return False

        a = group[idx]
        b = group[target]
        a["queue_pos"], b["queue_pos"] = b["queue_pos"], a["queue_pos"]
        _write_queue_file(state, mode)
        return True


def _group_key(f: dict) -> tuple:
    if _is_top_level(f):
        return ("top",)
    pid = f.get("parent_id")
    if pid is None:
        return ("top",)
    return ("child", int(pid))


def move_queue_entry_to_display_index(
    entry_id: int,
    target_display_index: int,
    mode: str = MODE_ENCODE,
    *,
    final_index: bool = False,
) -> bool:
    """Déplace une entrée à un index de display_rows (même groupe parent/dossier).

    final_index=True : l'entrée se retrouve exactement à cet index (glisser-déposer ENCODE/DECODE).
    """
    with _lock:
        state = _read_queue_file(mode)
        files = state.get("files", [])
        visible = display_rows(files, respect_collapse=True)

        from_idx = next(
            (i for i, f in enumerate(visible) if f.get("id") == entry_id),
            None,
        )
        if from_idx is None:
            return False
        if target_display_index < 0 or target_display_index >= len(visible):
            return False
        if from_idx == target_display_index:
            return False

        src = visible[from_idx]
        dst = visible[target_display_index]
        if _group_key(src) != _group_key(dst):
            return False

        _normalize_queue_positions(files)

        if _is_top_level(src):
            group = sorted([f for f in files if _is_top_level(f)], key=_sort_key)
        else:
            pid = int(src["parent_id"])
            group = sorted(
                [f for f in files if f.get("parent_id") == pid],
                key=_sort_key,
            )

        from_g = next(i for i, f in enumerate(group) if f.get("id") == entry_id)
        to_g = next(i for i, f in enumerate(group) if f.get("id") == dst.get("id"))

        item = group.pop(from_g)
        if to_g > from_g and not final_index:
            to_g -= 1
        group.insert(to_g, item)

        for i, f in enumerate(group):
            f["queue_pos"] = i

        _write_queue_file(state, mode)
        return True


def _add_folder_tree(folder: Path, mode: str, state: dict, existing: set[str]) -> list[dict]:
    folder = folder.resolve()
    fk = _row_key({"entry_kind": ENTRY_FOLDER, "full_path": str(folder)})
    if fk in existing:
        return []

    cfg = load_config()
    max_mb = float(cfg.get("max_file_mb", 500))
    scanned = scan_paths([str(folder)], max_mb=max_mb, mode=mode)
    encodable = [s for s in scanned if s.get("state") not in ("unpnak", "reject")]
    if mode == MODE_ENCODE:
        encodable = [s for s in encodable if s.get("state") != "done"]

    folder_id = _next_id(state)
    folder_row = {
        "id": folder_id,
        "checked": True,
        "entry_kind": ENTRY_FOLDER,
        "queue_pos": _next_queue_pos(state, None),
        "path": str(folder.parent),
        "full_path": str(folder),
        "name": folder.name,
        "ext": "DIR",
        "size": "—",
        "sizeB": 0,
        "codec": "—",
        "cat": "folder",
        "state": "queue",
        "collapsed": False,
        "compression_profile": DEFAULT_PROFILE,
        "star_rating": DEFAULT_STAR_RATING,
        "child_count": len(encodable),
    }
    state.setdefault("files", []).append(folder_row)
    existing.add(fk)

    added = [folder_row]
    for item in encodable:
        rel = Path(item["full_path"]).relative_to(folder)
        item = {**item, "name": str(rel), "parent_id": folder_id}
        row = _append_row(state, item, existing, parent_id=folder_id)
        if row:
            added.append(row)
    return added


def _prune_stale_decode_errors(state: dict) -> int:
    """Retire les entrées decode en erreur dont le fichier n'existe plus."""
    kept: list[dict] = []
    removed = 0
    for f in state.get("files", []):
        fp = f.get("full_path")
        if (
            f.get("state") == "error"
            and fp
            and not Path(str(fp)).is_file()
        ):
            removed += 1
            continue
        kept.append(f)
    state["files"] = kept
    return removed


def add_paths(paths: list[str], mode: str = MODE_ENCODE) -> list[dict[str, Any]]:
    cfg = load_config()
    max_mb = float(cfg.get("max_file_mb", 500))

    with _lock:
        state = _read_queue_file(mode)
        if mode == MODE_DECODE:
            _prune_stale_decode_errors(state)
            if not state.get("active_job"):
                reset_working_files_in_state(state)
        existing = {_row_key(f) for f in state.get("files", [])}
        added: list[dict] = []

        for raw in paths:
            p = Path(raw)
            if mode == MODE_ENCODE and p.is_file():
                # un fichier déjà traité peut être remis pour un nouvel encodage (autre niveau, test…)
                key = str(p.resolve()).lower()
                again = next((f for f in state.get("files", [])
                              if f.get("entry_kind") != ENTRY_FOLDER and _row_key(f) == key
                              and f.get("state") in ("done", "error")), None)
                if again is not None:
                    again.update({"state": "queue", "prog": 0, "error": None, "notice": "—",
                                  "ratio": None, "checked": True, "output_dir": None,
                                  "notice_size": None, "notice_bytes": 0,
                                  # nouvel encodage voulu : ne pas « reprendre » l'ancienne notice
                                  "force_reencode": True})
                    added.append(again)
                    continue
            if mode == MODE_DECODE and p.is_file():
                key = str(p.resolve()).lower()
                for f in state.get("files", []):
                    if _row_key(f) == key:
                        f.update({
                            "state": "queue",
                            "prog": 0,
                            "error": None,
                            "notice": "—",
                        })
                        break
            if mode == MODE_ENCODE and p.is_dir():
                added.extend(_add_folder_tree(p, mode, state, existing))
                continue

            if p.is_file():
                batch = scan_paths([raw], max_mb=max_mb, mode=mode)
            elif p.is_dir():
                batch = scan_paths([raw], max_mb=max_mb, mode=mode)
            else:
                continue

            for item in batch:
                row = _append_row(state, item, existing)
                if row:
                    if mode == MODE_ENCODE and codec_supports_quality(item.get("codec")):
                        update_file_in_state(state, row["id"], compression_profile=DEFAULT_PROFILE)
                        row["compression_profile"] = DEFAULT_PROFILE
                    added.append(row)

        _write_queue_file(state, mode)
        return added


def update_file_in_state(queue: dict, file_id: int, **fields: Any) -> dict | None:
    for f in queue.get("files", []):
        if f.get("id") == file_id:
            f.update(fields)
            return f
    return None


def _output_still_valid(row: dict) -> bool:
    out = row.get("output_dir")
    if not out:
        return False
    p = Path(str(out))
    if p.is_file():
        return p.exists()
    if not p.exists():
        return False
    if p.is_dir():
        try:
            return any(p.iterdir())
        except OSError:
            return False
    return False


def reconcile_encode_outputs(mode: str = MODE_ENCODE) -> int:
    """Marque done les entrées queue/error/work dont la notice existe déjà sur disque."""
    if mode != MODE_ENCODE:
        return 0
    from pnakotus.encode_stats import fmt_bytes
    from pnakotus.notice_locate import build_encode_notice_index, find_encode_notice_on_disk

    notice_index = build_encode_notice_index()
    with _lock:
        state = _read_queue_file(mode)
        files = state.get("files", [])
        changed = 0
        for f in files:
            if f.get("entry_kind") == ENTRY_FOLDER:
                continue
            if f.get("state") in ("done", "reject") or f.get("force_reencode"):
                continue
            notice = find_encode_notice_on_disk(f, files, index=notice_index)
            if not notice or not notice.is_file():
                continue
            try:
                src_sz = Path(str(f.get("full_path") or "")).stat().st_size
                notice_sz = notice.stat().st_size
                ratio = max(1, round(100 * notice_sz / src_sz)) if src_sz and notice_sz else None
            except OSError:
                ratio = None
                notice_sz = 0
            f.update({
                "state": "done",
                "prog": 100,
                "ratio": ratio,
                "notice": f"≈{fmt_bytes(notice_sz)}" if notice_sz else "encodé",
                "output_dir": str(notice),
                "notice_size": __import__("pnakotus.router", fromlist=["fmt_size"]).fmt_size(notice_sz) if notice_sz else "—",
                "notice_bytes": int(notice_sz or 0),
                "error": None,
            })
            changed += 1
        if changed:
            _write_queue_file(state, mode)
        return changed


def reconcile_stale_done(mode: str = MODE_ENCODE) -> int:
    """Remet en queue les entrées done dont la sortie n'existe plus."""
    with _lock:
        state = _read_queue_file(mode)
        changed = 0
        for f in state.get("files", []):
            if f.get("entry_kind") == ENTRY_FOLDER:
                continue
            if f.get("state") != "done":
                continue
            if _output_still_valid(f):
                continue
            f.update({
                "state": "queue",
                "prog": 0,
                "ratio": None,
                "notice": "—",
                "output_dir": None,
                "error": None,
            })
            changed += 1
        if changed:
            _write_queue_file(state, mode)
        return changed


def reconcile_selected_batches(mode: str = MODE_ENCODE) -> int:
    """
    Dossiers selected : déployés, au pied des lots done, orphelins done rattachés.
    """
    if mode != MODE_ENCODE:
        return 0
    from collections import defaultdict

    from pnakotus.output_batches import (
        BATCH_KIND_SELECTED,
        classify_batch_dir_name,
        resolve_encode_batch_dir,
    )

    changed = 0
    with _lock:
        state = _read_queue_file(mode)
        for f in state.get("files", []):
            if f.get("entry_kind") == ENTRY_FOLDER and f.get("batch_kind") == BATCH_KIND_SELECTED:
                if f.get("collapsed"):
                    f["collapsed"] = False
                    changed += 1
        before = {
            int(f["id"]): f.get("queue_pos")
            for f in state.get("files", [])
            if _is_top_level(f) and f.get("id") is not None
        }
        _pin_selected_after_done_lots(state)
        after = {
            int(f["id"]): f.get("queue_pos")
            for f in state.get("files", [])
            if _is_top_level(f) and f.get("id") is not None
        }
        if before != after:
            changed += 1
        if changed:
            _write_queue_file(state, mode)

    groups: dict[str, list[int]] = defaultdict(list)
    for f in list_files(mode):
        if f.get("entry_kind") == ENTRY_FOLDER:
            continue
        if f.get("parent_id") is not None:
            continue
        if f.get("state") != "done":
            continue
        out = f.get("output_dir")
        if not out or f.get("id") is None:
            continue
        batch_dir = resolve_encode_batch_dir(str(out))
        if batch_dir is None:
            continue
        info = classify_batch_dir_name(batch_dir.name)
        if not info or info[0] != "selected":
            continue
        groups[str(batch_dir.resolve())].append(int(f["id"]))

    for batch_path, ids in groups.items():
        n, _ = attach_job_batch_folder(
            mode, Path(batch_path), ids, batch_kind=BATCH_KIND_SELECTED,
        )
        changed += n

    return changed


def reconcile_decode_metadata(mode: str = MODE_DECODE) -> int:
    """Met à jour étoiles / qualité des notices decode (chemin ou en-tête .pnak)."""
    if mode != MODE_DECODE:
        return 0
    from pnakotus.decode_metadata import infer_decode_metadata

    with _lock:
        state = _read_queue_file(mode)
        changed = 0
        for f in state.get("files", []):
            if f.get("entry_kind") == ENTRY_FOLDER:
                continue
            fp = f.get("full_path")
            if not fp:
                continue
            inferred = infer_decode_metadata(Path(str(fp)), f.get("codec"))
            if not inferred:
                continue
            updates = {k: v for k, v in inferred.items() if f.get(k) != v}
            if updates:
                f.update(updates)
                changed += 1
        if changed:
            _write_queue_file(state, mode)
        return changed


def reconcile_encode_codecs(mode: str = MODE_ENCODE) -> int:
    """Remet TRACE-I sur les images sans choix utilisateur explicite de TRACE-C."""
    if mode != MODE_ENCODE:
        return 0
    from pnakotus.router import IMAGE_EXT

    with _lock:
        state = _read_queue_file(mode)
        changed = 0
        for f in state.get("files", []):
            if f.get("entry_kind") == ENTRY_FOLDER:
                continue
            fp = f.get("full_path")
            if not fp:
                continue
            ext = Path(str(fp)).suffix.lower()
            if ext not in IMAGE_EXT:
                continue
            if f.get("codec") != "TRACE-C":
                continue
            if f.get("codec_user_chosen"):
                continue
            st = f.get("state")
            f.update({
                "codec": "TRACE-I",
                "type": "I",
                "cat": "auto",
            })
            if st == "choice":
                f["state"] = "queue"
            changed += 1
        if changed:
            _write_queue_file(state, mode)
        return changed


def reconcile_encode_profiles(mode: str = MODE_ENCODE) -> int:
    """Normalise les clés de profil legacy — ne pas écraser les réglages utilisateur."""
    if mode != MODE_ENCODE:
        return 0
    from pnakotus.compression_profiles import normalize_profile

    with _lock:
        state = _read_queue_file(mode)
        changed = 0
        for f in state.get("files", []):
            prof = normalize_profile(f.get("compression_profile"))
            if f.get("compression_profile") != prof:
                f["compression_profile"] = prof
                changed += 1

        if changed:
            _write_queue_file(state, mode)
        return changed


def clear_done(mode: str = MODE_ENCODE) -> int:
    """Retire de la liste les entrées marquées done (pas les dossiers)."""
    with _lock:
        state = _read_queue_file(mode)
        before = len(state.get("files", []))
        state["files"] = [
            f for f in state.get("files", [])
            if f.get("state") != "done" or f.get("entry_kind") == ENTRY_FOLDER
        ]
        removed = before - len(state["files"])
        if removed:
            _write_queue_file(state, mode)
        return removed


def update_file(file_id: int, mode: str = MODE_ENCODE, **fields: Any) -> dict[str, Any] | None:
    with _lock:
        state = _read_queue_file(mode)
        row = update_file_in_state(state, file_id, **fields)
        if row is None:
            return None

        if row.get("entry_kind") == ENTRY_FOLDER and "compression_profile" in fields:
            fp = fields["compression_profile"]
            if fp != PER_FILE_PROFILE:
                for child in state.get("files", []):
                    if child.get("parent_id") == file_id and codec_supports_quality(child.get("codec")):
                        child["compression_profile"] = fp

        if row.get("entry_kind") == ENTRY_FOLDER and "star_rating" in fields:
            rating = normalize_star_rating(fields["star_rating"])
            row["star_rating"] = rating
            if row.get("compression_profile") != PER_FILE_PROFILE:
                profile = profile_for_star_rating(rating)
                row["compression_profile"] = profile
                for child in state.get("files", []):
                    if child.get("parent_id") == file_id:
                        child["star_rating"] = rating
                        if codec_supports_quality(child.get("codec")):
                            child["compression_profile"] = profile

        if row.get("entry_kind") == ENTRY_FOLDER and "checked" in fields:
            checked = fields["checked"]
            for child in state.get("files", []):
                if child.get("parent_id") == file_id:
                    child["checked"] = checked

        _write_queue_file(state, mode)
        return row


def toggle_folder(folder_id: int, mode: str = MODE_ENCODE) -> bool:
    with _lock:
        state = _read_queue_file(mode)
        row = next((f for f in state.get("files", []) if f.get("id") == folder_id), None)
        if not row or row.get("entry_kind") != ENTRY_FOLDER:
            return False
        row["collapsed"] = not row.get("collapsed", False)
        _write_queue_file(state, mode)
        return True


def remove_files_by_filter(filter_key: str, mode: str = MODE_ENCODE) -> int:
    """Retire toutes les entrées fichier correspondant au filtre codec (encode)."""
    from pnakotus.codec_filters import ordered_matching_ids

    ids = ordered_matching_ids(list_files(mode), filter_key)
    if not ids:
        return 0
    remove_ids = set(ids)
    with _lock:
        state = _read_queue_file(mode)
        before = len(state.get("files", []))
        state["files"] = [f for f in state.get("files", []) if f.get("id") not in remove_ids]
        removed = before - len(state["files"])
        if removed:
            _write_queue_file(state, mode)
        return removed


def remove_file(file_id: int, mode: str = MODE_ENCODE) -> bool:
    with _lock:
        state = _read_queue_file(mode)
        target = next((f for f in state.get("files", []) if f.get("id") == file_id), None)
        if not target:
            return False
        remove_ids = {file_id}
        if target.get("entry_kind") == ENTRY_FOLDER:
            for f in state.get("files", []):
                if f.get("parent_id") == file_id:
                    remove_ids.add(f["id"])
        before = len(state.get("files", []))
        state["files"] = [f for f in state.get("files", []) if f.get("id") not in remove_ids]
        if len(state["files"]) < before:
            _write_queue_file(state, mode)
            return True
    return False


def clear_queue(mode: str = MODE_ENCODE) -> None:
    with _lock:
        _write_queue_file(_empty_state(), mode)


def set_active_job(info: dict[str, Any] | None, mode: str = MODE_ENCODE) -> None:
    with _lock:
        state = _read_queue_file(mode)
        state["active_job"] = info
        _write_queue_file(state, mode)


def increment_active_job_done(delta: int = 1, mode: str = MODE_ENCODE) -> None:
    with _lock:
        state = _read_queue_file(mode)
        job = state.get("active_job")
        if job is not None:
            job["done"] = int(job.get("done", 0)) + delta
            _write_queue_file(state, mode)


def reset_working_files(mode: str = MODE_ENCODE) -> int:
    """Remet en queue les fichiers laissés en état work (après annulation)."""
    with _lock:
        state = _read_queue_file(mode)
        changed = reset_working_files_in_state(state)
        if changed:
            _write_queue_file(state, mode)
        return changed


def reset_working_files_in_state(state: dict) -> int:
    changed = 0
    for f in state.get("files", []):
        if f.get("entry_kind") == ENTRY_FOLDER:
            continue
        if f.get("state") != "work":
            continue
        f.update({"state": "queue", "prog": 0, "error": None})
        changed += 1
    return changed


def prepare_job_start(mode: str = MODE_ENCODE) -> int:
    """Remet active_job à zéro et les fichiers work en queue avant un nouveau job."""
    with _lock:
        state = _read_queue_file(mode)
        state["active_job"] = None
        changed = reset_working_files_in_state(state)
        _write_queue_file(state, mode)
        return changed


def get_active_job(mode: str = MODE_ENCODE) -> dict[str, Any] | None:
    with _lock:
        return _read_queue_file(mode).get("active_job")


def repin_batch_folders(mode: str = MODE_ENCODE) -> list[int]:
    """Remet les dossiers lot en tête de liste (file déjà cliqué auparavant)."""
    from pnakotus.output_batches import BATCH_KIND_SELECTED

    with _lock:
        state = _read_queue_file(mode)
        batch = [
            f for f in state.get("files", [])
            if f.get("entry_kind") == ENTRY_FOLDER
            and f.get("batch_kind")
            and f.get("batch_kind") != BATCH_KIND_SELECTED
        ]
        selected = [
            f for f in state.get("files", [])
            if f.get("entry_kind") == ENTRY_FOLDER
            and f.get("batch_kind") == BATCH_KIND_SELECTED
        ]
        if not batch and not selected:
            return []
        _pin_selected_after_done_lots(state)
        _write_queue_file(state, mode)
        return [int(f["id"]) for f in batch + selected]


def attach_job_batch_folder(
    mode: str,
    batch_dir: Path,
    file_ids: list[int],
    *,
    batch_kind: str = "lot",
) -> tuple[int, int | None]:
    """Regroupe les fichiers done d'un job sous une ligne dossier (Pnaks… / Decode…).

    ENCODE et DECODE n'utilisent plus ce regroupement : les lignes traitées restent en place
    (colorées), et les sorties se consultent dans les onglets ENCODED et DECODED.
    """
    from pnakotus.output_batches import BATCH_KIND_SELECTED

    if mode in (MODE_ENCODE, MODE_DECODE):
        return 0, None

    batch_dir = Path(batch_dir).resolve()
    is_selected = batch_kind == BATCH_KIND_SELECTED
    with _lock:
        state = _read_queue_file(mode)
        fk = _row_key({"entry_kind": ENTRY_FOLDER, "full_path": str(batch_dir)})
        folder = next((f for f in state.get("files", []) if _row_key(f) == fk), None)
        created = folder is None
        if folder is None:
            folder_id = _next_id(state)
            folder = {
                "id": folder_id,
                "checked": True,
                "entry_kind": ENTRY_FOLDER,
                "queue_pos": _next_queue_pos(state, None),
                "path": str(batch_dir.parent),
                "full_path": str(batch_dir),
                "name": batch_dir.name,
                "ext": "DIR",
                "size": "—",
                "sizeB": 0,
                "codec": "—",
                "cat": "folder",
                "state": "done",
                "collapsed": not is_selected,
                "compression_profile": DEFAULT_PROFILE,
                "star_rating": DEFAULT_STAR_RATING,
                "child_count": 0,
                "batch_kind": batch_kind,
            }
            state.setdefault("files", []).append(folder)
        else:
            folder_id = int(folder["id"])
            folder["state"] = "done"
            folder["batch_kind"] = batch_kind
            if is_selected:
                folder["collapsed"] = False

        attached = 0
        id_set = {int(i) for i in file_ids}
        child_pos = max(
            (
                f.get("queue_pos", f.get("id", 0))
                for f in state.get("files", [])
                if f.get("parent_id") == folder_id
            ),
            default=-1,
        )
        attach_order = {int(fid): i for i, fid in enumerate(file_ids)}
        for f in sorted(
            (f for f in state.get("files", []) if f.get("id") in id_set),
            key=lambda row: attach_order.get(int(row["id"]), 10**9),
        ):
            if f.get("entry_kind") == ENTRY_FOLDER:
                continue
            if f.get("state") != "done":
                continue
            f["parent_id"] = folder_id
            child_pos += 1
            f["queue_pos"] = child_pos
            out = f.get("output_dir")
            if out:
                try:
                    rel = Path(str(out)).resolve().relative_to(batch_dir)
                    f["name"] = str(rel).replace("\\", "/")
                except ValueError:
                    pass
            attached += 1

        folder["child_count"] = sum(
            1 for f in state.get("files", [])
            if f.get("parent_id") == folder_id and f.get("entry_kind") != ENTRY_FOLDER
        )
        if attached or created:
            if not is_selected:
                _promote_top_level_first(state, folder_id)
            _pin_selected_after_done_lots(state)
        _write_queue_file(state, mode)
        return attached, folder_id


def attach_archive_batch_file(
    mode: str,
    archive_file: Path,
    file_ids: list[int],
    *,
    batch_kind: str = "archive",
) -> tuple[int, int | None]:
    """
    Regroupe les notices archivées sous une ligne lot repliable (fichier .tar.zst unique).
    """
    archive_file = Path(archive_file).resolve()
    with _lock:
        state = _read_queue_file(mode)
        fk = _row_key({"entry_kind": ENTRY_FOLDER, "full_path": str(archive_file)})
        folder = next((f for f in state.get("files", []) if _row_key(f) == fk), None)
        if folder is None:
            folder_id = _next_id(state)
            try:
                sz = archive_file.stat().st_size
            except OSError:
                sz = 0
            folder = {
                "id": folder_id,
                "checked": True,
                "entry_kind": ENTRY_FOLDER,
                "queue_pos": _next_queue_pos(state, None),
                "path": str(archive_file.parent),
                "full_path": str(archive_file),
                "name": archive_file.name,
                "ext": archive_file.suffix or ".zst",
                "size": _fmt_size(sz) if sz else "—",
                "sizeB": sz,
                "codec": "ARCHIVE",
                "cat": "archive",
                "type": "Z",
                "state": "done",
                "collapsed": True,
                "compression_profile": DEFAULT_PROFILE,
                "star_rating": DEFAULT_STAR_RATING,
                "child_count": 0,
                "batch_kind": batch_kind,
                "notice": archive_file.name,
            }
            state.setdefault("files", []).append(folder)
        else:
            folder_id = int(folder["id"])
            folder["state"] = "done"
            folder["batch_kind"] = batch_kind
            folder["collapsed"] = True
            try:
                sz = archive_file.stat().st_size
                folder["sizeB"] = sz
                folder["size"] = _fmt_size(sz)
            except OSError:
                pass

        attached = 0
        id_set = {int(i) for i in file_ids}
        for f in state.get("files", []):
            fid = f.get("id")
            if fid not in id_set:
                continue
            if f.get("entry_kind") == ENTRY_FOLDER:
                continue
            if f.get("state") != "done":
                continue
            f["parent_id"] = folder_id
            f["output_dir"] = str(archive_file)
            f["notice"] = archive_file.name
            attached += 1

        folder["child_count"] = sum(
            1 for f in state.get("files", [])
            if f.get("parent_id") == folder_id
        )
        _promote_top_level_first(state, folder_id)
        _write_queue_file(state, mode)
        return attached, folder_id


def attach_files_to_queue_folder(
    mode: str,
    folder_id: int,
    file_ids: list[int],
) -> int:
    """Rattache des fichiers done à un dossier lot déjà présent dans la queue."""
    with _lock:
        state = _read_queue_file(mode)
        folder = next(
            (f for f in state.get("files", []) if f.get("id") == folder_id),
            None,
        )
    if not folder or folder.get("entry_kind") != ENTRY_FOLDER:
        return 0
    batch_path = folder.get("full_path")
    if not batch_path:
        return 0
    kind = str(folder.get("batch_kind") or "lot")
    attached, _ = attach_job_batch_folder(
        mode,
        Path(str(batch_path)),
        file_ids,
        batch_kind=kind,
    )
    return attached


def _fmt_size(n: int) -> str:
    x = float(n)
    for u in ("o", "Ko", "Mo", "Go"):
        if x < 1024:
            return f"{int(x)} {u}" if u == "o" else f"{x:.1f} {u}"
        x /= 1024
    return f"{x:.1f} Go"


def run_with_lock(fn: Callable[[], Any]) -> Any:
    with _lock:
        return fn()
