"""Aiguillage fichier → codec TRACE."""

from __future__ import annotations

from pathlib import Path

from pnakotus.notices import ARCHIVE_INPUT_EXTENSIONS, DECODE_EXTENSIONS, ENCODE_NOTICE_SUFFIXES

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif", ".gif", ".heic"}
AUDIO_EXT = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".wma", ".opus"}
VIDEO_EXT = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".wmv"}
BOOK_EXT = {".epub", ".mobi", ".azw", ".azw3"}
DOC_EXT = {".pdf"}
# texte et bureautique → TRACE-T (sans perte)
TEXT_EXT = {".txt", ".md", ".text", ".markdown", ".rst", ".log", ".csv", ".tsv", ".json", ".xml", ".html", ".htm",
            ".yaml", ".yml", ".ini", ".tex", ".srt",
            ".docx", ".docm", ".doc", ".odt", ".rtf", ".xlsx", ".xlsm", ".xls", ".ods",
            ".pptx", ".pptm", ".ppt", ".odp"}
ARCHIVE_EXT = {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"}


def fmt_size(n: int) -> str:
    x = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if x < 1024:
            if unit == "B":
                return f"{int(x)} B"
            return f"{x:.1f} {unit}"
        x /= 1024
    return f"{x:.1f} PB"


def fmt_size_mb(n: int) -> float:
    return round(n / (1024 * 1024), 2)


def classify(path: Path) -> dict:
    path = path.resolve()
    ext = path.suffix.lower()
    try:
        size = path.stat().st_size
    except OSError:
        size = 0

    mtime = path.stat().st_mtime if path.exists() else 0
    from datetime import datetime

    date = datetime.fromtimestamp(mtime).strftime("%d/%m/%Y") if mtime else "—"

    base = {
        "path": str(path.parent),
        "full_path": str(path),
        "name": path.name,
        "ext": ext.lstrip(".").upper() or "?",
        "size": fmt_size(size),
        "sizeB": fmt_size_mb(size),
        "date": date,
        "dims": "—",
        "ratio": None,
        "notice": "—",
        "prog": 0,
        "state": "queue",
    }

    if ext in IMAGE_EXT:
        return {
            **base,
            "type": "I",
            "codec": "TRACE-I",
            "cat": "auto",
        }
    if ext in AUDIO_EXT:
        return {
            **base,
            "type": "A",
            "codec": "TRACE-A",
            "cat": "auto",
        }
    if ext in VIDEO_EXT:
        return {
            **base,
            "type": "V",
            "codec": "TRACE-V",
            "cat": "auto",
        }
    if ext == ".epub":
        return {
            **base,
            "type": "E",
            "codec": "TRACE-E",
            "cat": "auto",
        }
    if ext in {".mobi", ".azw", ".azw3"}:
        return {
            **base,
            "type": "B",
            "codec": "TRACE-B",
            "cat": "auto",
        }
    if ext == ".pdf":
        return {
            **base,
            "type": "?",
            "codec": "B/D/C",
            "cat": "choice",
            "state": "choice",
        }
    if ext in TEXT_EXT:
        return {
            **base,
            "type": "T",
            "codec": "TRACE-T",
            "cat": "auto",
        }
    if ext in DOC_EXT:
        return {
            **base,
            "type": "D",
            "codec": "TRACE-D",
            "cat": "auto",
        }
    if ext in ARCHIVE_EXT:
        return {
            **base,
            "type": "Z",
            "codec": "—",
            "cat": "unpnak",
            "state": "unpnak",
        }
    if ext in {".pnak", ".dpnak", ".cpnak", ".ecdc", ".bpnak", ".epnak", ".vpnak", ".tpnak", ".xpnak", ".trace",
               ".zst"}:
        return {
            **base,
            "type": "Q",
            "codec": "notice",
            "cat": "auto",
            "state": "done",
        }

    return {
        **base,
        "type": "Z",
        "codec": "—",
        "cat": "unpnak",
        "state": "unpnak",
    }


DECODE_EXT = DECODE_EXTENSIONS  # compat interne


def _file_row_base(path: Path) -> dict:
    path = path.resolve()
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    from datetime import datetime

    mtime = path.stat().st_mtime if path.exists() else 0
    date = datetime.fromtimestamp(mtime).strftime("%d/%m/%Y") if mtime else "—"
    return {
        "path": str(path.parent),
        "full_path": str(path),
        "name": path.name,
        "ext": path.suffix.lstrip(".").upper() or "?",
        "size": fmt_size(size),
        "sizeB": fmt_size_mb(size),
        "date": date,
        "dims": "—",
        "ratio": None,
        "notice": "—",
        "prog": 0,
    }


def classify_decode(path: Path) -> dict | None:
    """Classifie une notice pour le décodage (ou incompatible)."""
    path = path.resolve()
    if not path.is_file():
        return None

    ext = path.suffix.lower()
    base = _file_row_base(path)

    if ext in DECODE_EXTENSIONS:
        t, codec = DECODE_EXTENSIONS[ext]
        from pnakotus.decode_metadata import infer_decode_metadata

        row = {
            **base,
            "type": t,
            "codec": codec,
            "cat": "auto",
            "state": "queue",
        }
        row.update(infer_decode_metadata(path, codec))
        return row

    expected = ", ".join(sorted(DECODE_EXTENSIONS))
    msg = f"Format non décodable ici ({expected})"
    return {
        **base,
        "type": "Z",
        "codec": "—",
        "cat": "unpnak",
        "state": "reject",
        "error": msg,
        "notice": "NON",
    }


def classify_archive(path: Path) -> dict | None:
    """Classifie une notice pour l'archivage TRACE-X (momification)."""
    path = path.resolve()
    if not path.is_file():
        return None

    ext = path.suffix.lower()
    base = _file_row_base(path)

    if ext in (".xpnak", ".zst", ".pnakz"):
        label = "archive .pnakz" if ext == ".pnakz" else "TRACE-X"
        return {
            **base,
            "type": "X",
            "codec": "TRACE-X",
            "cat": "auto",
            "state": "reject",
            "error": f"Déjà archivé ({label})",
            "notice": "NON",
        }

    if ext in ARCHIVE_INPUT_EXTENSIONS:
        t, codec = ARCHIVE_INPUT_EXTENSIONS[ext]
        return {
            **base,
            "type": t,
            "codec": codec,
            "cat": "auto",
            "state": "queue",
        }

    expected = ", ".join(sorted(ARCHIVE_INPUT_EXTENSIONS))
    msg = f"Format non archivable ici ({expected})"
    return {
        **base,
        "type": "Z",
        "codec": "—",
        "cat": "unpnak",
        "state": "reject",
        "error": msg,
        "notice": "NON",
    }


def scan_paths(paths: list[str], max_mb: float | None = None, mode: str = "encode") -> list[dict]:
    found: list[dict] = []
    seen: set[str] = set()

    for raw in paths:
        p = Path(raw)
        if p.is_file():
            candidates = [p]
        elif p.is_dir():
            candidates = [f for f in p.rglob("*") if f.is_file()]
        else:
            continue

        for f in sorted(candidates):
            key = str(f.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            if mode == "decode":
                item = classify_decode(f)
                if item is None:
                    continue
            elif mode == "archive":
                item = classify_archive(f)
                if item is None:
                    continue
            else:
                item = classify(f)
                if max_mb is not None and item["sizeB"] > max_mb and item["cat"] != "unpnak":
                    item["state"] = "limit"
            found.append(item)

    return found
