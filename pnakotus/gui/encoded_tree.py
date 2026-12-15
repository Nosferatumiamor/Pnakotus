"""Arbre navigable du dossier encoded/ — .pnak draggables, double-clic → queue Paper Data."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QMimeData, QUrl
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QAbstractItemView, QTreeWidget, QTreeWidgetItem

from pnakotus.paths import ENCODED

if TYPE_CHECKING:
    from pnakotus.gui.paperdata_panel import PaperDataPanel

_ROLE_PATH = Qt.ItemDataRole.UserRole


class EncodedTree(QTreeWidget):
    """Répercussion de encoded/ — dossiers datés et .pnak draggables."""

    def __init__(self, panel: PaperDataPanel, parent=None) -> None:
        super().__init__(parent)
        self._panel = panel
        self.setObjectName("paperEncodedTree")
        self.setHeaderHidden(True)
        self.setRootIsDecorated(True)
        self.setAlternatingRowColors(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.itemDoubleClicked.connect(self._on_double_click)

    def startDrag(self, supportedActions) -> None:
        paths = self._selected_pnak_paths()
        if not paths:
            return
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)

    def _selected_pnak_paths(self) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in self.selectedItems():
            raw = item.data(0, _ROLE_PATH)
            if not raw:
                continue
            path = Path(str(raw))
            if path.suffix.lower() != ".pnak" or not path.is_file():
                continue
            key = str(path.resolve())
            if key in seen:
                continue
            seen.add(key)
            out.append(key)
        return out

    def _on_double_click(self, item: QTreeWidgetItem, _column: int) -> None:
        raw = item.data(0, _ROLE_PATH)
        if not raw:
            return
        path = Path(str(raw))
        if path.suffix.lower() == ".pnak" and path.is_file():
            self._panel.add_paths([str(path.resolve())])

    def refresh_tree(self) -> None:
        self.clear()
        root = ENCODED
        if not root.is_dir():
            return
        try:
            entries = sorted(
                root.iterdir(),
                key=lambda p: (not p.is_dir(), p.name.lower()),
            )
        except OSError:
            return
        for entry in entries:
            if entry.is_dir():
                self._add_dir(None, entry)
            elif entry.suffix.lower() == ".pnak":
                self._add_file(None, entry)

    def _add_dir(self, parent: QTreeWidgetItem | None, dir_path: Path) -> QTreeWidgetItem:
        item = QTreeWidgetItem([dir_path.name])
        item.setData(0, _ROLE_PATH, str(dir_path))
        item.setToolTip(0, str(dir_path))
        if parent is None:
            self.addTopLevelItem(item)
        else:
            parent.addChild(item)
        try:
            entries = sorted(
                dir_path.iterdir(),
                key=lambda p: (not p.is_dir(), p.name.lower()),
            )
        except OSError:
            return item
        for entry in entries:
            if entry.is_dir():
                self._add_dir(item, entry)
            elif entry.suffix.lower() == ".pnak":
                self._add_file(item, entry)
        return item

    def _add_file(self, parent: QTreeWidgetItem | None, file_path: Path) -> QTreeWidgetItem:
        item = QTreeWidgetItem([file_path.name])
        item.setData(0, _ROLE_PATH, str(file_path.resolve()))
        item.setToolTip(0, str(file_path.resolve()))
        if parent is None:
            self.addTopLevelItem(item)
        else:
            parent.addChild(item)
        return item
