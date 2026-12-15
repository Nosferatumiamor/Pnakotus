"""Statistiques de taille pour un batch ARCHIVE (TRACE-X)."""

from __future__ import annotations

from pathlib import Path

from pnakotus.encode_stats import fmt_bytes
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


# Repères indicatifs (corpus + tronc partagé) — pas des garanties par notice.
ARCHIVE_SCALE_MARKERS = (
    (15, "souvent sans gain net"),
    (100, "gain possible"),
    (200, "compression croissante"),
    (500, "forte si schémas partagés"),
    (1000, "efficacité maximale attendue"),
)


def archive_corpus_tier(n_files: int) -> tuple[str, str]:
    """Retourne (libellé court, explication) selon la taille du lot."""
    if n_files <= 0:
        return "—", "Ajoutez des notices à archiver."
    if n_files < 30:
        return "très petit lot", (
            "Le dictionnaire zstd pèse presque autant que les notices ; "
            "le gain net est rare en dessous de ~30 fichiers."
        )
    if n_files < 100:
        return "petit lot", (
            "Compression en hausse, mais le tronc reste coûteux à amortir."
        )
    if n_files < 200:
        return "lot modeste", (
            "Le dictionnaire commence à être rentabilisé entre ~100 et 200 notices."
        )
    if n_files < 500:
        return "lot moyen", (
            "Dictionnaire bien amorti ; les codes répétés entre notices aident."
        )
    if n_files < 1000:
        return "gros lot", (
            "Efficacité nette attendue si beaucoup de structures partagées."
        )
    return "archivage massif", (
        "Corpus large — c'est là que TRACE-X est le plus rentable."
    )


def format_archive_scale_reference() -> str:
    parts = [f"~{n} fich. → {hint}" for n, hint in ARCHIVE_SCALE_MARKERS]
    return "Repères : " + " · ".join(parts)


def checked_corpus_stats(mode: str = "archive") -> tuple[int, int]:
    """Notices dans la file : (nombre, octets sources .pnak cumulés)."""
    n_files = 0
    src_total = 0
    for f in list_files(mode):
        if f.get("entry_kind") == ENTRY_FOLDER:
            continue
        n_files += 1
        src_total += _file_bytes(f.get("full_path"))
    return n_files, src_total


def format_archive_corpus_hint(n_files: int, source_bytes: int = 0) -> str:
    """Message sidebar — efficacité selon la taille du lot."""
    if n_files <= 0:
        return (
            "Plus vous ajoutez de notices au lot, plus la compression TRACE-X est efficace "
            "(dictionnaire zstd partagé entre toutes les notices)."
        )
    tier, detail = archive_corpus_tier(n_files)
    size_s = f" · {fmt_bytes(source_bytes)}" if source_bytes > 0 else ""
    return (
        f"{n_files} notice(s) dans la file{size_s} — {tier}.\n"
        f"{detail}\n"
        f"The more files you add to the archive, the more effective the compression will be.\n"
        f"{format_archive_scale_reference()}"
    )


def format_archive_idle_stats(mode: str = "archive") -> str:
    """Barre de stats ARCHIVE au repos — gain / Δ toujours visibles, sans pavé repères."""
    n_files, src = checked_corpus_stats(mode)
    if n_files <= 0:
        return "Notices — · .pnakz — · gain — · Δ —"
    src_s = fmt_bytes(src) if src > 0 else "—"
    return f"Notices {src_s} · .pnakz — · gain — · Δ — · {n_files} notices"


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


