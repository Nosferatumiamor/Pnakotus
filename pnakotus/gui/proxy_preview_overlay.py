"""Overlay plein écran pour parcourir les previews proxy décodées."""

from __future__ import annotations

from pnakotus.i18n import tr

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class ProxyPreviewOverlay(QWidget):
    """Vue agrandie avec navigation clavier / flèches."""

    closed = Signal()
    row_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("proxyPreviewOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "#proxyPreviewOverlay { background-color: rgba(8, 8, 12, 0.88); }"
            "QPushButton#proxyOverlayNav {"
            "  background: rgba(255,255,255,0.08); color: #ddd; border: 1px solid #444;"
            "  border-radius: 6px; font-size: 22px;"
            "  min-width: 44px; max-width: 44px;"
            "  min-height: 72px; max-height: 72px;"
            "}"
            "QPushButton#proxyOverlayNav:hover { background: rgba(255,255,255,0.16); }"
            "QPushButton#proxyOverlayClose {"
            "  background: rgba(0,0,0,0.35); color: #eee; border: 1px solid #555;"
            "  border-radius: 14px; font-size: 16px; min-width: 28px; max-width: 28px;"
            "  min-height: 28px; max-height: 28px;"
            "}"
        )
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._rows: list[int] = []
        self._pixmaps: dict[int, QPixmap] = {}
        self._labels: dict[int, str] = {}
        self._loader: Callable[[int], QPixmap | None] | None = None
        self._index = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)

        top = QHBoxLayout()
        top.addStretch(1)
        self.btn_close = QPushButton("✕")
        self.btn_close.setObjectName("proxyOverlayClose")
        self.btn_close.setToolTip(tr("Fermer (Échap)"))
        self.btn_close.clicked.connect(self.close_overlay)
        top.addWidget(self.btn_close)
        root.addLayout(top)

        root.addStretch(1)
        mid = QHBoxLayout()
        mid.setSpacing(12)
        self.btn_prev = QPushButton("‹")
        self.btn_prev.setObjectName("proxyOverlayNav")
        self.btn_prev.setToolTip(tr("Précédent (←)"))
        self.btn_prev.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.btn_prev.setFixedSize(44, 72)
        self.btn_prev.clicked.connect(self._go_prev)
        mid.addWidget(self.btn_prev)

        center = QVBoxLayout()
        center.setSpacing(6)
        self.disclaimer = QLabel(tr("Low res proxy"))
        self.disclaimer.setObjectName("muted")
        self.disclaimer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.disclaimer.setToolTip(
            tr("Aperçu proxy en qualité réduite — pas la résolution finale")
        )
        center.addWidget(self.disclaimer)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumSize(200, 200)
        self.image.setStyleSheet("background: transparent;")
        center.addWidget(self.image, stretch=1)
        mid.addLayout(center, stretch=1)

        self.btn_next = QPushButton("›")
        self.btn_next.setObjectName("proxyOverlayNav")
        self.btn_next.setToolTip(tr("Suivant (→)"))
        self.btn_next.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.btn_next.setFixedSize(44, 72)
        self.btn_next.clicked.connect(self._go_next)
        mid.addWidget(self.btn_next)
        root.addLayout(mid)

        self.caption = QLabel("")
        self.caption.setObjectName("muted")
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.caption)

        root.addStretch(1)

        self._backdrop = QWidget(self)
        self._backdrop.setStyleSheet("background: transparent;")
        self._backdrop.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._backdrop.lower()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._backdrop.setGeometry(self.rect())
        if self.isVisible() and self._rows:
            self._refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())

    def open_gallery(
        self,
        rows: list[int],
        pixmaps: dict[int, QPixmap],
        labels: dict[int, str],
        *,
        start_row: int | None = None,
        loader: Callable[[int], QPixmap | None] | None = None,
    ) -> None:
        self._loader = loader
        self._labels = labels
        self._pixmaps = dict(pixmaps)
        if loader is not None:
            self._rows = [int(r) for r in rows]
        else:
            self._rows = [
                int(r) for r in rows
                if r in pixmaps and not pixmaps[r].isNull()
            ]
        if not self._rows:
            return
        if start_row is not None and int(start_row) in self._rows:
            self._index = self._rows.index(int(start_row))
        else:
            self._index = 0
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self._refresh()
        self.show()
        self.raise_()
        self.setFocus()

    def _pixmap_for_row(self, row: int) -> QPixmap | None:
        pix = self._pixmaps.get(row)
        if pix is not None and not pix.isNull():
            return pix
        if self._loader is None:
            return None
        pix = self._loader(row)
        if pix is not None and not pix.isNull():
            self._pixmaps[row] = pix
        return pix

    def close_overlay(self) -> None:
        self.hide()
        self.closed.emit()

    def _go_prev(self) -> None:
        self._navigate(-1)

    def _go_next(self) -> None:
        self._navigate(1)

    def _navigate(self, delta: int) -> None:
        if not self._rows:
            return
        self._index = (self._index + delta) % len(self._rows)
        self._refresh()
        self.row_changed.emit(self._rows[self._index])

    def current_row(self) -> int | None:
        if not self._rows:
            return None
        return self._rows[self._index]

    def _refresh(self) -> None:
        if not self._rows:
            return
        row = self._rows[self._index]
        pix = self._pixmap_for_row(row)
        if pix is None or pix.isNull():
            self.image.setPixmap(QPixmap())
            self.image.setText(tr("Chargement…"))
            name = self._labels.get(row, f"Ligne {row + 1}")
            self.caption.setText(f"{self._index + 1}/{len(self._rows)} — {name}")
            return
        avail_w = max(320, self.width() - 200)
        avail_h = max(240, self.height() - 140)
        scaled = pix.scaled(
            avail_w,
            avail_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.image.setText("")
        self.image.setPixmap(scaled)
        self.image.setFixedSize(scaled.size())
        name = self._labels.get(row, f"Ligne {row + 1}")
        self.caption.setText(f"{self._index + 1}/{len(self._rows)} — {name}")
        self.btn_prev.setEnabled(len(self._rows) > 1)
        self.btn_next.setEnabled(len(self._rows) > 1)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Escape, Qt.Key.Key_Q):
            self.close_overlay()
            return
        if key in (Qt.Key.Key_Left, Qt.Key.Key_A):
            self._navigate(-1)
            return
        if key in (Qt.Key.Key_Right, Qt.Key.Key_D):
            self._navigate(1)
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.pos())
            if child in (None, self):
                self.close_overlay()
                return
        super().mousePressEvent(event)
