"""Envoyer des fichiers à la corbeille (Windows : récupérables ; ailleurs : effacés)."""

from __future__ import annotations

import sys
from pathlib import Path


def to_trash(paths: list[Path]) -> list[Path]:
    """Met les fichiers à la corbeille ; retourne ceux qui n'ont pas pu partir (ouverts ailleurs, droits…)."""
    paths = [Path(p) for p in paths if Path(p).exists()]
    if not paths:
        return []
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
        for p in paths:                      # un par un : un fichier verrouillé n'empêche pas les autres
            op = SHFILEOPSTRUCTW(
                wFunc=FO_DELETE, pFrom=str(p.resolve()) + "\0\0",
                fFlags=FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI,
            )
            ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    else:
        for p in paths:
            try:
                p.unlink()
            except OSError:
                pass
    return [p for p in paths if p.exists()]
