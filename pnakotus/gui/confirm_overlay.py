"""Question posée par-dessus la fenêtre : fond assombri, carte au centre, deux boutons (ou un seul)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from pnakotus.i18n import tr

_ACCENT = {"warn": "#e8c547", "strong": "#e0784a", "stop": "#d9534f"}


class ConfirmOverlay(QWidget):
    def __init__(
        self,
        host: QWidget,
        title: str,
        text: str,
        *,
        level: str = "warn",
        yes: str | None = None,
        no: str | None = None,
        on_answer: Callable[[bool], None] | None = None,
    ) -> None:
        host = host.window()
        super().__init__(host)
        self._host = host
        self._on_answer = on_answer
        self._answered = False
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("ConfirmOverlay { background: rgba(0, 0, 0, 170); }")
        accent = _ACCENT.get(level, _ACCENT["warn"])

        card = QFrame(self)
        card.setObjectName("confirmCard")
        card.setStyleSheet(
            f"QFrame#confirmCard {{ background: #1f1f1f; border: 2px solid {accent}; border-radius: 10px; }}"
            "QFrame#confirmCard QLabel { background: transparent; border: none; }"
        )
        card.setMaximumWidth(560)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(26, 22, 26, 20)
        lay.setSpacing(12)
        head = QLabel(title)
        head.setWordWrap(True)
        head.setStyleSheet(f"color: {accent}; font-size: 17px; font-weight: 600;")
        lay.addWidget(head)
        body = QLabel(text)
        body.setWordWrap(True)
        body.setTextFormat(Qt.TextFormat.PlainText)
        body.setStyleSheet("color: #dddddd; font-size: 13px;")
        lay.addWidget(body)
        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_no = None
        if no is not None:
            self.btn_no = QPushButton(no)
            self.btn_no.clicked.connect(lambda: self._answer(False))
            row.addWidget(self.btn_no)
        self.btn_yes = QPushButton(yes or tr("OK"))
        self.btn_yes.setStyleSheet(f"QPushButton {{ border: 1px solid {accent}; padding: 6px 16px; }}")
        self.btn_yes.clicked.connect(lambda: self._answer(True))
        row.addWidget(self.btn_yes)
        lay.addLayout(row)
        self._card = card

        host.installEventFilter(self)
        self._fit()
        self.show()
        self.raise_()
        (self.btn_no or self.btn_yes).setFocus()   # par défaut, le choix prudent

    def _fit(self) -> None:
        self.setGeometry(self._host.rect())
        self._card.adjustSize()
        c = self._card
        c.move((self.width() - c.width()) // 2, (self.height() - c.height()) // 2)

    def eventFilter(self, obj, ev) -> bool:  # noqa: N802
        if obj is self._host and ev.type() == ev.Type.Resize:
            self._fit()
        return False

    def keyPressEvent(self, ev) -> None:  # noqa: N802
        if ev.key() == Qt.Key.Key_Escape:
            self._answer(False)
        else:
            super().keyPressEvent(ev)

    def _answer(self, ok: bool) -> None:
        if self._answered:
            return
        self._answered = True
        self._host.removeEventFilter(self)
        self.close()
        self.deleteLater()
        if self._on_answer is not None:
            self._on_answer(ok)
