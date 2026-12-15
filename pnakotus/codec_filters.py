"""Filtres de navigation par codec / zone de décision (file encode)."""

from __future__ import annotations

from pathlib import Path

from pnakotus.queue import ENTRY_FOLDER, display_rows
from pnakotus.router import IMAGE_EXT

CHOICE_CODECS = frozenset({"B/D/C", "B ou D", "—", ""})
IMAGE_SWITCH_CODECS = frozenset({"TRACE-I", "TRACE-C"})

# (clé, libellé court) — les groupes se chevauchent volontairement
FILTER_GROUPS: list[tuple[str, str]] = [
    ("choice", "À décider"),
    ("img_ic", "Images I/C"),
    ("pdf_bdc", "PDF B/D/C"),
    ("TRACE-I", "TRACE-I"),
    ("TRACE-C", "TRACE-C"),
    ("TRACE-B", "TRACE-B"),
    ("TRACE-D", "TRACE-D"),
    ("TRACE-E", "TRACE-E"),
    ("TRACE-A", "TRACE-A"),
    ("TRACE-V", "TRACE-V"),
]


def _path_ext(file_row: dict) -> str:
    fp = file_row.get("full_path") or file_row.get("path") or ""
    return Path(str(fp)).suffix.lower()


def _is_image_row(file_row: dict) -> bool:
    return _path_ext(file_row) in IMAGE_EXT


def _is_pdf_row(file_row: dict) -> bool:
    return _path_ext(file_row) == ".pdf"


def file_matches_filter(file_row: dict, filter_key: str) -> bool:
    if file_row.get("entry_kind") == ENTRY_FOLDER:
        return False

    codec = file_row.get("codec") or ""
    state = file_row.get("state", "")

    if filter_key == "choice":
        return state == "choice" or codec in CHOICE_CODECS

    if filter_key == "img_ic":
        return _is_image_row(file_row) and codec in IMAGE_SWITCH_CODECS

    if filter_key == "pdf_bdc":
        if _is_pdf_row(file_row):
            return True
        return state == "choice" and codec == "B/D/C"

    if filter_key.startswith("TRACE-"):
        return codec == filter_key

    return False


def ordered_matching_ids(files: list[dict], filter_key: str) -> list[int]:
    ids: list[int] = []
    for f in display_rows(files, respect_collapse=False):
        if f.get("entry_kind") == ENTRY_FOLDER:
            continue
        if file_matches_filter(f, filter_key):
            fid = f.get("id")
            if fid is not None:
                ids.append(int(fid))
    return ids


def filter_counts(files: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for key, _label in FILTER_GROUPS:
        counts[key] = len(ordered_matching_ids(files, key))
    return counts


def active_filter_groups(counts: dict[str, int]) -> list[tuple[str, str, int]]:
    """Groupes de filtre présents dans le lot (count > 0)."""
    out: list[tuple[str, str, int]] = []
    for key, label in FILTER_GROUPS:
        n = counts.get(key, 0)
        if n > 0:
            out.append((key, label, n))
    return out


def summary_line(counts: dict[str, int]) -> str:
    parts = [
        f"I/C:{counts.get('img_ic', 0)}",
        f"I:{counts.get('TRACE-I', 0)}",
        f"C:{counts.get('TRACE-C', 0)}",
        f"PDF:{counts.get('pdf_bdc', 0)}",
        f"?:{counts.get('choice', 0)}",
    ]
    return " · ".join(parts)
