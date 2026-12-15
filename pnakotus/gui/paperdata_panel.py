"""Onglet PAPER DATA — queue des fichiers à imprimer, génération des pages, relecture des scans.

Remplace l'onglet PaperBack de la V1 : même queue (alimentée par « Send to Paper Data » depuis
ENCODE, DECODE et ARCHIVE), même arbre encoded/, mais l'encodage et la relecture passent par
Paper Data (pages PDF à imprimer à 100 %, scans en gris 600 dpi), sur toutes les plateformes.
"""

from __future__ import annotations

from pnakotus.i18n import tr
from pnakotus.gui.file_check_table import FileCheckTable

import json
from pathlib import Path

from PySide6.QtCore import QMimeData, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QDrag, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pnakotus.gui.fs_reveal import reveal_path_in_explorer
from pnakotus.gui.paperdata_workers import PaperPrintWorker, PaperRestoreWorker
from pnakotus.output_batches import make_paper_print_dir, make_paper_restore_dir
from pnakotus.paperdata import bridge, lot
from pnakotus.paperdata.scans import SCAN_SUFFIXES, is_scan
from pnakotus.paths import (
    DATA,
    ENCODED,
    PAPERDATA_PRINTS,
    PAPERDATA_RESTORED,
    PAPERDATA_SCANS,
    USER_CONFIG,
    WORK,
    ensure_runtime_dirs,
)

_SETTINGS_PATH = USER_CONFIG.parent / "paperdata_settings.json"


def _is_notice(p: Path) -> bool:
    """Notice Pnakotus de n'importe quel codec (TRACE-I, B, E…) : à envoyer au décodage."""
    from pnakotus.notices import DECODE_EXTENSIONS

    return p.suffix.lower() in DECODE_EXTENSIONS and p.suffix.lower() != ".zst"   # .zst : trop générique
_QUEUE_PATH = DATA / "queue_paperdata.json"
_COL_CHECK = 0
_COL_DONE = 1
_COL_NAME = 2
_COL_SIZE = 3
_COL_PRINT = 4
_COL_REMOVE = 5
_DONE_COLOR = QColor("#97C459")
_EFFORTS = (
    ("full", tr("Complète (papier plié ou froissé)")),
    ("fast", tr("Rapide (scan propre, à plat)")),
    ("thorough", tr("Approfondie (lente, pages abîmées)")),
)
_PROFILE_LABELS = {
    "A4s-180j": tr("Sûr — 180 pts/pouce (recommandé)"),
    "A4s-180k": tr("Maximum — 180 pts/pouce, peu de marge"),
    "A4s-180": tr("Ancien sûr — 180 pts/pouce"),
    "A4s-120": tr("Large — 120 pts/pouce"),
    "A4s-90": tr("Très large — 90 pts/pouce"),
}


def _page_count(p: Path) -> int:
    """Pages d'un PDF ou d'une image multipage (TIFF…) ; 1 sinon."""
    try:
        if p.suffix.lower() == ".pdf":
            import fitz

            with fitz.open(p) as d:
                return d.page_count
        from PIL import Image

        with Image.open(p) as im:
            return int(getattr(im, "n_frames", 1))
    except Exception:  # noqa: BLE001
        return 1


def _fmt_size(nbytes: int) -> str:
    if nbytes < 1024:
        return f"{nbytes} o"
    if nbytes < 1024 * 1024:
        return f"{nbytes / 1024:.1f} Ko"
    return f"{nbytes / (1024 * 1024):.1f} Mo"


class PaperQueueTable(QTableWidget):
    """Queue Paper Data — les fichiers restent draggables (vers l'explorateur, un mail…)."""

    def __init__(self, panel: PaperDataPanel, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._panel = panel
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)

    def startDrag(self, supportedActions) -> None:
        rows = sorted({idx.row() for idx in self.selectionModel().selectedRows()})
        paths = [self._panel._inbox[r]["path"] for r in rows if 0 <= r < len(self._panel._inbox)]
        if not paths:
            return
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


class _WiaScan(QThread):
    """Numérisation par le script WIA (pnakotus/paperdata/wia_scan.ps1), hors du fil de l'interface."""

    line = Signal(str)
    done = Signal(bool, str, str)

    def __init__(self, dest: Path, parent=None) -> None:
        super().__init__(parent)
        self._dest = dest

    def run(self) -> None:
        import subprocess

        script = Path(__file__).resolve().parents[1] / "paperdata" / "wia_scan.ps1"
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                 "-Out", str(self._dest), "-Dpi", "600"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            self.done.emit(False, str(self._dest), str(e))
            return
        for ln in (proc.stdout or "").splitlines():
            if ln.strip():
                self.line.emit(ln.strip())
        if proc.returncode == 0 and self._dest.is_file():
            self.done.emit(True, str(self._dest), "")
        else:
            err = (proc.stderr or proc.stdout or "").strip().splitlines()
            self.done.emit(False, str(self._dest), err[-1] if err else tr("aucun scanner WIA détecté"))


