"""Combo choix codec (images I/C, PDF B/D/C, EPUB E/B, texte B/D)."""

from __future__ import annotations

from pnakotus.i18n import tr

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QTableWidget

BOOK_CODEC_ITEMS: list[tuple[str, str]] = [
    ("Choisir…", ""),
    (tr("TRACE-B (livre)"), "TRACE-B"),
    (tr("TRACE-D (admin)"), "TRACE-D"),
]

PDF_CODEC_ITEMS: list[tuple[str, str]] = [
    ("Choisir…", ""),
    (tr("TRACE-B (livre)"), "TRACE-B"),
    (tr("TRACE-D (admin)"), "TRACE-D"),
    (tr("TRACE-C (album BD)"), "TRACE-C"),
]

EPUB_CODEC_ITEMS: list[tuple[str, str]] = [
    (tr("TRACE-E (reste un EPUB)"), "TRACE-E"),
    (tr("TRACE-B (EPUB et PDF mis en page)"), "TRACE-B"),
]

IMAGE_CODEC_ITEMS: list[tuple[str, str]] = [
    (tr("TRACE-I (image)"), "TRACE-I"),
    (tr("TRACE-C (planche BD)"), "TRACE-C"),
]

_VARIANT_ITEMS = {
    "book": BOOK_CODEC_ITEMS,
    "pdf": PDF_CODEC_ITEMS,
    "epub": EPUB_CODEC_ITEMS,
    "image": IMAGE_CODEC_ITEMS,
}


class CodecCombo(QComboBox):
    def __init__(
        self,
        variant: str = "book",
        on_before_open: Callable[[], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._variant = variant
        self._on_before_open = on_before_open
        self.setFocusPolicy(Qt.NoFocus)
        for label, data in _VARIANT_ITEMS.get(variant, BOOK_CODEC_ITEMS):
            self.addItem(label, data)

    def variant(self) -> str:
        return self._variant

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            if self._on_before_open:
                self._on_before_open()
            self.showPopup()
            event.accept()
            return
        super().mousePressEvent(event)


class RowCodecCombo(CodecCombo):
    def __init__(
        self,
        table: QTableWidget,
        row: int,
        variant: str = "book",
        on_before_open: Callable[[], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(variant=variant, on_before_open=on_before_open, parent=parent)
        self._table = table
        self._row = row
