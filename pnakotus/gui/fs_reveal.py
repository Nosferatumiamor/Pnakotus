"""Ouvrir l'explorateur sur un fichier (sélectionné) ou un dossier."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices


def _shell_select(target: Path) -> bool:
    """Windows : sélectionne l'élément dans la fenêtre Explorer déjà ouverte sur son dossier, sinon en ouvre
    une. Pour un dossier, on pointe son fichier le plus récent (le dossier lui-même s'afficherait dans son parent)."""
    import ctypes
    from ctypes import wintypes

    if target.is_dir():
        try:
            files = [p for p in target.iterdir() if p.is_file()]
        except OSError:
            return False
        if not files:
            return False
        target = max(files, key=lambda p: p.stat().st_mtime)
    try:
        shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32
        ole32.CoInitialize(None)                       # déjà fait par Qt sur le fil principal : sans effet
        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
        shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
        shell32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD]
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        pidl = shell32.ILCreateFromPathW(str(target))
        if not pidl:
            return False
        try:
            return shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0) == 0
        finally:
            shell32.ILFree(pidl)
    except (OSError, AttributeError):
        return False


def reveal_path_in_explorer(path: Path) -> bool:
    try:
        target = path.resolve()
    except OSError:
        return False

    if sys.platform == "win32":
        if target.exists() and _shell_select(target):
            return True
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
