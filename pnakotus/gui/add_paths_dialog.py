"""Sélecteurs système pour ajouter à la file (pas de fenêtre intermédiaire)."""

from __future__ import annotations

from pnakotus.i18n import tr

from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QFileDialog, QWidget

from pnakotus.config import load_config, save_config


def default_browse_dir() -> str:
    """Dernier dossier utilisé, sinon Bureau, sinon profil utilisateur."""
    raw = load_config().get("last_add_files_dir")
    if raw:
        remembered = Path(str(raw))
        if remembered.is_dir():
            return str(remembered.resolve())
    desktop = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.DesktopLocation,
    )
    if desktop:
        desk = Path(desktop)
        if desk.is_dir():
            return str(desk.resolve())
    return str(Path.home().resolve())


def remember_browse_dir(path: str | Path) -> None:
    target = Path(path)
    folder = target if target.is_dir() else target.parent
    if not folder.is_dir():
        return
    cfg = load_config()
    cfg["last_add_files_dir"] = str(folder.resolve())
    save_config(cfg)


def pick_files(
    parent: QWidget | None,
    *,
    title: str,
    start_dir: str | None = None,
) -> list[str]:
    """Ouvre le sélecteur de fichiers natif (multi-sélection)."""
    start = start_dir or default_browse_dir()
    files, _filter = QFileDialog.getOpenFileNames(
        parent,
        title,
        start,
        tr("Tous les fichiers (*.*)"),
    )
    return list(files)


def pick_folder(
    parent: QWidget | None,
    *,
    title: str,
    start_dir: str | None = None,
) -> str | None:
    """Ouvre le sélecteur de dossier natif."""
    start = start_dir or default_browse_dir()
    folder = QFileDialog.getExistingDirectory(
        parent,
        title,
        start,
        QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontResolveSymlinks,
    )
    return folder or None
