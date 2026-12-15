"""Récapitulatif léger de session encode / decode (fichiers txt datés)."""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from pnakotus.encode_stats import format_encode_stats, fmt_bytes
from pnakotus.paths import DATA, ensure_runtime_dirs
from pnakotus.queue import ENTRY_FOLDER

LOGS_ROOT = DATA / "logs"


def ensure_logs_dirs() -> Path:
    ensure_runtime_dirs()
    LOGS_ROOT.mkdir(parents=True, exist_ok=True)
    return LOGS_ROOT


def month_folder_name(when: datetime | None = None) -> str:
    """Sous-dossier mois-année, ex. 06-26 (juin 2026)."""
    dt = when or datetime.now()
    return dt.strftime("%m-%y")


def month_logs_dir(when: datetime | None = None) -> Path:
    d = ensure_logs_dirs() / month_folder_name(when)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _truncate(text: str, max_len: int = 52) -> str:
    s = (text or "").strip()
    if len(s) <= max_len:
        return s
    return s[: max_len - 1] + "…"


def _sample_names(file_ids: list[int], rows: dict[int, dict], *, limit: int = 10) -> list[str]:
    names: list[str] = []
    for fid in file_ids:
        f = rows.get(fid)
        if not f or f.get("entry_kind") == ENTRY_FOLDER:
            continue
        names.append(_truncate(str(f.get("name") or "?")))
        if len(names) >= limit:
            break
    return names