def archive_batch_bytes(
    file_ids: list[int],
    *,
    mode: str = "archive",
    source_bytes: int | None = None,
) -> tuple[int, int]:
    """Retourne (octets notices source .pnak, octets .xpnak cumulés pour les lignes done)."""
    rows = {f["id"]: f for f in list_files(mode)}
    src_total = source_bytes if source_bytes is not None else 0
    arch_total = 0
    counted_archives: set[str] = set()

    for fid in file_ids:
        f = rows.get(fid)
        if not f or f.get("entry_kind") == ENTRY_FOLDER:
            continue
        if source_bytes is None:
            src_total += _file_bytes(f.get("full_path"))
        if f.get("state") != "done":
            continue
        out_dir = f.get("output_dir")
        if not out_dir:
            continue
        p = Path(str(out_dir))
        if p.suffix.lower() == ".pnakz" and p.is_file():
            key = str(p.resolve()).lower()
            if key not in counted_archives:
                counted_archives.add(key)
                arch_total += p.stat().st_size
            continue
        notice = f.get("notice")
        if notice and notice != "—":
            arch_total += _file_bytes(str(p / str(notice)))

    return src_total, arch_total


def format_archive_stats(
    source_bytes: int,
    archived_bytes: int,
    *,
    partial: bool = False,
    payload_bytes: int | None = None,
    codebook_bytes: int | None = None,
    codebook_embedded: bool = False,
    n_files: int | None = None,
    compact: bool = False,
) -> str:
    """Compare notices .pnak vs livrable archive (.pnakz [+ codebook sidecar si présent])."""
    src_s = fmt_bytes(source_bytes) if source_bytes else "—"
    if source_bytes <= 0:
        return "Notices — · .pnakz — · gain — · Δ —" if compact else f"Notices —  ·  livrable —  ·  gain —  ·  Δ —"
    codebook = int(codebook_bytes or 0)
    deliverable = archived_bytes + codebook if archived_bytes > 0 and not codebook_embedded else archived_bytes
    if deliverable <= 0:
        if compact:
            n = f" · {n_files} notices" if n_files else ""
            tail = " · …" if partial else ""
            return f"Notices {src_s} · .pnakz — · gain — · Δ —{n}{tail}"
        tier = ""
        if n_files is not None and n_files > 0:
            tier_lbl, _ = archive_corpus_tier(n_files)
            tier = f"  ·  {n_files} fich. ({tier_lbl})"
        return f"Notices {src_s}  ·  livrable —  ·  gain —  ·  Δ —{tier}"

    ratio_pct = (1.0 - deliverable / source_bytes) * 100.0
    delta = source_bytes - deliverable
    arch_s = fmt_bytes(archived_bytes)
    if codebook > 0 and not codebook_embedded:
        livrable_s = f".pnakz {arch_s} + codebook {fmt_bytes(codebook)}"
        deliverable = archived_bytes + codebook
    elif codebook > 0 and codebook_embedded:
        livrable_s = f".pnakz {arch_s} (dict {fmt_bytes(codebook)} inclus)"
        deliverable = archived_bytes
    else:
        livrable_s = f".pnakz {arch_s}"
        deliverable = archived_bytes

    if compact:
        out_s = fmt_bytes(deliverable)
        if delta >= 0:
            gain_s = f"−{ratio_pct:.1f} %"
            delta_s = fmt_bytes(delta)
        else:
            gain_s = f"+{abs(ratio_pct):.1f} %"
            delta_s = f"+{fmt_bytes(-delta)}"
        n = f" · {n_files} fich." if n_files else ""
        tail = " · …" if partial else ""
        return f"Notices {src_s} → .pnakz {out_s} · {gain_s} · Δ {delta_s}{n}{tail}"

    if delta >= 0:
        gain_s = f"−{ratio_pct:.1f} %"
        delta_s = fmt_bytes(delta)
    else:
        gain_s = f"+{abs(ratio_pct):.1f} %"
        delta_s = f"+{fmt_bytes(-delta)}"
    tail = "  ·  en cours…" if partial else ""
    extra = ""
    if payload_bytes is not None and payload_bytes > 0 and payload_bytes != archived_bytes:
        extra = f"  ·  payload notices {fmt_bytes(payload_bytes)}"
    tier = ""
    if n_files is not None and n_files > 0:
        tier_lbl, _ = archive_corpus_tier(n_files)
        tier = f"  ·  {n_files} fich. ({tier_lbl})"
    return (
        f"Notices {src_s}  ·  {livrable_s}  ·  {gain_s}  ·  Δ {delta_s}{extra}{tier}{tail}"
    )
