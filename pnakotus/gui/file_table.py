"""Tableau de queue avec drag-and-drop et sélection par glisser."""

from __future__ import annotations

from pnakotus.i18n import tr

from PySide6.QtCore import QEvent, Qt, QItemSelectionModel, Signal, QPoint
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent, QPainter, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QHeaderView,
    QMenu,
    QPushButton,
    QTableWidget,
    QToolButton,
    QWidget,
)

from pnakotus.gui.drop_paths import paths_from_drop


class SelectAllHeaderView(QHeaderView):
    """En-tête colonne SELECT avec case tout cocher / tout décocher."""

    check_changed = Signal(int)  # Qt.CheckState

    def __init__(self, orientation=Qt.Horizontal, parent=None) -> None:
        super().__init__(orientation, parent)
        self.check_column = 0
        self._syncing = False
        self._check = QCheckBox(self)
        self._check.setTristate(True)
        self._check.setFocusPolicy(Qt.NoFocus)
        self._check.setToolTip(tr("Select all / unselect all"))
        self._check.stateChanged.connect(self._emit_check_changed)
        self.sectionResized.connect(self._reposition_checkbox)
        self.geometriesChanged.connect(self._reposition_checkbox)

    def _emit_check_changed(self, state: int) -> None:
        if self._syncing:
            return
        self.check_changed.emit(state)

    def set_check_state(self, *, all_checked: bool, partial: bool) -> None:
        self._syncing = True
        if partial:
            self._check.setCheckState(Qt.PartiallyChecked)
        elif all_checked:
            self._check.setCheckState(Qt.Checked)
        else:
            self._check.setCheckState(Qt.Unchecked)
        self._syncing = False

    def _reposition_checkbox(self, *_args) -> None:
        if self.check_column < 0:
            self._check.hide()
            return
        self._check.show()
        if self.count() <= self.check_column:
            return
        x = self.sectionPosition(self.check_column)
        w = self.sectionSize(self.check_column)
        hint = self._check.sizeHint()
        self._check.move(
            x + max(0, (w - hint.width()) // 2),
            max(0, (self.height() - hint.height()) // 2),
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reposition_checkbox()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._reposition_checkbox()


SORT_MODES = ("import", "codec", "size")
SORT_MODE_LABELS = {
    "import": tr("Import order"),
    "codec": tr("Codec type"),
    "size": tr("File size"),
}


class EncodeTableHeaderView(SelectAllHeaderView):
    """En-tête encode : case tout cocher + tri colonne Codec."""

    sort_mode_changed = Signal(str)
    sort_reverse_toggled = Signal()

    def __init__(self, orientation=Qt.Horizontal, parent=None) -> None:
        super().__init__(orientation, parent)
        self.codec_column = 6
        self._sort_mode = "import"
        self._sort_reverse = False
        self._reverse_btn = QToolButton(self)
        self._reverse_btn.setObjectName("codecSortReverse")
        self._reverse_btn.setText("↕")
        self._reverse_btn.setToolTip(tr("Inverser l'ordre de tri"))
        self._reverse_btn.setFixedSize(18, 18)
        self._reverse_btn.clicked.connect(self._on_reverse_clicked)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)
        self.sectionClicked.connect(self._on_section_clicked)

    def set_codec_column(self, col: int) -> None:
        self.codec_column = col

    def set_sort_state(self, mode: str, reverse: bool) -> None:
        if mode not in SORT_MODES:
            mode = "import"
        self._sort_mode = mode
        self._sort_reverse = reverse
        self._reposition_reverse_btn()
        if self.count() > self.codec_column:
            self.updateSection(self.codec_column)

    def sort_state(self) -> tuple[str, bool]:
        return self._sort_mode, self._sort_reverse

    def _on_reverse_clicked(self) -> None:
        self._sort_reverse = not self._sort_reverse
        self.sort_reverse_toggled.emit()
        if self.count() > self.codec_column:
            self.updateSection(self.codec_column)

    def _on_section_clicked(self, logical_index: int) -> None:
        if logical_index != self.codec_column:
            return
        pos = self.mapFromGlobal(self.cursor().pos())
        if self._reverse_btn.isVisible() and self._reverse_btn.geometry().contains(pos):
            return
        idx = SORT_MODES.index(self._sort_mode)
        self._sort_mode = SORT_MODES[(idx + 1) % len(SORT_MODES)]
        self.sort_mode_changed.emit(self._sort_mode)
        if self.count() > self.codec_column:
            self.updateSection(self.codec_column)

    def _on_context_menu(self, pos: QPoint) -> None:
        logical = self.logicalIndexAt(pos)
        if logical != self.codec_column:
            return
        menu = QMenu(self)
        for mode in SORT_MODES:
            action = menu.addAction(SORT_MODE_LABELS[mode])
            action.setCheckable(True)
            action.setChecked(mode == self._sort_mode)
            action.triggered.connect(lambda _checked=False, m=mode: self._pick_sort_mode(m))
        menu.exec(self.mapToGlobal(pos))

    def _pick_sort_mode(self, mode: str) -> None:
        if mode not in SORT_MODES or mode == self._sort_mode:
            return
        self._sort_mode = mode
        self.sort_mode_changed.emit(self._sort_mode)
        if self.count() > self.codec_column:
            self.updateSection(self.codec_column)

    def _reposition_reverse_btn(self) -> None:
        if self.count() <= self.codec_column:
            self._reverse_btn.hide()
            return
        x = self.sectionPosition(self.codec_column)
        w = self.sectionSize(self.codec_column)
        self._reverse_btn.move(x + max(2, w - self._reverse_btn.width() - 2), max(2, (self.height() - 18) // 2))
        self._reverse_btn.show()
        self._reverse_btn.raise_()

    def _reposition_checkbox(self, *_args) -> None:
        super()._reposition_checkbox(*_args)
        self._reposition_reverse_btn()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reposition_reverse_btn()

    def paintSection(self, painter: QPainter, rect, logical_index: int) -> None:
        if logical_index != self.codec_column:
            super().paintSection(painter, rect, logical_index)
            return
        painter.save()
        painter.fillRect(rect, self.palette().button())
        label = "Codec"
        if self._sort_mode != "import":
            label += " •"
        painter.setPen(self.palette().color(self.foregroundRole()))
        text_rect = rect.adjusted(4, 0, -22, 0)
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, label)
        painter.restore()


class FileQueueTable(QTableWidget):
    """Zone centrale : liste des fichiers + dépôt par glisser-déposer."""

    files_dropped = Signal(list)
    row_reorder_requested = Signal(int, int, bool)  # file_id, target_row, insert_after

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.NoDragDrop)
        self.rank_column = 1
        self._drag_anchor_row: int | None = None
        self._drag_selecting = False
        self._rank_drag_file_id: int | None = None
        self._rank_drag_from_row: int | None = None
        self._rank_drop_row: int | None = None
        self._rank_insert_after = False
        self._rank_dragging = False
        self._press_pos = None
        self._pending_single: int | None = None
        self._check_anchor: int | None = None
        self._check_mode = True
        self._drop_line = QWidget(self.viewport())
        self._drop_line.setFixedHeight(2)
        self._drop_line.setStyleSheet("background-color: #7F77DD;")
        self._drop_line.hide()
        self.viewport().installEventFilter(self)

    def _event_pos(self, event) -> object:
        if hasattr(event, "position"):
            return event.position().toPoint()
        return event.pos()

    def _index_at(self, pos) -> int:
        idx = self.indexAt(pos)
        if not idx.isValid():
            return -1
        return idx.row()

    def _file_id_at_row(self, row: int) -> int | None:
        widget = self.cellWidget(row, self.rank_column)
        if widget is None:
            return None
        fid = widget.property("file_id")
        return int(fid) if fid is not None else None

    def _hit_move_button(self, row: int, col: int, pos) -> bool:
        widget = self.cellWidget(row, col)
        if widget is None:
            return False
        local = widget.mapFrom(self.viewport(), pos)
        target = widget.childAt(local)
        while target is not None:
            if isinstance(target, QToolButton) and target.objectName() == "moveBtn":
                return True
            target = target.parentWidget()
            if target is widget:
                break
        return False

    def _cell_is_interactive(self, row: int, col: int, pos) -> bool:
        """True si le clic doit atteindre un widget (combo, étoile, ×…) et non la sélection."""
        if col == self.rank_column and not self._hit_move_button(row, col, pos):
            return False

        widget = self.cellWidget(row, col)
        if widget is None:
            return False

        from pnakotus.gui.codec_combo import RowCodecCombo
        from pnakotus.gui.quality_cell import QualityCellWidget, TraceEQualityCellWidget
        from pnakotus.gui.queue_widgets import RankCellWidget

        if isinstance(
            widget,
            (QualityCellWidget, TraceEQualityCellWidget, RankCellWidget, RowCodecCombo, QPushButton),
        ):
            if isinstance(widget, RankCellWidget):
                return self._hit_move_button(row, col, pos)
            return True

        local = widget.mapFrom(self.viewport(), pos)
        if not widget.rect().contains(local):
            return False
        target = widget.childAt(local)
        if target is None:
            return False
        if target.objectName() in (
            "starBtn", "moveBtn", "removeBtn", "folderToggle",
            "qualityProfileLbl", "collectiveToggle", "perFileToggle",
        ):
            return True
        return isinstance(target, (QToolButton, QPushButton, QComboBox))

    def _apply_row_selection(self, row: int, modifiers: Qt.KeyboardModifiers) -> None:
        sm = self.selectionModel()
        if sm is None or row < 0:
            return
        idx = self.model().index(row, 0)
        flags = QItemSelectionModel.Rows
        if modifiers & Qt.ControlModifier:
            sm.select(idx, QItemSelectionModel.Toggle | flags)
        elif modifiers & Qt.ShiftModifier:
            sm.select(idx, QItemSelectionModel.SelectCurrent | flags)
        else:
            sm.clearSelection()
            sm.select(idx, QItemSelectionModel.Select | flags)
        self.setFocus(Qt.MouseFocusReason)

    # ── Souris : case = cocher (glisser pour étendre) ; ailleurs = sélectionner, glisser = déplacer ──
    def _show_drop_line(self, row: int, pos) -> None:
        y_top = self.rowViewportPosition(row)
        h = self.rowHeight(row)
        self._rank_drop_row = row
        self._rank_insert_after = pos.y() > y_top + h // 2
        line_y = y_top + h if self._rank_insert_after else y_top
        self._drop_line.setGeometry(0, line_y - 1, self.viewport().width(), 2)
        self._drop_line.show()
        self._drop_line.raise_()

    def _clear_rank_drag(self) -> None:
        self._rank_drag_file_id = None
        self._rank_drag_from_row = None
        self._rank_drop_row = None
        self._rank_dragging = False
        self._press_pos = None
        self._drop_line.hide()
        self.viewport().unsetCursor()

    def _set_rows(self, r0: int, r1: int, on: bool) -> None:
        sm = self.selectionModel()
        if sm is None:
            return
        flag = QItemSelectionModel.Select if on else QItemSelectionModel.Deselect
        for r in range(min(r0, r1), max(r0, r1) + 1):
            sm.select(self.model().index(r, 0), flag | QItemSelectionModel.Rows)

    def _handle_press(self, event) -> bool:
        if event.button() != Qt.LeftButton:
            return False
        pos = self._event_pos(event)
        idx = self.indexAt(pos)
        if not idx.isValid():
            return False
        row, col = idx.row(), idx.column()
        sm = self.selectionModel()
        mods = event.modifiers()
        if col == self.rank_column and not (mods & Qt.ShiftModifier):
            on = not (sm is not None and sm.isRowSelected(row))
            self._set_rows(row, row, on)
            self._check_anchor = row
            self._check_mode = on
            self.setFocus(Qt.MouseFocusReason)
            return True
        if mods & (Qt.ControlModifier | Qt.ShiftModifier):
            self._apply_row_selection(row, mods)
            return True
        already = sm is not None and sm.isRowSelected(row)
        if not already or len(sm.selectedRows()) <= 1:
            self._apply_row_selection(row, Qt.NoModifier)
        self._pending_single = row if already else None
        self._rank_drag_file_id = self._file_id_at_row(row)
        self._rank_drag_from_row = row
        self._press_pos = pos
        self._rank_dragging = False
        return True

    def _handle_move(self, event) -> bool:
        if not (event.buttons() & Qt.LeftButton):
            return False
        pos = self._event_pos(event)
        row = self._index_at(pos)
        if self._check_anchor is not None:
            if row >= 0:
                self._set_rows(self._check_anchor, row, self._check_mode)
            return True
        if self._rank_drag_file_id is None or self._press_pos is None:
            return False
        if not self._rank_dragging:
            if (pos - self._press_pos).manhattanLength() < QApplication.startDragDistance():
                return True
            self._rank_dragging = True
            self.viewport().setCursor(Qt.ClosedHandCursor)
        if row >= 0:
            self._show_drop_line(row, pos)
        return True

    def _handle_release(self, event) -> bool:
        if self._check_anchor is not None:
            self._check_anchor = None
            return True
        if self._rank_drag_file_id is None:
            return False
        if self._rank_dragging and self._rank_drop_row is not None:
            if self._rank_drop_row != self._rank_drag_from_row:
                self.row_reorder_requested.emit(
                    self._rank_drag_file_id, self._rank_drop_row, self._rank_insert_after,
                )
        elif self._pending_single is not None:
            # clic simple sur une ligne déjà dans une sélection multiple : ne garder qu'elle
            self._apply_row_selection(self._pending_single, Qt.NoModifier)
        self._pending_single = None
        self._clear_rank_drag()
        return True

    def eventFilter(self, watched, event) -> bool:
        if watched is self.viewport():
            et = event.type()
            if et == QEvent.Type.MouseButtonPress:
                pos = self._event_pos(event)
                idx = self.indexAt(pos)
                if idx.isValid() and self._cell_is_interactive(idx.row(), idx.column(), pos):
                    return False
                if self._handle_press(event):
                    return True
            elif et == QEvent.Type.MouseMove:
                if self._handle_move(event):
                    return True
            elif et == QEvent.Type.MouseButtonRelease:
                if self._handle_release(event):
                    return True
            elif et == QEvent.Type.MouseButtonDblClick:
                pos = self._event_pos(event)
                idx = self.indexAt(pos)
                if idx.isValid() and not self._cell_is_interactive(idx.row(), idx.column(), pos):
                    if idx.column() != self.rank_column:
                        self.cellDoubleClicked.emit(idx.row(), idx.column())
                    return True
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        md = event.mimeData()
        if md.hasUrls() or md.hasText() or md.hasFormat("text/uri-list"):
            event.acceptProposedAction()
            self.setStyleSheet("QTableWidget { outline: 2px dashed #7F77DD; }")
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if event.mimeData().hasUrls() or event.mimeData().hasText() or event.mimeData().hasFormat("text/uri-list"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self.setStyleSheet("")
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self.setStyleSheet("")
        paths = paths_from_drop(event)
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
        else:
            event.ignore()
