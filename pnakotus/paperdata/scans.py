"""Scans → images en gris 8 bits (PGM) que l'outil Paper Data sait lire.

Toute image que Pillow ouvre (PNG, JPEG, BMP, TIFF multipage…) et les PDF de scanner
(une image par page, rendue à 600 dpi par PyMuPDF quand il est installé).
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageSequence

SCAN_SUFFIXES = {".bmp", ".png", ".tif", ".tiff", ".jpg", ".jpeg", ".webp", ".pnm", ".pgm", ".pdf"}
PDF_DPI = 600


def _native_dpi(page) -> int:
    """Résolution de l'image qui couvre la page (pages Paper Data : 360 dpi ; PDF de scanner : celle du scan).

    Rééchantillonner une page à une autre résolution brouille ses points : une page Paper Data à 360 dpi
    rendue à 600 dpi peut ne plus montrer ses repères. Sans image pleine page, PDF_DPI.
    """
    try:
        best = 0.0
        for info in page.get_images(full=True):
            w = info[2]
            for r in page.get_image_rects(info[0]):
                if r.width >= page.rect.width * 0.8:
                    best = max(best, w / (r.width / 72))
        if best:
            # une image aux points (PDF Paper Data allégé : 180 dpi) est agrandie d'un facteur entier, au moins 360 dpi :
            # chaque point reste un carré net de plusieurs pixels
            k = max(1, -(-360 // round(best)))
            return int(min(1200, round(best) * k))
    except Exception:  # noqa: BLE001 — PDF exotique : on garde la valeur sûre
        pass
    return PDF_DPI


def is_scan(path: Path) -> bool:
    return path.suffix.lower() in SCAN_SUFFIXES


def to_gray_pages(src: Path, work_dir: Path) -> list[Path]:
    """Une image PGM par page du scan, dans work_dir."""
    work_dir.mkdir(parents=True, exist_ok=True)
    stem = src.stem.replace(" ", "_")
    out: list[Path] = []
    if src.suffix.lower() == ".pdf":
        try:
            import pymupdf as fitz  # PyMuPDF (requirements.txt)
        except ImportError:
            try:
                import fitz
            except ImportError as e:
                raise RuntimeError("Scan PDF : PyMuPDF requis (pip install pymupdf)") from e
        with fitz.open(src) as doc:
            for i, page in enumerate(doc):
                pix = page.get_pixmap(dpi=_native_dpi(page), colorspace=fitz.csGRAY, alpha=False)
                img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                dest = work_dir / f"{stem}-{i + 1:02d}.pgm"
                img.save(dest)
                out.append(dest)
        return out
    with Image.open(src) as im:
        for i, frame in enumerate(ImageSequence.Iterator(im)):
            dest = work_dir / f"{stem}-{i + 1:02d}.pgm"
            if frame.mode.startswith("I;16") or frame.mode == "I":
                # gris 16 bits : convert("L") écrêterait au lieu de mettre à l'échelle
                frame = frame.convert("I").point(lambda v: v * (1 / 256))
            frame.convert("L").save(dest)
            out.append(dest)
    return out
