"""Vérification des dépendances Python par codec."""

from __future__ import annotations

import importlib.util
import shutil

# import_name -> nom pip affiché à l'utilisateur
CODEC_PYTHON_DEPS: dict[str, list[tuple[str, str]]] = {
    "TRACE-I": [
        ("torch", "torch"),
        ("compressai", "compressai"),
        ("cv2", "opencv-python"),
        ("PIL", "Pillow"),
        ("numpy", "numpy"),
    ],
    "TRACE-A": [
        ("torch", "torch"),
        ("transformers", "transformers"),
        ("torchaudio", "torchaudio"),
        ("soundfile", "soundfile"),
    ],
    "TRACE-V": [
        ("torch", "torch"),
        ("transformers", "transformers"),
        ("torchaudio", "torchaudio"),
        ("soundfile", "soundfile"),
    ],
    "TRACE-B": [
        ("PIL", "Pillow"),
        ("numpy", "numpy"),
        ("torch", "torch"),
        ("compressai", "compressai"),
        ("cv2", "opencv-python"),
    ],
    "TRACE-E": [
        ("PIL", "Pillow"),
        ("numpy", "numpy"),
        ("torch", "torch"),
        ("compressai", "compressai"),
    ],

    "TRACE-D": [
        ("numpy", "numpy"),
        ("PIL", "Pillow"),
        ("torch", "torch"),
        ("compressai", "compressai"),
        ("cv2", "opencv-python"),
        ("fitz", "pymupdf"),
        ("img2pdf", "img2pdf"),
    ],
    "TRACE-C": [
        ("numpy", "numpy"),
        ("PIL", "Pillow"),
        ("torch", "torch"),
        ("compressai", "compressai"),
        ("cv2", "opencv-python"),
        ("fitz", "pymupdf"),
        ("img2pdf", "img2pdf"),
        ("easyocr", "easyocr"),
        ("surya", "surya-ocr"),
    ],
}


def missing_python_modules(codec: str) -> list[str]:
    missing: list[str] = []
    for import_name, pip_name in CODEC_PYTHON_DEPS.get(codec, []):
        if importlib.util.find_spec(import_name) is None:
            if pip_name not in missing:
                missing.append(pip_name)
    return missing


def codec_deps_message(codec: str) -> str | None:
    missing = missing_python_modules(codec)
    if not missing:
        return None
    pkgs = " ".join(missing)
    return (
        f"Dépendances Python manquantes pour {codec} :\n{', '.join(missing)}\n\n"
        f"Installez-les avec :\n"
        f"  {python_exe()} -m pip install {pkgs}\n\n"
        f"Ou relancez l'installation : scripts/install.ps1 (Windows), scripts/install.sh (Linux, macOS)"
    )


def python_ready() -> bool:
    return shutil.which(python_exe()) is not None


def python_exe() -> str:
    from pnakotus.paths import VENV_PYTHON
    import sys

    if VENV_PYTHON.exists():
        return str(VENV_PYTHON)
    return sys.executable