def write_session_log(
    *,
    job_mode: str,
    file_ids: list[int],
    result: dict[str, Any],
    rows: dict[int, dict],
    source_bytes: int = 0,
    pnak_bytes: int = 0,
    when: datetime | None = None,
) -> Path:
    """Écrit un txt récap unique ; retourne le chemin du fichier."""
    dt = when or datetime.now()
    uid = uuid.uuid4().hex[:8]
    out_dir = month_logs_dir(dt)
    fname = f"session_{dt.strftime('%Y%m%d_%H%M%S')}_{uid}.txt"
    path = out_dir / fname

    mode_label = (
        "ENCODE" if job_mode == "encode"
        else "ARCHIVE" if job_mode == "archive"
        else "DECODE"
    )
    ok_n = int(result.get("ok", 0))
    fail_n = int(result.get("fail", 0))
    skipped = int(result.get("skipped", 0))
    total = len(file_ids)
    samples = _sample_names(file_ids, rows)

    lines: list[str] = [
        f"Pnakotus — session {mode_label}",
        f"Date : {dt.strftime('%Y-%m-%d %H:%M:%S')}",
        f"ID   : {uid}",
        "",
        f"Fichiers dans le batch : {total}",
        f"Réussis : {ok_n}  ·  Échecs : {fail_n}  ·  Ignorés : {skipped}",
        "",
    ]

    if samples:
        lines.append(f"Échantillon ({min(len(samples), 10)} premiers) :")
        for name in samples:
            lines.append(f"  · {name}")
        if total > len(samples):
            lines.append(f"  … et {total - len(samples)} autre(s)")
        lines.append("")

    if job_mode == "encode" and source_bytes > 0:
        lines.append("Compression :")
        lines.append(f"  {format_encode_stats(source_bytes, pnak_bytes)}")
        if pnak_bytes > 0:
            ratio = (1.0 - pnak_bytes / source_bytes) * 100.0
            saved = max(0, source_bytes - pnak_bytes)
            lines.append(
                f"  Delta : {fmt_bytes(saved)} économisés "
                f"({ratio:.1f} % de réduction vs sources du batch)"
            )
        lines.append("")
    elif job_mode == "archive" and source_bytes > 0:
        from pnakotus.archive_stats import format_archive_stats

        lines.append("Momification TRACE-X :")
        arch_stats = format_archive_stats(
            source_bytes,
            pnak_bytes,
            payload_bytes=result.get("payload_bytes"),
            codebook_bytes=result.get("codebook_bytes"),
            codebook_embedded=bool(result.get("codebook_embedded")),
            n_files=result.get("n_files"),
        )
        lines.append(f"  {arch_stats}")
        batch_dir = result.get("batch_dir")
        if batch_dir:
            lines.append(f"  Lot : {batch_dir}")
        lines.append("")

    reencodes: list[dict] = list(result.get("reencodes") or [])
    if reencodes:
        lines.append(f"RÉ-ENCODAGES / COPIES ({len(reencodes)}) :")
        for item in reencodes:
            src_n = _truncate(str(item.get("source_name") or "?"), 64)
            notice_n = str(item.get("notice_name") or "?")
            existing_n = str(item.get("existing_name") or "?")
            copy_i = item.get("copy_index", "?")
            lines.append(f"  · {src_n}")
            lines.append(f"    Nouvelle notice : {notice_n}  (copie {copy_i})")
            lines.append(f"    Déjà présent    : {existing_n}")
        lines.append("")

    failures: list[dict] = list(result.get("failures") or [])
    if failures:
        lines.append(f"ÉCHECS ({len(failures)}) :")
        for item in failures:
            name = _truncate(str(item.get("name") or "?"), 64)
            loc = str(item.get("path") or "—")
            err = str(item.get("error") or "échec inconnu").strip()
            lines.append(f"  · {name}")
            lines.append(f"    Fichier : {loc}")
            lines.append(f"    Raison  : {err}")
        lines.append("")
    elif fail_n:
        lines.append("ÉCHECS : voir la console pour le détail.")
        lines.append("")

    lines.append(f"Log : {path.resolve()}")

    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def build_console_summary(
    *,
    job_mode: str,
    result: dict[str, Any],
    source_bytes: int = 0,
    pnak_bytes: int = 0,
) -> tuple[str, list[str]]:
    """Message principal (ok) + lignes warn pour chaque échec."""
    label = (
        "Encodage" if job_mode == "encode"
        else "Archivage" if job_mode == "archive"
        else "Décodage"
    )
    ok_n = int(result.get("ok", 0))
    fail_n = int(result.get("fail", 0))
    main = f"{label} terminé — OK: {ok_n}, échecs: {fail_n}"
    if job_mode == "encode" and source_bytes > 0:
        main += f" · {format_encode_stats(source_bytes, pnak_bytes)}"
        if pnak_bytes > 0:
            ratio = (1.0 - pnak_bytes / source_bytes) * 100.0
            saved = max(0, source_bytes - pnak_bytes)
            main += f" · {ratio:.1f} % compressé · Δ {fmt_bytes(saved)}"
    elif job_mode == "archive":
        src = int(result.get("source_bytes") or 0)
        arch = int(result.get("archived_bytes") or 0)
        if src > 0 and arch > 0:
            from pnakotus.archive_stats import format_archive_stats

            arch_stats = format_archive_stats(
                src,
                arch,
                payload_bytes=result.get("payload_bytes"),
                codebook_bytes=result.get("codebook_bytes"),
                codebook_embedded=bool(result.get("codebook_embedded")),
                n_files=result.get("n_files"),
            )
            main += f" · {arch_stats}"

    reencode_lines: list[str] = []
    for item in result.get("reencodes") or []:
        src_n = item.get("source_name") or "?"
        notice_n = item.get("notice_name") or "?"
        existing_n = item.get("existing_name") or "?"
        copy_i = item.get("copy_index", "?")
        reencode_lines.append(
            f"COPIE ({copy_i}) — {src_n} → {notice_n}  (pnak existant : {existing_n})"
        )

    failure_lines: list[str] = []
    for item in result.get("failures") or []:
        name = item.get("name") or "?"
        loc = item.get("path") or "—"
        err = item.get("error") or "échec"
        failure_lines.append(f"ÉCHEC — {name}  ({loc})  —  {err}")

    return main, reencode_lines + failure_lines
