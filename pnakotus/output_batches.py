"""Lots datés : Pnaks/Decode (sélection cochée) et selected (fichiers isolés du jour)."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

BATCH_KIND_LOT = "lot"
BATCH_KIND_SELECTED = "selected"

_LOT_ENCODE_RE = re.compile(r"^Pnaks(\d+)-(\d{2}-\d{2}-\d{2})$", re.I)
_LOT_DECODE_RE = re.compile(r"^Decode(\d+)-(\d{2}-\d{2}-\d{2})$", re.I)
_LOT_PAPER_PRINT_RE = re.compile(r"^Print(\d+)-(\d{2}-\d{2}-\d{2})$", re.I)
_LOT_PAPER_RESTORE_RE = re.compile(r"^PaperData(\d+)-(\d{2}-\d{2}-\d{2})$", re.I)
_LOT_ARCHIVE_RE = re.compile(r"^Archive(\d+)-(\d{2}-\d{2}-\d{2})(?:\.pnakz)?$", re.I)
_SELECTED_RE = re.compile(r"^selected(\d+)-(\d{2}-\d{2}-\d{2})$", re.I)


def _date_stamp() -> str:
    return datetime.now().strftime("%d-%m-%y")


def _next_lot_name(root: Path, prefix: str) -> str:
    """Pnaks001-DD-MM-YY ou Decode001-DD-MM-YY — un nouveau dossier par job lot."""
    stamp = _date_stamp()
    pat = re.compile(rf"^{re.escape(prefix)}(\d+)-{re.escape(stamp)}$", re.I)
    max_n = 0
    if root.is_dir():
        for entry in root.iterdir():
            if not entry.is_dir():
                continue
            m = pat.match(entry.name)
            if m:
                max_n = max(max_n, int(m.group(1)))
    n = max_n + 1
    width = 3 if n <= 999 else len(str(n))
    return f"{prefix}{n:0{width}d}-{stamp}"


def get_or_create_selected_daily_dir(root: Path) -> tuple[Path, str]:
    """Un seul dossier selected001-DD-MM-YY par jour — réutilisé pour tous les solos."""
    root.mkdir(parents=True, exist_ok=True)
    stamp = _date_stamp()
    pat = re.compile(rf"^selected(\d+)-{re.escape(stamp)}$", re.I)
    candidates: list[tuple[int, Path]] = []
    if root.is_dir():
        for entry in root.iterdir():
            if not entry.is_dir():
                continue
            m = pat.match(entry.name)
            if m:
                candidates.append((int(m.group(1)), entry))
    if candidates:
        candidates.sort(key=lambda x: x[0])
        path = candidates[0][1]
        return path, path.name
    name = f"selected001-{stamp}"
    path = root / name
    path.mkdir(parents=True, exist_ok=True)
    return path, name


def make_encode_batch_dir(encoded_root: Path, *, kind: str = BATCH_KIND_LOT) -> tuple[Path, str]:
    """Plus de dossiers de lot : toutes les notices vont à plat dans OUTPUTS/encoded."""
    encoded_root.mkdir(parents=True, exist_ok=True)
    return encoded_root, encoded_root.name


def make_decode_batch_dir(decoded_root: Path, *, kind: str = BATCH_KIND_LOT) -> tuple[Path, str]:
    """Plus de dossiers de lot : tous les fichiers restaurés vont à plat dans OUTPUTS/decoded."""
    decoded_root.mkdir(parents=True, exist_ok=True)
    return decoded_root, decoded_root.name


def make_paper_print_dir(root: Path) -> tuple[Path, str]:
    """Print001-DD-MM-YY — pages générées depuis l'onglet PAPER DATA (une impression)."""
    root.mkdir(parents=True, exist_ok=True)
    name = _next_lot_name(root, "Print")
    batch_dir = root / name
    batch_dir.mkdir(parents=True, exist_ok=True)
    return batch_dir, name


def make_paper_restore_dir(root: Path) -> tuple[Path, str]:
    """PaperData001-DD-MM-YY — fichiers relus depuis des scans."""
    root.mkdir(parents=True, exist_ok=True)
    name = _next_lot_name(root, "PaperData")
    batch_dir = root / name
    batch_dir.mkdir(parents=True, exist_ok=True)
    return batch_dir, name


def make_archive_batch_name(archived_root: Path, *, suffix: str = ".pnakz") -> str:
    """Archive001-DD-MM-YY — numéroté par jour, comme Pnaks001."""
    stamp = _date_stamp()
    pat = re.compile(rf"^Archive(\d+)-{re.escape(stamp)}{re.escape(suffix)}$", re.I)
    max_n = 0
    if archived_root.is_dir():
        for entry in archived_root.iterdir():
            if not entry.is_file():
                continue
            m = pat.match(entry.name)
            if m:
                max_n = max(max_n, int(m.group(1)))
    n = max_n + 1
    width = 3 if n <= 999 else len(str(n))
    return f"Archive{n:0{width}d}-{stamp}"


def classify_batch_dir_name(name: str) -> tuple[str, str] | None:
    """Retourne (kind, name) — kind ∈ lot_encode | lot_decode | selected."""
    if _SELECTED_RE.match(name):
        return "selected", name
    if _LOT_ENCODE_RE.match(name):
        return "lot_encode", name
    if _LOT_DECODE_RE.match(name):
        return "lot_decode", name
    if _LOT_PAPER_PRINT_RE.match(name):
        return "lot_paper_print", name
    if _LOT_PAPER_RESTORE_RE.match(name):
        return "lot_paper_restore", name
    if _LOT_ARCHIVE_RE.match(name):
        return "lot_archive", name
    return None


def batch_folder_from_path(path: str | Path) -> tuple[str, str] | None:
    """Trouve le dossier lot/selected ancêtre d'un chemin de sortie."""
    p = Path(path)
    for part in reversed(p.parts):
        info = classify_batch_dir_name(part)
        if info:
            return info
    return None


def resolve_encode_batch_dir(output_dir: str | Path) -> Path | None:
    """Dossier lot Pnaks… / selected… contenant une notice encodée."""
    from pnakotus.paths import ENCODED

    p = Path(output_dir).resolve()
    if p.is_file():
        p = p.parent
    encoded_root = ENCODED.resolve()
    for ancestor in [p, *p.parents]:
        if ancestor == encoded_root:
            break
        info = classify_batch_dir_name(ancestor.name)
        if info and info[0] in ("lot_encode", "selected"):
            return ancestor
    return None


def batch_folder_sidebar_line(path: str | Path | None) -> str | None:
    """Libellé barre latérale pour le dossier de sortie."""
    if not path:
        return None
    info = batch_folder_from_path(path)
    if not info:
        return None
    kind, name = info
    if kind == "selected":
        return f"Sélection du jour : {name}"
    if kind == "lot_encode":
        return f"Lot encodé : {name}"
    if kind == "lot_decode":
        return f"Lot décodé : {name}"
    if kind == "lot_paper_print":
        return f"Pages Paper Data : {name}"
    if kind == "lot_paper_restore":
        return f"Paper Data restauré : {name}"
    if kind == "lot_archive":
        return f"Archive : {name}"
    return None
