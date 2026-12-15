"""Splash et icônes Pnakotus (assets/ à la racine du repo)."""

from __future__ import annotations

import sys
from pathlib import Path

from pnakotus.paths import ROOT

ASSETS_DIR = ROOT / "assets"
SPLASH_IMAGE = ASSETS_DIR / "splash.png"
ICON_IMAGE = ASSETS_DIR / "icon.png"
ICON_ICO = ASSETS_DIR / "icon.ico"
LAUNCHER_ICO = ASSETS_DIR / "launcher.ico"

SPLASH_MAX_WIDTH = 420
SPLASH_MAX_HEIGHT = 560

# ID stable pour la barre des tâches Windows (sinon icône pythonw.exe).
WIN_APP_USER_MODEL_ID = "Pnakotus.GenerativeCompression.1"


def apply_windows_taskbar_identity() -> None:
    """Évite l'icône Python dans la barre des tâches quand on lance via pythonw."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            WIN_APP_USER_MODEL_ID
        )
    except (AttributeError, OSError):
        pass


def _icon_path() -> Path | None:
    if ICON_ICO.is_file():
        return ICON_ICO
    if ICON_IMAGE.is_file():
        return ICON_IMAGE
    return None


def load_app_icon():
    from PySide6.QtGui import QIcon

    path = _icon_path()
    if not path:
        return None
    icon = QIcon(str(path.resolve()))
    if icon.isNull() and ICON_IMAGE.is_file() and path != ICON_IMAGE:
        icon = QIcon(str(ICON_IMAGE.resolve()))
    return None if icon.isNull() else icon


def load_splash_pixmap():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPixmap

    if not SPLASH_IMAGE.is_file():
        return None
    pix = QPixmap(str(SPLASH_IMAGE))
    if pix.isNull():
        return None
    if pix.width() > SPLASH_MAX_WIDTH or pix.height() > SPLASH_MAX_HEIGHT:
        pix = pix.scaled(
            SPLASH_MAX_WIDTH,
            SPLASH_MAX_HEIGHT,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return pix
