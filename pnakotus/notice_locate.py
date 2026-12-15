"""Chemins des notices encodées — sans deviner un autre dossier que celui enregistré."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from pnakotus.notices import ENCODE_NOTICE_SUFFIXES
from pnakotus.paths import ENCODED, ensure_runtime_dirs

_COPY_SUFFIX_RE = re.compile(r"^(.+) \((\d+)\)$")
_NOTICE_FILE_SUFFIXES = frozenset(
    ext.lower() for ext in ENCODE_NOTICE_SUFFIXES.values()
)


def _notice_base_stem(stem: str) -> str:
    m = _COPY_SUFFIX_RE.match(stem)
    return m.group(1) if m else stem


def build_encode_notice_index() -> dict[tuple[str, str], Path]:
    """
    Indexe toutes les notices sous ENCODED/ en une passe.
    Clé : (stem_base.lower(), suffix.lower()) → chemin le plus récent.
    """
    ensure_runtime_dirs()
    best: dict[tuple[str, str], tuple[float, Path]] = {}
    if not ENCODED.is_dir():
        return {}
    try:
        entries = list(ENCODED.rglob("*"))
    except OSError:
        return {}
    for p in entries:
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext not in _NOTICE_FILE_SUFFIXES:
            continue
        try:
            mtime = p.stat().st_mtime
        except OSError:
            mtime = 0.0
        base = _notice_base_stem(p.stem)
        key = (base.lower(), ext)
        prev = best.get(key)
        if prev is None or mtime >= prev[0]:
            best[key] = (mtime, p.resolve())
    return {k: v[1] for k, v in best.items()}


@dataclass(frozen=True)
class NoticeAllocation:
    path: Path
    copy_index: int
    existing: Path | None = None


def _notice_extension(codec: str) -> str:
    if codec == "TRACE-A":
        return ".ecdc"
    return ENCODE_NOTICE_SUFFIXES.get(codec, "")


def allocate_notice_path(out_dir: Path, source_stem: str, codec: str) -> NoticeAllocation:
    """Choisit un nom libre : base, puis base (1), base (2), …"""
    ext = _notice_extension(codec)
    return allocate_unique_path(out_dir, source_stem, ext)


def allocate_unique_path(out_dir: Path, source_stem: str, ext: str) -> NoticeAllocation:
    """Nom de fichier unique dans out_dir (doublons → stem (1), stem (2)…)."""
    out_dir = Path(out_dir)
    base = source_stem
    m = _COPY_SUFFIX_RE.match(base)
    if m:
        base = m.group(1)

    occupied: set[int] = set()
    existing_base: Path | None = None

    try:
        entries = list(out_dir.iterdir()) if out_dir.is_dir() else []
    except OSError:
        entries = []

    ext_l = ext.lower()
    for p in entries:
        if not p.is_file() or p.suffix.lower() != ext_l:
            continue
        stem = p.stem
        if stem == base:
            occupied.add(0)
            existing_base = p
        else:
            cm = _COPY_SUFFIX_RE.match(stem)
            if cm and cm.group(1) == base:
                occupied.add(int(cm.group(2)))

    if 0 not in occupied:
        return NoticeAllocation(out_dir / f"{base}{ext}", 0, None)

    n = 1
    while n in occupied:
        n += 1
    ref = existing_base or (out_dir / f"{base}{ext}")
    return NoticeAllocation(out_dir / f"{base} ({n}){ext}", n, ref)


def allocate_restored_path(out_dir: Path, source_stem: str, ext: str) -> Path:
    """Chemin restauré unique : {stem}_restored.ext ou {stem} (1)_restored.ext …"""
    return allocate_unique_path(out_dir, f"{source_stem}_restored", ext).path


def notice_filename(stem: str, codec: str) -> str:
    suffix = ENCODE_NOTICE_SUFFIXES.get(codec, "")
    if codec == "TRACE-A":
        return f"{stem}.ecdc"
    if suffix:
        return f"{stem}{suffix}"
    return stem


def path_from_output_dir(output_dir: str | Path | None, stem: str, codec: str) -> Path | None:
    """Résout output_dir (fichier ou dossier) vers la notice, sans chercher ailleurs."""
    if not output_dir or not stem or not codec:
        return None
    p = Path(str(output_dir))
    if p.is_file():
        return p.resolve() if p.exists() else None
    if p.is_dir():
        cand = p / notice_filename(stem, codec)
        return cand.resolve() if cand.is_file() else None
    # output_dir enregistré comme chemin fichier cible
    return p.resolve() if p.exists() else None


def resolve_encode_output_path(file_row: dict) -> Path | None:
    """Notice d'une ligne encode done — uniquement via output_dir enregistré."""
    codec = str(file_row.get("codec") or "")
    src_raw = file_row.get("full_path") or file_row.get("path")
    stem = Path(str(src_raw)).stem if src_raw else ""
    if not stem and file_row.get("output_dir"):
        stem = Path(str(file_row["output_dir"])).stem
    return path_from_output_dir(file_row.get("output_dir"), stem, codec)


def resolve_decode_input_path(file_row: dict) -> Path | None:
    """Notice à décoder — uniquement le chemin enregistré dans la queue decode."""
    raw = file_row.get("full_path") or file_row.get("path")
    if not raw:
        return None
    p = Path(str(raw))
    return p.resolve() if p.is_file() else None


