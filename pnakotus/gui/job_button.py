"""Bouton principal ENCODE / DECODE.

Au repos : un bouton ordinaire. Pendant un traitement : il change de couleur, une lueur le balaie de
gauche à droite, et deux commandes apparaissent dessus : ⏸ pause (▶ pour reprendre) et ✕ abort.
"""

from __future__ import annotations

from pnakotus.i18n import tr

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import QPushButton, QToolButton

_BUSY_STYLE = (
    "QPushButton {{ background-color: {bg}; border: 1px solid {border}; color: #f2fff8;"
    " font-weight: 600; text-align: left; padding-left: 14px; }}"
)
_CTRL_STYLE = (
    "QToolButton { background: rgba(0,0,0,70); color: white; border: 1px solid rgba(255,255,255,90);"
    " border-radius: 6px; font-size: 15px; font-weight: bold; }"
    "QToolButton:hover { background: rgba(255,255,255,60); }"
)


class JobRunButton(QPushButton):
    pause_clicked = Signal()
    abort_clicked = Signal()

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(text, parent)
        self._busy = False
        self._paused = False
        self._can_pause = True
        self._phase = 0.0
        self._idle_text = text
        self._busy_text = tr("Working…")
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._tick)
        self.btn_pause = self._ctrl("⏸", tr("Pause (après le fichier en cours)"), self.pause_clicked)
        self.btn_abort = self._ctrl("✕", tr("Abort : arrêter le traitement"), self.abort_clicked)

    def _ctrl(self, text: str, tip: str, signal) -> QToolButton:
        b = QToolButton(self)
        b.setText(text)
        b.setToolTip(tip)
        b.setStyleSheet(_CTRL_STYLE)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(signal.emit)
        b.hide()
        return b

    # ── état ────────────────────────────────────────────────
    def set_can_pause(self, ok: bool) -> None:
        self._can_pause = ok
        self._layout_ctrls()

    def set_busy(self, busy: bool, text: str = "") -> None:
        if busy == self._busy and not text:
            return
        self._busy = busy
        if text:
            self._busy_text = text
        if busy:
            self.setEnabled(True)          # les commandes posées dessus doivent rester cliquables
            self._timer.start()
        else:
            self._timer.stop()
            self._paused = False
        self._apply_look()

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self.btn_pause.setText("▶" if paused else "⏸")
        self.btn_pause.setToolTip(tr("Reprendre") if paused else tr("Pause (après le fichier en cours)"))
        self._apply_look()

    def is_busy(self) -> bool:
        return self._busy

    def setText(self, text: str) -> None:  # noqa: N802
        self._idle_text = text
        if not self._busy:
            super().setText(text)

    def _apply_look(self) -> None:
        if self._busy:
            bg, border = ("#6b5a1e", "#c9a640") if self._paused else ("#1f7a5a", "#5fd3a5")
            self.setStyleSheet(_BUSY_STYLE.format(bg=bg, border=border))
            super().setText((tr("Paused — ") if self._paused else "") + self._busy_text)
        else:
            self.setStyleSheet("")
            super().setText(self._idle_text)
        self._layout_ctrls()
        self.update()

    def _layout_ctrls(self) -> None:
        h = max(24, self.height() - 14)
        y = (self.height() - h) // 2
        x = self.width() - 8 - h
        self.btn_abort.setGeometry(x, y, h, h)
        self.btn_abort.setVisible(self._busy)
        x -= h + 6
        self.btn_pause.setGeometry(x, y, h, h)
        self.btn_pause.setVisible(self._busy and self._can_pause)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._layout_ctrls()

    # ── animation ───────────────────────────────────────────
    def _tick(self) -> None:
        self._phase = (self._phase + (0.004 if self._paused else 0.012)) % 1.0
        self.update()

    def paintEvent(self, ev) -> None:  # noqa: N802
        super().paintEvent(ev)
        if not self._busy:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        clip = QPainterPath()
        clip.addRoundedRect(r, 5, 5)
        p.setClipPath(clip)
        band = r.width() * 0.35
        x = -band + (r.width() + 2 * band) * self._phase
        g = QLinearGradient(x, 0, x + band, 0)
        alpha = 40 if self._paused else 85
        g.setColorAt(0.0, QColor(255, 255, 255, 0))
        g.setColorAt(0.5, QColor(255, 255, 255, alpha))
        g.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(QRectF(x, r.top(), band, r.height()), g)

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if self._busy:        # pendant un traitement, seul ⏸ / ✕ agissent
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802
        if self._busy:
            ev.accept()
            return
        super().mouseReleaseEvent(ev)
