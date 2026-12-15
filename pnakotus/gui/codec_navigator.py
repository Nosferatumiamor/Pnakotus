"""Navigation rapide par codec dans la file ENCODE (liste scrollable + clear)."""

from __future__ import annotations

from pnakotus.i18n import tr

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from pnakotus.codec_filters import (
    active_filter_groups,
    filter_counts,
    ordered_matching_ids,
    summary_line,
)
from pnakotus.queue import MODE_ENCODE, list_files


class _CodecFilterRow(QWidget):
    """Une ligne : libellé (n) + bouton clear."""

    selected = Signal(str)
    clear_requested = Signal(str)

    def __init__(
        self,
        filter_key: str,
        label: str,
        count: int,
        *,
        active: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.filter_key = filter_key
        self.setObjectName("codecNavRowActive" if active else "codecNavRow")
        self.setCursor(Qt.PointingHandCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 1, 2, 1)
        lay.setSpacing(4)

        self.lbl = QLabel(f"{label} ({count})")
        self.lbl.setObjectName("codecNavRowLabel")
        self.lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay.addWidget(self.lbl, stretch=1)

        self.btn_clear = QPushButton(tr("clear"))
        self.btn_clear.setObjectName("codecNavClear")
        self.btn_clear.setFixedHeight(18)
        self.btn_clear.setToolTip(tr('Retirer du batch tous les fichiers « {0} »').format(label))
        self.btn_clear.clicked.connect(self._on_clear)
        lay.addWidget(self.btn_clear)

    def _on_clear(self) -> None:
        self.clear_requested.emit(self.filter_key)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            if not self.btn_clear.geometry().contains(pos):
                self.selected.emit(self.filter_key)
                event.accept()
                return
        super().mousePressEvent(event)


class CodecNavigatorBar(QWidget):
    """Compteurs par codec (liste) + flèches pour parcourir le filtre actif."""

    navigate_to = Signal(int)  # file_id
    clear_filter = Signal(str)  # filter_key

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("codecNav")
        self._filter_key = ""
        self._match_ids: list[int] = []
        self._cursor = -1
        self._row_widgets: list[_CodecFilterRow] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(4)

        title = QLabel("CODECS")
        title.setObjectName("muted")
        root.addWidget(title)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("codecNavScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setMaximumHeight(132)
        self._list_host = QWidget()
        self._list_host.setObjectName("codecNavList")
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(1)
        self._list_layout.addStretch(1)
        self.scroll.setWidget(self._list_host)
        root.addWidget(self.scroll)

        nav = QHBoxLayout()
        nav.setSpacing(4)
        self.btn_prev = QPushButton("◀")
        self.btn_prev.setObjectName("pageNav")
        self.btn_prev.setFixedWidth(28)
        self.btn_prev.setToolTip(tr("Fichier précédent dans ce filtre"))
        self.btn_prev.clicked.connect(lambda: self._step(-1))
        nav.addWidget(self.btn_prev)

        self.lbl_pos = QLabel("—")
        self.lbl_pos.setObjectName("codecNavPos")
        self.lbl_pos.setAlignment(Qt.AlignCenter)
        self.lbl_pos.setMinimumWidth(52)
        nav.addWidget(self.lbl_pos)

        self.btn_next = QPushButton("▶")
        self.btn_next.setObjectName("pageNav")
        self.btn_next.setFixedWidth(28)
        self.btn_next.setToolTip(tr("Fichier suivant dans ce filtre"))
        self.btn_next.clicked.connect(lambda: self._step(1))
        nav.addWidget(self.btn_next)
        root.addLayout(nav)

        self.lbl_summary = QLabel("—")
        self.lbl_summary.setObjectName("muted")
        self.lbl_summary.setWordWrap(True)
        root.addWidget(self.lbl_summary)

        hint = QLabel(tr("Uniquement les codecs du batch — ◀ ▶ pour parcourir."))
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        root.addWidget(hint)
        root.addStretch(1)

    def _rebuild_filter_list(self, counts: dict[str, int]) -> None:
        active = active_filter_groups(counts)
        prev_key = self._filter_key
        for row in self._row_widgets:
            row.deleteLater()
        self._row_widgets.clear()

        while self._list_layout.count() > 0:
            item = self._list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        pick_key = prev_key if any(k == prev_key for k, _, _ in active) else (
            active[0][0] if active else ""
        )
        self._filter_key = pick_key

        for key, label, n in active:
            row = _CodecFilterRow(key, label, n, active=(key == pick_key), parent=self._list_host)
            row.selected.connect(self._on_row_selected)
            row.clear_requested.connect(self.clear_filter.emit)
            self._row_widgets.append(row)
            self._list_layout.addWidget(row)
        self._list_layout.addStretch(1)

        if not active:
            empty = QLabel(tr("Aucun fichier dans le batch"))
            empty.setObjectName("muted")
            self._list_layout.insertWidget(0, empty)

    def _on_row_selected(self, filter_key: str) -> None:
        self._filter_key = filter_key
        for row in self._row_widgets:
            row.setObjectName(
                "codecNavRowActive" if row.filter_key == filter_key else "codecNavRow"
            )
            row.style().unpolish(row)
            row.style().polish(row)
        files = list_files(MODE_ENCODE)
        self._match_ids = ordered_matching_ids(files, self._filter_key)
        self._cursor = 0 if self._match_ids else -1
        self._sync_pos_label()
        if self._match_ids:
            self.navigate_to.emit(self._match_ids[0])

    def refresh(self, *, keep_position: bool = True) -> None:
        files = list_files(MODE_ENCODE)
        counts = filter_counts(files)
        self._rebuild_filter_list(counts)
        self.lbl_summary.setText(summary_line(counts))

        prev_id = None
        if keep_position and 0 <= self._cursor < len(self._match_ids):
            prev_id = self._match_ids[self._cursor]

        if self._filter_key:
            self._match_ids = ordered_matching_ids(files, self._filter_key)
        else:
            self._match_ids = []

        if prev_id is not None and prev_id in self._match_ids:
            self._cursor = self._match_ids.index(prev_id)
        elif self._match_ids:
            self._cursor = min(max(self._cursor, 0), len(self._match_ids) - 1)
        else:
            self._cursor = -1

        self._sync_pos_label()

    def _step(self, delta: int) -> None:
        if not self._match_ids:
            return
        if self._cursor < 0:
            self._cursor = 0
        else:
            self._cursor = (self._cursor + delta) % len(self._match_ids)
        self._sync_pos_label()
        self.navigate_to.emit(self._match_ids[self._cursor])

    def _sync_pos_label(self) -> None:
        if not self._match_ids:
            self.lbl_pos.setText("0/0")
            self.btn_prev.setEnabled(False)
            self.btn_next.setEnabled(False)
            return
        self.lbl_pos.setText(f"{self._cursor + 1}/{len(self._match_ids)}")
        self.btn_prev.setEnabled(True)
        self.btn_next.setEnabled(True)

    def note_selection(self, file_id: int | None) -> None:
        """Synchronise la position si l'utilisateur sélectionne une ligne du filtre actif."""
        if file_id is None or file_id not in self._match_ids:
            return
        self._cursor = self._match_ids.index(file_id)
        self._sync_pos_label()
