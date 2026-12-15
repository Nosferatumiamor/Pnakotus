"""Barre de pagination pour la file encode / decode (listes longues)."""

from __future__ import annotations

from pnakotus.i18n import tr

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QWidget,
)


def page_window(current: int, total_pages: int, *, window_size: int = 5) -> tuple[int, int]:
    """Fenêtre glissante de numéros de page (1-based)."""
    if total_pages <= 0:
        return 1, 1
    if total_pages <= window_size:
        return 1, total_pages
    half = window_size // 2
    start = max(1, current - half)
    end = min(total_pages, start + window_size - 1)
    start = max(1, end - window_size + 1)
    return start, end


class QueuePaginationBar(QWidget):
    """« ‹ [1][2]…[5] › » + saut direct."""

    page_selected = Signal(int)  # 1-based

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._current = 1
        self._total_pages = 1
        self._total_rows = 0
        self._page_size = 100
        self._window_size = 5
        self._page_btn_container: QWidget | None = None
        self._page_btn_layout: QHBoxLayout | None = None
        self._page_buttons: list[QPushButton] = []
        self._syncing = False

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        self.lbl_range = QLabel("—")
        self.lbl_range.setObjectName("pageRange")
        root.addWidget(self.lbl_range)

        root.addSpacing(8)

        self.btn_first = QPushButton("«")
        self.btn_first.setObjectName("pageNav")
        self.btn_first.setToolTip(tr("Première page"))
        self.btn_first.clicked.connect(lambda: self._emit_page(1))
        root.addWidget(self.btn_first)

        self.btn_prev = QPushButton("‹")
        self.btn_prev.setObjectName("pageNav")
        self.btn_prev.setToolTip(tr("Page précédente"))
        self.btn_prev.clicked.connect(lambda: self._emit_page(self._current - 1))
        root.addWidget(self.btn_prev)

        self._page_btn_container = QWidget()
        self._page_btn_layout = QHBoxLayout(self._page_btn_container)
        self._page_btn_layout.setContentsMargins(0, 0, 0, 0)
        self._page_btn_layout.setSpacing(2)
        root.addWidget(self._page_btn_container)

        self.btn_next = QPushButton("›")
        self.btn_next.setObjectName("pageNav")
        self.btn_next.setToolTip(tr("Page suivante"))
        self.btn_next.clicked.connect(lambda: self._emit_page(self._current + 1))
        root.addWidget(self.btn_next)

        self.btn_last = QPushButton("»")
        self.btn_last.setObjectName("pageNav")
        self.btn_last.setToolTip(tr("Dernière page"))
        self.btn_last.clicked.connect(lambda: self._emit_page(self._total_pages))
        root.addWidget(self.btn_last)

        root.addSpacing(8)

        root.addWidget(QLabel(tr("Page")))
        self.spin_jump = QSpinBox()
        self.spin_jump.setObjectName("pageJump")
        self.spin_jump.setMinimum(1)
        self.spin_jump.setMaximum(1)
        self.spin_jump.setToolTip(tr("Numéro de page"))
        root.addWidget(self.spin_jump)

        self.btn_go = QPushButton(tr("Go"))
        self.btn_go.setObjectName("pageGo")
        self.btn_go.setToolTip(tr("Aller à la page indiquée"))
        self.btn_go.clicked.connect(self._on_go)
        root.addWidget(self.btn_go)

        self.set_state(page=1, total_pages=1, total_rows=0, page_size=100)

    def set_state(
        self,
        *,
        page: int,
        total_pages: int,
        total_rows: int,
        page_size: int,
    ) -> None:
        self._syncing = True
        self._current = max(1, min(page, max(1, total_pages)))
        self._total_pages = max(1, total_pages)
        self._total_rows = max(0, total_rows)
        self._page_size = max(1, page_size)

        if self._total_rows == 0:
            self.lbl_range.setText(tr("0 entrée"))
        else:
            start_row = (self._current - 1) * self._page_size + 1
            end_row = min(self._current * self._page_size, self._total_rows)
            self.lbl_range.setText(
                f"{start_row}–{end_row} / {self._total_rows}  ·  "
                f"p. {self._current}/{self._total_pages}"
            )

        self.spin_jump.setMaximum(self._total_pages)
        self.spin_jump.setValue(self._current)

        multi_page = self._total_pages > 1
        self.btn_first.setEnabled(multi_page and self._current > 1)
        self.btn_prev.setEnabled(multi_page and self._current > 1)
        self.btn_next.setEnabled(multi_page and self._current < self._total_pages)
        self.btn_last.setEnabled(multi_page and self._current < self._total_pages)
        self.btn_go.setEnabled(multi_page)
        self.spin_jump.setEnabled(multi_page)

        self._rebuild_page_buttons()
        self._syncing = False

    def _rebuild_page_buttons(self) -> None:
        if self._page_btn_layout is None:
            return
        for btn in self._page_buttons:
            self._page_btn_layout.removeWidget(btn)
            btn.deleteLater()
        self._page_buttons.clear()

        if self._total_pages <= 1:
            return

        start, end = page_window(self._current, self._total_pages, window_size=self._window_size)
        for num in range(start, end + 1):
            btn = QPushButton(str(num))
            btn.setObjectName("pageBtnActive" if num == self._current else "pageBtn")
            btn.setProperty("page_num", num)
            btn.setFixedWidth(28)
            btn.clicked.connect(self._on_page_btn)
            self._page_buttons.append(btn)
            self._page_btn_layout.addWidget(btn)

    def _on_page_btn(self) -> None:
        btn = self.sender()
        if btn is None:
            return
        num = btn.property("page_num")
        if num is not None:
            self._emit_page(int(num))

    def _on_go(self) -> None:
        self._emit_page(self.spin_jump.value())

    def _emit_page(self, page: int) -> None:
        if self._syncing:
            return
        page = max(1, min(page, self._total_pages))
        if page == self._current:
            return
        self.page_selected.emit(page)