def missing_notice_hint(stored: str | Path) -> str:
    """Aide si le nom ressemble à d'autres notices dans le même dossier."""
    p = Path(str(stored))
    parent = p.parent
    if not parent.is_dir():
        return ""
    siblings = sorted(
        x.name for x in parent.iterdir()
        if x.is_file() and x.suffix.lower() in {".pnak", ".dpnak", ".cpnak", ".ecdc", ".bpnak", ".epnak", ".vpnak", ".xpnak"}
    )
    if not siblings or p.name in siblings:
        return ""
    shown = ", ".join(siblings[:4])
    if len(siblings) > 4:
        shown += f", … ({len(siblings)} au total)"
    return f" — dans {parent.name}/ : {shown}"


def locate_in_output_dir(stem: str, codec: str, out_dir: Path, *, expected: Path | None = None) -> Path | None:
    """Après encodage : cherche la notice uniquement dans le dossier de sortie prévu."""
    ensure_runtime_dirs()
    if expected is not None and expected.is_file():
        return expected.resolve()
    if out_dir.is_file() and out_dir.exists():
        return out_dir.resolve()
    if out_dir.is_dir():
        cand = out_dir / notice_filename(stem, codec)
        if cand.is_file():
            return cand.resolve()
        ext = _notice_extension(codec).lower()
        base = stem
        try:
            for p in out_dir.iterdir():
                if not p.is_file() or p.suffix.lower() != ext:
                    continue
                if p.stem == base:
                    return p.resolve()
                cm = _COPY_SUFFIX_RE.match(p.stem)
                if cm and cm.group(1) == base:
                    return p.resolve()
        except OSError:
            pass
    return None


def _encode_search_dirs(batch_root: Path, file_row: dict, all_files: list[dict], codec: str) -> list[Path]:
    """Dossiers candidats pour une notice dans un lot encodé."""
    from pnakotus.compression_profiles import normalize_profile
    from pnakotus.config import load_config
    from pnakotus.star_rating import AGGRESSIVE_DIR_NAME, VIDEO_DIR_NAME, effective_star_rating, star_tier_name

    if codec == "TRACE-V":
        return [batch_root / VIDEO_DIR_NAME]
    if load_config().get("encode_output_layout") == "flat":
        return [batch_root]
    profile = normalize_profile(
        file_row.get("compression_profile") or "standard",
    )
    if profile == "aggressive":
        return [batch_root / AGGRESSIVE_DIR_NAME]
    stars = effective_star_rating(file_row, all_files or [])
    return [batch_root / star_tier_name(stars, profile)]


def find_encode_notice_on_disk(
    file_row: dict,
    all_files: list[dict] | None = None,
    *,
    index: dict[tuple[str, str], Path] | None = None,
) -> Path | None:
    """Recherche une notice déjà produite (reprise après crash / relance)."""
    codec = str(file_row.get("codec") or "")
    src_raw = file_row.get("full_path") or file_row.get("path")
    if not src_raw or not codec or codec in ("—", "B ou D", "B/D/C", ""):
        return None
    src = Path(str(src_raw))
    if not src.is_file():
        return None
    stem = src.stem

    recorded = resolve_encode_output_path(file_row)
    if recorded and recorded.is_file():
        return recorded

    ext = _notice_extension(codec).lower()
    if ext and index is not None:
        found = index.get((_notice_base_stem(stem).lower(), ext))
        if found and found.is_file():
            return found

    if index is not None:
        return None

    ensure_runtime_dirs()
    from pnakotus.output_batches import classify_batch_dir_name

    candidates: list[tuple[float, Path]] = []

    def _scan_out_dir(out_dir: Path) -> None:
        found = locate_in_output_dir(stem, codec, out_dir)
        if found and found.is_file():
            try:
                candidates.append((found.stat().st_mtime, found))
            except OSError:
                candidates.append((0.0, found))

    # Lots datés Pnaks* / selected*
    if ENCODED.is_dir():
        batch_dirs: list[Path] = []
        for entry in ENCODED.iterdir():
            if entry.is_dir() and classify_batch_dir_name(entry.name):
                try:
                    batch_dirs.append((entry.stat().st_mtime, entry))
                except OSError:
                    batch_dirs.append((0.0, entry))
        batch_dirs.sort(key=lambda x: x[0], reverse=True)
        for _, batch_root in batch_dirs:
            for out_dir in _encode_search_dirs(batch_root, file_row, all_files or [], codec):
                _scan_out_dir(out_dir)

    # Ancien layout plat (hors lot)
    from pnakotus.star_rating import effective_star_rating, encode_aggressive_dir, encode_tier_dir, encode_video_dir

    legacy_roots = [ENCODED]
    if codec == "TRACE-V":
        legacy_roots.append(encode_video_dir())
    else:
        legacy_roots.extend(
            _encode_search_dirs(ENCODED, file_row, all_files or [], codec),
        )
        legacy_roots.append(encode_aggressive_dir())
        try:
            legacy_roots.append(encode_tier_dir(
                effective_star_rating(file_row, all_files or []),
                file_row.get("compression_profile") or "standard",
            ))
        except Exception:
            pass
    seen: set[str] = set()
    for root in legacy_roots:
        key = str(root.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        _scan_out_dir(root)

    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]
