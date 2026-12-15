"""Lot de fichiers pour une impression : compression solide LZMA quand elle fait gagner de la place.

Les fichiers d'une même impression sont mis bout à bout (tar) puis compressés ensemble en xz :
la fenêtre LZMA (64 Mo au niveau 9) sert de dictionnaire commun, une redondance entre deux
fichiers n'est payée qu'une fois. Les notices .pnak sortent déjà de codecs entropiques et ne
gagnent souvent presque rien : la compression n'est gardée que si elle économise au moins
GAIN_MIN de la place, sinon les fichiers partent tels quels (chacun garde son nom sur la page).
"""

from __future__ import annotations

import io
import lzma
import tarfile
from dataclasses import dataclass
from pathlib import Path

from pnakotus.paperdata.bridge import bundle_size

LOT_NAME = "pnakotus-lot.tar.xz"
GAIN_MIN = 0.02
_XZ_PRESET = 9 | lzma.PRESET_EXTREME


@dataclass
class PreparedLot:
    paths: list[Path]
    raw_bytes: int
    sent_bytes: int
    solid: bool

    def describe(self) -> str:
        if not self.solid:
            return f"{_fmt(self.raw_bytes)} (sans compression solide)"
        gain = 1 - self.sent_bytes / max(1, self.raw_bytes)
        return f"{_fmt(self.raw_bytes)} → {_fmt(self.sent_bytes)} en LZMA solide (−{gain:.0%})"


def _fmt(n: int) -> str:
    return f"{n / 1024:.1f} Ko" if n < 1024 * 1024 else f"{n / (1024 * 1024):.2f} Mo"


def check_names(paths: list[Path]) -> str | None:
    """Les noms sont gardés sur la page : deux fichiers ne peuvent pas porter le même."""
    seen: dict[str, Path] = {}
    for p in paths:
        key = p.name.lower()
        if key in seen:
            return f"Deux fichiers s'appellent {p.name} ({seen[key].parent.name}/ et {p.parent.name}/)"
        if p.name == LOT_NAME:
            return f"{LOT_NAME} est un nom réservé"
        seen[key] = p
    return None


def prepare(paths: list[Path], work_dir: Path, *, solid: bool) -> PreparedLot:
    raw = bundle_size([(p.name, p.stat().st_size) for p in paths])
    if not solid or not paths:
        return PreparedLot(list(paths), raw, raw, False)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for p in paths:
            info = tar.gettarinfo(str(p), arcname=p.name)
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            with open(p, "rb") as f:
                tar.addfile(info, f)
    packed = lzma.compress(buf.getvalue(), format=lzma.FORMAT_XZ, preset=_XZ_PRESET)
    sent = bundle_size([(LOT_NAME, len(packed))])
    if sent > raw * (1 - GAIN_MIN):
        return PreparedLot(list(paths), raw, raw, False)
    work_dir.mkdir(parents=True, exist_ok=True)
    out = work_dir / LOT_NAME
    out.write_bytes(packed)
    return PreparedLot([out], raw, sent, True)


def unpack_restored(folder: Path) -> list[Path] | None:
    """Défait un lot solide restauré dans son dossier. None s'il n'y en a pas."""
    lot = folder / LOT_NAME
    if not lot.is_file():
        return None
    out: list[Path] = []
    with tarfile.open(lot, mode="r:xz") as tar:
        for m in tar.getmembers():
            # noms à plat écrits par prepare() : rien d'autre n'est extrait
            name = Path(m.name).name
            if not m.isfile() or not name or name in (".", "..") or name != m.name:
                continue
            src = tar.extractfile(m)
            if src is None:
                continue
            dest = folder / name
            if dest.exists():
                dest = folder / f"{dest.stem}-restaure{dest.suffix}"
            dest.write_bytes(src.read())
            out.append(dest)
    lot.unlink()
    return out
