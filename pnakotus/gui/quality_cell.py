"""Colonne Quality unifiée : étoiles + libellé profil (+ bascule dossier collectif)."""

from __future__ import annotations

from pnakotus.i18n import tr

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QToolButton, QWidget

from pnakotus.compression_profiles import (
    AGGRESSIVE_PROFILE_KEY,
    DEFAULT_PROFILE,
    PER_FILE_PROFILE,
    profile_label,
)
from pnakotus.star_rating import profile_for_star_rating

TRACE_E_COMBO_ITEMS: list[tuple[str, str]] = [
    ("standard", "XZ"),
]


class TraceEQualityCellWidget(QWidget):
    """TRACE-E : menu Fast / Neural (pas d'étoiles)."""

    ITEMS: list[tuple[str, str]] = TRACE_E_COMBO_ITEMS
    ALIASES: dict[str, str] = {}

    def __init__(
        self,
        *,
        file_id: int,
        profile_key: str = DEFAULT_PROFILE,
        is_folder: bool = False,
        collective_mode: bool = True,
        inherited: bool = False,
        read_only: bool = False,
        row: int = -1,
        on_profile_change: Callable[[int, str], None] | None = None,
        on_collective_toggle: Callable[[int, bool], None] | None = None,
        on_row_select: Callable[[], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._file_id = file_id
        self._profile_key = self._norm(profile_key) or DEFAULT_PROFILE
        self._read_only = read_only
        self._inherited = inherited
        self._on_profile_change = on_profile_change
        self._on_collective_toggle = on_collective_toggle
        self._on_row_select = on_row_select
        self._row = row

        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 0, 4, 0)
        layout.setSpacing(4)

        self._collective_btn: QToolButton | None = None
        if is_folder and not read_only:
            self._collective_btn = self._make_collective_button()
            layout.addWidget(self._collective_btn)

        self._combo = QComboBox()
        self._combo.setObjectName("traceEQualityCombo")
        for key, label in self.ITEMS:
            self._combo.addItem(label, key)
        self._combo.setFocusPolicy(Qt.StrongFocus)
        self._combo.currentIndexChanged.connect(self._on_combo_changed)
        layout.addWidget(self._combo, stretch=1)

        self.setProperty("file_id", file_id)
        self._apply_state(profile_key, collective_mode, inherited, read_only)

    def _make_collective_button(self) -> QToolButton:
        btn = QToolButton()
        btn.setObjectName("collectiveToggle")
        btn.setCheckable(True)
        btn.setChecked(True)
        btn.setFixedSize(18, 18)
        btn.setFocusPolicy(Qt.NoFocus)
        btn.setToolTip(
            tr("Coché : tous les fichiers du dossier héritent de ce mode\n"
            "Décoché : chaque fichier peut avoir son propre réglage")
        )
        btn.toggled.connect(self._on_collective_toggled)
        return btn

    def _paint_collective_btn(self) -> None:
        if self._collective_btn is None:
            return
        if self._collective_btn.isChecked():
            self._collective_btn.setText("✓")
            self._collective_btn.setStyleSheet(
                "QToolButton#collectiveToggle {"
                "color: #97C459; background: #1e2e1a; border: 1px solid #97C459;"
                "border-radius: 3px; font-size: 12px; font-weight: bold; padding: 0; }"
            )
        else:
            self._collective_btn.setText("")
            self._collective_btn.setStyleSheet(
                "QToolButton#collectiveToggle {"
                "color: #666; background: transparent; border: 1px solid #555;"
                "border-radius: 3px; font-size: 12px; padding: 0; }"
            )

    def _on_collective_toggled(self, checked: bool) -> None:
        if self._on_row_select:
            self._on_row_select()
        if self._on_collective_toggle:
            self._on_collective_toggle(int(self._file_id), checked)
        self._paint_collective_btn()

    def _on_combo_changed(self, _index: int) -> None:
        if self._read_only:
            return
        if self._on_row_select:
            self._on_row_select()
        key = self._combo.currentData()
        if not key:
            return
        self._profile_key = str(key)
        self._combo.setToolTip(self._tooltip())
        if self._on_profile_change:
            self._on_profile_change(int(self._file_id), self._profile_key)

    def set_handlers(
        self,
        *,
        on_profile_change: Callable[[int, str], None] | None = None,
        on_collective_toggle: Callable[[int, bool], None] | None = None,
        on_row_select: Callable[[], None] | None = None,
        **_,
    ) -> None:
        self._on_profile_change = on_profile_change
        if on_collective_toggle is not None:
            self._on_collective_toggle = on_collective_toggle
        if on_row_select is not None:
            self._on_row_select = on_row_select
        self._paint_combo()

    def _paint_combo(self) -> None:
        idx = self._combo.findData(self._profile_key)
        if idx < 0:
            idx = self._combo.findData(DEFAULT_PROFILE)
        self._combo.blockSignals(True)
        self._combo.setCurrentIndex(max(0, idx))
        self._combo.blockSignals(False)
        self._combo.setEnabled(not self._read_only)
        suffix = " (hérité)" if self._inherited else ""
        self._combo.setToolTip(f"{self._combo.currentText()}{suffix}\n\n{self._tooltip()}")

    def _norm(self, key: str | None) -> str | None:
        key = self.ALIASES.get(str(key), key)
        return key if key in {k for k, _ in self.ITEMS} else None

    def _tooltip(self) -> str:
        return tr("XZ : texte compressé en secondes, sans perte.")

    def _apply_state(
        self,
        profile_key: str,
        collective_mode: bool,
        inherited: bool,
        read_only: bool,
    ) -> None:
        if self._norm(profile_key):
            self._profile_key = self._norm(profile_key)
        self._inherited = inherited
        self._read_only = read_only
        if self._collective_btn is not None:
            self._collective_btn.blockSignals(True)
            self._collective_btn.setChecked(collective_mode)
            self._collective_btn.blockSignals(False)
            self._paint_collective_btn()
        self._paint_combo()

    def update_state(
        self,
        *,
        stars: int = 3,
        profile_key: str,
        collective_mode: bool = True,
        per_file_mode: bool | None = None,
        inherited: bool = False,
        read_only: bool = False,
        profile_keys: list[str] | None = None,
        profile_display: str | None = None,
        **_,
    ) -> None:
        if per_file_mode is not None:
            collective_mode = not per_file_mode
        self._apply_state(profile_key, collective_mode, inherited, read_only)

    def set_profile_keys(self, keys: list[str]) -> None:
        pass

    def set_folder_mode(self, is_folder: bool, *, collective_mode: bool = True, per_file_mode: bool | None = None) -> None:
        if per_file_mode is not None:
            collective_mode = not per_file_mode
        if is_folder and not self._read_only:
            if self._collective_btn is None:
                self._collective_btn = self._make_collective_button()
                self.layout().insertWidget(0, self._collective_btn)
            self._collective_btn.blockSignals(True)
            self._collective_btn.setChecked(collective_mode)
            self._collective_btn.blockSignals(False)
            self._collective_btn.setVisible(True)
            self._paint_collective_btn()
        elif self._collective_btn is not None:
            self._collective_btn.setVisible(False)


class QualityCellWidget(TraceEQualityCellWidget):
    """Menu de qualité : SMALL (q1), STANDARD (q2), HD (q3). Remplace les étoiles."""

    ITEMS = [("aggressive", "SMALL"), ("standard", "STANDARD"), ("high_fidelity", "HD")]
    ALIASES = {"compact": "aggressive", "balanced": "standard", "quality": "standard", "auto": "standard"}
    TIPS = {
        "low": tr("LOW : le plus léger. Décor très réduit, visages et mains gardés (teintes approximatives)."),
        "aggressive": tr("SMALL : léger. Décor codé réduit, visages et mains gardés en meilleure qualité."),
        "standard": tr("STANDARD : le bon compromis (q2)."),
        "high_fidelity": tr("HD : le plus fidèle et le plus lourd (q3)."),
    }

    def __init__(self, *, stars: int = 3, profile_keys: list[str] | None = None, neutral: bool = False,
                 on_stars_change: Callable[[int, int], None] | None = None, **kw) -> None:
        # « neutral » signifiait « profil agressif, sans étoiles » : sans objet avec le menu
        if profile_keys and "low" in profile_keys:
            self.ITEMS = [("low", "LOW")] + list(type(self).ITEMS)   # LOW : images (TRACE-I) seulement
        super().__init__(**kw)
        self._combo.setObjectName("qualityCombo")

    def _tooltip(self) -> str:
        return self.TIPS.get(self._profile_key, "") + tr("\nLe bouton « Aperçu du rendu… » montre les trois.")

