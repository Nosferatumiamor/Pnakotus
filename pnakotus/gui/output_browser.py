"""Onglets ENCODED et DECODED : le contenu de OUTPUTS/encoded et OUTPUTS/decoded, en grille.

ENCODED : les notices produites. DECODED : les fichiers restaurés. Pas de regroupement : une ligne par
fichier, la plus récente en haut. Clic droit pour agir sur la sélection (décoder, envoyer, ouvrir…).
"""

from __future__ import annotations

from pnakotus.i18n import tr

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QFile, QFileSystemWatcher, QItemSelectionModel, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pnakotus.gui.fs_reveal import reveal_path_in_explorer
from pnakotus.notices import DECODE_EXTENSIONS

KIND_ENCODED = "encoded"
KIND_DECODED = "decoded"
_IGNORE = {".json", ".log", ".tmp", ".part"}

TYPE_COLORS = {"I": "#378ADD", "B": "#7ab845", "C": "#E85D75", "D": "#EF9F27", "E": "#2ECC71", "T": "#5DCAA5",
               "A": "#D4537E", "V": "#AFA9EC", "Q": "#378ADD", "X": "#E24B4A"}
_DECODED_TYPES = {
    "I": {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"},
    "A": {".wav", ".flac", ".mp3", ".ogg", ".m4a"},
    "V": {".mp4", ".mkv", ".webm", ".mov", ".avi"},
    "E": {".epub"},
    "D": {".pdf", ".docx", ".odt", ".txt"},
}
COLS = ["", "Name", "Codec", "Size", "Ratio", "Pages", "Date", ""]
C_CHECK, C_NAME, C_CODEC, C_SIZE, C_RATIO, C_PAGES, C_DATE, C_DEL = range(8)


def _fmt(n: int) -> str:
    for unit, div in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= div:
            return f"{n / div:.1f} {unit}"
    return f"{n} B"


def _open(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


class _SortItem(QTableWidgetItem):
    """Tri par valeur (taille, date) plutôt que par texte."""

    def __lt__(self, other) -> bool:  # noqa: D105
        a, b = self.data(Qt.UserRole + 1), other.data(Qt.UserRole + 1)
        if a is not None and b is not None:
            return a < b
        return super().__lt__(other)


class OutputBrowser(QWidget):
    send_to_decode = Signal(list)
    send_to_paper = Signal(list)
    send_to_archive = Signal(list)
    quick_send = Signal(str, list)      # "decode" | "paper" | "archive" : envoi sans quitter la page
    log = Signal(str, str)

    def __init__(self, root: Path, kind: str, parent=None) -> None:
        super().__init__(parent)
        self.root = Path(root)
        self.kind = kind
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)

        # cale réglée par la fenêtre : la grille démarre à la même hauteur que la file voisine
        self.top_pad = QWidget()
        self.top_pad.setFixedHeight(0)
        lay.addWidget(self.top_pad)
        bar = QHBoxLayout()
        self.summary = QLabel("")
        self.summary.setObjectName("muted")
        # le résumé contient le chemin du dossier : il ne doit pas imposer sa largeur à la colonne
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bar.addWidget(self.summary, stretch=1)
        for label, slot in ((tr("Open folder"), self._open_root), (tr("Refresh"), self.refresh)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            bar.addWidget(b)
        lay.addLayout(bar)

        self.table = QTableWidget(0, len(COLS))
        from pnakotus.gui.file_table import SelectAllHeaderView

        # même case « tout cocher » que dans la file
        self._check_hdr = SelectAllHeaderView(Qt.Horizontal, self.table)
        self._check_hdr.check_column = C_CHECK
        self._check_hdr.setSectionsClickable(True)
        self._check_hdr.setSortIndicatorShown(True)
        self._check_hdr.check_changed.connect(self._on_header_check)
        self.table.setHorizontalHeader(self._check_hdr)
        self.table.setHorizontalHeaderLabels([tr(c) for c in COLS])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(False)                       # noms sur une ligne, tronqués « … »
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table.setSortingEnabled(True)
        hdr = self.table.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(C_NAME, QHeaderView.ResizeMode.Stretch)
        for c, w in ((C_CHECK, 30), (C_DEL, 30)):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(c, w)
        for c, w in ((C_CODEC, 70), (C_SIZE, 64), (C_RATIO, 50), (C_PAGES, 50), (C_DATE, 104)):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(c, w)
        if kind != KIND_ENCODED:
            self.table.setColumnHidden(C_RATIO, True)
            self.table.setColumnHidden(C_PAGES, True)
        self.table.horizontalHeaderItem(C_PAGES).setToolTip(
            tr("Feuilles A4 que la notice ferait en Paper Data, aux réglages de PAPER DATA"))
        self._pages_est = None
        self.table.horizontalHeaderItem(C_CHECK).setToolTip(tr("Select all / none"))
        self.table.horizontalHeaderItem(C_DEL).setToolTip(tr("✕ : move the file to the recycle bin"))
        hdr.sectionClicked.connect(self._on_header_clicked)
        self.table.itemSelectionChanged.connect(self._sync_checks)
        self._fresh: set[str] = set()     # fichiers tout juste produits : jaune jusqu'au premier clic
        self.table.cellPressed.connect(self._unfresh_row)
        self.table.viewport().installEventFilter(self)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        self.table.cellDoubleClicked.connect(self._on_double)
        lay.addWidget(self.table, stretch=1)

        hint = (tr("Right-click a notice to decode it, send it to Paper Data or to the archive.")
                if kind == KIND_ENCODED else tr("Double-click to open a restored file. Right-click for more."))
        self.hint = QLabel(hint)
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)
        self._build_sidebar()
        self.table.itemSelectionChanged.connect(self._update_sidebar)

        # rafraîchissement automatique : une notice ou un fichier restauré qui arrive apparaît seul
        self.root.mkdir(parents=True, exist_ok=True)
        self._watcher = QFileSystemWatcher([str(self.root)], self)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(700)
        self._debounce.timeout.connect(self._auto_refresh)
        self._watcher.directoryChanged.connect(lambda _p: self._debounce.start())
        self._dirty = False

    def _auto_refresh(self) -> None:
        if self.isVisible():
            self.refresh()
        else:
            self._dirty = True

    # ── colonne de droite : détails et actions de la sélection ─
    def _build_sidebar(self) -> None:
        self.sidebar_widget = QWidget()
        self.sidebar_widget.setObjectName("sidePanel")
        side = QVBoxLayout(self.sidebar_widget)
        side.setContentsMargins(8, 8, 8, 8)
        side.setSpacing(6)
        if self.kind == KIND_ENCODED:
            # même place que « Encode selection » : trois envois côte à côte
            send_row = QHBoxLayout()
            send_row.setSpacing(6)
            for key, label, bg, fg, bd in (
                ("decode", "▶ Decode", "#534AB7", "#EEEDFE", "#6f66d6"),
                ("paper", tr("Paper Data"), "#243830", "#d0f0d8", "#58a870"),
                ("archive", "Archive", "#3d2e22", "#f0d8c0", "#c87840"),
            ):
                b = QPushButton(label)
                b.setMinimumHeight(46)
                b.setStyleSheet(
                    f"QPushButton {{ background: {bg}; color: {fg}; border: 1px solid {bd}; font-weight: 600; }}"
                    f"QPushButton:hover:enabled {{ border: 2px solid {fg}; }}"
                    "QPushButton:disabled { background: #262626; color: #555; border-color: #333; }")
                b.setToolTip(tr({"decode": "Envoyer la sélection dans la file DECODE",
                              "paper": "Envoyer la sélection vers PAPER DATA",
                              "archive": "Envoyer la sélection vers ARCHIVE"}[key]))
                b.clicked.connect(lambda _=False, k=key: self._quick_send(k))
                send_row.addWidget(b)
                self.side_buttons_send = getattr(self, "side_buttons_send", []) + [b]
            side.addLayout(send_row)
        else:
            title = QLabel("DECODED")
            title.setObjectName("sectionTitle")
            side.addWidget(title)
        select_row = QHBoxLayout()
        select_row.setSpacing(6)
        style = "decodeSecondary" if self.kind == KIND_ENCODED else "secondaryAction"
        for label, slot in ((tr("Select all"), self._select_all_rows), (tr("Select page"), self._select_visible_rows)):
            b = QPushButton(label)
            b.setObjectName(style)
            b.clicked.connect(slot)
            select_row.addWidget(b)
        side.addLayout(select_row)
        from pnakotus.gui.compare_view import CompareView

        # même vue que dans la file : ici la source de la notice et son rendu décodé
        self.view = CompareView()
        self.view.expand_requested.connect(self._open_big_view)
        self.view.setMinimumHeight(260)
        side.addWidget(self.view, stretch=10)
        self.btn_render = QPushButton(tr("Aperçu du rendu"))
        self.btn_render.setToolTip(tr("Décode la notice en mémoire et la compare à sa source (rideau ⇆)"))
        self.btn_render.clicked.connect(self._render_notice)
        self.btn_render.setVisible(self.kind == KIND_ENCODED)
        side.addWidget(self.btn_render)
        self._render_cache: dict[str, object] = {}
        self._render_worker = None
        self._big = None
        self.side_info = QLabel(tr("Aucun fichier sélectionné"))
        self.side_info.setWordWrap(False)
        self.side_info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self.side_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        side.addWidget(self.side_info)
        self.side_buttons: list[QPushButton] = list(getattr(self, "side_buttons_send", []))
        row = QHBoxLayout()            # Open / Show in folder côte à côte, comme dans la file
        row.setSpacing(6)
        side.addLayout(row)

        def add(label: str, slot) -> None:
            b = QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
            self.side_buttons.append(b)

        if self.kind != KIND_ENCODED:
            add(tr("Open"), lambda: [_open(p) for p in self.selected_files()[:10]])
        add(tr("Show in folder"), lambda: self.selected_files() and reveal_path_in_explorer(self.selected_files()[0]))
        self._update_sidebar()

    # ── vue source / rendu ───────────────────────────────────
    def _source_path_for(self, notice: Path) -> Path | None:
        import json

        idx = notice.parent / ".sources.json"
        try:
            info = json.loads(idx.read_text(encoding="utf-8")).get(notice.name, {}) if idx.is_file() else {}
            if info.get("source_path") and Path(info["source_path"]).is_file():
                return Path(info["source_path"])
        except (OSError, ValueError):
            pass
        try:
            from pnakotus.queue import MODE_ENCODE, list_files

            for f in list_files(MODE_ENCODE):
                if f.get("output_dir") and Path(f["output_dir"]) == notice and f.get("full_path"):
                    src = Path(f["full_path"])
                    return src if src.is_file() else None
        except Exception:  # noqa: BLE001
            pass
        return None

    def _notice_key(self, p: Path) -> str:
        return f"{p}|{p.stat().st_mtime_ns}"

    def _show_view(self, p: Path, letter: str, codec: str) -> None:
        from pnakotus.gui.compare_view import load_image

        self.btn_render.setEnabled(False)
        self.btn_render.setText(tr("Aperçu du rendu"))
        if self.kind == KIND_DECODED:
            img = load_image(p) if letter == "I" else None
            self.view.set_source(img, "DECODED") if img is not None else self.view.clear(codec)
            return
        if letter != "I":
            self.view.clear(tr("{0} — pas d'aperçu image").format(codec))
            return
        src = self._source_path_for(p)
        img = load_image(src) if src is not None else None
        rendu = self._render_cache.get(self._notice_key(p))
        tag = f"RENDU · {_fmt(p.stat().st_size)}"
        if img is not None:
            self.view.set_source(img, tr('SOURCE · {0}').format(_fmt(src.stat().st_size)))
            self.view.set_preview(rendu, tag) if rendu is not None else self.view.set_preview(None)
        elif rendu is not None:
            self.view.set_source(rendu, tag)
        else:
            self.view.clear(tr("Source introuvable — « Aperçu du rendu » décode la notice"))
        busy = self._render_worker is not None and self._render_worker.isRunning()
        self.btn_render.setText(tr("Décodage…") if busy else tr("Aperçu du rendu") + (" ✓" if rendu is not None else ""))
        self.btn_render.setEnabled(not busy and rendu is None)

    def _render_notice(self) -> None:
        from pnakotus.gui.compare_view import DecodePreviewWorker

        files = self.selected_files()
        if len(files) != 1 or (self._render_worker is not None and self._render_worker.isRunning()):
            return
        p = files[0]
        self.btn_render.setText(tr("Décodage…"))
        self.btn_render.setEnabled(False)
        self.log.emit("info", tr('Aperçu du rendu : décodage de {0}…').format(p.name))
        w = DecodePreviewWorker(str(p), self._notice_key(p), self)
        w.done.connect(self._on_render_done)
        w.failed.connect(lambda msg, _k: (self.log.emit("warn", tr('Aperçu du rendu impossible : {0}').format(msg)),
                                          setattr(self, "_render_worker", None), self._update_sidebar()))
        w.finished.connect(w.deleteLater)
        self._render_worker = w
        w.start()

    def _on_render_done(self, img, key: str, secs: float) -> None:
        self._render_cache[key] = img
        self._render_worker = None
        self.log.emit("ok", tr('Aperçu du rendu prêt ({0:.0f} s)').format(secs))
        self._update_sidebar()
        import shiboken6

        if self._big is not None and shiboken6.isValid(self._big) and self._big.isVisible():
            self._big.view.copy_state_from(self.view)

    def _open_big_view(self) -> None:
        from pnakotus.gui.compare_view import open_overlay

        self._big = open_overlay(self.view, self.sidebar_widget)

    def _update_sidebar(self) -> None:
        files = self.selected_files()
        for b in self.side_buttons:
            b.setEnabled(bool(files))
        if not files:
            self.view.clear(tr("Aucun fichier sélectionné"))
            self.btn_render.setEnabled(False)
            self.side_info.setText(tr("Aucun fichier sélectionné"))
            return
        if len(files) > 1:
            total = sum(p.stat().st_size for p in files if p.exists())
            self.view.clear(f"{len(files)} fichiers")
            self.btn_render.setEnabled(False)
            self.side_info.setText(tr('{0} fichiers sélectionnés · {1}').format(len(files), _fmt(total)))
            return
        p = files[0]
        st = p.stat()
        letter, codec = self._type_codec(p)
        # même bloc que dans la file : le nom, puis une ligne de détails
        self.side_info.setText(
            tr("<b>{0}</b><br><span style='color:#888'>{1} · {2} · {3}</span>").format(p.name, codec, _fmt(st.st_size), datetime.fromtimestamp(st.st_mtime).strftime('%d/%m/%Y %H:%M')))
        self.side_info.setToolTip(str(p))
        self._show_view(p, letter, codec)

    # ── contenu ──────────────────────────────────────────────
    def _wanted(self, p: Path) -> bool:
        if not p.is_file() or p.suffix.lower() in _IGNORE or p.name.startswith("."):
            return False
        if self.kind == KIND_ENCODED:
            return p.suffix.lower() in DECODE_EXTENSIONS
        return True

    def _type_codec(self, p: Path) -> tuple[str, str]:
        ext = p.suffix.lower()
        if self.kind == KIND_ENCODED:
            letter, codec = DECODE_EXTENSIONS.get(ext, ("?", ext.lstrip(".").upper()))
            return ("I" if letter == "Q" else letter), codec
        for letter, exts in _DECODED_TYPES.items():
            if ext in exts:
                return letter, ext.lstrip(".").upper()
        return "?", ext.lstrip(".").upper()

    def refresh(self) -> None:
        self._dirty = False
        keep = {str(p) for p in self.selected_files()} if hasattr(self, "side_buttons") else set()
        files: list[Path] = []
        if self.root.is_dir():
            files = [p for p in self.root.rglob("*") if self._wanted(p)]
        sources = self._source_sizes() if self.kind == KIND_ENCODED else {}
        if self.kind == KIND_ENCODED:
            from pnakotus.paperdata.estimate import PageEstimator

            if self._pages_est is None:
                self._pages_est = PageEstimator()
            else:
                self._pages_est.refresh()
        self.table.setSortingEnabled(False)
        self.table.clearContents()
        self.table.setRowCount(len(files))
        total = 0
        for row, p in enumerate(files):
            try:
                st = p.stat()
            except OSError:
                continue
            total += st.st_size
            letter, codec = self._type_codec(p)
            check = QTableWidgetItem("")
            check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            rm = QTableWidgetItem("✕")
            rm.setTextAlignment(Qt.AlignCenter)
            rm.setForeground(QColor("#c0645c"))
            rm.setToolTip(tr("Move to the recycle bin"))
            src_bytes = sources.get(str(p).lower()) or sources.get(p.name)
            ratio = _SortItem(f"{max(1, round(100 * st.st_size / src_bytes))}%" if src_bytes else "—")
            ratio.setData(Qt.UserRole + 1, st.st_size / src_bytes if src_bytes else 9.0)
            ratio.setTextAlignment(Qt.AlignCenter)
            if src_bytes:
                ratio.setToolTip(tr('Source : {0}').format(_fmt(src_bytes)))
            name = QTableWidgetItem(p.name)
            name.setData(Qt.UserRole, str(p))
            name.setToolTip(str(p))
            size = _SortItem(_fmt(st.st_size))
            size.setData(Qt.UserRole + 1, st.st_size)
            date = _SortItem(datetime.fromtimestamp(st.st_mtime).strftime("%d/%m/%Y %H:%M"))
            date.setData(Qt.UserRole + 1, st.st_mtime)
            pages = _SortItem("")
            if self.kind == KIND_ENCODED:
                n = self._pages_est.pages(p, st.st_size)
                text, tip, color = self._pages_est.describe(n)
                pages.setText(text)
                pages.setToolTip(tip)
                pages.setData(Qt.UserRole + 1, n if n is not None else 1e9)
                pages.setTextAlignment(Qt.AlignCenter)
                if color:
                    pages.setForeground(QColor(color))
            for col, it in ((C_CHECK, check), (C_NAME, name), (C_CODEC, QTableWidgetItem(codec)),
                            (C_SIZE, size), (C_RATIO, ratio), (C_PAGES, pages), (C_DATE, date), (C_DEL, rm)):
                self.table.setItem(row, col, it)
        self.table.setSortingEnabled(True)
        self.table.sortItems(C_DATE, Qt.DescendingOrder)
        self._fresh &= {str(p).lower() for p in files}
        for r in range(self.table.rowCount()):
            it = self.table.item(r, C_NAME)
            if it is not None and str(it.data(Qt.UserRole)).lower() in self._fresh:
                self._paint_row(r, True)
        for r in range(self.table.rowCount()):
            self.table.removeCellWidget(r, C_CHECK)
        if keep:   # garder la sélection à travers un rafraîchissement automatique
            for r in range(self.table.rowCount()):
                it = self.table.item(r, C_NAME)
                if it is not None and str(it.data(Qt.UserRole)) in keep:
                    self.table.selectRow(r) if len(keep) == 1 else self.table.selectionModel().select(
                        self.table.model().index(r, 0),
                        self.table.selectionModel().SelectionFlag.Select
                        | self.table.selectionModel().SelectionFlag.Rows)
        self._sync_checks()
        what = "notice(s)" if self.kind == KIND_ENCODED else tr("restored file(s)")
        self.summary.setText(f"{len(files)} {what} · {_fmt(total)}  —  {self.root}")

    def mark_fresh(self, paths) -> None:
        """Résultats du traitement qui vient de finir : surlignés en jaune jusqu'à ce qu'on clique dessus."""
        self._fresh |= {str(Path(p)).lower() for p in paths}
        self.refresh()

    def _paint_row(self, row: int, on: bool) -> None:
        for c in range(self.table.columnCount()):
            it = self.table.item(row, c)
            if it is not None:
                it.setData(Qt.BackgroundRole, QColor("#4d4210") if on else None)   # None : couleur normale de la ligne

    def _unfresh_row(self, row: int, _col: int = 0) -> None:
        it = self.table.item(row, C_NAME)
        key = str(it.data(Qt.UserRole)).lower() if it is not None else ""
        if key in self._fresh:
            self._fresh.discard(key)
            self._paint_row(row, False)

    def match_rows(self, row_height: int, header_height: int) -> None:
        self.table.verticalHeader().setDefaultSectionSize(row_height)
        self.table.verticalHeader().setMinimumSectionSize(min(row_height, 18))
        self.table.horizontalHeader().setFixedHeight(header_height)

    def _source_sizes(self) -> dict:
        """Taille de la source de chaque notice : index tenu par l'encodeur, sinon la file ENCODE."""
        import json

        out: dict = {}
        try:
            from pnakotus.queue import MODE_ENCODE, list_files

            for f in list_files(MODE_ENCODE):
                notice, src = f.get("output_dir"), f.get("full_path")
                if notice and src and Path(src).is_file():
                    out[str(Path(notice)).lower()] = Path(src).stat().st_size
        except Exception:  # noqa: BLE001
            pass
        for idx in {self.root / ".sources.json"} | set(self.root.rglob(".sources.json")):
            try:
                for name, info in json.loads(idx.read_text(encoding="utf-8")).items():
                    out[str(idx.parent / name).lower()] = int(info.get("source_bytes") or 0) or None
            except (OSError, ValueError, AttributeError):
                continue
        return out

    # ── cases à cocher (= sélection) et ✕ ────────────────────
    def _sync_checks(self) -> None:
        from pnakotus.gui.queue_widgets import SelectCellWidget

        sm = self.table.selectionModel()
        n_on = sum(1 for r in range(self.table.rowCount()) if sm.isRowSelected(r, self.table.rootIndex()))
        n = self.table.rowCount()
        self._check_hdr.set_check_state(all_checked=n > 0 and n_on == n, partial=0 < n_on < n)
        for r in range(self.table.rowCount()):
            on = sm.isRowSelected(r, self.table.rootIndex())
            w = self.table.cellWidget(r, C_CHECK)
            if w is None:     # posée après le tri : la case suit la ligne affichée
                w = SelectCellWidget(r, on)
                w.setToolTip(tr("Tick to select · several ticks = several files"))
                self.table.setCellWidget(r, C_CHECK, w)
            w.set_checked(on)

    def _on_header_check(self, state) -> None:
        n = self.table.rowCount()
        if Qt.CheckState(state) == Qt.CheckState.Unchecked or (n and len(self.selected_files()) >= n):
            self.table.clearSelection()
        else:
            self.table.selectAll()

    def _on_header_clicked(self, col: int) -> None:
        if col == C_CHECK:
            n = self.table.rowCount()
            if n and len(self.selected_files()) >= n:
                self.table.clearSelection()
            else:
                self.table.selectAll()
            self.table.sortItems(C_DATE, Qt.DescendingOrder)

    def eventFilter(self, obj, ev) -> bool:  # noqa: N802
        if obj is self.table.viewport() and ev.type() == QEvent.Type.MouseButtonPress \
                and ev.button() == Qt.MouseButton.LeftButton:
            idx = self.table.indexAt(ev.position().toPoint())
            if idx.isValid() and idx.column() == C_CHECK:
                # la case ajoute ou retire la ligne sans toucher aux autres
                self.table.selectionModel().select(
                    idx, QItemSelectionModel.SelectionFlag.Toggle | QItemSelectionModel.SelectionFlag.Rows)
                return True
            if idx.isValid() and idx.column() == C_DEL:
                it = self.table.item(idx.row(), C_NAME)
                if it is not None:
                    self._trash([Path(str(it.data(Qt.UserRole)))])
                return True
        return super().eventFilter(obj, ev)

    def _trash(self, files: list[Path]) -> None:
        """Retirer = envoyer à la corbeille (récupérable), jamais d'effacement définitif."""
        n = 0
        for p in files:
            if p.is_file() and QFile.moveToTrash(str(p)):
                n += 1
                self.log.emit("info", tr('Corbeille : {0}').format(p.name))
            elif p.exists():
                self.log.emit("warn", tr("Impossible d'envoyer à la corbeille : {0}").format(p.name))
        if n:
            self.refresh()

    # ── sélection et actions ─────────────────────────────────
    def selected_files(self) -> list[Path]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        out = []
        for r in rows:
            it = self.table.item(r, C_NAME)
            if it is not None:
                p = Path(str(it.data(Qt.UserRole)))
                if p.is_file():
                    out.append(p)
        return out

    def _quick_send(self, key: str) -> None:
        files = self.selected_files()
        if files:
            self.quick_send.emit(key, [str(p) for p in files])

    def _select_all_rows(self) -> None:
        self.table.selectAll()

    def _select_visible_rows(self) -> None:
        """Les lignes visibles à l'écran (la liste n'a pas de pages)."""
        t = self.table
        first = t.rowAt(0)
        last = t.rowAt(t.viewport().height() - 1)
        if first < 0:
            return
        last = t.rowCount() - 1 if last < 0 else last
        t.clearSelection()
        sm = t.selectionModel()
        for r in range(first, last + 1):
            sm.select(t.model().index(r, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)

    def _emit(self, signal) -> None:
        files = self.selected_files()
        if files:
            signal.emit([str(p) for p in files])

    def _open_root(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        _open(self.root)

    def _menu(self, pos: QPoint) -> None:
        if self.table.indexAt(pos).row() < 0:
            return
        files = self.selected_files()
        if not files:
            return
        n = len(files)
        one = n == 1
        menu = QMenu(self)
        if self.kind == KIND_ENCODED:
            menu.addAction(tr("Decode this file") if one else tr('Decode these {0} files').format(n),
                           lambda: self._emit(self.send_to_decode))
            menu.addAction(tr("Send to Paper Data"), lambda: self._emit(self.send_to_paper))
            menu.addAction(tr("Send to archive"), lambda: self._emit(self.send_to_archive))
        else:
            menu.addAction(tr("Open") if one else tr('Open these {0} files').format(min(n, 10)),
                           lambda: [_open(p) for p in files[:10]])
        menu.addSeparator()
        menu.addAction(tr("Remove (recycle bin)") if one else tr('Remove {0} files (recycle bin)').format(n),
                       lambda: self._trash(files))
        menu.addAction(tr("Show in folder"), lambda: reveal_path_in_explorer(files[0]))
        menu.addAction(tr("Copy path") if one else tr("Copy paths"),
                       lambda: QGuiApplication.clipboard().setText("\n".join(str(p) for p in files)))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _on_double(self, row: int, _col: int) -> None:
        it = self.table.item(row, C_NAME)
        if it is None:
            return
        p = Path(str(it.data(Qt.UserRole)))
        if self.kind == KIND_DECODED:
            _open(p)
        else:
            reveal_path_in_explorer(p)

    def showEvent(self, ev) -> None:  # noqa: N802
        self.refresh()
        super().showEvent(ev)