class PaperDataPanel(QWidget):
    log = Signal(str, str)
    send_to_archive = Signal(list)
    settings_changed = Signal()              # réglages d'impression : les colonnes « Pages » sont à recalculer
    decode_here = Signal(list)               # auto-decode : notices restaurées → DECODE, traitées aussitôt
    send_to_decode = Signal(list)
    pagination_changed = Signal(int, int, int, int)

    def __init__(self) -> None:
        super().__init__()
        self._inbox: list[dict] = self._load_inbox()
        self._settings = self._load_settings()
        self._profiles: list[bridge.Profile] = []
        self._default_parity = 0.2
        self._print_worker: PaperPrintWorker | None = None
        self._restore_worker: PaperRestoreWorker | None = None
        self._print_dir: Path | None = None
        self._print_entries: list[str] = []
        self._restore_dir: Path | None = None
        self._restore_scans: list[Path] = []
        self._waiting: dict[int, dict] = {}       # impressions incomplètes : scans déjà lus, pages manquantes
        self._completed: set[int] = set()         # impressions déjà restaurées dans cette session
        self._restore_effort = "full"
        self._last_restore_dir: Path | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 0, 0, 4)
        root.setSpacing(6)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(4, 4, 0, 0)
        toolbar.setSpacing(6)
        for label, slot in (
            (tr("Open printed pages"), lambda: self._open_dir(PAPERDATA_PRINTS)),
            (tr("Open restored files"), lambda: self._open_dir(PAPERDATA_RESTORED)),
            (tr("Open encoded"), lambda: self._open_dir(ENCODED)),
        ):
            btn = QPushButton(label)
            btn.setObjectName("paperSecondary")
            btn.clicked.connect(slot)
            toolbar.addWidget(btn)
        toolbar.addStretch(1)
        self.status_label = QLabel("")
        self.status_label.setObjectName("paperStatus")
        toolbar.addWidget(self.status_label)
        root.addLayout(toolbar)

        self._body_split = QSplitter(Qt.Orientation.Horizontal)
        self._left_split = QSplitter(Qt.Orientation.Vertical)
        queue_host = QWidget()
        queue_host.setMinimumWidth(300)
        restore_host = QWidget()
        restore_host.setMinimumHeight(120)
        self._left_split.addWidget(queue_host)
        self._left_split.addWidget(restore_host)
        self._left_split.setStretchFactor(0, 1)      # PRINT et SCAN à parts égales
        self._left_split.setStretchFactor(1, 1)
        self._left_split.setSizes([300, 300])

        self._right_split = QSplitter(Qt.Orientation.Vertical)
        actions_host = QWidget()
        self._console_slot = QWidget()
        self._console_slot.setMinimumHeight(88)
        self._right_split.addWidget(actions_host)
        self._right_split.addWidget(self._console_slot)
        self._right_split.setStretchFactor(0, 4)
        self._right_split.setStretchFactor(1, 1)
        self._right_split.setSizes([480, 120])

        from pnakotus.gui.paper_preview import PaperPreview

        self.preview = PaperPreview()      # les pages A4 à imprimer, ou la relecture d'un scan
        self.preview.selection_changed.connect(self.refresh_status)
        self._body_split.addWidget(self._left_split)
        self._body_split.addWidget(self.preview)
        self._body_split.addWidget(self._right_split)
        self._right_split.setMinimumWidth(260)
        self._body_split.setStretchFactor(0, 1)
        self._body_split.setStretchFactor(1, 1)
        self._body_split.setStretchFactor(2, 0)     # colonne de droite étroite, comme ENCODE / DECODE
        self._body_split.setSizes([520, 520, 300])
        root.addWidget(self._body_split, stretch=1)

        self._encoded_source = None      # la liste ENCODED, branchée par la fenêtre principale
        self._build_queue(queue_host)
        self._build_actions(actions_host, restore_host)
        self._load_profiles()
        self._rebuild_inbox_table()
        self._load_project_scans()

    # ── construction ─────────────────────────────────────────

    def _build_queue(self, host: QWidget) -> None:
        lay = QVBoxLayout(host)
        lay.setContentsMargins(4, 0, 2, 4)
        lay.setSpacing(4)
        box = QGroupBox(tr("PRINT — fichiers à mettre sur papier"))
        box.setObjectName("paperGroup")
        box_lay = QVBoxLayout(box)
        imp = QHBoxLayout()
        imp.setSpacing(6)
        self.btn_import_all = QPushButton(tr("Import encoded"))
        self.btn_import_all.setObjectName("paperPrimary")
        self.btn_import_all.setToolTip(tr("Ajouter toutes les notices de la liste ENCODED"))
        self.btn_import_all.clicked.connect(lambda: self._import_encoded(selection=False))
        self.btn_import_sel = QPushButton(tr("Import selection"))
        self.btn_import_sel.setObjectName("paperSecondary")
        self.btn_import_sel.setToolTip(tr("Ajouter les notices cochées dans ENCODED"))
        self.btn_import_sel.clicked.connect(lambda: self._import_encoded(selection=True))
        imp.addWidget(self.btn_import_all, stretch=1)
        imp.addWidget(self.btn_import_sel, stretch=1)
        box_lay.addLayout(imp)

        self.inbox_table = PaperQueueTable(self, 0, 6)
        self.inbox_table.setHorizontalHeaderLabels(["", tr("Done"), tr("Fichier"), tr("Poids"), tr("Pages"), ""])
        hdr = self.inbox_table.horizontalHeader()
        for col in (_COL_CHECK, _COL_DONE, _COL_SIZE, _COL_PRINT):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(_COL_NAME, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(_COL_REMOVE, QHeaderView.ResizeMode.Fixed)
        self.inbox_table.setColumnWidth(_COL_REMOVE, 28)
        self.inbox_table.setColumnHidden(_COL_DONE, True)     # « Terminé » ne parlait à personne : la colonne Pages dit déjà où c'est imprimé
        self.inbox_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.inbox_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.inbox_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.inbox_table.setAlternatingRowColors(True)
        self.inbox_table.verticalHeader().setVisible(False)
        self.inbox_table.itemChanged.connect(self._on_queue_item_changed)
        self.inbox_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.inbox_table.customContextMenuRequested.connect(self._print_menu)
        box_lay.addWidget(self.inbox_table, stretch=1)

        btns = QHBoxLayout()
        for label, slot in (
            (tr("Select all"), lambda: self._set_all_checked(True)),
            (tr("Unselect all"), lambda: self._set_all_checked(False)),
            (tr("Clear done"), self.clear_done),
            (tr("Clear list"), self.clear_list),
        ):
            btn = QPushButton(label)
            btn.setObjectName("paperSecondary")
            btn.clicked.connect(slot)
            btns.addWidget(btn)
        btns.addStretch(1)
        self.inbox_count_label = QLabel(tr("0 fichier(s)"))
        self.inbox_count_label.setObjectName("paperHint")
        btns.addWidget(self.inbox_count_label)
        box_lay.addLayout(btns)
        lay.addWidget(box, stretch=1)

    def _build_actions(self, host: QWidget, restore_host: QWidget) -> None:
        lay = QVBoxLayout(host)
        lay.setContentsMargins(2, 0, 4, 4)
        lay.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_print = QPushButton("PRINT")
        self.btn_print.setToolTip(tr("Imprimer les pages cochées dans l'aperçu, à 100 %"))
        self.btn_print.clicked.connect(self._start_print)
        self.btn_scan = QPushButton("SCAN")
        self.btn_scan.setToolTip(tr("Numériser une feuille (600 dpi, gris) : elle arrive dans la liste SCAN"))
        self.btn_scan.clicked.connect(self._scan_sheet)
        self.btn_restore = QPushButton("RESTORE")
        self.btn_restore.setToolTip(tr("Relire les scans sélectionnés dans la liste SCAN (tous si aucun n'est sélectionné)"))
        self.btn_restore.clicked.connect(lambda: self._start_restore(str(self.combo_effort.currentData()), self._selected_scans()))
        for b in (self.btn_print, self.btn_scan, self.btn_restore):
            b.setObjectName("paperPrimary")
            b.setMinimumHeight(40)
            row.addWidget(b)
        lay.addLayout(row)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_pdf = QPushButton("PDF")
        self.btn_pdf.setObjectName("paperSecondary")
        self.btn_pdf.setToolTip(tr("Écrire les pages cochées dans un seul PDF (à imprimer plus tard, à 100 %)"))
        self.btn_pdf.clicked.connect(self._pdf_clicked)
        self._pdf_for_scans = False          # True quand des scans sont choisis : le bouton les réunit en PDF
        row.addWidget(self.btn_pdf, stretch=1)
        self.cb_pdf_too = QCheckBox(tr("PDF aussi à l'impression"))
        self.cb_pdf_too.setChecked(bool(self._settings.get("pdf_too", True)))
        self.cb_pdf_too.setToolTip(tr("Garder un PDF des pages imprimées, pour les réimprimer"))
        self.cb_pdf_too.toggled.connect(self._on_settings_changed)
        pdf_col = QVBoxLayout()
        pdf_col.setSpacing(2)
        pdf_col.addWidget(self.cb_pdf_too)
        self.cb_pdf_scan = QCheckBox(tr("PDF au scan"))
        self.cb_pdf_scan.setChecked(bool(self._settings.get("pdf_scan", False)))
        self.cb_pdf_scan.setToolTip(tr("Coché : chaque feuille scannée est gardée en PDF (plus léger que l'image brute).\n"
                                       "Décoché : gardée en image BMP. Dans les deux cas, les scans restent dans le "
                                       "projet jusqu'à « Supprimer les scans… »."))
        self.cb_pdf_scan.toggled.connect(self._on_settings_changed)
        pdf_col.addWidget(self.cb_pdf_scan)
        row.addLayout(pdf_col, stretch=2)
        lay.addLayout(row)
        lay.addSpacing(10)

        print_box = QGroupBox(tr("PAGES — réglages d'impression"))
        print_box.setObjectName("paperGroup")
        form = QFormLayout(print_box)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)   # colonne étroite : libellé au-dessus
        self.combo_profile = QComboBox()
        self.combo_profile.currentIndexChanged.connect(self._on_settings_changed)
        form.addRow(tr("Densité :"), self.combo_profile)
        self.spin_parity = QDoubleSpinBox()
        self.spin_parity.setRange(5, 100)
        self.spin_parity.setDecimals(0)
        self.spin_parity.setSuffix(" %")
        self.spin_parity.setToolTip(
            tr("Blocs de parité ajoutés à l'impression : ils remplacent les blocs perdus "
            "(pli, tache, page manquante). 20 % par défaut."),
        )
        self.spin_parity.setValue(float(self._settings.get("parity_pct", 20)))
        self.spin_parity.valueChanged.connect(self._on_settings_changed)
        form.addRow(tr("Parité :"), self.spin_parity)
        self.cb_solid = QCheckBox(tr("Compression solide LZMA"))
        self.cb_solid.setToolTip(tr("Compresse le lot d'un bloc ; gardée seulement si elle fait gagner ≥ 2 %"))
        self.cb_solid.setChecked(bool(self._settings.get("solid", True)))
        self.cb_solid.toggled.connect(self._on_settings_changed)
        form.addRow("", self.cb_solid)
        self.cb_bmp = QCheckBox(tr("Aussi en BMP 360 dpi"))
        self.cb_bmp.setToolTip(tr("Pour imprimer pixel pour pixel, sans mise à l'échelle"))
        self.cb_bmp.setChecked(bool(self._settings.get("bmp", False)))
        self.cb_bmp.toggled.connect(self._on_settings_changed)
        form.addRow("", self.cb_bmp)
        self.cb_duplex = QCheckBox(tr("Recto-verso (en chantier)"))
        self.cb_duplex.setEnabled(False)
        self.cb_duplex.setToolTip(tr("Prochaine version : imprimer au dos des feuilles, avec une pause et des "
                                     "instructions pour remettre la pile dans le bon sens, côté vierge."))
        form.addRow("", self.cb_duplex)
        self.plan_label = QLabel("")
        self.plan_label.setObjectName("paperHint")
        self.plan_label.setWordWrap(True)
        form.addRow("", self.plan_label)
        self.edit_label = QLineEdit(str(self._settings.get("label", "PNAKOTUS")))
        self.edit_label.setToolTip(tr("Texte imprimé en tête de chaque page, avant la date et le numéro de page"))
        self.edit_label.setMaxLength(60)
        self.edit_label.textChanged.connect(self._on_settings_changed)
        form.addRow(tr("En-tête :"), self.edit_label)
        tip = QLabel(tr("Imprimer les PDF à 100 % (taille réelle), sans « ajuster à la page »."))
        tip.setObjectName("paperHint")
        tip.setWordWrap(True)
        form.addRow("", tip)
        lay.addWidget(print_box)
        lay.addStretch(1)
        self.block_map = self.preview.block_map      # la carte des blocs vit dans l'aperçu (mode scan)
        # auto-decode : en haut de l'aperçu, visible avant tout scan pour pouvoir la décocher
        self.cb_auto_decode = QCheckBox(tr("Auto-decode"))
        self.cb_auto_decode.setChecked(bool(self._settings.get("auto_decode", True)))
        self.cb_auto_decode.toggled.connect(self._on_settings_changed)
        help_ = QLabel("?")
        help_.setObjectName("helpBubble")
        help_.setAlignment(Qt.AlignmentFlag.AlignCenter)
        help_.setFixedSize(16, 16)
        help_.setStyleSheet("QLabel#helpBubble{border:1px solid #777; border-radius:8px; color:#bbb; font-size:10px;}")
        tip = tr("Envoie les fichiers restaurés à DECODE et les traite immédiatement")
        for w in (self.cb_auto_decode, help_):
            w.setToolTip(tip)
        self.preview.head_options.addWidget(self.cb_auto_decode)
        self.preview.head_options.addWidget(help_)
        self.preview.send_decode_requested.connect(self.send_to_decode)

        lay = QVBoxLayout(restore_host)          # RESTORE : sous PRINT, dans la colonne de gauche
        lay.setContentsMargins(4, 0, 2, 4)
        restore_box = QGroupBox(tr("SCAN — relire des pages scannées"))
        restore_box.setObjectName("paperGroup")
        rlay = QVBoxLayout(restore_box)
        hint = QLabel(
            tr("Scanner chaque feuille à 600 dpi en niveaux de gris, la feuille entière avec ses "
            "quatre repères. Déposez ici toutes les pages d'une même impression (ordre libre)."),
        )
        hint.setObjectName("paperHint")
        hint.setWordWrap(True)
        rlay.addWidget(hint)
        self.scan_list = FileCheckTable(accept_drops=True)
        self.scan_list.setMinimumHeight(90)
        self.scan_list.setToolTip(tr("Cochez ou surlignez des scans ; sans choix, RESTORE relit toute la liste"))
        self.scan_list.files_dropped.connect(self.add_scans)
        self.scan_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.scan_list.customContextMenuRequested.connect(self._scan_menu)
        self.scan_list.itemSelectionChanged.connect(self._sync_pdf_button)
        self.scan_list.itemChanged.connect(lambda _i: self._sync_pdf_button())
        rlay.addWidget(self.scan_list, stretch=1)
        srow = QHBoxLayout()
        for label, slot in (
            (tr("Add scans…"), self._pick_scans),
            (tr("Remove"), self._remove_selected_scans),
            (tr("Clear"), self.scan_list.clear_files),
            (tr("Open folder"), self._reveal_scans),
            (tr("Supprimer les scans…"), self._delete_project_scans),
        ):
            btn = QPushButton(label)
            btn.setObjectName("paperSecondary")
            btn.clicked.connect(slot)
            srow.addWidget(btn)
        srow.addStretch(1)
        rlay.addLayout(srow)
        srow = QHBoxLayout()
        srow.addStretch(1)
        self.combo_effort = QComboBox()
        for key, label in _EFFORTS:
            self.combo_effort.addItem(label, key)
        srow.addWidget(self.combo_effort)
        rlay.addLayout(srow)
        lay.addWidget(restore_box, stretch=1)

    def _load_profiles(self) -> None:
        self.combo_profile.blockSignals(True)
        self.combo_profile.clear()
        try:
            self._profiles, self._default_parity = bridge.profiles()
        except bridge.PaperDataError as e:
            self._profiles = []
            self.log.emit("warn", tr('Paper Data indisponible : {0}').format(e))
        for p in self._profiles:
            self.combo_profile.addItem(_PROFILE_LABELS.get(p.id, p.id), p.id)
            self.combo_profile.setItemData(
                self.combo_profile.count() - 1, f"{p.id} : {p.note}", Qt.ItemDataRole.ToolTipRole,
            )
        wanted = self._settings.get("profile")
        for i in range(self.combo_profile.count()):
            if self.combo_profile.itemData(i) == wanted:
                self.combo_profile.setCurrentIndex(i)
                break
        self.combo_profile.blockSignals(False)
        self.refresh_status()

    # ── API utilisée par la fenêtre principale ───────────────

    def add_paths(self, paths: list[str]) -> int:
        added = 0
        seen = {e["path"] for e in self._inbox}
        for raw in paths:
            p = Path(raw)
            if not p.is_file():
                self.log.emit("warn", tr('Fichier introuvable : {0}').format(p.name))
                continue
            resolved = str(p.resolve())
            if resolved in seen:
                continue
            if p.suffix.lower() != ".pnak":
                self.log.emit("info", tr('En queue (pas un .pnak) : {0}').format(p.name))
            seen.add(resolved)
            self._inbox.append(self._new_entry(resolved, p.stat().st_size))
            added += 1
        if added:
            self._save_inbox()
            self._rebuild_inbox_table()
        return added

    def add_scans(self, paths: list[str], *, fresh: bool = False) -> None:
        for raw in paths:
            p = Path(raw)
            if not p.is_file() or not is_scan(p):
                self.log.emit("warn", tr('Pas une image de scan : {0}').format(p.name))
                continue
            n = _page_count(p)
            self.scan_list.add_file(p, tr("{0} pages").format(n) if n > 1 else "", fresh=fresh)
        self.refresh_status()

    # ── scans du projet : gardés d'une session à l'autre, effacés seulement quand on le demande ──
    def _load_project_scans(self) -> None:
        """Les scans de paper_scans reviennent dans la liste au démarrage : une impression de plusieurs pages peut
        se scanner en plusieurs fois, même d'un jour à l'autre."""
        if PAPERDATA_SCANS.is_dir():
            files = sorted((p for p in PAPERDATA_SCANS.iterdir() if p.is_file() and is_scan(p)),
                           key=lambda p: p.stat().st_mtime)
            if files:
                self.add_scans([str(p) for p in files])

    @staticmethod
    def _in_project(p: Path) -> bool:
        try:
            return Path(p).resolve().parent == PAPERDATA_SCANS.resolve()
        except OSError:
            return False

    def _delete_scan_files(self, paths: list[Path], *, title: str, intro: str) -> None:
        """Efface des scans du projet (à la corbeille), après confirmation. Jamais les scans importés d'ailleurs."""
        from pnakotus.gui.confirm_overlay import ConfirmOverlay

        mine = [p for p in paths if self._in_project(p) and p.is_file()]
        if not mine:
            self.log.emit("info", tr("Aucun scan du projet à supprimer (les scans importés d'ailleurs ne sont "
                                     "jamais effacés : « Remove » les retire seulement de la liste)"))
            return
        size = sum(p.stat().st_size for p in mine)

        def answer(ok: bool) -> None:
            if not ok:
                return
            from pnakotus.gui.fs_trash import to_trash

            left = to_trash(mine)
            gone = [p for p in mine if p not in left]
            self.scan_list.remove_paths(gone)
            self.refresh_status()
            self.log.emit("ok", tr('{0} scan(s) mis à la corbeille ({1})').format(len(gone), _fmt_size(size)))
            if left:
                self.log.emit("warn", tr('{0} scan(s) ouvert(s) ailleurs, gardé(s) : {1}').format(
                    len(left), ", ".join(p.name for p in left)))

        ConfirmOverlay(
            self, title,
            tr('{0}\n\n{1} fichier(s), {2}. Vérifiez que vous n\'en avez plus besoin : une impression qui n\'est '
               'pas encore entièrement restaurée ne pourra plus l\'être sans rescanner ses feuilles.\n\n'
               'Ils partent à la corbeille de Windows.').format(intro, len(mine), _fmt_size(size)),
            level="strong", yes=tr('Supprimer ({0})').format(_fmt_size(size)), no=tr("Annuler"), on_answer=answer)

    def _delete_project_scans(self) -> None:
        files = [p for p in PAPERDATA_SCANS.iterdir() if p.is_file()] if PAPERDATA_SCANS.is_dir() else []
        self._delete_scan_files(
            files, title=tr("Supprimer les scans du projet"),
            intro=tr("Vous allez effacer tous les scans de votre projet (dossier paper_scans)."))

    def _delete_selected_scans(self) -> None:
        self._delete_scan_files(
            self._selected_scans(), title=tr("Supprimer des scans"),
            intro=tr("Vous allez effacer les scans choisis du disque, pas seulement de la liste."))

    def _scan_to_pdf(self, bmp: Path) -> Path:
        """PDF au scan : la feuille gardée en PDF (image sans perte, à sa taille A4), l'image brute effacée."""
        import fitz

        pdf = bmp.with_suffix(".pdf")
        try:
            with fitz.open(bmp) as img, fitz.open("pdf", img.convert_to_pdf()) as one:
                one.save(pdf, deflate=True, garbage=3)
            bmp.unlink()
            return pdf
        except Exception as e:  # noqa: BLE001
            self.log.emit("warn", tr('PDF au scan impossible ({0}) : image gardée telle quelle').format(e))
            return bmp

    def _sync_pdf_button(self) -> None:
        """Des scans choisis : le bouton PDF s'allume et les réunit en un PDF ; sinon il sert aux pages de PRINT."""
        for_scans = bool(self.scan_list.selected_paths() or self.scan_list.checked_paths())
        if for_scans == self._pdf_for_scans:
            self.refresh_status()
            return
        self._pdf_for_scans = for_scans
        self.btn_pdf.setObjectName("paperPrimary" if for_scans else "paperSecondary")
        self.btn_pdf.setToolTip(tr("Réunir les scans choisis dans un seul PDF") if for_scans
                                else tr("Écrire les pages cochées dans un seul PDF (à imprimer plus tard, à 100 %)"))
        self.btn_pdf.style().unpolish(self.btn_pdf)
        self.btn_pdf.style().polish(self.btn_pdf)
        self.refresh_status()

    def _pdf_clicked(self) -> None:
        if self._pdf_for_scans:
            self._scans_to_pdf(self.scan_list.checked_paths() or self.scan_list.selected_paths())
        else:
            self._export_pdf()

    def _reveal_scans(self) -> None:
        """Le scan surligné dans l'Explorateur, sinon le dossier des scans (les scans sont lourds : on les efface de là)."""
        from pnakotus.gui.fs_reveal import reveal_path_in_explorer

        sel = self.scan_list.selected_paths() or self.scan_list.checked_paths()
        target = sel[0] if sel and sel[0].exists() else PAPERDATA_SCANS
        PAPERDATA_SCANS.mkdir(parents=True, exist_ok=True)
        reveal_path_in_explorer(target)

    def mount_console(self, console_wrap: QWidget) -> None:
        console_wrap.setParent(None)
        lay = self._console_slot.layout()
        if lay is None:
            lay = QVBoxLayout(self._console_slot)
            lay.setContentsMargins(0, 4, 0, 0)
            lay.setSpacing(0)
        lay.addWidget(console_wrap)
        total = max(200, self._right_split.height())
        self._right_split.setSizes([max(320, total - 160), 160])

    def unmount_console(self, console_wrap: QWidget) -> None:
        console_wrap.setParent(None)

    def reload_lists(self) -> None:
        self._inbox = self._load_inbox()
        self._rebuild_inbox_table()
        self._sync_import_buttons()

    def refresh_status(self) -> None:
        reason = bridge.missing_reason()
        busy = self._busy()
        self.btn_print.setEnabled(reason is None and not busy and self._preview_ready() is not None
                                  and bool(self.preview.selected_pages()))
        self.btn_restore.setEnabled(reason is None and not busy and self.scan_list.count() > 0)
        self.btn_pdf.setEnabled(self.btn_print.isEnabled() or (self._pdf_for_scans and not busy))
        self.btn_scan.setEnabled(not busy and not self._scanning())
        if reason:
            self.status_label.setText(reason)
        elif self._print_worker and self._print_worker.isRunning():
            self.status_label.setText(tr("Génération des pages…"))
        elif self._restore_worker and self._restore_worker.isRunning():
            self.status_label.setText(tr("Lecture des scans…"))
        else:
            self.status_label.setText("")
        self._update_plan()
        self._schedule_preview()

    def pagination_state(self) -> tuple[int, int, int, int]:
        total = len(self._inbox)
        return 1, 1, total, max(total, 1)

    def set_page(self, page_1based: int) -> None:
        pass

    def clear_list(self) -> None:
        n = len(self._inbox)
        self._inbox.clear()
        self._save_inbox()
        self._rebuild_inbox_table()
        self.log.emit("info", tr('Queue Paper Data vidée ({0})').format(n))

    def clear_done(self) -> None:
        before = len(self._inbox)
        self._inbox = [e for e in self._inbox if not e.get("done")]
        self._save_inbox()
        self._rebuild_inbox_table()
        self.log.emit("info", tr('{0} entrée(s) done retirée(s)').format(before - len(self._inbox)))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_import_buttons()

    # ── impression ───────────────────────────────────────────

    def _current_profile(self) -> bridge.Profile | None:
        pid = self.combo_profile.currentData()
        return next((p for p in self._profiles if p.id == pid), None)

    def _parity(self) -> float:
        return self.spin_parity.value() / 100.0

    def _checked_entries(self) -> list[dict]:
        return [e for e in self._inbox if e.get("checked", True) and Path(e["path"]).is_file()]

    def _update_plan(self) -> None:
        profile = self._current_profile()
        entries = self._checked_entries()
        if profile is None or not entries:
            self.plan_label.setText("")
            return
        size = bridge.bundle_size([(Path(e["path"]).name, int(e.get("size", 0))) for e in entries])
        pages = profile.pages_for(size, self._parity())
        cap = profile.page_capacity(self._parity())
        solid = tr(" (moins si la compression solide gagne)") if self.cb_solid.isChecked() else ""
        self.plan_label.setText(
            tr('{0} fichier(s), {1} → {2} page(s){3}. Une page pleine porte {4} à ce réglage.').format(len(entries), _fmt_size(size), pages, solid, _fmt_size(cap)),
        )

    # ── aperçu des pages (généré à chaque changement de la sélection ou des réglages) ──
    def _preview_sig(self) -> tuple | None:
        profile = self._current_profile()
        entries = self._checked_entries()
        if profile is None or not entries:
            return None
        return (tuple(e["path"] for e in entries), profile.id, round(self._parity(), 3),
                self.cb_solid.isChecked(), self.edit_label.text().strip())

    def _schedule_preview(self) -> None:
        if not hasattr(self, "preview"):
            return
        sig = self._preview_sig()
        if sig == getattr(self, "_preview_wanted", object()):
            return
        self._preview_wanted = sig
        if not hasattr(self, "_preview_timer"):
            from PySide6.QtCore import QTimer

            self._preview_timer = QTimer(self)
            self._preview_timer.setSingleShot(True)
            self._preview_timer.timeout.connect(self._build_preview)
        self._preview_timer.start(450)

    def _build_preview(self) -> None:
        w = getattr(self, "_preview_worker", None)
        sig = self._preview_wanted
        if sig is not None and w is not None and w.isRunning():
            if not self._page_guard([Path(p) for p in sig[0]]):
                return                           # la question passe avant l'aperçu en cours
            self._preview_timer.start(300)       # on refera l'aperçu à la fin de celui en cours
            return
        self._preview_done = None
        if sig is None:
            self.preview.clear(tr("Cochez des fichiers dans PRINT pour voir les pages"))
            self.refresh_status()
            return
        paths = [Path(p) for p in sig[0]]
        problem = lot.check_names(paths)
        if problem:
            self.preview.clear(problem)
            return
        if not self._page_guard(paths):
            return
        import shutil
        import tempfile

        root = WORK / "paperdata" / "preview"
        root.mkdir(parents=True, exist_ok=True)
        old = getattr(self, "_preview_dir", None)
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
        self._preview_dir = Path(tempfile.mkdtemp(prefix="pages-", dir=root))
        self.preview.set_busy(tr("Mise en page…"))
        self._preview_worker = PaperPrintWorker(
            paths, self._preview_dir, profile_id=sig[1], parity=sig[2], solid=sig[3], bmp=True,
            label=sig[4], parent=self,
        )
        self._preview_worker.done.connect(lambda summ, prep, s=sig, d=self._preview_dir: self._on_preview_done(s, d, summ, prep))
        self._preview_worker.failed.connect(lambda m: self.preview.clear(f"Aperçu impossible : {m}"))
        self._preview_worker.start()

    # ── garde-fou : nombre de pages ──
    def _page_guard(self, paths: list[Path]) -> bool:
        """True si on peut mettre en page. Sinon une question est posée (ou la sélection est trop grosse)."""
        from pnakotus.gui.confirm_overlay import ConfirmOverlay
        from pnakotus.paperdata import estimate

        if getattr(self, "_guard_open", False):
            return False
        profile = self._current_profile()
        if profile is None:
            return True
        files = [(p.name, p.stat().st_size) for p in paths if p.is_file()]
        pages = estimate.pages_for_files(files, profile, self._parity())
        lv = estimate.level(pages)
        if lv == 0 and estimate.fits(profile, pages):
            self._guard_ok = 0
            return True
        if estimate.fits(profile, pages) and lv <= getattr(self, "_guard_ok", 0):
            return True                                 # déjà accepté à ce niveau
        n = len(files)
        what = tr('{0} fichier(s), {1}').format(n, _fmt_size(sum(s for _, s in files)))
        self.preview.clear(tr('Cette sélection ferait jusqu\'à {0} pages : réponse attendue.').format(pages))
        self._guard_open = True
        accepted = getattr(self, "_guard_ok", 0)       # ce qui était déjà accepté reste coché

        def answer(ok: bool, level: int = lv) -> None:
            self._guard_open = False
            if ok and estimate.fits(profile, pages):
                self._guard_ok = level
            else:
                self._uncheck_largest(profile, accepted)
            self._preview_wanted = object()             # relance l'aperçu sur la sélection qui reste
            self._schedule_preview()

        if not estimate.fits(profile, pages):
            ConfirmOverlay(
                self, tr('Trop gros pour une impression : {0} pages').format(pages),
                tr('{0} → environ {1} pages A4 à {2} points/pouce.\n\nUne impression Paper Data contient au plus '
                   '{3} pages à ce réglage. Imprimez ces fichiers en plusieurs fois, ou choisissez une densité '
                   'plus basse.\n\nLes fichiers les plus lourds vont être décochés.').format(
                    what, pages, profile.dpi, estimate.max_pages(profile)),
                level="stop", yes=tr("Compris"), on_answer=lambda _ok: answer(False))
        elif lv == 2:
            ConfirmOverlay(
                self, tr('Attention : {0} pages à imprimer').format(pages),
                tr('{0} → jusqu\'à {1} pages A4 à {2} points/pouce.\n\nLa restauration de ce fichier sera très '
                   'incommode : il faudra rescanner chacune des {1} feuilles, sans en perdre ni en abîmer trop.\n\n'
                   'Est-ce que vous l\'acceptez ?').format(what, pages, profile.dpi),
                level="strong", yes=tr("J'accepte"), no=tr("Non, décocher les plus gros"), on_answer=answer)
        else:
            ConfirmOverlay(
                self, tr('Cette impression fera {0} pages').format(pages),
                tr('{0} → jusqu\'à {1} pages A4 à {2} points/pouce.\n\nC\'est beaucoup de papier, et autant de '
                   'feuilles à rescanner pour retrouver les fichiers. Vous êtes sûr de votre coup ?').format(
                    what, pages, profile.dpi),
                level="warn", yes=tr('Oui, préparer les {0} pages').format(pages),
                no=tr("Non, décocher les plus gros"), on_answer=answer)
        return False

    def _uncheck_largest(self, profile, keep_level: int = 0) -> None:
        """Décoche les fichiers les plus lourds jusqu'à revenir au niveau déjà accepté (et à une impression possible)."""
        from pnakotus.paperdata import estimate

        checked = sorted(self._checked_entries(), key=lambda e: -int(e.get("size", 0)))
        while checked:
            files = [(Path(e["path"]).name, int(e.get("size", 0))) for e in checked]
            pages = estimate.pages_for_files(files, profile, self._parity())
            if estimate.level(pages) <= keep_level and estimate.fits(profile, pages):
                break
            checked.pop(0)["checked"] = False
        self._guard_ok = keep_level
        self._save_inbox()
        self._rebuild_inbox_table()

    def _on_preview_done(self, sig, out_dir: Path, summary: dict, prepared) -> None:
        if sig != self._preview_wanted:
            return                              # une autre sélection attend déjà son tour
        images = [out_dir / (Path(p).stem + ".bmp") for p in summary.get("pages", [])]
        self._preview_done = (sig, out_dir, summary, prepared)
        self.preview.show_pages([i for i in images if i.is_file()], summary)
        self.refresh_status()

    def _preview_ready(self):
        done = getattr(self, "_preview_done", None)
        if done is None or done[0] != self._preview_sig():
            return None
        return done

    def _start_print(self) -> None:
        ready = self._preview_ready()
        pages = self.preview.selected_pages()
        if self._busy() or ready is None or not pages:
            return
        self._output(ready, pages, to_printer=True, pdf=self.cb_pdf_too.isChecked())

    def _export_pdf(self) -> None:
        ready = self._preview_ready()
        pages = self.preview.selected_pages()
        if self._busy() or ready is None or not pages:
            return
        self._output(ready, pages, to_printer=False, pdf=True)

    def _output(self, ready, pages: list[int], *, to_printer: bool, pdf: bool) -> None:
        """Imprimer les pages choisies (à 100 %) et/ou les écrire dans un PDF unique."""
        import shutil

        sig, src, summary, prepared = ready
        all_pages = summary.get("pages", [])
        stems = [Path(all_pages[i]).stem for i in pages]
        if to_printer and not self._send_to_printer([src / f"{s}.bmp" for s in stems]):
            return                                   # impression annulée : rien n'est noté
        out_dir = None
        if pdf:
            import fitz

            out_dir, name = make_paper_print_dir(PAPERDATA_PRINTS)
            label = (sig[4] or "pages").replace(" ", "_")
            doc = fitz.open()
            for s in stems:
                with fitz.open(src / f"{s}.pdf") as one:
                    doc.insert_pdf(one)
            pdf_path = out_dir / f"{label}-{int(summary.get('set', 0)):04X}.pdf"
            doc.save(pdf_path)
            doc.close()
            if self.cb_bmp.isChecked():
                for s in stems:
                    shutil.copy2(src / f"{s}.bmp", out_dir / f"{s}.bmp")
            if (src / "print.json").is_file():
                shutil.copy2(src / "print.json", out_dir / "print.json")
        for e in self._inbox:
            if e["path"] in sig[0]:
                e["print_dir"] = str(out_dir) if out_dir else e.get("print_dir", "")
                e["print_pages"] = len(all_pages)
        self._save_inbox()
        self._rebuild_inbox_table()
        part = "" if len(pages) == len(all_pages) else tr(' (pages {0} sur {1})').format(', '.join(str(i + 1) for i in pages), len(all_pages))
        what = " et ".join(x for x in ("imprimée(s)" if to_printer else "", f"PDF → {out_dir.name}/" if out_dir else "") if x)
        self.log.emit("ok", tr('{0} page(s) {1}{2} · impression {3:04X}, {4}').format(len(pages), what, part, int(summary.get('set', 0)), prepared.describe()))
        if out_dir is not None and not to_printer:
            self._open_dir(out_dir)

    def _send_to_printer(self, images: list[Path]) -> bool:
        """Les pages telles quelles, sur toute la feuille : 100 %, sans mise à l'échelle par le pilote."""
        from PySide6.QtGui import QImage, QPageLayout, QPageSize, QPainter
        from PySide6.QtPrintSupport import QPrintDialog, QPrinter

        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        printer.setPageOrientation(QPageLayout.Orientation.Portrait)
        printer.setFullPage(True)
        printer.setDocName(tr("Paper Data"))
        dlg = QPrintDialog(printer, self)
        dlg.setWindowTitle(tr("Imprimer à 100 % — Paper Data — sans économie d'encre"))
        if dlg.exec() != QPrintDialog.DialogCode.Accepted:
            return False
        # Qualité imposée au pilote, quoi que dise le réglage par défaut de l'imprimante : la plus haute
        # résolution qu'elle annonce (passe la qualité « brouillon » en « supérieure » sur la plupart des
        # pilotes) et le noir seul (en couleur, le noir est souvent fait avec les trois encres : gris, flou).
        # L'économie d'encre/toner et la qualité « Haute » d'Epson sont des réglages privés du pilote (Epson
        # n'annonce même pas ses résolutions à Windows) : à régler une fois dans les préférences d'impression.
        # plafond 1200 dpi : une imprimante PDF qui annonce 4000 dpi donnerait des pages de plusieurs centaines de Mo
        res = [r for r in printer.supportedResolutions() if 0 < r <= 1200]
        if res:
            printer.setResolution(max(res))
        printer.setColorMode(QPrinter.ColorMode.GrayScale)
        self.log.emit("info", tr("Impression : {0} dpi, noir seul").format(printer.resolution()))
        painter = QPainter(printer)
        try:
            for i, path in enumerate(images):
                if i:
                    printer.newPage()
                img = QImage(str(path))
                # La page fait exactement 210 × 297 mm à 360 dpi. Pnakotus l'agrandit lui-même à la résolution de
                # l'imprimante, au plus proche et en noir et blanc pur, puis la pose pixel pour pixel : laissé au
                # pilote, l'agrandissement est lissé en gris puis tramé, et les points bavent jusqu'à être illisibles.
                rect = printer.paperRect(QPrinter.Unit.DevicePixel).toRect()
                dev = img.scaled(rect.size(), Qt.AspectRatioMode.IgnoreAspectRatio,
                                 Qt.TransformationMode.FastTransformation)
                dev = dev.convertToFormat(QImage.Format.Format_Mono, Qt.ImageConversionFlag.ThresholdDither)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                painter.drawImage(rect.topLeft(), dev)
        finally:
            painter.end()
        return True

    # ── clics droits ─────────────────────────────────────────
    def _print_menu(self, pos) -> None:
        menu = self._make_print_menu(pos)
        if menu is not None:
            menu.exec(self.inbox_table.viewport().mapToGlobal(pos))

    def _make_print_menu(self, pos):
        from PySide6.QtWidgets import QMenu

        row = self.inbox_table.rowAt(pos.y())
        if not (0 <= row < len(self._inbox)):
            return None
        rows = sorted({i.row() for i in self.inbox_table.selectionModel().selectedRows()} | {row})
        entries = [self._inbox[r] for r in rows if 0 <= r < len(self._inbox)]
        menu = QMenu(self)
        on_page = all(e.get("checked", True) for e in entries)
        if on_page:
            menu.addAction(tr("Retirer de la page"), lambda: self._set_checked(entries, False))
        else:
            menu.addAction(tr("Add to page"), lambda: self._set_checked(entries, True))
        a = menu.addAction(tr("Print solo"), lambda: self._print_solo(entries[0]))
        a.setEnabled(len(entries) == 1 and not self._busy())
        menu.addAction(tr("Send to archive"), lambda: self.send_to_archive.emit([e["path"] for e in entries]))
        menu.addSeparator()
        menu.addAction(tr("Remove"), lambda: [self._remove_entry(e["path"]) for e in list(entries)])
        return menu

    def _set_checked(self, entries: list[dict], on: bool) -> None:
        for e in entries:
            e["checked"] = on
        self._save_inbox()
        self._rebuild_inbox_table()

    def _print_solo(self, entry: dict) -> None:
        """Ce fichier seul sur ses propres pages, imprimé tout de suite (la page en cours n'est pas touchée)."""
        import tempfile

        profile = self._current_profile()
        if profile is None:
            return
        root = WORK / "paperdata" / "preview"
        root.mkdir(parents=True, exist_ok=True)
        out = Path(tempfile.mkdtemp(prefix="solo-", dir=root))
        sig = ((entry["path"],), profile.id, round(self._parity(), 3), self.cb_solid.isChecked(), self.edit_label.text().strip())
        self.log.emit("info", tr('Print solo : {0}…').format(Path(entry['path']).name))
        self._print_worker = PaperPrintWorker(
            [Path(entry["path"])], out, profile_id=sig[1], parity=sig[2], solid=sig[3], bmp=True, label=sig[4], parent=self,
        )
        self._print_worker.done.connect(
            lambda summ, prep: self._output((sig, out, summ, prep), list(range(len(summ.get("pages", [])))),
                                            to_printer=True, pdf=self.cb_pdf_too.isChecked()))
        self._print_worker.failed.connect(self._on_print_failed)
        self._print_worker.finished.connect(self.refresh_status)
        self._print_worker.start()
        self.refresh_status()

    def _scan_menu(self, pos) -> None:
        menu = self._make_scan_menu(pos)
        if menu is not None:
            menu.exec(self.scan_list.viewport().mapToGlobal(pos))

    def _make_scan_menu(self, pos):
        from PySide6.QtWidgets import QMenu

        if self.scan_list.itemAt(pos) is None:
            return None
        menu = QMenu(self)
        sel = self._selected_scans()
        a = menu.addAction(tr('Restore ({0})').format(len(sel)), lambda: self._start_restore(str(self.combo_effort.currentData()), sel))
        a.setEnabled(not self._busy())
        menu.addAction(tr('Export PDF ({0})').format(len(sel)), lambda: self._scans_to_pdf(sel))
        pdfs = [p for p in sel if p.suffix.lower() == ".pdf"]
        b = menu.addAction(tr('Print ({0})').format(len(pdfs)), lambda: self._print_pdfs(pdfs))
        b.setEnabled(bool(pdfs))
        menu.addSeparator()
        menu.addAction(tr("Remove"), self._remove_selected_scans)
        n_mine = sum(1 for p in sel if self._in_project(p))
        d = menu.addAction(tr('Supprimer le fichier ({0})').format(n_mine), self._delete_selected_scans)
        d.setEnabled(n_mine > 0)
        d.setToolTip(tr("Efface le scan du disque (corbeille). Les scans importés d'ailleurs ne sont jamais effacés."))
        menu.setToolTipsVisible(True)
        return menu

    def _print_pdfs(self, pdfs: list[Path]) -> None:
        """Réimprime des planches PDF par Pnakotus, pas par la visionneuse : chaque page est redessinée à 360 dpi sur
        la grille de ses points, sans lissage, et envoyée à 100 % (le pilote ne peut ni la réduire ni la lisser)."""
        import fitz
        from datetime import datetime

        out = WORK / "paperdata" / "preview" / f"reprint-{datetime.now():%Y%m%d-%H%M%S}"
        out.mkdir(parents=True, exist_ok=True)
        pages: list[Path] = []
        for pdf in pdfs:
            try:
                doc = fitz.open(pdf)
            except Exception as exc:  # noqa: BLE001
                self.log.emit("warn", tr('{0} : illisible ({1})').format(pdf.name, exc))
                continue
            for page in doc:
                pix = page.get_pixmap(dpi=360, colorspace=fitz.csGRAY, alpha=False)
                path = out / f"{pdf.stem}-{page.number + 1:03d}.png"
                pix.save(str(path))
                pages.append(path)
            doc.close()
        if pages and self._send_to_printer(pages):
            self.log.emit("ok", tr("{0} page(s) envoyée(s) à l'imprimante à 100 %").format(len(pages)))

    def _selected_scans(self) -> list[Path]:
        return self.scan_list.target_paths()

    def _scans_to_pdf(self, scans: list[Path]) -> None:
        """Planches déjà scannées ou importées (images, PDF, multipages) réunies dans un seul PDF."""
        import fitz

        if not scans:
            return
        out_dir, name = make_paper_print_dir(PAPERDATA_PRINTS)
        doc = fitz.open()
        for p in scans:
            try:
                if p.suffix.lower() == ".pdf":
                    with fitz.open(p) as one:
                        doc.insert_pdf(one)
                else:
                    with fitz.open(p) as img:          # chaque image (et chaque image d'un TIFF) devient une page
                        with fitz.open("pdf", img.convert_to_pdf()) as one:
                            doc.insert_pdf(one)
            except Exception as e:  # noqa: BLE001
                self.log.emit("warn", tr('PDF : {0} ignoré ({1})').format(p.name, e))
        if not doc.page_count:
            doc.close()
            out_dir.rmdir()
            return
        dest = out_dir / f"scans-{name}.pdf"
        doc.save(dest)
        self.log.emit("ok", tr('{0} page(s) de scan → {1}/{2}').format(doc.page_count, name, dest.name))
        doc.close()
        self._open_dir(out_dir)

    # ── numérisation ─────────────────────────────────────────
    def _scanning(self) -> bool:
        w = getattr(self, "_scan_thread", None)
        return w is not None and w.isRunning()

    def _scan_sheet(self) -> None:
        """Une feuille A4 en gris 600 dpi par WIA (Windows) ; elle arrive dans la liste SCAN."""
        import sys
        from datetime import datetime

        if sys.platform != "win32":
            self.log.emit("warn", tr("Numérisation directe : Windows seulement pour l'instant. Importez vos scans dans la liste SCAN."))
            return
        PAPERDATA_SCANS.mkdir(parents=True, exist_ok=True)
        dest = PAPERDATA_SCANS / f"scan-{datetime.now():%Y%m%d-%H%M%S}.bmp"
        self._scan_thread = _WiaScan(dest, self)
        self._scan_thread.line.connect(lambda m: self.log.emit("info", m))
        self._scan_thread.done.connect(self._on_scanned)
        self._scan_thread.finished.connect(self.refresh_status)
        self.btn_scan.setText(tr("SCAN…"))
        self._scan_thread.start()
        self.refresh_status()

    def _on_scanned(self, ok: bool, dest: str, msg: str) -> None:
        self.btn_scan.setText("SCAN")
        if ok:
            if self.cb_pdf_scan.isChecked():
                dest = str(self._scan_to_pdf(Path(dest)))
            self.add_scans([dest], fresh=True)
            self.log.emit("ok", tr('Feuille numérisée → {0}').format(Path(dest).name))
            if not self._busy():                       # relecture immédiate de la feuille qui vient d'arriver,
                new = Path(dest).resolve()             # avec les feuilles déjà lues d'une impression incomplète
                scans = [new] + [p for p in self._waiting_scans() if p != new]
                self._start_restore(str(self.combo_effort.currentData()), scans)
        else:
            self.log.emit("err", tr('Numérisation impossible : {0}').format(msg))

    def _on_print_failed(self, msg: str) -> None:
        self.log.emit("err", tr('Paper Data : {0}').format(msg))
        if self._print_dir is not None and not any(self._print_dir.iterdir()):
            self._print_dir.rmdir()

    # ── relecture ────────────────────────────────────────────

    def _pick_scans(self) -> None:
        pattern = " ".join(f"*{s}" for s in sorted(SCAN_SUFFIXES))
        PAPERDATA_SCANS.mkdir(parents=True, exist_ok=True)
        paths, _ = QFileDialog.getOpenFileNames(
            self, tr("Scans à relire"), str(PAPERDATA_SCANS), tr('Scans ({0});;Tous (*)').format(pattern),
        )
        if paths:
            self.add_scans(paths)

    def _remove_selected_scans(self) -> None:
        self.scan_list.remove_paths(self.scan_list.checked_paths() or self.scan_list.selected_paths())
        self.refresh_status()

    def _start_restore(self, effort: str, scans: list[Path] | None = None) -> None:
        if self._busy():
            return
        if scans is None:
            scans = self.scan_list.all_paths()
        if not scans:
            self.log.emit("warn", tr("Aucun scan à relire"))
            return
        out_dir, name = make_paper_restore_dir(PAPERDATA_RESTORED)
        self._restore_dir = out_dir
        self._restore_scans = scans
        self._restore_effort = effort
        self.log.emit("info", tr('Relecture de {0} scan(s) → {1}/ (lecture {2})').format(len(scans), name, effort))
        self._restore_worker = PaperRestoreWorker(scans, out_dir, effort=effort, parent=self)
        self._restore_worker.progress.connect(self._on_restore_line)
        self.preview.start_scan(scans)
        self._restore_worker.done.connect(self._on_restore_done)
        self._restore_worker.failed.connect(self._on_restore_failed)
        self._restore_worker.finished.connect(self.refresh_status)
        self._restore_worker.start()
        self.refresh_status()

    def _waiting_scans(self) -> list[Path]:
        out: list[Path] = []
        for w in self._waiting.values():
            for p in w["scans"]:
                if p.is_file() and p not in out:
                    out.append(p)
        return out

    def _track_waiting(self, result: dict) -> list[dict]:
        """Note les impressions incomplètes (et les scans qui les portent) ; oublie celles qui sont complètes."""
        from pnakotus.gui.block_map import missing_sheets

        src = result.get("page_src") or []
        sheets = result.get("sheets", [])
        restored: list[Path] = []
        for s in result.get("sets", []):
            if s.get("ok"):
                self._waiting.pop(int(s["set"]), None)
                self._completed.add(int(s["set"]))
                restored += [Path(src[i]) for i, sh in enumerate(sheets) if i < len(src) and sh.get("set") == s["set"]]
        waiting = []
        self._extra_only = False
        for w in missing_sheets(result):
            mine = [Path(src[i]) for i, sh in enumerate(sheets) if i < len(src) and sh.get("set") == w["set"]]
            if w["set"] in self._completed:            # feuille en plus d'une impression déjà restaurée
                restored += mine
                self.log.emit("info", tr('Impression {0} déjà restaurée : cette feuille n\'apporte rien de plus.').format(w["hex"]))
                self._extra_only = True
                continue
            waiting.append(w)
            w["scans"] = list(dict.fromkeys(mine)) or list(self._restore_scans)
            self._waiting[w["set"]] = w
        if restored:                                   # toutes les feuilles de l'impression, même relues par ricochet
            self.scan_list.mark_done(restored)
        return waiting

    def _on_restore_line(self, line: str) -> None:
        if not self.block_map.feed(line):        # les lignes de carte ne vont pas dans la console
            self.log.emit("info", line)

    def _on_restore_done(self, result: dict, unpacked: list[Path] | None) -> None:
        from pnakotus.gui.block_map import page_ranges

        self.block_map.finish(result)
        waiting = self._track_waiting(result)
        out_dir = self._restore_dir
        sheets = result.get("sheets", [])
        read = sum(int(s.get("ok", 0)) for s in sheets)
        total = sum(int(s.get("blocks", 0)) for s in sheets)
        stats = tr('{0}/{1} blocs lus sur {2} page(s), {3} reconstruit(s)').format(read, total, len(sheets), result.get('rebuilt', 0))
        if result.get("ok"):
            names = [p.name for p in unpacked] if unpacked else [f["stored"] for f in result.get("files", [])]
            self.log.emit("ok", tr('Restauré : {0} fichier(s) → {1}/ ({2})').format(len(names), out_dir.name if out_dir else '?', stats))
            for n in names:
                self.log.emit("info", f"  {n}")
            self._last_restore_dir = out_dir
            self._last_restored = (out_dir, list(unpacked or []))
            self.preview.show_restored(out_dir, list(unpacked or []))   # Preview / Open folder dans l'aperçu
            notices = [str(p) for p in unpacked or [] if _is_notice(p)]
            if notices and self.cb_auto_decode.isChecked():
                self.decode_here.emit(notices)
            sets = result.get("sets", [])
            if len(sets) > 1:
                self.log.emit("info", tr('{0} impressions différentes dans ces scans : un dossier print-XXXX chacune').format(len(sets)))
            return
        bad = [f["name"] for f in result.get("files", []) if not f.get("crcOk")]
        self.preview.show_restored(out_dir, list(unpacked or []))
        if unpacked and not bad:                       # scans mélangés : une impression complète, une autre pas
            notices = [str(p) for p in unpacked if _is_notice(p)]
            if notices and self.cb_auto_decode.isChecked():
                self.decode_here.emit(notices)
        for w in waiting:                              # le décodage attend toutes les pages de l'impression
            msg = tr('Impression {0} : {1} page(s) lue(s) sur {2}. Il manque les pages {3} : scannez-les, '
                     'elles seront relues avec celles déjà scannées.').format(
                w["hex"], len(w["seen"]), w["total"], page_ranges(w["missing"]))
            self.log.emit("warn", msg)
            self.preview.show_waiting(tr('Impression {0} : il manque les pages {1} sur {2}').format(
                w["hex"], page_ranges(w["missing"]), w["total"]))
        if self._extra_only and not waiting and not unpacked and getattr(self, "_last_restored", None):
            self.preview.show_restored(*self._last_restored)   # feuille en trop : on garde la liste précédente
        if waiting or self._extra_only:
            if out_dir is not None and not unpacked and out_dir.is_dir() and not any(out_dir.iterdir()):
                out_dir.rmdir()
            return
        if bad:
            self.log.emit("err", tr('Fichiers relus mais abîmés (CRC faux) : {0} ({1})').format(', '.join(bad), stats))
        elif not result.get("found"):
            self.log.emit(
                "err",
                tr("Aucune page Paper Data trouvée. Scanner à plat, 600 dpi, gris, la feuille entière avec ses quatre repères."),
            )
        else:
            self.log.emit(
                "warn",
                tr("Incomplet : {0}, {1} bloc(s) de données manquent. Scannez les autres pages de l'impression, ou rescannez celle-ci.").format(stats, result.get('missing', 0)),
            )
        if out_dir is not None and not bad and not any(out_dir.iterdir()):
            out_dir.rmdir()
        nxt = {"fast": "full", "full": "thorough"}.get(self._restore_effort)
        if result.get("canTryHarder") and nxt and read < total:   # pages présentes mais mal lues
            label = dict(_EFFORTS)[nxt]
            answer = QMessageBox.question(
                self,
                tr("Paper Data"),
                tr('Les pages ont été trouvées mais pas entièrement lues.\n\nRelire avec la lecture « {0} » ? (plus lente, plusieurs minutes par page)').format(label),
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._start_restore(nxt, self._restore_scans)

    def _on_restore_failed(self, msg: str) -> None:
        self.block_map.grid.running = False
        self.block_map.grid.update()
        self.block_map.report.setPlainText(tr('Échec de la relecture : {0}').format(msg))
        self.log.emit("err", tr('Paper Data : {0}').format(msg))
        if self._restore_dir is not None and self._restore_dir.is_dir() and not any(self._restore_dir.iterdir()):
            self._restore_dir.rmdir()

    def _busy(self) -> bool:
        return bool(
            (self._print_worker and self._print_worker.isRunning())
            or (self._restore_worker and self._restore_worker.isRunning())
        )

    # ── queue ────────────────────────────────────────────────

    @staticmethod
    def _new_entry(path: str, size: int) -> dict:
        return {"path": path, "checked": True, "size": size, "done": False}

    def _load_inbox(self) -> list[dict]:
        ensure_runtime_dirs()
        try:
            data = json.loads(_QUEUE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        inbox: list[dict] = []
        for raw in data.get("files", []) if isinstance(data, dict) else []:
            if not isinstance(raw, dict) or not isinstance(raw.get("path"), str):
                continue
            p = Path(raw["path"])
            if not p.is_file():
                continue
            entry = self._new_entry(str(p.resolve()), p.stat().st_size)
            entry["checked"] = bool(raw.get("checked", True))
            entry["done"] = bool(raw.get("done"))
            for key in ("print_dir", "print_pages"):
                if key in raw:
                    entry[key] = raw[key]
            inbox.append(entry)
        return inbox

    def _save_inbox(self) -> None:
        ensure_runtime_dirs()
        try:
            _QUEUE_PATH.write_text(
                json.dumps({"files": self._inbox}, indent=2, ensure_ascii=False), encoding="utf-8",
            )
        except OSError:
            pass

    def _load_settings(self) -> dict:
        try:
            return json.loads(_SETTINGS_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _on_settings_changed(self, *_args) -> None:
        self._settings = {
            "profile": self.combo_profile.currentData(),
            "parity_pct": self.spin_parity.value(),
            "solid": self.cb_solid.isChecked(),
            "bmp": self.cb_bmp.isChecked(),
            "label": self.edit_label.text().strip(),
            "pdf_too": self.cb_pdf_too.isChecked(),
            "pdf_scan": self.cb_pdf_scan.isChecked() if hasattr(self, "cb_pdf_scan") else False,
            "auto_decode": self.cb_auto_decode.isChecked() if hasattr(self, "cb_auto_decode") else True,
        }
        try:
            _SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            _SETTINGS_PATH.write_text(json.dumps(self._settings, indent=2), encoding="utf-8")
        except OSError:
            pass
        self._update_plan()
        if hasattr(self, "inbox_table"):
            self._rebuild_inbox_table()                # pages de chaque fichier à ces réglages
        self.settings_changed.emit()

    def _rebuild_inbox_table(self) -> None:
        t = self.inbox_table
        t.blockSignals(True)
        t.setRowCount(len(self._inbox))
        for row, entry in enumerate(self._inbox):
            p = Path(entry["path"])
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Checked if entry.get("checked", True) else Qt.CheckState.Unchecked)
            done = QTableWidgetItem()
            done.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            done.setCheckState(Qt.CheckState.Checked if entry.get("done") else Qt.CheckState.Unchecked)
            name = QTableWidgetItem(p.name)
            name.setToolTip(entry["path"])
            if entry.get("done"):
                name.setForeground(_DONE_COLOR)
            printed = self._pages_item(p, int(entry.get("size", 0)))
            if entry.get("print_dir"):          # déjà imprimé : où et combien, dans l'info-bulle
                printed.setToolTip(printed.toolTip() + "\n" + tr('Imprimé : {0} page(s) · {1}').format(
                    entry.get("print_pages", "?"), Path(entry["print_dir"]).name))
            t.setItem(row, _COL_CHECK, chk)
            t.setItem(row, _COL_DONE, done)
            t.setItem(row, _COL_NAME, name)
            t.setItem(row, _COL_SIZE, QTableWidgetItem(_fmt_size(int(entry.get("size", 0)))))
            t.setItem(row, _COL_PRINT, printed)
            rm = QPushButton("×")
            rm.setObjectName("removeBtn")
            rm.clicked.connect(lambda _=False, path=entry["path"]: self._remove_entry(path))
            t.setCellWidget(row, _COL_REMOVE, rm)
        t.blockSignals(False)
        self.inbox_count_label.setText(tr('{0} fichier(s)').format(len(self._inbox)))
        self.refresh_status()
        self.pagination_changed.emit(*self.pagination_state())

    def _pages_item(self, path: Path, size: int) -> QTableWidgetItem:
        from pnakotus.paperdata.estimate import PageEstimator

        est = PageEstimator.__new__(PageEstimator)       # réglages de l'écran, pas ceux du disque
        est.profile, est.parity = self._current_profile(), self._parity()
        text, tip, color = est.describe(est.pages(path, size) if est.profile is not None else None)
        it = QTableWidgetItem(text)
        it.setToolTip(tip)
        it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if color:
            it.setForeground(QColor(color))
        return it

    def _on_queue_item_changed(self, item: QTableWidgetItem) -> None:
        row, col = item.row(), item.column()
        if not (0 <= row < len(self._inbox)) or col not in (_COL_CHECK, _COL_DONE):
            return
        key = "checked" if col == _COL_CHECK else "done"
        self._inbox[row][key] = item.checkState() == Qt.CheckState.Checked
        self._save_inbox()
        if col == _COL_DONE:
            self._rebuild_inbox_table()
        else:
            self.refresh_status()

    def _remove_entry(self, path: str) -> None:
        self._inbox = [e for e in self._inbox if e["path"] != path]
        self._save_inbox()
        self._rebuild_inbox_table()
        self.log.emit("info", tr('Retiré : {0}').format(Path(path).name))

    # ── import depuis ENCODED ────────────────────────────────
    def set_encoded_source(self, browser) -> None:
        self._encoded_source = browser
        browser.table.itemSelectionChanged.connect(self._sync_import_buttons)
        self._sync_import_buttons()

    def _encoded_paths(self, *, selection: bool) -> list[str]:
        b = self._encoded_source
        if b is None:
            return []
        if selection:
            return [str(p) for p in b.selected_files()]
        out = []
        for r in range(b.table.rowCount()):
            it = b.table.item(r, 1)
            if it is not None and it.data(Qt.ItemDataRole.UserRole):
                p = Path(str(it.data(Qt.ItemDataRole.UserRole)))
                if p.is_file():
                    out.append(str(p))
        return out

    def _sync_import_buttons(self) -> None:
        if not hasattr(self, "btn_import_all"):
            return
        n_all = len(self._encoded_paths(selection=False))
        n_sel = len(self._encoded_paths(selection=True))
        self.btn_import_all.setText(tr('Import encoded ({0})').format(n_all))
        self.btn_import_all.setEnabled(n_all > 0)
        self.btn_import_sel.setText(tr('Import selection ({0})').format(n_sel))
        self.btn_import_sel.setVisible(n_sel > 0)

    def _import_encoded(self, *, selection: bool) -> None:
        paths = self._encoded_paths(selection=selection)
        n = self.add_paths(paths)
        skip = len(paths) - n
        self.log.emit("ok", tr('{0} notice(s) importée(s) dans PRINT').format(n) + (tr(' ({0} déjà en liste)').format(skip) if skip else ""))

    def _set_all_checked(self, checked: bool) -> None:
        for e in self._inbox:
            e["checked"] = checked
        self._save_inbox()
        self._rebuild_inbox_table()

    def _open_dir(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        if not reveal_path_in_explorer(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))
