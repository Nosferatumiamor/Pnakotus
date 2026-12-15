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
from pnakotus.gui.file_check_table import FileCheckTable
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
    send_decode_requested = Signal(list)     # notices restaurées à mettre dans l'onglet DECODE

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
        self.head_options = QHBoxLayout()     # options toujours visibles (auto-decode), avant A4 / Microfilm
        self.head_options.setSpacing(4)
        head.addLayout(self.head_options)
        head.addSpacing(10)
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
        sl.addWidget(self.block_map, stretch=5)
        rest = QWidget()
        rl = QVBoxLayout(rest)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)
        rh = QHBoxLayout()
        self.restored_label = QLabel(tr("FICHIERS RESTAURÉS"))
        self.restored_label.setObjectName("sectionTitle")
        rh.addWidget(self.restored_label, stretch=1)
        self.btn_preview = QPushButton(tr("Preview"))
        self.btn_preview.setToolTip(tr("Aperçu des notices cochées (ou surlignées), décodées en cache seulement :\n"
                                       "rien n'est écrit dans les sorties. Pour le vrai fichier : Send to decode."))
        self.btn_preview.clicked.connect(self._preview_targets)
        self.btn_send_decode = QPushButton(tr("Send to decode"))
        self.btn_send_decode.setToolTip(tr("Mettre les notices cochées (ou surlignées) dans l'onglet DECODE"))
        self.btn_send_decode.clicked.connect(lambda: self._emit_targets(self.send_decode_requested))
        self.btn_open_dir = QPushButton(tr("Open folder"))
        self.btn_open_dir.clicked.connect(self._reveal_restored)
        for b in (self.btn_preview, self.btn_send_decode, self.btn_open_dir):
            b.setObjectName("paperSecondary")
            b.setEnabled(False)
            rh.addWidget(b)
        rl.addLayout(rh)
        body = QHBoxLayout()
        body.setSpacing(6)
        self.restored = FileCheckTable()
        self.restored.setToolTip(tr("Double-clic : aperçu · clic droit : aperçu, envoyer vers DECODE"))
        self.restored.file_activated.connect(lambda p: self._run_preview([p]))
        self.restored.itemSelectionChanged.connect(self._on_restored_selection)
        self.restored.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.restored.customContextMenuRequested.connect(self._restored_menu)
        body.addWidget(self.restored, stretch=3)
        self.decoded_view = QLabel(tr("Preview : l'aperçu s'affiche ici"))
        self.decoded_view.setObjectName("paperHint")
        self.decoded_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.decoded_view.setWordWrap(True)
        self.decoded_view.setStyleSheet("background:#161616; border:1px solid #2a2a2a;")
        self.decoded_img = CompareView()          # image décodée : clic pour l'ouvrir en grand, zoom comme ailleurs
        self.decoded_img.expand_requested.connect(lambda: open_overlay(self.decoded_img, self))
        self.decoded_stack = QStackedWidget()
        self.decoded_stack.setMinimumWidth(150)
        self.decoded_stack.addWidget(self.decoded_view)
        self.decoded_stack.addWidget(self.decoded_img)
        body.addWidget(self.decoded_stack, stretch=2)
        rl.addLayout(body, stretch=1)
        self._decoded: dict[str, Path] = {}       # notice → fichier décodé (auto-decode)
        self._previews: dict[str, object] = {}    # notice → QImage de l'aperçu en cache
        self._preview_fail: set[str] = set()
        self._preview_busy: set[str] = set()
        self._pv_worker = None
        sl.addWidget(rest, stretch=6)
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
        self.restored.clear_files()
        self._restored_dir = None
        self.restored_label.setText(tr("FICHIERS RESTAURÉS — lecture en cours…"))
        for b in (self.btn_preview, self.btn_send_decode, self.btn_open_dir):
            b.setEnabled(False)
        self._show_decoded(None)

    def show_restored(self, out_dir: Path | None, files: list[Path]) -> None:
        self._restored_dir = out_dir if out_dir is not None and out_dir.is_dir() else None
        self.restored_label.setStyleSheet("")
        self.restored.clear_files()
        for f in files:
            self.restored.add_file(f)
        self.restored_label.setText(tr('FICHIERS RESTAURÉS ({0})').format(len(files)) if files else tr("FICHIERS RESTAURÉS — aucun"))
        if files:
            self.restored.selectRow(0)
        self.btn_open_dir.setEnabled(self._restored_dir is not None)
        for b in (self.btn_preview, self.btn_send_decode):
            b.setEnabled(bool(files))
        self._on_restored_selection()

    def show_waiting(self, text: str) -> None:
        """Impression incomplète : le titre du bloc dit quelles pages scanner encore."""
        self.restored_label.setText(tr("FICHIERS RESTAURÉS") + " — " + text)
        self.restored_label.setStyleSheet("color: #e8c547;")

    def _current_restored(self) -> Path | None:
        sel = self.restored.selected_paths()
        return sel[0] if sel else self.restored.current_path()

    def _emit_targets(self, signal) -> None:
        paths = self.restored.checked_paths() or self.restored.selected_paths()
        if paths:
            signal.emit([str(p) for p in paths])

    def _restored_menu(self, pos) -> None:
        from PySide6.QtWidgets import QMenu

        if self.restored.itemAt(pos) is None:
            return
        n = len(self.restored.checked_paths() or self.restored.selected_paths())
        menu = QMenu(self)
        menu.addAction(tr("Preview ({0})").format(n), self._preview_targets)
        menu.addAction(tr("Send to decode ({0})").format(n), lambda: self._emit_targets(self.send_decode_requested))
        menu.addSeparator()
        menu.addAction(tr("Show in folder"), self._reveal_restored)
        menu.exec(self.restored.viewport().mapToGlobal(pos))

    def _on_restored_selection(self) -> None:
        p = self._current_restored()
        if p is None:
            self._show_decoded(None)
            return
        k = str(p)
        if k in self._decoded and self._decoded[k].exists():
            self._show_decoded(self._decoded[k])
        elif k in self._previews:
            self._show_image(self._previews[k], p.name + "  " + tr("(aperçu)"), tr("Aperçu en cache, pas écrit sur le disque"))
        else:
            self.decoded_stack.setCurrentWidget(self.decoded_view)
            self.decoded_view.setText(tr("Aperçu en cours…") if k in self._preview_busy
                                      else tr("Pas d'aperçu pour ce fichier (notices TRACE-I et images seulement)")
                                      if k in self._preview_fail else tr("Preview : l'aperçu s'affiche ici"))

    def _preview_targets(self) -> None:
        self._run_preview(self.restored.checked_paths() or self.restored.selected_paths())

    def _run_preview(self, paths: list[Path]) -> None:
        """Décode en cache (sous-processus TRACE-I) : l'image reste en mémoire, rien dans OUTPUTS."""
        from pnakotus.gui.workers import QueuePnakPreviewWorker

        todo = []
        for p in map(Path, paths):
            k = str(p)
            if k in self._previews or k in self._preview_busy:
                continue
            if p.suffix.lower() in _IMAGE_EXTS and (img := load_image(p)) is not None:
                self._previews[k] = img                  # image restorée telle quelle : rien à décoder
            elif p.suffix.lower() == ".pnak":
                todo.append(p)
            else:
                self._preview_fail.add(k)                # pas une notice TRACE-I
        if not todo or (self._pv_worker is not None and self._pv_worker.isRunning()):
            self._on_restored_selection()
            return
        self._preview_fail.difference_update(str(p) for p in todo)
        self._preview_busy = {str(p) for p in todo}
        by_id = dict(enumerate(todo))
        w = QueuePnakPreviewWorker(list(by_id.items()), self, preview_scale=1.0)
        w.thumb_ready.connect(lambda i, data: self._preview_ready(by_id[i], data))
        w.thumb_failed.connect(lambda i, _l: self._preview_failed(by_id[i]))
        w.failed.connect(lambda _m: [self._preview_failed(p) for p in todo])
        w.finished.connect(self._preview_done)
        self._pv_worker = w
        self._on_restored_selection()
        w.start()

    def _preview_ready(self, p: Path, data: bytes) -> None:
        from PySide6.QtGui import QImage

        img = QImage.fromData(data)
        self._preview_busy.discard(str(p))
        if img.isNull():
            self._preview_fail.add(str(p))
        else:
            self._previews[str(p)] = img
        self._on_restored_selection()

    def _preview_failed(self, p: Path) -> None:
        self._preview_busy.discard(str(p))
        self._preview_fail.add(str(p))
        self._on_restored_selection()

    def _preview_done(self) -> None:
        for k in list(self._preview_busy):            # pas de miniature : fichier non TRACE-I, notice abîmée…
            self._preview_fail.add(k)
        self._preview_busy.clear()
        self._on_restored_selection()

    def _show_image(self, img, label: str, tip: str) -> None:
        self.decoded_img.set_source(img, label)
        self.decoded_img.setToolTip(tr("Clic : ouvrir en grand (zoom)") + "\n" + tip)
        self.decoded_stack.setCurrentWidget(self.decoded_img)

    def show_decoded(self, outputs: dict) -> None:
        """Résultats de Decode : {notice: fichier décodé}. L'aperçu montre celui de la ligne surlignée."""
        for notice, out in outputs.items():
            self._decoded[str(Path(notice).resolve())] = Path(out)
        self._on_restored_selection()

    def _show_decoded(self, out: Path | None, pending: bool = False) -> None:
        v = self.decoded_view
        self.decoded_stack.setCurrentWidget(v)
        if out is None:
            v.setText(tr("Preview : l'aperçu s'affiche ici") if pending or self.restored.count() else "")
            return
        if out.suffix.lower() in _IMAGE_EXTS:
            img = load_image(out)
            if img is not None:
                self._show_image(img, out.name, str(out))
                return
        v.setText(tr("Décodé : {0}").format(out.name))
        v.setToolTip(str(out))

    def _reveal_restored(self) -> None:
        from pnakotus.gui.fs_reveal import reveal_path_in_explorer

        p = self._current_restored()
        target = p if p is not None and p.exists() else self._restored_dir
        if target is not None:
            reveal_path_in_explorer(target)


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}


def _size(p: Path) -> str:
    try:
        n = p.stat().st_size
    except OSError:
        return "?"
    return f"{n / 1024:.1f} Ko" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} Mo"
