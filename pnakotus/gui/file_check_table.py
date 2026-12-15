"""Liste de fichiers en tableau : case à cocher, nom, poids, date et heure (listes SCAN et FICHIERS RESTAURÉS de PAPER DATA)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from pnakotus.i18n import tr

COL_CHECK, COL_NAME, COL_SIZE, COL_DATE = range(4)
_PATH = Qt.ItemDataRole.UserRole


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} o"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} Ko"
    return f"{n / 1024 / 1024:.1f} Mo"


class FileCheckTable(QTableWidget):
    """Tableau de fichiers. Les actions portent sur les lignes cochées, sinon sur les lignes surlignées, sinon sur tout."""

    files_dropped = Signal(list)
    file_activated = Signal(object)          # Path, double-clic

    def __init__(self, parent=None, *, accept_drops: bool = False) -> None:
        super().__init__(0, 4, parent)
        self.setHorizontalHeaderLabels(["", tr("Fichier"), tr("Poids"), tr("Date")])
        hdr = self.horizontalHeader()
        hdr.setSectionResizeMode(COL_CHECK, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        fm = self.fontMetrics()                      # largeurs fixes : poids et date jamais tronqués
        for col, sample in ((COL_SIZE, "999.9 Ko"), (COL_DATE, "15/12/26 03:29")):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.setColumnWidth(col, fm.horizontalAdvance(sample) + 22)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(22)
        self.setWordWrap(False)
        self.cellDoubleClicked.connect(self._activated)
        self.cellPressed.connect(self._pressed)
        self.setAcceptDrops(accept_drops)

    # ── contenu ─────────────────────────────────────────────
    def add_file(self, path: Path, note: str = "", *, fresh: bool = False) -> bool:
        key = str(Path(path).resolve())
        if key in {str(p) for p in self.all_paths()}:
            return False
        try:
            st = Path(path).stat()
            size, when = _fmt_size(st.st_size), datetime.fromtimestamp(st.st_mtime).strftime("%d/%m/%y %H:%M")
        except OSError:
            size, when = "?", ""
        row = self.rowCount()
        self.insertRow(row)
        check = QTableWidgetItem()
        check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        check.setCheckState(Qt.CheckState.Unchecked)
        name = QTableWidgetItem(Path(path).name + (f"  ({note})" if note else ""))
        name.setData(_PATH, key)
        name.setToolTip(key)
        size_item = QTableWidgetItem(size)
        size_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for col, item in ((COL_CHECK, check), (COL_NAME, name), (COL_SIZE, size_item), (COL_DATE, QTableWidgetItem(when))):
            self.setItem(row, col, item)
        self.resizeColumnToContents(COL_CHECK)
        if fresh:
            self._set_fresh(row, True)
            self.scrollToItem(name)
        return True

    def _set_fresh(self, row: int, on: bool) -> None:
        """Ligne toute neuve : surlignée en jaune jusqu'au premier clic."""
        from PySide6.QtGui import QBrush, QColor

        for col in range(self.columnCount()):
            item = self.item(row, col)
            if item is not None:
                done = bool(item.data(Qt.ItemDataRole.UserRole + 2))
                item.setBackground(QBrush(QColor("#4d4210")) if on else QBrush(QColor("#17301f")) if done else QBrush())
                item.setData(Qt.ItemDataRole.UserRole + 1, on)

    def mark_done(self, paths) -> None:
        """Fichiers traités : ligne teintée verte, comme dans les autres listes (remplace le jaune de nouveauté)."""
        wanted = {str(Path(p).resolve()).lower() for p in paths}
        for r in range(self.rowCount()):
            p = self.path_at_row(r)
            if p is None or str(Path(p).resolve()).lower() not in wanted:
                continue
            for col in range(self.columnCount()):
                item = self.item(r, col)
                if item is not None:
                    item.setData(Qt.ItemDataRole.UserRole + 2, True)
            self._set_fresh(r, False)

    def _pressed(self, row: int, _col: int) -> None:
        item = self.item(row, COL_NAME)
        if item is not None and item.data(Qt.ItemDataRole.UserRole + 1):
            self._set_fresh(row, False)

    def clear_files(self) -> None:
        self.setRowCount(0)

    def count(self) -> int:
        return self.rowCount()

    def path_at_row(self, row: int) -> Path | None:
        item = self.item(row, COL_NAME)
        return Path(item.data(_PATH)) if item is not None else None

    def all_paths(self) -> list[Path]:
        return [p for r in range(self.rowCount()) if (p := self.path_at_row(r)) is not None]

    def checked_paths(self) -> list[Path]:
        return [p for r in range(self.rowCount())
                if (c := self.item(r, COL_CHECK)) is not None and c.checkState() == Qt.CheckState.Checked
                and (p := self.path_at_row(r)) is not None]

    def selected_paths(self) -> list[Path]:
        rows = sorted({i.row() for i in self.selectionModel().selectedRows()})
        return [p for r in rows if (p := self.path_at_row(r)) is not None]

    def target_paths(self) -> list[Path]:
        """Lignes cochées, sinon surlignées, sinon toutes."""
        return self.checked_paths() or self.selected_paths() or self.all_paths()

    def current_path(self) -> Path | None:
        return self.path_at_row(self.currentRow()) if self.currentRow() >= 0 else None

    def remove_paths(self, paths: list[Path]) -> None:
        gone = {str(p) for p in paths}
        for r in reversed(range(self.rowCount())):
            p = self.path_at_row(r)
            if p is not None and str(p) in gone:
                self.removeRow(r)

    def set_all_checked(self, on: bool) -> None:
        for r in range(self.rowCount()):
            c = self.item(r, COL_CHECK)
            if c is not None:
                c.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def _activated(self, row: int, _col: int) -> None:
        p = self.path_at_row(row)
        if p is not None:
            self.file_activated.emit(p)

    # ── glisser-déposer ─────────────────────────────────────
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if self.acceptDrops() and event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self.acceptDrops() and event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
        event.acceptProposedAction()
