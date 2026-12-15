"""Conversion livres EPUB/MOBI ↔ PDF via Calibre (ebook-convert)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from pnakotus.paths import python_exe, tool as pnak_tool

BOOK_INPUT_EXT = {".epub", ".mobi", ".azw", ".azw3"}

LIBREOFFICE = pnak_tool("libreoffice", "App", "libreoffice", "program", "soffice.exe")


def _run(cmd: list[str], cwd: Path | None = None) -> None:
    cmd = list(cmd)
    if cmd and cmd[0] in ("py", "python", "pythonw"):
        cmd[0] = str(python_exe())
    print("RUN:", *cmd)
    subprocess.run(cmd, cwd=cwd, check=True)


def ebook_convert_exe() -> Path | None:
    """Calibre ebook-convert — EPUB/MOBI → PDF (LibreOffice ne gère pas l'EPUB)."""
    candidates: list[Path] = []
    which = shutil.which("ebook-convert")
    if which:
        candidates.append(Path(which))
    candidates.extend([
        pnak_tool("calibre", "ebook-convert.exe"),
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Calibre2" / "ebook-convert.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Calibre2" / "ebook-convert.exe",
    ])
    for path in candidates:
        if path.is_file():
            return path
    return None


def epub_to_pdf(epub_path: Path, pdf_path: Path | None = None, *, label: str = "Pnakotus") -> Path:
    """Convertit un EPUB en PDF. Nécessite Calibre ebook-convert."""
    epub_path = Path(epub_path)
    pdf_path = Path(pdf_path) if pdf_path else epub_path.with_suffix(".pdf")
    calibre = ebook_convert_exe()
    if calibre is None:
        raise FileNotFoundError(
            "Calibre (ebook-convert) introuvable. "
            "Installez Calibre ou copiez tools/calibre/ebook-convert.exe."
        )
    print(f"\n[{label}] EPUB → PDF via Calibre")
    _run([str(calibre), str(epub_path), str(pdf_path)])
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Calibre n'a pas produit le PDF attendu : {pdf_path}")
    return pdf_path


def normalize_book_to_pdf(input_path: Path, work: Path, *, label: str = "TRACE-B") -> Path:
    """PDF tel quel ; EPUB/livres → PDF (Calibre, sinon LibreOffice) pour pdftohtml."""
    input_path = Path(input_path)
    ext = input_path.suffix.lower()
    if ext == ".pdf":
        return input_path
    if ext in BOOK_INPUT_EXT:
        work.mkdir(parents=True, exist_ok=True)
        out = work / f"{input_path.stem}.pdf"

        calibre = ebook_convert_exe()
        if calibre is not None:
            print(f"\n[{label}] {ext} → PDF via Calibre")
            _run([str(calibre), str(input_path), str(out)])
            if out.is_file():
                return out
            print("  ⚠  Calibre n'a pas produit le PDF attendu")

        if LIBREOFFICE.is_file():
            print(f"\n[{label}] {ext} → PDF via LibreOffice")
            try:
                _run([
                    str(LIBREOFFICE), "--headless", "--convert-to", "pdf",
                    "--outdir", str(work), str(input_path),
                ])
            except subprocess.CalledProcessError:
                print("  ⚠  LibreOffice : échec de conversion")
            if out.is_file():
                return out

        raise FileNotFoundError(
            f"Impossible de convertir {input_path.name} en PDF. "
            "Installez Calibre (ebook-convert) ou copiez tools/calibre/ebook-convert.exe."
        )
    raise ValueError(
        f"Attendu un PDF ou un livre ({', '.join(sorted(BOOK_INPUT_EXT))}), pas {ext}"
    )
