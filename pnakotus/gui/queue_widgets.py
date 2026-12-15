"""Widgets de ligne queue : indentation arborescence et boutons monter/descendre."""

from __future__ import annotations

from pnakotus.i18n import tr

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

RowClickFn = Callable[[int, Qt.KeyboardModifiers], None]

CHILD_INDENT_PX = 32


class IndentedTypeCell(QWidget):
    """Lettre type (I, B, …) avec marge gauche optionnelle."""

    def __init__(
        self,
        letter: str,
        color: str | QColor,
        *,
        indent_px: int = 0,
        row: int = 0,
        on_row_click: RowClickFn | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._row = row
        self._on_row_click = on_row_click
        layout = QHBoxLayout(self)
        layout.setContentsMargins(indent_px, 0, 2, 0)
        layout.setSpacing(0)
        label = QLabel(letter)
        label.setAlignment(Qt.AlignCenter)
        label.setStyleSheet(f"color: {color}; font-weight: 600;")
        layout.addWidget(label, stretch=1)

    def mousePressEvent(self, event) -> None:
        # la table gère le clic (sélection, glisser pour déplacer la ligne)
        event.ignore()


class FolderNameCell(QWidget):
    """En-tête dossier : flèche cliquable + icône + nom."""

    def __init__(
        self,
        icon: QIcon,
        folder_name: str,
        child_count: int,
        *,
        collapsed: bool,
        folder_id: int,
        on_toggle: Callable[[int], None],
        row: int = 0,
        on_row_click: RowClickFn | None = None,
        on_rename: Callable[[int], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._row = row
        self._on_row_click = on_row_click
        self._folder_id = folder_id
        self._on_rename = on_rename
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(4)

        arrow = QToolButton()
        self._arrow = arrow
        arrow.setObjectName("folderToggle")
        arrow.setText("▶" if collapsed else "▼")
        arrow.setFixedSize(22, 22)
        arrow.setFocusPolicy(Qt.NoFocus)
        arrow.setToolTip(tr("Replier / déplier le dossier"))
        arrow.clicked.connect(lambda: on_toggle(folder_id))

        icon_label = QLabel()
        icon_label.setPixmap(icon.pixmap(16, 16))
        icon_label.setFixedWidth(18)
        icon_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        suffix = ""
        if child_count:
            suffix = f" ({child_count} fichier{'s' if child_count != 1 else ''})"
        name_label = QLabel(f"{folder_name}{suffix}")
        name_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        layout.addWidget(arrow)
        layout.addWidget(icon_label)
        layout.addWidget(name_label, stretch=1)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and not self._arrow.geometry().contains(event.pos()):
            if self._on_row_click is not None:
                self._on_row_click(self._row, event.modifiers())
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._on_rename is not None:
            self._on_rename(self._folder_id)
        super().mouseDoubleClickEvent(event)


class IndentedNameCell(QWidget):
    """Icône + nom avec marge gauche (contenu de dossier décalé)."""

    def __init__(
        self,
        icon: QIcon,
        text: str,
        *,
        indent_px: int = 0,
        muted: bool = False,
        row: int = 0,
        on_row_click: RowClickFn | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._row = row
        self._on_row_click = on_row_click
        layout = QHBoxLayout(self)
        layout.setContentsMargins(indent_px, 0, 6, 0)
        layout.setSpacing(6)
        icon_label = QLabel()
        icon_label.setPixmap(icon.pixmap(16, 16))
        icon_label.setFixedWidth(18)
        layout.addWidget(icon_label)
        text_label = QLabel(text)
        if muted:
            text_label.setStyleSheet("color: #7d877f;")
        layout.addWidget(text_label, stretch=1)

    def mousePressEvent(self, event) -> None:
        # la table gère le clic (sélection, glisser pour déplacer la ligne)
        event.ignore()


class StarRatingWidget(QWidget):
    """Trois étoiles cliquables (1–3) pour la note de classement."""

    def __init__(
        self,
        rating: int = 3,
        *,
        file_id: int | None = None,
        on_change: Callable[[int, int], None] | None = None,
        on_row_select: Callable[[], None] | None = None,
        enabled: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._file_id = file_id
        self._on_change = on_change
        self._on_row_select = on_row_select
        self._rating = 3
        self._neutral = False
        self._buttons: list[QToolButton] = []

        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(0)

        for star in range(1, 4):
            btn = QToolButton()
            btn.setObjectName("starBtn")
            btn.setText("★")
            btn.setFixedSize(20, 20)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setToolTip(tr('{0} étoile{1}').format(star, 's' if star > 1 else ''))
            btn.clicked.connect(lambda _checked=False, n=star: self._pick(n))
            layout.addWidget(btn)
            self._buttons.append(btn)

        self.setProperty("file_id", file_id)
        self.setEnabled(enabled)
        self._rating = max(1, min(3, int(rating)))
        self.set_neutral(False)

    def set_neutral(self, neutral: bool) -> None:
        """Toutes les étoiles grises — mode Agressif (hors classement ★)."""
        self._neutral = neutral
        if neutral:
            gray = "#555555"
            for btn in self._buttons:
                btn.setStyleSheet(
                    f"QToolButton#starBtn {{ color: {gray}; border: none; font-size: 14px; padding: 0; }}"
                )
                btn.setEnabled(False)
            return
        for i, btn in enumerate(self._buttons, start=1):
            color = "#EF9F27" if i <= self._rating else "#555555"
            btn.setStyleSheet(
                f"QToolButton#starBtn {{ color: {color}; border: none; font-size: 14px; padding: 0; }}"
            )
            btn.setEnabled(self.isEnabled())

    def set_on_change(self, on_change: Callable[[int, int], None] | None) -> None:
        self._on_change = on_change

    def set_on_row_select(self, on_row_select: Callable[[], None] | None) -> None:
        self._on_row_select = on_row_select

    def set_rating(self, rating: int) -> None:
        if self._neutral:
            return
        self._rating = max(1, min(3, int(rating)))
        for i, btn in enumerate(self._buttons, start=1):
            color = "#EF9F27" if i <= self._rating else "#555555"
            btn.setStyleSheet(
                f"QToolButton#starBtn {{ color: {color}; border: none; font-size: 14px; padding: 0; }}"
            )

    def setEnabled(self, enabled: bool) -> None:
        super().setEnabled(enabled)
        if not self._neutral:
            for btn in self._buttons:
                btn.setEnabled(enabled)

    def rating(self) -> int:
        return self._rating

    def _pick(self, star: int) -> None:
        if self._neutral:
            return
        if self._on_row_select is not None:
            self._on_row_select()
        self.set_rating(star)
        if self._on_change is not None:
            self._on_change(int(self._file_id or 0), star)


class RankCellWidget(QWidget):
    """Rang affiché (glisser pour réordonner) + flèches haut / bas."""

    def __init__(
        self,
        file_id: int,
        rank_num: int,
        on_move: Callable[[int, int], None],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("file_id", file_id)

        root = QHBoxLayout(self)
        root.setContentsMargins(2, 0, 0, 0)
        root.setSpacing(2)

        self._rank_lbl = QLabel(str(rank_num))
        self._rank_lbl.setObjectName("rankHandle")
        self._rank_lbl.setAlignment(Qt.AlignCenter)
        self._rank_lbl.setFixedWidth(20)
        self._rank_lbl.setCursor(Qt.SizeVerCursor)
        self._rank_lbl.setToolTip(tr("Maintenir et glisser pour réordonner"))
        self._rank_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        arrows = QVBoxLayout()
        arrows.setContentsMargins(0, 0, 0, 0)
        arrows.setSpacing(0)

        btn_up = QToolButton()
        btn_up.setObjectName("moveBtn")
        btn_up.setText("▲")
        btn_up.setToolTip(tr("Monter dans la liste"))
        btn_up.setFixedSize(18, 13)
        btn_up.setFocusPolicy(Qt.NoFocus)
        btn_up.clicked.connect(lambda: on_move(file_id, -1))

        btn_down = QToolButton()
        btn_down.setObjectName("moveBtn")
        btn_down.setText("▼")
        btn_down.setToolTip(tr("Descendre dans la liste"))
        btn_down.setFixedSize(18, 13)
        btn_down.setFocusPolicy(Qt.NoFocus)
        btn_down.clicked.connect(lambda: on_move(file_id, 1))

        arrows.addWidget(btn_up, alignment=Qt.AlignHCenter)
        arrows.addWidget(btn_down, alignment=Qt.AlignHCenter)

        root.addWidget(self._rank_lbl)
        root.addLayout(arrows)

    def set_rank(self, rank_num: int) -> None:
        self._rank_lbl.setText(str(rank_num))


class SelectCellWidget(QWidget):
    """Case de sélection de la ligne. La table gère les clics (cocher, glisser pour étendre)."""

    def __init__(self, file_id: int, checked: bool = False, parent=None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QCheckBox

        self.setProperty("file_id", file_id)
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self._box = QCheckBox()
        self._box.setFocusPolicy(Qt.NoFocus)
        self._box.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._box.setChecked(checked)
        self.setToolTip(tr("Cocher pour sélectionner · maintenir et glisser pour cocher plusieurs lignes"))
        root.addWidget(self._box, alignment=Qt.AlignCenter)

    def set_checked(self, checked: bool) -> None:
        if self._box.isChecked() != checked:
            self._box.setChecked(checked)


# Compatibilité imports
MoveButtonsWidget = RankCellWidget
