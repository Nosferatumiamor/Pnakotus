"""Bloc d'aperçu de PAPER DATA, au centre de l'onglet.

Mode « pages » : les feuilles A4 telles qu'elles sortiront (repères, en-tête, numéro de page), générées
à partir des fichiers cochés dans PRINT ; une vignette cochable par page pour n'en imprimer qu'une partie.
Mode « scan » : pendant une relecture, la page scannée et la carte de ses blocs, puis le diagnostic.
"""

from __future__ import annotations

from pnakotus.i18n import tr

from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from pnakotus.gui.block_map import BlockMapView
from pnakotus.gui.compare_view import CompareView, load_image, open_overlay

MODE_PAGES, MODE_SCAN = 0, 1


def _on_a4(img):
    """La dernière page est souvent plus courte : on la pose en haut d'une feuille A4 blanche."""
    if img is None or img.isNull():
        return img
    h = round(img.width() * 297 / 210)
    if img.height() >= h - 2:
        return img
    from PySide6.QtGui import QImage, QPainter

    page = QImage(img.width(), h, QImage.Format.Format_RGB32)
    page.fill(0xFFFFFF)
    p = QPainter(page)
    p.drawImage(0, 0, img)
    p.end()
    return page


class PaperPreview(QWidget):
    selection_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._pages: list[Path] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 0, 4, 4)
        lay.setSpacing(6)

        head = QHBoxLayout()
        self.title = QLabel(tr("APERÇU — PAGE A4"))
        self.title.setObjectName("sectionTitle")
        head.addWidget(self.title)
        head.addStretch(1)
        fmt = QButtonGroup(self)
        for i, (label, tip, on) in enumerate((
            ("A4", tr("Pages A4 à imprimer"), True),
            ("Microfilm", tr("Prochaine version : sortie microfilm (selon les specs des films Kodak, etc.)"), False),
        )):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.setEnabled(on)
            b.setToolTip(tip)
            b.setObjectName("paperSecondary")
            if not on:  # grisé franchement, quel que soit le thème
                b.setStyleSheet("QPushButton:disabled { color: #6b6b6b; background: #2a2a2a; border: 1px solid #3a3a3a; }")
            fmt.addButton(b, i)
            head.addWidget(b)
        lay.addLayout(head)

        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setFixedHeight(6)
        self.busy.hide()
        lay.addWidget(self.busy)

        self.stack = QStackedWidget()
        lay.addWidget(self.stack, stretch=1)

        # ── pages à imprimer
        pages = QWidget()
        pl = QVBoxLayout(pages)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(6)
        self.page_view = CompareView()
        self.page_view.expand_requested.connect(lambda: open_overlay(self.page_view, self))
        self.page_view.clear(tr("Cochez des fichiers dans PRINT pour voir les pages"))
        pl.addWidget(self.page_view, stretch=3)
        strip_head = QHBoxLayout()
        self.pages_label = QLabel("")
        self.pages_label.setObjectName("paperHint")
        strip_head.addWidget(self.pages_label, stretch=1)
        for label, on in ((tr("Toutes"), True), (tr("Aucune"), False)):
            b = QPushButton(label)
            b.setObjectName("paperSecondary")
            b.clicked.connect(lambda _=False, v=on: self._check_all(v))
            strip_head.addWidget(b)
        self._strip_btns = strip_head
        self._bottom = QWidget()          # bas du bloc : vignettes des pages, ou fichiers restaurés
        bl = QVBoxLayout(self._bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addLayout(strip_head)
        self.strip = QListWidget()
        self.strip.setViewMode(QListWidget.ViewMode.IconMode)
        self.strip.setFlow(QListWidget.Flow.LeftToRight)
        self.strip.setWrapping(False)
        self.strip.setIconSize(QSize(110, 156))
        self.strip.setMinimumHeight(200)
        self.strip.setMovement(QListWidget.Movement.Static)
        self.strip.setToolTip(tr("Cocher les pages à imprimer · cliquer pour l'afficher"))
        self.strip.currentRowChanged.connect(self._show_page)
        self.strip.itemChanged.connect(lambda _i: self._sync_label())
        bl.addWidget(self.strip, stretch=1)
        pl.addWidget(self._bottom, stretch=2)
        self.stack.addWidget(pages)

        # ── relecture d'un scan : en haut la carte des blocs, en bas les fichiers restaurés
        scan = QWidget()
        sl = QVBoxLayout(scan)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(6)
        self.block_map = BlockMapView()
        sl.addWidget(self.block_map, stretch=3)
        rest = QWidget()
        rl = QVBoxLayout(rest)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)
        rh = QHBoxLayout()
        self.restored_label = QLabel(tr("FICHIERS RESTAURÉS"))
        self.restored_label.setObjectName("sectionTitle")
        rh.addWidget(self.restored_label, stretch=1)
        self.btn_open_file = QPushButton(tr("Open"))
        self.btn_open_file.setObjectName("paperSecondary")
        self.btn_open_file.clicked.connect(self._open_restored)
        self.btn_open_dir = QPushButton(tr("Open folder"))
        self.btn_open_dir.setObjectName("paperSecondary")
        self.btn_open_dir.clicked.connect(self._reveal_restored)
        for b in (self.btn_open_file, self.btn_open_dir):
            b.setEnabled(False)
            rh.addWidget(b)
        rl.addLayout(rh)
        self.restored = QListWidget()
        self.restored.setToolTip(tr("Double-clic : ouvrir le fichier"))
        self.restored.itemDoubleClicked.connect(lambda _i: self._open_restored())
        self.restored.currentRowChanged.connect(lambda r: self.btn_open_file.setEnabled(r >= 0))
        rl.addWidget(self.restored, stretch=1)
        sl.addWidget(rest, stretch=2)
        self._restored_dir: Path | None = None
        self.stack.addWidget(scan)

    # ── pages ───────────────────────────────────────────────
    def set_mode(self, mode: int) -> None:
        self.stack.setCurrentIndex(mode)
        self.title.setText(tr("APERÇU — PAGE A4") if mode == MODE_PAGES else tr("SCAN — relecture des blocs"))

    def set_busy(self, text: str) -> None:
        self.set_mode(MODE_PAGES)
        self.busy.show()
        self.pages_label.setText(text)

    def clear(self, text: str) -> None:
        self.busy.hide()
        self._pages = []
        self.strip.clear()
        self.page_view.clear(text)
        self.pages_label.setText("")

    def show_pages(self, images: list[Path], summary: dict) -> None:
        """images : une image par feuille, dans l'ordre."""
        self.busy.hide()
        self.set_mode(MODE_PAGES)
        keep = self.strip.currentRow()
        self._pages = images
        self.strip.blockSignals(True)
        self.strip.clear()
        for i, img in enumerate(images, start=1):
            pm = QPixmap.fromImage(_on_a4(load_image(img, max_side=4200)))
            it = QListWidgetItem(QIcon(pm.scaled(108, 152, Qt.AspectRatioMode.KeepAspectRatio,
                                                  Qt.TransformationMode.SmoothTransformation)), f"p. {i}")
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            self.strip.addItem(it)
        self.strip.blockSignals(False)
        self._summary = summary
        self.strip.setCurrentRow(min(max(keep, 0), len(images) - 1) if images else -1)
        self._show_page(self.strip.currentRow())
        self._sync_label()

    def _show_page(self, row: int) -> None:
        if 0 <= row < len(self._pages):
            img = _on_a4(load_image(self._pages[row], max_side=4200))
            if img is not None:
                self.page_view.set_source(img, tr('PAGE {0}/{1}').format(row + 1, len(self._pages)))

    def _check_all(self, on: bool) -> None:
        for i in range(self.strip.count()):
            self.strip.item(i).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def _sync_label(self) -> None:
        n = len(self._pages)
        k = len(self.selected_pages())
        if n:
            s = getattr(self, "_summary", {}) or {}
            info = f"{n} page(s)" + (f" · impression {int(s.get('set', 0)):04X}" if s else "")
            self.pages_label.setText(info + ("" if k == n else tr(' · {0} à imprimer').format(k)))
        self.selection_changed.emit()

    def selected_pages(self) -> list[int]:
        return [i for i in range(self.strip.count())
                if self.strip.item(i).checkState() == Qt.CheckState.Checked]

    def page_count(self) -> int:
        return len(self._pages)

    # ── scan ────────────────────────────────────────────────
    def start_scan(self, scans: list[Path]) -> None:
        self.set_mode(MODE_SCAN)
        self.block_map.start(len(scans))
        self.restored.clear()
        self._restored_dir = None
        self.restored_label.setText(tr("FICHIERS RESTAURÉS — lecture en cours…"))
        for b in (self.btn_open_file, self.btn_open_dir):
            b.setEnabled(False)

    def show_restored(self, out_dir: Path | None, files: list[Path]) -> None:
        self._restored_dir = out_dir if out_dir is not None and out_dir.is_dir() else None
        self.restored.clear()
        for f in files:
            it = QListWidgetItem(f"{f.name}   ({_size(f)})")
            it.setData(Qt.ItemDataRole.UserRole, str(f))
            it.setToolTip(str(f))
            self.restored.addItem(it)
        self.restored_label.setText(tr('FICHIERS RESTAURÉS ({0})').format(len(files)) if files else tr("FICHIERS RESTAURÉS — aucun"))
        if files:
            self.restored.setCurrentRow(0)
        self.btn_open_dir.setEnabled(self._restored_dir is not None)

    def _current_restored(self) -> Path | None:
        it = self.restored.currentItem()
        return Path(it.data(Qt.ItemDataRole.UserRole)) if it is not None else None

    def _open_restored(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        p = self._current_restored()
        if p is not None and p.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))

    def _reveal_restored(self) -> None:
        from pnakotus.gui.fs_reveal import reveal_path_in_explorer

        p = self._current_restored()
        target = p if p is not None and p.exists() else self._restored_dir
        if target is not None:
            reveal_path_in_explorer(target)


def _size(p: Path) -> str:
    try:
        n = p.stat().st_size
    except OSError:
        return "?"
    return f"{n / 1024:.1f} Ko" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} Mo"
