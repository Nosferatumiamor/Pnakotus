"""Ouvrir l'explorateur sur un fichier (sélectionné) ou un dossier."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices


def reveal_path_in_explorer(path: Path) -> bool:
    try:
        target = path.resolve()
    except OSError:
        return False

    if sys.platform == "win32":
        if target.is_file() and target.exists():
            # Explorer veut /select,"chemin" tel quel : passé en liste, Python mettait des guillemets autour de
            # tout l'argument dès qu'il y avait une espace, et Explorer ouvrait Documents à la place.
            # Ligne de commande directe, sans shell : un chemin Windows ne peut pas contenir de guillemet.
            subprocess.Popen(f'explorer /select,"{target}"')
            return True
        if target.is_dir() and target.exists():
            subprocess.Popen(["explorer", str(target)])
            return True
        parent = target.parent
        if parent.is_dir():
            subprocess.Popen(["explorer", str(parent.resolve())])
            return True
        return False

    if sys.platform == "darwin" and target.exists():
        subprocess.Popen(["open", "-R", str(target)] if target.is_file() else ["open", str(target)])
        return True
    if target.is_file() and target.exists():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.parent)))
        return True
    if target.is_dir() and target.exists():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        return True
    if target.parent.is_dir():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.parent)))
        return True
    return False
