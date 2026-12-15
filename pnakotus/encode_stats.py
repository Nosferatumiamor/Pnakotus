"""Statistiques de taille pour un batch d'encodage."""

from __future__ import annotations

from pathlib import Path

from pnakotus.queue import ENTRY_FOLDER, list_files


def _file_bytes(path: str | None) -> int:
    if not path:
        return 0
    p = Path(path)
    if not p.is_file():
        return 0
    try:
        return p.stat().st_size
    except OSError:
        return 0


def encode_batch_bytes(
    file_ids: list[int],
    *,
    mode: str = "encode",
    source_bytes: int | None = None,
) -> tuple[int, int]:
    """Retourne (octets sources, octets .pnak cumulés pour les lignes done du batch)."""
    rows = {f["id"]: f for f in list_files(mode)}
    src_total = source_bytes if source_bytes is not None else 0
    pnak_total = 0

    for fid in file_ids:
        f = rows.get(fid)
        if not f or f.get("entry_kind") == ENTRY_FOLDER:
            continue
        if source_bytes is None:
            src_total += _file_bytes(f.get("full_path") or f.get("path"))
        if f.get("state") != "done":
            continue
        pnak_total += _file_bytes(f.get("output_dir"))

    return src_total, pnak_total


def fmt_bytes(n: int) -> str:
    if n <= 0:
        return "0 B"
    x = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if x < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(x)} B"
            return f"{x:.1f} {unit}"
        x /= 1024
    return f"{x:.1f} GB"


def format_encode_stats(
    source_bytes: int,
    pnak_bytes: int,
    *,
    partial: bool = False,
    eta: str | None = None,
) -> str:
    src_s = fmt_bytes(source_bytes) if source_bytes else "—"
    if source_bytes <= 0:
        return f"Source — · .pnak — · gain — · Δ —"
    if pnak_bytes <= 0:
        tail = " · …" if partial else ""
        eta_s = f" · {eta}" if eta else ""
        return f"Source {src_s} · .pnak — · gain — · Δ —{eta_s}{tail}"

    ratio_pct = (1.0 - pnak_bytes / source_bytes) * 100.0
    delta = source_bytes - pnak_bytes
    pnak_s = fmt_bytes(pnak_bytes)
    if delta >= 0:
        gain_s = f"−{ratio_pct:.1f} %"
        delta_s = fmt_bytes(delta)
    else:
        gain_s = f"+{abs(ratio_pct):.1f} %"
        delta_s = f"+{fmt_bytes(-delta)}"
    tail = " · …" if partial else ""
    eta_s = f" · {eta}" if eta else ""
    return f"Source {src_s} · .pnak {pnak_s} · {gain_s} · Δ {delta_s}{eta_s}{tail}"


def format_job_eta(remaining_seconds: float | None) -> str:
    """Libellé ETA pour la barre de statut."""
    if remaining_seconds is None or remaining_seconds < 0 or remaining_seconds != remaining_seconds:
        return ""
    s = int(remaining_seconds)
    if s < 45:
        return f"ETA ~{max(1, s)}s"
    if s < 3600:
        m, sec = divmod(s, 60)
        return f"ETA ~{m}m" if sec < 20 else f"ETA ~{m}m{sec // 10 * 10}s"
    h, rem = divmod(s, 3600)
    m = rem // 60
    return f"ETA ~{h}h{m:02d}m"
