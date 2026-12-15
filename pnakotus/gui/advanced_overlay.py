"""Overlay ADVANCED — déverrouillage agressif / haute fidélité."""

from __future__ import annotations

from pnakotus.i18n import tr

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeyEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

_DISCLAIMER = (
    tr("In the Quality column, next to the selected file, click on the quality "
    "label next to the stars until you reach aggressive level or high fidelity mode.")
)


class AdvancedOverlay(QWidget):
    closed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("advancedOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addStretch(1)

        row = QHBoxLayout()
        row.addStretch(1)

        panel = QWidget()
        panel.setObjectName("advancedOverlayPanel")
        panel_lay = QVBoxLayout(panel)
        panel_lay.setContentsMargins(20, 18, 20, 18)
        panel_lay.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("ADVANCED")
        title.setObjectName("advancedOverlayTitle")
        header.addWidget(title)
        header.addStretch(1)
        btn_close = QPushButton("✕")
        btn_close.setObjectName("advancedOverlayClose")
        btn_close.setFixedSize(28, 28)
        btn_close.setToolTip(tr("Close (Esc)"))
        btn_close.clicked.connect(self.close_overlay)
        header.addWidget(btn_close)
        panel_lay.addLayout(header)

        self.cb_unlock_aggressive = QCheckBox(tr("unlock aggressive mode"))
        self.cb_unlock_aggressive.setObjectName("toolbarCheck")
        self.cb_unlock_aggressive.setToolTip(
            tr("Shows the Aggressive profile in Quality (output encoded/aggressive/)")
        )
        panel_lay.addWidget(self.cb_unlock_aggressive)

        self.cb_unlock_high_fidelity = QCheckBox(tr("unlock high fidelity mode"))
        self.cb_unlock_high_fidelity.setObjectName("toolbarCheck")
        self.cb_unlock_high_fidelity.setToolTip(
            tr("Shows the High fidelity profile in Quality (output encoded/3star high_fidelity/)")
        )
        panel_lay.addWidget(self.cb_unlock_high_fidelity)

        disclaimer = QLabel(tr(_DISCLAIMER))
        disclaimer.setObjectName("advancedOverlayDisclaimer")
        disclaimer.setWordWrap(True)
        panel_lay.addWidget(disclaimer)

        # Dossier des sorties : notices, fichiers restaurés, impressions Paper Data, archives
        out_title = QLabel(tr("OUTPUT FOLDER"))
        out_title.setObjectName("advancedOverlayTitle")
        panel_lay.addWidget(out_title)
        self.lbl_outputs = QLabel()
        self.lbl_outputs.setObjectName("advancedOverlayDisclaimer")
        self.lbl_outputs.setWordWrap(True)
        self.lbl_outputs.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        panel_lay.addWidget(self.lbl_outputs)
        out_row = QHBoxLayout()
        for text, slot in (("Open", self._open_outputs), ("Change…", self._change_outputs),
                           ("Default", self._reset_outputs)):
            b = QPushButton(tr(text))
            b.clicked.connect(slot)
            out_row.addWidget(b)
        out_row.addStretch(1)
        panel_lay.addLayout(out_row)
        self._refresh_outputs()

        # Langue de l'interface (prise en compte au prochain démarrage)
        lang_title = QLabel(tr("LANGUAGE"))
        lang_title.setObjectName("advancedOverlayTitle")
        panel_lay.addWidget(lang_title)
        lang_row = QHBoxLayout()
        self.cmb_language = QComboBox()
        from pnakotus.i18n import LANGUAGES, configured_language

        self.cmb_language.addItem(tr("System"), None)
        for code, name in LANGUAGES.items():
            self.cmb_language.addItem(name, code)
        current = configured_language()
        self.cmb_language.setCurrentIndex(max(0, self.cmb_language.findData(current)) if current else 0)
        self.cmb_language.currentIndexChanged.connect(self._language_changed)
        lang_row.addWidget(self.cmb_language)
        lang_row.addStretch(1)
        panel_lay.addLayout(lang_row)
        self.lbl_language = QLabel("")
        self.lbl_language.setObjectName("advancedOverlayDisclaimer")
        panel_lay.addWidget(self.lbl_language)

        row.addWidget(panel)
        row.addStretch(1)
        root.addLayout(row)
        root.addStretch(1)

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def _language_changed(self, _index: int) -> None:
        from pnakotus.i18n import set_language

        set_language(self.cmb_language.currentData())
        self.lbl_language.setText(tr("Restart Pnakotus to change the language."))

    def _refresh_outputs(self, note: str = "") -> None:
        from pnakotus.paths import DEFAULT_OUTPUTS, OUTPUTS, configured_outputs_dir

        chosen = configured_outputs_dir()
        lines = [tr("Current: {0}").format(OUTPUTS)]
        if chosen is not None and chosen.resolve() != OUTPUTS:
            lines.append(tr("Next start: {0}").format(chosen))
        elif chosen is None and OUTPUTS != DEFAULT_OUTPUTS.resolve():
            lines.append(tr("Next start: {0}").format(DEFAULT_OUTPUTS))
        lines.append(tr("Encoded notices, restored files, Paper Data prints and archives go here "
                        "(subfolders encoded/, decoded/, paper_prints/, archived/)."))
        if note:
            lines.append(note)
        self.lbl_outputs.setText("\n".join(lines))

    def _open_outputs(self) -> None:
        from pnakotus.paths import OUTPUTS

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(OUTPUTS)))

    def _change_outputs(self) -> None:
        from pnakotus.paths import OUTPUTS, set_outputs_dir

        folder = QFileDialog.getExistingDirectory(self, tr("Output folder"), str(OUTPUTS))
        if not folder:
            return
        set_outputs_dir(Path(folder))
        self._refresh_outputs(tr("Restart Pnakotus to use it. Existing files stay where they are."))

    def _reset_outputs(self) -> None:
        from pnakotus.paths import set_outputs_dir

        set_outputs_dir(None)
        self._refresh_outputs(tr("Restart Pnakotus to use it. Existing files stay where they are."))

    def open_overlay(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self.show()
        self.raise_()
        self.setFocus()

    def close_overlay(self) -> None:
        self.hide()
        self.closed.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Q):
            self.close_overlay()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            panel = self.findChild(QWidget, "advancedOverlayPanel")
            if panel is not None:
                mapped = panel.mapFrom(self, event.position().toPoint())
                if not panel.rect().contains(mapped):
                    self.close_overlay()
                    return
        super().mousePressEvent(event)
