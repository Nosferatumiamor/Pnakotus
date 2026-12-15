"""Panneau ARCHIVE — concaténation .tar.zst (mode prod) ; TRACE-X V2 en veille."""

from __future__ import annotations

from pnakotus.i18n import tr

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal, QUrl, QSize, QEvent
from PySide6.QtCore import QItemSelectionModel
from PySide6.QtGui import QDesktopServices, QColor, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from pnakotus.archive_experimental import EXPERIMENTAL_UI_TOOLTIP, is_archive_experimental
from pnakotus.archive_simple import is_archive_container
from pnakotus.config import load_config, save_config
from pnakotus.dict_corpus import format_motif_tiers, motif_tiers_from_cfg
from pnakotus.notices import NOTICE_EXTENSIONS, archive_hint
from pnakotus.paths import ARCHIVED, CODEBOOKS, DECODED, ENCODED, ensure_runtime_dirs
from pnakotus.queue import (
    ENTRY_FOLDER,
    MODE_ARCHIVE,
    add_paths,
    clear_done,
    clear_queue,
    display_rows,
    list_files,
    move_queue_entry,
    move_queue_entry_to_display_index,
    reconcile_stale_done,
    remove_file,
)
from pnakotus.gui.add_paths_dialog import pick_files, pick_folder
from pnakotus.gui.drop_paths import paths_from_drop
from pnakotus.gui.file_table import FileQueueTable
from pnakotus.gui.queue_widgets import IndentedNameCell, IndentedTypeCell, RankCellWidget
from pnakotus.gui.proxy_preview_overlay import ProxyPreviewOverlay
from pnakotus.gui.workers import ArchiveManifestWorker, ArchiveProxyPreviewWorker

COL_MOVE = 0
COL_TYPE = 1
COL_NAME = 2
COL_PATH = 3
COL_SIZE = 4
COL_CODEC = 5
COL_STATE = 6
COL_INFO = 7
COL_REMOVE = 8

INS_COL_NAME = 0
INS_COL_CODEC = 1
INS_COL_STAR = 2
INS_COL_PREV = 3

STATE_COLORS = {
    "queue": "#888",
    "work": "#C87840",
    "done": "#97C459",
    "error": "#E24B4A",
    "reject": "#E24B4A",
}

TYPE_COLORS = {
    "I": "#378ADD",
    "B": "#7ab845",
    "C": "#E85D75",
    "D": "#EF9F27",
    "E": "#2ECC71",
    "T": "#5DCAA5",
    "A": "#D4537E",
    "V": "#AFA9EC",
    "Q": "#AFA9EC",
    "Z": "#E24B4A",
}

DEFAULT_QUEUE_PAGE_SIZE = 100

_VIDEO_EXTS = frozenset({
    ".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".wmv", ".flv", ".mpeg", ".mpg",
})
_AUDIO_EXTS = frozenset({
    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".wma",
})
_IMAGE_EXTS = frozenset({
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif",
})
_PDF_EXTS = frozenset({".pdf"})
_DOC_EXTS = frozenset({".doc", ".docx", ".odt", ".txt", ".md", ".rtf", ".epub"})


def _entry_file_name(entry: dict) -> str:
    return str(entry.get("source_name") or entry.get("staged_name") or "")


def _entry_is_trace_i_entry(entry: dict) -> bool:
    codec = _entry_codec(entry)
    staged = _entry_file_name(entry)
    return codec == "TRACE-I" or staged.lower().endswith(".pnak")


def _entry_media_kind(entry: dict) -> str:
    if _entry_is_trace_i_entry(entry):
        return "trace_i"
    name = _entry_file_name(entry).lower()
    ext = Path(name).suffix
    codec = _entry_codec(entry).upper()
    if ext in _VIDEO_EXTS or codec in ("V", "Q"):
        return "video"
    if ext in _AUDIO_EXTS or codec == "A":
        return "audio"
    if ext in _PDF_EXTS:
        return "pdf"
    if ext in _DOC_EXTS or codec in ("B", "D"):
        return "document"
    if ext in _IMAGE_EXTS or codec == "I":
        return "image"
    return "file"


def _media_standard_icon(kind: str) -> QStyle.StandardPixmap:
    if kind == "video":
        return QStyle.StandardPixmap.SP_MediaPlay
    if kind == "audio":
        return QStyle.StandardPixmap.SP_MediaVolume
    if kind == "pdf":
        return QStyle.StandardPixmap.SP_FileDialogDetailedView
    if kind == "document":
        return QStyle.StandardPixmap.SP_FileDialogDetailedView
    if kind == "image":
        return QStyle.StandardPixmap.SP_FileDialogContentsView
    return QStyle.StandardPixmap.SP_FileIcon


def _entry_type_icon_pixmap(entry: dict, style: QStyle, size: int = 48) -> QPixmap:
    sp = _media_standard_icon(_entry_media_kind(entry))
    return style.standardIcon(sp).pixmap(size, size)


def _media_kind_label(kind: str) -> str:
    return {
        "video": "Vidéo",
        "audio": "Audio",
        "pdf": "PDF",
        "document": "Document",
        "image": "Image",
        "file": "Fichier",
    }.get(kind, "Fichier")


def _stars_text(value: object) -> str:
    try:
        n = int(value or 0)
    except (TypeError, ValueError):
        return "—"
    if n < 1:
        return "—"
    return "★" * min(3, n)


def _entry_codec(entry: dict) -> str:
    codec = entry.get("codec")
    if codec:
        return str(codec)
    name = str(entry.get("staged_name") or entry.get("source_name") or "")
    ext = Path(name).suffix.lower()
    info = NOTICE_EXTENSIONS.get(ext)
    return info[1] if info else "—"


class ArchivePanel(QWidget):
    log = Signal(str, str)
    run_requested = Signal(str, list)
    unarchive_requested = Signal(list)
    abort_requested = Signal()
    pause_requested = Signal()
    send_to_decode = Signal(list)
    send_to_paper = Signal(list)
    pagination_changed = Signal(int, int, int, int)
    corpus_changed = Signal()
    preview_progress = Signal(int, int)
    preview_finished = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.queue_mode = MODE_ARCHIVE
        self.job_mode = MODE_ARCHIVE
        self._busy = False
        self._job_paused = False
        self._experimental = is_archive_experimental()
        self._building = False
        self._queue_snapshot: tuple | None = None
        self._files_cache: list[dict] | None = None
        self._page = 0
        self._page_size = int(load_config().get("queue_page_size", DEFAULT_QUEUE_PAGE_SIZE))
        self._total_display_rows = 0
        self._selected_id: int | None = None
        self._pending_focus_id: int | None = None
        self._run_scope: str | None = None
        self._setting_run_scope = False
        self._inspector_archive_path: Path | None = None
        self._inspector_source_id: int | None = None
        self._inspector_entries: list[dict] = []
        self._proxy_pixmaps: dict[int, object] = {}
        self._preview_worker: ArchiveProxyPreviewWorker | None = None
        self._manifest_worker: ArchiveManifestWorker | None = None
        self._manifest_load_token = 0
        self._member_selected_row: int | None = None
        self._last_preview_row: int | None = None
        self._viewer_display_row: int | None = None
        self._viewer_source_pixmap: QPixmap | None = None
        self._preview_total = 0
        self._preview_trace_i_rows: set[int] = set()
        self._preview_queue_rows: set[int] = set()
        self._preview_paused = False
        self._preview_token = 0
        self._preview_active = False
        self._preview_overlay: ProxyPreviewOverlay | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        hint = QLabel(archive_hint())
        hint.setObjectName("muted")
        hint.installEventFilter(self)
        self._drop_hint_label = hint
        root.addWidget(hint)
        self.setAcceptDrops(True)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self._add_start_dir = str(ENCODED if ENCODED.exists() else Path.home())
        btn_add = QToolButton()
        btn_add.setText(tr("Ajouter"))
        btn_add.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        btn_add.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        add_menu = QMenu(btn_add)
        add_menu.addAction(tr("Parcourir un dossier…"), self._add_folder)
        btn_add.setMenu(add_menu)
        btn_add.clicked.connect(self._add_files)
        bar.addWidget(btn_add)
        self.btn_open_outputs = QToolButton()
        self.btn_open_outputs.setObjectName("openOutputsBtn")
        self.btn_open_outputs.setText(tr("Open outputs"))
        self.btn_open_outputs.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_open_outputs.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        open_menu = QMenu(self.btn_open_outputs)
        for label, folder in (
            ("Encoded", ENCODED),
            ("Decoded", DECODED),
            ("Archived", ARCHIVED),
        ):
            act = open_menu.addAction(label)
            act.setToolTip(str(folder.resolve()))
            act.triggered.connect(
                lambda _checked=False, path=folder: self._open_folder(path),
            )
        self.btn_open_outputs.setMenu(open_menu)
        bar.addWidget(self.btn_open_outputs)
        self.btn_send_to = QToolButton()
        self.btn_send_to.setObjectName("sendAction")
        self.btn_send_to.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_send_to.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._send_menu = QMenu(self.btn_send_to)
        self.btn_send_to.setMenu(self._send_menu)
        self._send_menu.aboutToShow.connect(self._rebuild_send_menu)
        self.btn_send_to.setText(tr("Send to (0)"))
        bar.addWidget(self.btn_send_to)
        bar.addSpacing(8)
        study_row = QHBoxLayout()
        study_row.setSpacing(14)
        self.cb_send_codebook_study = QCheckBox(tr("send codebook to study"))
        self.cb_send_codebook_study.setObjectName("toolbarCheck")
        self.cb_send_codebook_study.setToolTip(
            tr('Copie le dictionnaire zstd (.codebook.zstd + métadonnées JSON) dans {0}/ après chaque archivage — corpus pour recherche ou entraînement de codebooks généralistes.').format(CODEBOOKS.name)
        )
        self.cb_send_codebook_study.blockSignals(True)
        self.cb_send_codebook_study.setChecked(
            bool(load_config().get("archive_send_codebook_to_study"))
        )
        self.cb_send_codebook_study.blockSignals(False)
        self.cb_send_codebook_study.toggled.connect(self._on_send_codebook_study_toggled)
        study_row.addWidget(self.cb_send_codebook_study)
        self.cb_archive_solid_deep = QCheckBox(tr("archive solid deep"))
        self.cb_archive_solid_deep.setObjectName("toolbarCheck")
        self.cb_archive_solid_deep.setToolTip(
            tr("TRACE-X deep : soup .pnak + dict zstd cover débridé (jusqu'à {0} % du lot, max {1} Mo). Motifs byte : paliers longueur → min fichiers distincts ({2}).").format(load_config().get('archive_dict_corpus_pct_max', 50), load_config().get('archive_dict_max_mb', 128), format_motif_tiers(motif_tiers_from_cfg(load_config())))
        )
        self.cb_archive_solid_deep.blockSignals(True)
        self.cb_archive_solid_deep.setChecked(bool(load_config().get("archive_solid_deep")))
        self.cb_archive_solid_deep.blockSignals(False)
        self.cb_archive_solid_deep.toggled.connect(self._on_archive_solid_deep_toggled)
        study_row.addWidget(self.cb_archive_solid_deep)
        self.cb_archive_solid_cas = QCheckBox(tr("archive solid CAS"))
        self.cb_archive_solid_cas.setObjectName("toolbarCheck")
        self.cb_archive_solid_cas.setToolTip(
            tr("PNAK-CHUNK (deep requis) : refs explicites vers motifs 16o/12o/8o… "
            "(même paliers que le dict) + literals ; zstd couche 2 ; "
            "choix auto vs flux PNXF direct.")
        )
        self.cb_archive_solid_cas.blockSignals(True)
        self.cb_archive_solid_cas.setChecked(bool(load_config().get("archive_solid_cas")))
        self.cb_archive_solid_cas.blockSignals(False)
        self.cb_archive_solid_cas.toggled.connect(self._on_archive_solid_cas_toggled)
        study_row.addWidget(self.cb_archive_solid_cas)
        btn_open_codebooks = QPushButton(tr("Open codebooks"))
        btn_open_codebooks.setToolTip(str(CODEBOOKS.resolve()))
        btn_open_codebooks.clicked.connect(lambda: self._open_folder(CODEBOOKS))
        study_row.addWidget(btn_open_codebooks)
        btn_motif_lab = QPushButton(tr("Motif lab"))
        btn_motif_lab.setToolTip(
            tr("Examine les petits motifs répétés sur la sélection : "
            "gain net par ref, chevauchements, sélection gloutonne.")
        )
        btn_motif_lab.clicked.connect(self._open_motif_lab)
        study_row.addWidget(btn_motif_lab)
        self._experimental_widgets = (
            self.cb_send_codebook_study,
            self.cb_archive_solid_deep,
            self.cb_archive_solid_cas,
            btn_open_codebooks,
            btn_motif_lab,
        )
        for w in self._experimental_widgets:
            w.setVisible(self._experimental)
            if not self._experimental:
                w.setToolTip(EXPERIMENTAL_UI_TOOLTIP)
        bar.addLayout(study_row)
        bar.addStretch(1)
        root.addLayout(bar)

        headers = ["RANK", "Type", "Name", "File", "Size", "Codec", "State", "Info", ""]
        self.table = FileQueueTable(0, len(headers))
        self.table.rank_column = COL_MOVE
        self.table.row_reorder_requested.connect(self._on_table_row_reorder)
        self.table.setHorizontalHeader(QHeaderView(Qt.Horizontal, self.table))
        self.table.setHorizontalHeaderLabels([tr(h) for h in headers])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setCascadingSectionResizes(True)
        for col, width in (
            (COL_MOVE, 54),
            (COL_TYPE, 46),
            (COL_REMOVE, 34),
        ):
            hdr.setSectionResizeMode(col, hdr.ResizeMode.Fixed)
            self.table.setColumnWidth(col, width)
        hdr.setSectionResizeMode(COL_NAME, hdr.ResizeMode.Stretch)
        for col, width in (
            (COL_PATH, 108),
            (COL_SIZE, 64),
            (COL_CODEC, 72),
            (COL_STATE, 68),
            (COL_INFO, 72),
        ):
            hdr.setSectionResizeMode(col, hdr.ResizeMode.Interactive)
            self.table.setColumnWidth(col, width)
        self.table.files_dropped.connect(self._on_drop)
        self.table.cellDoubleClicked.connect(self._on_double_click)
        self.table.itemSelectionChanged.connect(self._on_select)

        # ancien inspecteur (liste du contenu, vignettes) : gardé hors écran, remplacé par UNPACK et l'aperçu
        self._legacy_host = QWidget()
        self._legacy_host.hide()
        inspector_layout = QVBoxLayout(self._legacy_host)
        inspector_layout.setContentsMargins(8, 4, 8, 4)
        inspector_layout.setSpacing(8)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(8)
        self.inspector_title = QLabel(tr("Contenu archive"))
        self.inspector_title.setObjectName("title")
        hdr_row.addWidget(self.inspector_title, stretch=1)
        self.btn_preview_proxies = QPushButton(tr("Preview"))
        self.btn_preview_proxies.setObjectName("archiveSecondary")
        self.btn_preview_proxies.setEnabled(False)
        self.btn_preview_proxies.setToolTip(
            tr("Décode les proxies manquants (aperçu 50 %, GPU si dispo). "
            "Les demandes s'ajoutent à la file pendant le warmup ou un job en cours.")
        )
        self.btn_preview_proxies.clicked.connect(self._preview_all_proxies)
        hdr_row.addWidget(self.btn_preview_proxies)
        self.inspector_count = QLabel("—")
        self.inspector_count.setObjectName("muted")
        hdr_row.addWidget(self.inspector_count)
        inspector_layout.addLayout(hdr_row)

        self.btn_run = QPushButton(tr("▶ Archive"))
        self.btn_run.setObjectName("archivePrimary")
        self.btn_run.setEnabled(False)
        self.btn_run.clicked.connect(self._run_primary)
        inspector_layout.addWidget(self.btn_run)

        select_row = QHBoxLayout()
        select_row.setSpacing(6)
        self.btn_select_all = QPushButton(tr("Select all"))
        self.btn_select_all.setObjectName("archiveSecondary")
        self.btn_select_all.setToolTip(
            tr("Cible toute la file archivable — sans surbrillance dans le tableau")
        )
        self.btn_select_all.clicked.connect(self._select_all_for_run)
        self.btn_select_page = QPushButton(tr("Select page"))
        self.btn_select_page.setObjectName("archiveSecondary")
        self.btn_select_page.setToolTip(
            tr("Cible la page courante — sans surbrillance dans le tableau")
        )
        self.btn_select_page.clicked.connect(self._select_page_for_run)
        for btn in (self.btn_select_all, self.btn_select_page):
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            select_row.addWidget(btn)
        inspector_layout.addLayout(select_row)

        self.btn_unzip = QPushButton(tr("▶ Unzip"))
        self.btn_unzip.setObjectName("archiveSecondary")
        self.btn_unzip.setEnabled(False)
        self.btn_unzip.clicked.connect(self._unzip_primary)
        inspector_layout.addWidget(self.btn_unzip)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)
        self.btn_abort = QPushButton(tr("Abort"))
        self.btn_abort.setObjectName("abortBtn")
        self.btn_abort.setEnabled(False)
        self.btn_abort.setToolTip(tr("Interrompt l'opération en cours"))
        self.btn_abort.clicked.connect(self._on_abort_clicked)
        ctrl_row.addWidget(self.btn_abort)
        self.btn_pause = QPushButton(tr("Pause"))
        self.btn_pause.setObjectName("jobCtrlBtn")
        self.btn_pause.setEnabled(False)
        self.btn_pause.setToolTip(tr("Pause / reprend le décodage preview entre deux fichiers"))
        self.btn_pause.clicked.connect(self._on_pause_clicked)
        ctrl_row.addWidget(self.btn_pause)
        inspector_layout.addLayout(ctrl_row)

        self.member_table = QTableWidget(0, 4)
        self.member_table.setObjectName("archiveMemberTable")
        self.member_table.setHorizontalHeaderLabels([tr("Fichier"), tr("Codec"), "★", tr("Prev")])
        self.member_table.verticalHeader().setVisible(False)
        self.member_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.member_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.member_table.setAlternatingRowColors(True)
        self.member_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        mhdr = self.member_table.horizontalHeader()
        mhdr.setStretchLastSection(False)
        mhdr.setSectionResizeMode(INS_COL_NAME, QHeaderView.ResizeMode.Stretch)
        mhdr.setSectionResizeMode(INS_COL_CODEC, QHeaderView.ResizeMode.Fixed)
        mhdr.setSectionResizeMode(INS_COL_STAR, QHeaderView.ResizeMode.Fixed)
        mhdr.setSectionResizeMode(INS_COL_PREV, QHeaderView.ResizeMode.Fixed)
        self.member_table.setColumnWidth(INS_COL_CODEC, 88)
        self.member_table.setColumnWidth(INS_COL_STAR, 44)
        self.member_table.setColumnWidth(INS_COL_PREV, 56)
        self.member_table.setIconSize(QSize(48, 48))
        self.member_table.cellClicked.connect(self._on_member_row_clicked)
        inspector_layout.addWidget(self.member_table, stretch=1)

        self.proxy_viewer = QLabel(tr("Sélectionnez un fichier ou lancez Preview pour tout l'archive"))
        self.proxy_viewer.setObjectName("previewThumb")
        self.proxy_viewer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.proxy_viewer.setMinimumHeight(100)
        self.proxy_viewer.setWordWrap(True)
        inspector_layout.addWidget(self.proxy_viewer, stretch=1)

        self._build_new_layout(root)

        self.sidebar_widget = QWidget()
        self.sidebar_widget.setObjectName("sidePanel")
        self.sidebar_widget.setFixedWidth(0)
        self.sidebar_widget.hide()

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(0)
        self._refresh_timer.timeout.connect(self.refresh)

        self.member_table.viewport().installEventFilter(self)
        self.proxy_viewer.installEventFilter(self)
        self._legacy_host.installEventFilter(self)
        self.table.viewport().installEventFilter(self)

        style = QApplication.style()
        self._icon_file = style.standardIcon(QStyle.SP_FileIcon)

    # ── nouvelle page : QUEUE + ARCHIVES | UNPACK + aperçu | colonne d'actions ─────────
    def _build_new_layout(self, root: QVBoxLayout) -> None:
        from PySide6.QtWidgets import QButtonGroup, QComboBox, QFormLayout, QGroupBox, QSplitter

        from pnakotus.gui.archive_blocks import ArchiveCenter, ArchivesBox

        split = QSplitter(Qt.Orientation.Vertical)
        queue_box = QGroupBox(tr("QUEUE — notices à archiver"))
        queue_box.setObjectName("archiveGroup")
        ql = QVBoxLayout(queue_box)
        ql.setContentsMargins(6, 8, 6, 6)
        ql.setSpacing(6)
        scope = QHBoxLayout()
        scope.setSpacing(6)
        lab = QLabel(tr("Envoyer :"))
        lab.setObjectName("muted")
        scope.addWidget(lab)
        self._scope_group = QButtonGroup(self)
        self._scope_group.setExclusive(True)
        self.btn_scope_all = QPushButton(tr("Tous"))
        self.btn_scope_page = QPushButton(tr("Page"))
        self.btn_scope_sel = QPushButton(tr("Sélection"))
        for i, (b, tip) in enumerate((
            (self.btn_scope_all, tr("Toute la file")),
            (self.btn_scope_page, tr("La page affichée de la file")),
            (self.btn_scope_sel, tr("Les lignes surlignées dans la file (clic, Ctrl+clic, Maj+clic)")),
        )):
            b.setCheckable(True)
            b.setObjectName("archiveSecondary")
            b.setToolTip(tip)
            self._scope_group.addButton(b, i)
            scope.addWidget(b)
        self.btn_scope_all.setChecked(True)
        self._scope_group.idClicked.connect(self._on_scope_clicked)
        scope.addStretch(1)
        self._queue_buttons_row = scope      # Clear list / Clear done / Refresh, prêtés par la fenêtre principale
        ql.addLayout(scope)
        self.table.setColumnHidden(COL_PATH, True)      # colonne étroite : le chemin est dans l'infobulle du nom
        ql.addWidget(self.table, stretch=1)
        split.addWidget(queue_box)

        self.archives_box = ArchivesBox()
        split.addWidget(self.archives_box)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        split.setSizes([360, 360])
        root.addWidget(split, stretch=1)

        self.center_host = ArchiveCenter()
        self.unpack = self.center_host.unpack
        self.archive_preview = self.center_host.preview
        self.archives_box.open_requested.connect(lambda paths: self.unpack.open_archives(paths))
        self.archives_box.unpack_requested.connect(lambda paths: self.unpack.unpack([(p, None) for p in paths]))
        self.archives_box.log.connect(self.log)
        self.unpack.log.connect(self.log)
        self.unpack.send_to_decode.connect(self.send_to_decode)
        self.unpack.unpacked.connect(self._update_action_buttons)
        self.unpack.contents_changed.connect(self._update_action_buttons)
        self.unpack.tree.itemSelectionChanged.connect(self._update_action_buttons)
        self.archives_box.tree.itemSelectionChanged.connect(self._update_action_buttons)
        from pnakotus.gui.selection_sync import exclusive_selection

        exclusive_selection(self.table, self.archives_box.tree, self.unpack.tree)
        self.archive_preview.log.connect(self.log)

        # colonne de droite, étroite comme sur les autres pages : actions, réglages, console
        self.inspector_host = QSplitter(Qt.Orientation.Vertical)
        self.inspector_host.setObjectName("archiveInspector")
        self.inspector_host.setMinimumWidth(260)
        actions = QWidget()
        al = QVBoxLayout(actions)
        al.setContentsMargins(2, 0, 4, 4)
        al.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_run.setText("ARCHIVE")
        self.btn_unzip.setText("UNPACK")
        self.btn_unzip.setObjectName("archivePrimary")
        self.btn_unzip.clicked.disconnect()
        self.btn_unzip.clicked.connect(lambda: self.unpack.unpack())
        for b in (self.btn_run, self.btn_unzip):
            b.setMinimumHeight(40)
            row.addWidget(b)
        al.addLayout(row)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.btn_abort)
        row.addWidget(self.btn_pause)
        al.addLayout(row)
        al.addSpacing(10)
        box = QGroupBox(tr("ARCHIVE — réglages"))
        box.setObjectName("archiveGroup")
        form = QFormLayout(box)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        self.combo_level = QComboBox()
        for label, lvl in ((tr("Standard (zstd 19)"), 19), (tr("Maximum (zstd 22, lent)"), 22), (tr("Rapide (zstd 3)"), 3)):
            self.combo_level.addItem(label, lvl)
        cur = int(load_config().get("archive_zstd_level", 19))
        self.combo_level.setCurrentIndex(max(0, self.combo_level.findData(cur)))
        self.combo_level.currentIndexChanged.connect(self._on_level_changed)
        self.combo_level.setToolTip(tr("Les notices sont déjà compressées : le niveau change peu la taille, surtout la durée"))
        form.addRow(tr("Compression"), self.combo_level)
        tip = QLabel(
            tr("Chaque notice est déjà compressée au maximum par son codec : l'archive sert surtout à tout ranger "
            "dans un seul fichier (pas de place perdue sur le disque), vérifié et dédupliqué. Les doublons ne sont "
            "stockés qu'une fois ; les sons TRACE-A sont recodés quand ça fait gagner de la place. Tout se relit "
            "à l'octet près. Le contenu se lit sans décompresser ; UNPACK écrit dans archived/extracted/.")
        )
        tip.setObjectName("muted")
        tip.setWordWrap(True)
        form.addRow(tip)
        al.addWidget(box)
        al.addStretch(1)
        self._console_slot = QWidget()
        self._console_slot.setMinimumHeight(88)
        self.inspector_host.addWidget(actions)
        self.inspector_host.addWidget(self._console_slot)
        self.inspector_host.setStretchFactor(0, 4)
        self.inspector_host.setStretchFactor(1, 1)

    def mount_queue_buttons(self, buttons: list) -> None:
        for b in buttons:
            self._queue_buttons_row.addWidget(b)

    def mount_console(self, console_wrap: QWidget) -> None:
        console_wrap.setParent(None)
        lay = self._console_slot.layout()
        if lay is None:
            lay = QVBoxLayout(self._console_slot)
            lay.setContentsMargins(0, 4, 0, 0)
            lay.setSpacing(0)
        lay.addWidget(console_wrap)
        total = max(200, self.inspector_host.height())
        self.inspector_host.setSizes([max(320, total - 160), 160])

    def _on_level_changed(self) -> None:
        cfg = load_config()
        cfg["archive_zstd_level"] = int(self.combo_level.currentData())
        save_config(cfg)

    def _on_scope_clicked(self, i: int) -> None:
        self._scope_explicit = i in (0, 1)
        if i == 0:
            self._apply_run_scope(None)
        elif i == 1:
            self._apply_run_scope("page")
        else:
            self._update_action_buttons()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        sel = self.archives_box.selected()
        self.archives_box.refresh(select=sel[0] if sel else None)

    def on_archive_done(self, archive_file: str | None) -> None:
        """Après un archivage : l'archive en tête d'ARCHIVES, ouverte dans UNPACK."""
        self.archives_box.refresh(select=Path(archive_file) if archive_file else None)

    def pagination_state(self) -> tuple[int, int, int, int]:
        total_pages = max(1, self._page_count(self._total_display_rows))
        return self._page, total_pages, self._total_display_rows, self._page_size

    def set_page(self, page: int) -> None:
        total_pages = self._page_count(self._total_display_rows)
        page = max(0, min(page, total_pages - 1))
        if page != self._page:
            if self._run_scope == "page":
                self._run_scope = None
            self._page = page
            self.refresh()

    def _row_file_id(self, row: int) -> int | None:
        w = self.table.cellWidget(row, COL_MOVE)
        if w is not None:
            fid = w.property("file_id")
            if fid is not None:
                return int(fid)
        item = self.table.item(row, COL_PATH)
        if item is not None:
            fid = item.data(Qt.UserRole)
            if fid is not None:
                return int(fid)
        return None

    def _all_queue_file_ids(self) -> list[int]:
        return [
            int(f["id"])
            for f in self._cached_files_list()
            if f.get("entry_kind") != ENTRY_FOLDER and f.get("id") is not None
        ]

    def _current_page_file_ids(self) -> list[int]:
        ids: list[int] = []
        files_by_id = self._files_by_id()
        for row in range(self.table.rowCount()):
            fid = self._row_file_id(row)
            if fid is None:
                continue
            f = files_by_id.get(fid)
            if f and f.get("entry_kind") != ENTRY_FOLDER:
                ids.append(fid)
        return ids

    def _is_packable_row(self, f: dict, files_by_id: dict[int, dict]) -> bool:
        from pnakotus.archive_extract import is_unarchive_target

        if f.get("entry_kind") == ENTRY_FOLDER:
            return False
        if is_unarchive_target(f) or self._is_archive_row(f):
            return False
        parent_id = f.get("parent_id")
        if parent_id is not None:
            parent = files_by_id.get(int(parent_id))
            if parent and parent.get("batch_kind") == "archive":
                return False
        return True

    def _filter_packable_ids(self, file_ids: list[int]) -> list[int]:
        files_by_id = self._files_by_id()
        return [
            int(fid)
            for fid in file_ids
            if (row := files_by_id.get(fid)) and self._is_packable_row(row, files_by_id)
        ]

    def _is_unzip_target_id(self, fid: int, files_by_id: dict[int, dict]) -> bool:
        from pnakotus.archive_extract import is_unarchive_target

        row = files_by_id.get(fid)
        return bool(row and is_unarchive_target(row))

    def _filter_unzip_ids(self, file_ids: list[int]) -> list[int]:
        files_by_id = self._files_by_id()
        return [int(fid) for fid in file_ids if self._is_unzip_target_id(int(fid), files_by_id)]

    def _resolve_archive_targets(self) -> tuple[list[int], str]:
        highlighted = self._get_highlighted_file_ids()
        if highlighted:
            return self._filter_packable_ids(highlighted), "selected"
        if self._run_scope == "page":
            return self._filter_packable_ids(self._current_page_file_ids()), "selected"
        return self._filter_packable_ids(self._all_queue_file_ids()), "lot"

    def _resolve_unzip_targets(self) -> tuple[list[int], str]:
        from pnakotus.archive_extract import is_unarchive_target

        files_by_id = self._files_by_id()
        if self._inspector_source_id is not None and self._inspector_archive_path is not None:
            row = files_by_id.get(self._inspector_source_id)
            if row and (is_unarchive_target(row) or self._is_archive_row(row)):
                return [int(self._inspector_source_id)], "selected"

        highlighted = self._get_highlighted_file_ids()
        if highlighted:
            ids = self._filter_unzip_ids(highlighted)
            if ids:
                return ids, "selected"
        if self._run_scope == "page":
            ids = self._filter_unzip_ids(self._current_page_file_ids())
            if ids:
                return ids, "selected"
        return self._filter_unzip_ids(self._all_queue_file_ids()), "lot"

    def _sync_archive_button_labels(self) -> None:
        archive_ids, archive_kind = self._resolve_archive_targets()
        unzip_ids, unzip_kind = self._resolve_unzip_targets()
        self.btn_run.setText(tr('ARCHIVE ({0})').format(len(archive_ids)) if archive_ids else "ARCHIVE")
        if hasattr(self, "unpack"):
            return
        if unzip_kind == "selected" and unzip_ids:
            self.btn_unzip.setText(tr('▶ Unzip selection ({0})').format(len(unzip_ids)))
        elif unzip_ids:
            self.btn_unzip.setText(tr('▶ Unzip queue ({0})').format(len(unzip_ids)))
        else:
            self.btn_unzip.setText(tr("▶ Unzip"))

    def _apply_run_scope(self, scope: str | None) -> None:
        self._setting_run_scope = True
        try:
            self._run_scope = scope
            if self.table.selectionModel().hasSelection():
                self.table.clearSelection()
        finally:
            self._setting_run_scope = False
        self._update_action_buttons()

    def clear_run_selection(self) -> None:
        self._apply_run_scope(None)

    def _select_all_for_run(self) -> None:
        self._apply_run_scope(None)

    def _select_page_for_run(self) -> None:
        self._apply_run_scope("page")

    def _run_target_file_ids(self) -> list[int]:
        highlighted = self._get_highlighted_file_ids()
        if highlighted:
            return highlighted
        if self._run_scope == "page":
            return self._current_page_file_ids()
        return self._all_queue_file_ids()

    def _send_target_file_ids(self) -> list[int]:
        return self._run_target_file_ids()

    def _decode_send_paths_for_scope(self, *, verify_disk: bool = True) -> list[str]:
        return self._notice_paths_for_file_ids(
            self._run_target_file_ids(),
            verify_disk=verify_disk,
        )

    def _paper_send_paths_for_scope(self, *, verify_disk: bool = True) -> list[str]:
        return self._notice_paths_for_file_ids(
            self._run_target_file_ids(),
            verify_disk=verify_disk,
        )

    def _send_target_count(self) -> int:
        scope = self._run_target_file_ids()
        files_by_id = self._files_by_id()
        return sum(
            1
            for fid in scope
            if files_by_id.get(fid, {}).get("entry_kind") != ENTRY_FOLDER
        )

    def _rebuild_send_menu(self) -> None:
        self._send_menu.clear()
        for key, label in (
            ("paper", tr("Send to Paper Data")),
            ("decode", tr("Send to decode")),
        ):
            if key == "paper":
                n = len(self._paper_send_paths_for_scope(verify_disk=False))
            else:
                n = len(self._decode_send_paths_for_scope(verify_disk=False))
            if self._busy or n <= 0:
                continue
            act = self._send_menu.addAction(f"{label} ({n})")
            act.triggered.connect(
                lambda _checked=False, a=key: self._trigger_send_action(a),
            )

    def _trigger_send_action(self, action: str) -> None:
        if action == "paper":
            paths = self._paper_send_paths_for_scope()
            if not paths:
                self.log.emit("warn", tr("Aucun fichier ciblé à envoyer vers PAPER DATA"))
                return
            self.send_to_paper.emit(paths)
            return
        if action == "decode":
            paths = self._decode_send_paths_for_scope()
            if not paths:
                self.log.emit("warn", tr("Aucune notice ciblée à envoyer vers DECODE"))
                return
            self.send_to_decode.emit(paths)
            return

    def _sync_send_combo_labels(self) -> None:
        pass

    def _page_count(self, total_rows: int) -> int:
        if total_rows <= 0:
            return 1
        return (total_rows + self._page_size - 1) // self._page_size

    def _emit_pagination(self) -> None:
        page, total_pages, total_rows, page_size = self.pagination_state()
        self.pagination_changed.emit(page, total_pages, total_rows, page_size)

    def _cached_files_list(self, *, force: bool = False) -> list[dict]:
        if force or self._files_cache is None:
            self._files_cache = list_files(self.queue_mode)
        return self._files_cache

    def _invalidate_files_cache(self) -> None:
        self._files_cache = None

    def _files_by_id(self, files: list[dict] | None = None) -> dict[int, dict]:
        pool = files if files is not None else self._cached_files_list()
        return {int(f["id"]): f for f in pool if f.get("id") is not None}

    def refresh_if_changed(self) -> None:
        snap = tuple(
            (
                f.get("id"),
                f.get("state"),
                f.get("prog"),
                f.get("checked"),
                f.get("notice"),
            )
            for f in list_files(self.queue_mode)
        )
        if snap != self._queue_snapshot:
            self.refresh()

    def refresh(self) -> None:
        reconcile_stale_done(self.queue_mode)
        self._building = True
        self._invalidate_files_cache()
        all_files = self._cached_files_list(force=True)
        visible = display_rows(all_files)
        self._total_display_rows = len(visible)
        total_pages = self._page_count(self._total_display_rows)
        if self._page >= total_pages:
            self._page = max(0, total_pages - 1)
        page_start = self._page * self._page_size
        page_rows = visible[page_start : page_start + self._page_size]

        self.table.setRowCount(0)
        self.table.setRowCount(len(page_rows))

        for row, f in enumerate(page_rows):
            fid = f.get("id")
            tc = TYPE_COLORS.get(f.get("type", "?"), "#888")

            rank_w = RankCellWidget(int(fid), page_start + row + 1, self._on_move_queue)
            self.table.setCellWidget(row, COL_MOVE, rank_w)

            type_w = IndentedTypeCell(f.get("type", "?"), tc, indent_px=0)
            self.table.setCellWidget(row, COL_TYPE, type_w)

            name_w = IndentedNameCell(self._icon_file, f.get("name", ""), indent_px=0)
            name_w.setToolTip(str(f.get("full_path") or f.get("name", "")))
            self.table.setCellWidget(row, COL_NAME, name_w)

            path_item = QTableWidgetItem(f.get("path", ""))
            path_item.setData(Qt.UserRole, fid)
            self.table.setItem(row, COL_PATH, path_item)
            self.table.setItem(row, COL_SIZE, QTableWidgetItem(f.get("size", "")))
            self.table.setItem(row, COL_CODEC, QTableWidgetItem(f.get("codec", "")))

            state = f.get("state", "queue")
            st = QTableWidgetItem(state)
            st.setForeground(QColor(STATE_COLORS.get(state, "#888")))
            if f.get("error"):
                st.setToolTip(str(f["error"]))
            self.table.setItem(row, COL_STATE, st)

            if f.get("state") == "reject":
                info = f.get("error") or "NON"
            elif f.get("ratio"):
                info = f"{f['ratio']}%"
            else:
                info = f.get("notice") or "—"
            info_item = QTableWidgetItem(str(info))
            if f.get("state") == "reject":
                info_item.setForeground(QColor("#E24B4A"))
            self.table.setItem(row, COL_INFO, info_item)

            btn = QPushButton("×")
            btn.setObjectName("removeBtn")
            btn.setProperty("file_id", fid)
            btn.clicked.connect(self._on_remove_btn)
            self.table.setCellWidget(row, COL_REMOVE, btn)

        self._building = False
        self._queue_snapshot = tuple(
            (
                f.get("id"),
                f.get("state"),
                f.get("prog"),
                f.get("checked"),
                f.get("notice"),
            )
            for f in all_files
        )
        self._emit_pagination()
        self._update_action_buttons()
        self._update_corpus_scale_label()
        self._apply_pending_focus()
        if self._selected_id is not None and self._selected_id in self._files_by_id(all_files):
            f = self._files_by_id(all_files).get(self._selected_id)
            if f:
                self._populate_inspector(f)

    def _preview_worker_running(self) -> bool:
        return self._preview_worker is not None and self._preview_worker.isRunning()

    def _clear_queued_preview_cells(self) -> None:
        for row in set(self._preview_queue_rows) | set(self._preview_trace_i_rows):
            if row in self._proxy_pixmaps:
                continue
            item = self.member_table.item(row, INS_COL_PREV)
            if item is None or item.text() == "queue":
                self._set_prev_cell(row, state="none")

    def _invalidate_preview_session(self) -> int:
        self._preview_token += 1
        self._preview_active = False
        return self._preview_token

    def _preview_session_valid(self, token: int) -> bool:
        return token == self._preview_token and self._preview_active

    def _on_abort_clicked(self) -> None:
        if self._preview_active or self._preview_worker_running():
            self.log.emit("warn", tr("Preview annulé"))
            self._preview_paused = False
            self.set_job_paused(False)
            self._clear_queued_preview_cells()
            self._stop_preview_worker()
            self._preview_trace_i_rows = set()
            self._preview_queue_rows = set()
            self.btn_preview_proxies.setText(tr("Preview"))
            self.btn_preview_proxies.setEnabled(bool(self._inspector_entries))
            self.btn_abort.setEnabled(self._busy)
            if hasattr(self, "btn_pause"):
                self.btn_pause.setEnabled(self._busy)
            self.preview_finished.emit()
            self._show_last_preview_in_viewer()
            return
        self.abort_requested.emit()

    def _on_pause_clicked(self) -> None:
        if self._preview_active or self._preview_worker_running():
            self._preview_paused = not self._preview_paused
            self.set_job_paused(self._preview_paused)
            if self._preview_paused:
                self.log.emit("info", tr("Preview en pause"))
                self.proxy_viewer.setText(tr("Preview en pause — Resume pour continuer"))
            else:
                self.log.emit("info", tr("Preview repris"))
                if self._last_preview_row is not None:
                    self._show_last_preview_in_viewer()
                else:
                    self.proxy_viewer.setText(tr("Preview repris…"))
            return
        self.pause_requested.emit()

    def set_job_paused(self, paused: bool) -> None:
        self._job_paused = paused
        if hasattr(self, "btn_pause"):
            self.btn_pause.setText(tr("Resume") if paused else tr("Pause"))

    def focus_folder_id(self, folder_id: int) -> bool:
        """Affiche la page du lot archive et le sélectionne."""
        all_files = self._cached_files_list() if self._files_cache else list_files(self.queue_mode)
        visible = display_rows(all_files)
        display_idx = next(
            (i for i, f in enumerate(visible) if f.get("id") == folder_id),
            None,
        )
        if display_idx is None:
            return False
        self._pending_focus_id = int(folder_id)
        target_page = display_idx // self._page_size
        if target_page != self._page:
            self._page = target_page
            self.refresh()
        else:
            self._restore_selection([int(folder_id)])
            row = self._files_by_id().get(int(folder_id))
            if row:
                self._selected_id = int(folder_id)
                self._populate_inspector(row)
        return True

    def _apply_pending_focus(self) -> None:
        fid = self._pending_focus_id
        if fid is None:
            return
        visible = display_rows(self._cached_files_list())
        on_page = any(
            f.get("id") == fid
            for f in visible[self._page * self._page_size : (self._page + 1) * self._page_size]
        )
        if not on_page:
            return
        self._restore_selection([int(fid)])
        row = self._files_by_id().get(int(fid))
        if row:
            self._selected_id = int(fid)
            self._populate_inspector(row)
        self._pending_focus_id = None

    def _restore_selection(self, file_ids: list[int]) -> None:
        id_set = {int(i) for i in file_ids}
        self.table.blockSignals(True)
        self.table.clearSelection()
        sm = self.table.selectionModel()
        for row in range(self.table.rowCount()):
            fid = self._row_file_id(row)
            if fid is not None and fid in id_set:
                idx = self.table.model().index(row, COL_MOVE)
                sm.select(idx, QItemSelectionModel.Select | QItemSelectionModel.Rows)
        self.table.blockSignals(False)

    def _is_archive_row(self, f: dict) -> bool:
        if f.get("batch_kind") == "archive":
            return True
        if f.get("entry_kind") == ENTRY_FOLDER and str(f.get("full_path", "")).lower().endswith(
            (".tar.zst", ".pnakz")
        ):
            return True
        fp = f.get("full_path") or f.get("output_dir") or ""
        return bool(fp) and is_archive_container(Path(str(fp)))

    def _stop_manifest_worker(self) -> None:
        worker = self._manifest_worker
        if worker is not None and worker.isRunning():
            worker.wait(2000)
        self._manifest_worker = None

    def _reset_inspector(self) -> None:
        self._manifest_load_token += 1
        self._stop_manifest_worker()
        self._inspector_archive_path = None
        self._inspector_source_id = None
        self._inspector_entries = []
        self._proxy_pixmaps = {}
        self._preview_trace_i_rows = set()
        self._preview_queue_rows = set()
        self._preview_total = 0
        self._member_selected_row = None
        self._stop_preview_worker()
        self.preview_finished.emit()
        self.inspector_title.setText(tr("Contenu archive"))
        self.inspector_count.setText("—")
        self.btn_preview_proxies.setEnabled(False)
        self.member_table.setRowCount(0)
        self.proxy_viewer.setPixmap(QPixmap())
        self.proxy_viewer.setText(tr("Sélectionnez un fichier ou lancez Preview pour tout l'archive"))
        self._update_action_buttons()

    def _stop_preview_worker(self, *, wait: bool = True) -> None:
        self._clear_queued_preview_cells()
        self._invalidate_preview_session()
        self._preview_queue_rows = set()
        self._preview_trace_i_rows = set()
        worker = self._preview_worker
        self._preview_worker = None
        if worker is None:
            return
        if worker.isRunning():
            if hasattr(worker, "kill_subprocess"):
                worker.kill_subprocess()
            worker.requestInterruption()
            if wait:
                for _ in range(20):
                    if not worker.isRunning():
                        break
                    QApplication.processEvents()
                    worker.wait(100)

    def _populate_inspector(self, f: dict | None) -> None:
        if not f or not self._is_archive_row(f):
            return
        path = Path(str(f.get("full_path") or f.get("output_dir") or ""))
        fid = f.get("id")
        if fid is not None:
            self._inspector_source_id = int(fid)
        if not path.is_file():
            self.inspector_title.setText(f.get("name") or "Archive")
            self.inspector_count.setText(tr("fichier introuvable"))
            return
        if self._inspector_archive_path == path:
            self.inspector_title.setText(path.name)
            self._update_action_buttons()
            return
        self._reset_inspector()
        self._inspector_archive_path = path
        if fid is not None:
            self._inspector_source_id = int(fid)
        self.inspector_title.setText(path.name)
        self.inspector_count.setText(tr("chargement…"))
        self.member_table.setRowCount(1)
        loading = QTableWidgetItem(tr("Lecture du manifeste…"))
        loading.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.member_table.setItem(0, INS_COL_NAME, loading)
        self.btn_preview_proxies.setEnabled(False)
        self.btn_preview_proxies.setText(tr("chargement…"))
        self._update_action_buttons()
        self.log.emit("info", tr('Archive — ouverture {0}').format(path.name))
        self._start_manifest_load(path)

    def _start_manifest_load(self, path: Path) -> None:
        self._manifest_load_token += 1
        token = self._manifest_load_token
        self._stop_manifest_worker()
        worker = ArchiveManifestWorker(path, self)
        worker.loaded.connect(
            lambda entries: self._on_manifest_loaded(token, entries),
            Qt.ConnectionType.QueuedConnection,
        )
        worker.failed.connect(
            lambda msg: self._on_manifest_failed(token, msg),
            Qt.ConnectionType.QueuedConnection,
        )
        worker.log.connect(self.log.emit, Qt.ConnectionType.QueuedConnection)
        self._manifest_worker = worker
        worker.start()

    def _on_manifest_loaded(self, token: int, entries: list) -> None:
        if token != self._manifest_load_token:
            return
        self._manifest_worker = None
        self._inspector_entries = list(entries)
        n = len(entries)
        self.inspector_count.setText(tr('{0} fichier{1}').format(n, 's' if n != 1 else ''))
        has_trace_i = any(self._entry_is_trace_i_row(e) for e in entries)
        self.btn_preview_proxies.setText(tr("Preview"))
        self.btn_preview_proxies.setEnabled(n > 0 and has_trace_i)
        self._fill_member_table(entries)
        self._update_action_buttons()
        self._try_start_preview_worker()

    def _on_manifest_failed(self, token: int, message: str) -> None:
        if token != self._manifest_load_token:
            return
        self._manifest_worker = None
        self._inspector_entries = []
        self.inspector_count.setText(tr("erreur manifeste"))
        self.member_table.setRowCount(1)
        err = QTableWidgetItem(tr('Manifeste illisible : {0}').format(message))
        err.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.member_table.setItem(0, INS_COL_NAME, err)
        self.btn_preview_proxies.setEnabled(False)
        self.btn_preview_proxies.setText(tr("Preview"))
        self.log.emit("warn", tr('Archive — manifeste : {0}').format(message))
        self._update_action_buttons()

    def _pending_preview_rows(self) -> set[int]:
        return {r for r in self._preview_queue_rows if r not in self._proxy_pixmaps}

    def _preview_start_blocked_reason(self) -> str | None:
        from pnakotus.backend_readiness import is_warmup_finished, warmup_wait_message

        if not is_warmup_finished():
            return warmup_wait_message()
        if self._manifest_worker is not None and self._manifest_worker.isRunning():
            return tr("chargement manifeste en cours")
        if self._busy:
            return tr("job encode/decode en cours")
        return None

    def on_backend_warmup_finished(self) -> None:
        if self._pending_preview_rows():
            self.log.emit("info", tr("Preview — backend prêt, démarrage de la file"))
        self._try_start_preview_worker()

    def _try_start_preview_worker(self) -> None:
        if self._preview_worker_running():
            return
        pending = self._pending_preview_rows()
        if not pending:
            return
        if self._preview_start_blocked_reason():
            return
        if self._inspector_archive_path is None or not self._inspector_entries:
            return

        session = self._preview_token
        if not self._preview_active:
            self._preview_active = True
            self._preview_paused = False
            self.set_job_paused(False)
            self.btn_abort.setEnabled(True)
            if hasattr(self, "btn_pause"):
                self.btn_pause.setEnabled(True)
        self.log.emit("info", tr('Preview — {0} proxy(s) à décoder').format(len(pending)))
        self._sync_preview_progress_ui()
        self._launch_preview_worker(self._sorted_preview_rows(pending), session)

    def _sorted_preview_rows(self, rows: set[int]) -> set[int]:
        """Conserve l'ordre du tableau inspecteur."""
        order = [r for r in range(len(self._inspector_entries)) if r in rows]
        return set(order)

    def _ordered_missing_preview_rows(self) -> list[int]:
        rows: list[int] = []
        for i, entry in enumerate(self._inspector_entries):
            if self._entry_is_trace_i_row(entry) and i not in self._proxy_pixmaps:
                rows.append(i)
        return rows

    def _preview_row_labels(self) -> dict[int, str]:
        labels: dict[int, str] = {}
        for i, entry in enumerate(self._inspector_entries):
            labels[i] = str(
                entry.get("source_name") or entry.get("staged_name") or f"#{i + 1}"
            )
        return labels

    def _gallery_preview_rows(self) -> list[int]:
        return [
            i
            for i, entry in enumerate(self._inspector_entries)
            if self._entry_is_trace_i_row(entry) and i in self._proxy_pixmaps
        ]

    def _open_preview_overlay(self, start_row: int | None = None) -> None:
        rows = self._gallery_preview_rows()
        if not rows:
            return
        row = start_row if start_row in self._proxy_pixmaps else (self._last_preview_row or rows[0])
        if row not in self._proxy_pixmaps:
            row = rows[0]
        host = self.window()
        if self._preview_overlay is None:
            self._preview_overlay = ProxyPreviewOverlay(host)
            self._preview_overlay.closed.connect(self._on_preview_overlay_closed)
            self._preview_overlay.row_changed.connect(self._on_overlay_row_changed)
        self._preview_overlay.open_gallery(
            rows,
            self._proxy_pixmaps,
            self._preview_row_labels(),
            start_row=row,
        )

    def _on_overlay_row_changed(self, row: int) -> None:
        if row in self._proxy_pixmaps:
            self._show_proxy_pixmap(self._proxy_pixmaps[row], row=row)

    def _on_preview_overlay_closed(self) -> None:
        row = None
        if self._preview_overlay is not None:
            row = self._preview_overlay.current_row()
        if row is None:
            row = self._viewer_display_row
        if row is not None and row in self._proxy_pixmaps:
            self._show_proxy_pixmap(self._proxy_pixmaps[row], row=row)
        elif self._last_preview_row is not None:
            self._show_last_preview_in_viewer()

    def _entry_is_trace_i_row(self, entry: dict) -> bool:
        return _entry_is_trace_i_entry(entry)

    def _apply_viewer_pixmap(self) -> None:
        pix = self._viewer_source_pixmap
        if pix is None or pix.isNull():
            return
        w = max(80, self.proxy_viewer.width() - 16)
        h = max(80, self.proxy_viewer.height() - 16)
        scaled = pix.scaled(
            w,
            h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.proxy_viewer.setText("")
        self.proxy_viewer.setPixmap(scaled)

    def _show_proxy_pixmap(self, pixmap: QPixmap, *, row: int | None = None) -> None:
        if row is not None:
            self._viewer_display_row = int(row)
            self._last_preview_row = int(row)
        self._viewer_source_pixmap = pixmap
        self._apply_viewer_pixmap()
        self.proxy_viewer.setCursor(Qt.CursorShape.PointingHandCursor)
        self.proxy_viewer.setToolTip(tr("Cliquer pour agrandir — flèches pour naviguer"))

    def _show_media_type_preview(self, entry: dict, row: int) -> None:
        kind = _entry_media_kind(entry)
        self._viewer_display_row = int(row)
        self._viewer_source_pixmap = None
        name = _entry_file_name(entry)
        style = QApplication.style()
        icon = _entry_type_icon_pixmap(entry, style, 96)
        self.proxy_viewer.setPixmap(icon)
        self.proxy_viewer.setText("")
        self.proxy_viewer.setCursor(Qt.CursorShape.ArrowCursor)
        self.proxy_viewer.setToolTip(f"{_media_kind_label(kind)} — {name}")

    def _set_prev_cell(
        self,
        row: int,
        *,
        pixmap: QPixmap | None = None,
        state: str = "none",
    ) -> None:
        """Prev : miniature si dispo, sinon « queue » (en attente) ou « none »."""
        item = self.member_table.item(row, INS_COL_PREV)
        if item is None:
            item = QTableWidgetItem()
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.member_table.setItem(row, INS_COL_PREV, item)
        if pixmap is not None and not pixmap.isNull():
            thumb = pixmap.scaled(
                48,
                48,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            item.setData(Qt.ItemDataRole.DecorationRole, thumb)
            item.setText("")
            item.setForeground(QColor())
            self.member_table.setRowHeight(row, 52)
            return
        item.setData(Qt.ItemDataRole.DecorationRole, None)
        item.setText(state)
        self.member_table.setRowHeight(row, 28)
        if state == "queue":
            item.setForeground(QColor("#C87840"))
        else:
            item.setForeground(QColor("#888"))

    def _fill_member_table(self, entries: list[dict]) -> None:
        self.member_table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            name = str(entry.get("source_name") or entry.get("staged_name") or f"#{entry.get('index')}")
            self.member_table.setRowHeight(row, 28)
            name_item = QTableWidgetItem(name)
            name_item.setToolTip(name)
            self.member_table.setItem(row, INS_COL_NAME, name_item)
            codec_item = QTableWidgetItem(_entry_codec(entry))
            self.member_table.setItem(row, INS_COL_CODEC, codec_item)
            star_item = QTableWidgetItem(_stars_text(entry.get("star_rating")))
            star_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.member_table.setItem(row, INS_COL_STAR, star_item)
            if self._entry_is_trace_i_row(entry):
                if row in self._proxy_pixmaps:
                    self._set_prev_cell(row, pixmap=self._proxy_pixmaps[row])
                elif row in self._preview_trace_i_rows:
                    self._set_prev_cell(row, state="queue")
                else:
                    self._set_prev_cell(row, state="none")
            else:
                style = QApplication.style()
                self._set_prev_cell(row, pixmap=_entry_type_icon_pixmap(entry, style, 40))

    def _preview_all_proxies(self) -> None:
        only_rows: set[int] | None = None
        if self._member_selected_row is not None:
            only_rows = {self._member_selected_row}
        self._load_proxy_previews(only_rows=only_rows)

    def _preview_queue_counts(self) -> tuple[int, int]:
        total = len(self._preview_queue_rows)
        done = sum(1 for r in self._preview_queue_rows if r in self._proxy_pixmaps)
        return done, total

    def _sync_preview_progress_ui(self) -> None:
        done, total = self._preview_queue_counts()
        self._preview_total = total
        if total:
            self.preview_progress.emit(done, total)
        if self._preview_active or self._preview_worker_running():
            self.btn_preview_proxies.setText(tr('Preview… {0}/{1}').format(done, total))

    def _show_last_preview_in_viewer(self) -> None:
        row = self._viewer_display_row if self._viewer_display_row is not None else self._last_preview_row
        if row is not None:
            pix = self._proxy_pixmaps.get(row)
            if isinstance(pix, QPixmap) and not pix.isNull():
                self._show_proxy_pixmap(pix, row=row)
                return
        n = len(self._proxy_pixmaps)
        if n:
            self.proxy_viewer.setPixmap(QPixmap())
            self.proxy_viewer.setText(
                tr('{0} miniature(s) — sélectionnez une ligne ou Preview pour en ajouter').format(n)
            )
        else:
            self.proxy_viewer.setPixmap(QPixmap())
            self.proxy_viewer.setText(tr("Sélectionnez un fichier ou lancez Preview"))

    def _launch_preview_worker(self, target_rows: set[int], session: int) -> None:
        self._preview_worker = ArchiveProxyPreviewWorker(
            self._inspector_archive_path,
            self._inspector_entries,
            self,
            only_rows=set(target_rows),
            is_paused=lambda: self._preview_paused,
        )
        worker = self._preview_worker

        def _guard(fn):
            def wrapped(*args):
                if not self._preview_session_valid(session):
                    return
                fn(*args)
            return wrapped

        worker.thumb_ready.connect(
            _guard(self._on_proxy_thumb_ready), Qt.ConnectionType.QueuedConnection,
        )
        worker.thumb_failed.connect(
            _guard(self._on_proxy_thumb_failed), Qt.ConnectionType.QueuedConnection,
        )
        worker.progress.connect(
            _guard(self._on_proxy_progress), Qt.ConnectionType.QueuedConnection,
        )
        worker.started.connect(
            _guard(self._on_preview_batch_started), Qt.ConnectionType.QueuedConnection,
        )
        worker.log.connect(self.log.emit, Qt.ConnectionType.QueuedConnection)
        worker.finished_all.connect(
            _guard(self._on_proxy_preview_batch_done), Qt.ConnectionType.QueuedConnection,
        )
        worker.failed.connect(
            _guard(self._on_proxy_preview_failed), Qt.ConnectionType.QueuedConnection,
        )
        worker.start()

    def _load_proxy_previews(self, *, only_rows: set[int] | None = None) -> None:
        if self._inspector_archive_path is None or not self._inspector_entries:
            return

        trace_i_rows = {
            i for i, e in enumerate(self._inspector_entries) if self._entry_is_trace_i_row(e)
        }
        if only_rows is not None:
            target_rows = {r for r in only_rows if r in trace_i_rows}
        else:
            target_rows = set(self._ordered_missing_preview_rows())
        target_rows = {r for r in target_rows if r not in self._proxy_pixmaps}
        if not target_rows:
            if (
                only_rows is not None
                and len(only_rows) == 1
                and (row := next(iter(only_rows))) in self._proxy_pixmaps
            ):
                pix = self._proxy_pixmaps[row]
                if isinstance(pix, QPixmap):
                    self._show_proxy_pixmap(pix, row=row)
            else:
                self.log.emit("info", tr("Preview — déjà en cache"))
            return

        self._preview_queue_rows |= target_rows
        self._preview_trace_i_rows |= target_rows
        self._fill_member_table(self._inspector_entries)
        for row in target_rows:
            self._set_prev_cell(row, state="queue")

        if self._preview_worker_running():
            self.log.emit("info", tr('Preview — {0} fichier(s) ajouté(s) à la file').format(len(target_rows)))
            self._sync_preview_progress_ui()
            return

        blocked = self._preview_start_blocked_reason()
        if blocked:
            self.log.emit("info", tr('Preview — {0} en file ({1})').format(len(target_rows), blocked))
            self.proxy_viewer.setText(tr('Preview en file — {0}').format(blocked))
            self._sync_preview_progress_ui()
            return

        self._try_start_preview_worker()

    def _on_preview_batch_started(self, batch_total: int) -> None:
        done, total = self._preview_queue_counts()
        self.preview_progress.emit(done, max(total, batch_total))

    def _on_proxy_progress(self, current: int, total: int, name: str) -> None:
        label = name if len(name) <= 40 else f"…{name[-36:]}"
        if name == "(chargement modèle)":
            self.log.emit("info", tr("Preview — chargement modèle CompressAI…"))
        elif name != "(sous-processus)":
            self.log.emit("info", tr('Preview — proxy {0}/{1} : {2}').format(current, total, label))
        done, qtotal = self._preview_queue_counts()
        self.btn_preview_proxies.setText(tr('Preview… {0}/{1}').format(max(done, current), max(qtotal, total)))
        self.preview_progress.emit(max(done, current - 1), max(qtotal, total))

    def _qimage_to_pixmap(self, image) -> QPixmap | None:
        if isinstance(image, QPixmap):
            return image.copy() if not image.isNull() else None
        if isinstance(image, QImage):
            copied = image.copy()
            return QPixmap.fromImage(copied) if not copied.isNull() else None
        return None

    def _png_bytes_to_pixmap(self, payload: bytes | bytearray) -> QPixmap | None:
        if not payload:
            return None
        pixmap = QPixmap()
        if not pixmap.loadFromData(bytes(payload), "PNG"):
            return None
        return pixmap.copy()

    def _on_proxy_thumb_ready(self, row: int, payload) -> None:
        if isinstance(payload, (bytes, bytearray)):
            pixmap = self._png_bytes_to_pixmap(payload)
        else:
            pixmap = self._qimage_to_pixmap(payload)
        if pixmap is None or pixmap.isNull():
            self.log.emit("warn", tr('Preview — miniature illisible (ligne {0})').format(row + 1))
            self._set_prev_cell(int(row), state="none")
            self._preview_queue_rows.discard(int(row))
            return
        self._proxy_pixmaps[int(row)] = pixmap
        self._last_preview_row = int(row)
        self._set_prev_cell(int(row), pixmap=pixmap)
        self._show_proxy_pixmap(pixmap, row=int(row))
        self._sync_preview_progress_ui()

    def _on_proxy_thumb_failed(self, row: int, name: str) -> None:
        self._set_prev_cell(int(row), state="none")
        self._preview_queue_rows.discard(int(row))

    def _remaining_preview_rows(self) -> set[int]:
        return {r for r in self._preview_queue_rows if r not in self._proxy_pixmaps}

    def _on_proxy_preview_batch_done(self) -> None:
        self._preview_worker = None
        remaining = self._remaining_preview_rows()
        if remaining and self._preview_active:
            session = self._preview_token
            self.log.emit("info", tr('Preview — suite de la file ({0} restant(s))').format(len(remaining)))
            self._launch_preview_worker(remaining, session)
            return
        self._finish_preview_session()

    def _finish_preview_session(self) -> None:
        self._preview_worker = None
        self._preview_active = False
        self._preview_paused = False
        self.set_job_paused(False)
        for row in list(self._preview_queue_rows):
            if row not in self._proxy_pixmaps:
                item = self.member_table.item(row, INS_COL_PREV)
                if item and item.text() == "queue":
                    self._set_prev_cell(row, state="none")
        self._preview_trace_i_rows = set()
        self._preview_queue_rows = set()
        self.btn_preview_proxies.setText(tr("Preview"))
        self.btn_abort.setEnabled(self._busy)
        if hasattr(self, "btn_pause"):
            self.btn_pause.setEnabled(self._busy)
        n = len(self._proxy_pixmaps)
        total = self._preview_total
        self.preview_finished.emit()
        self._show_last_preview_in_viewer()
        self.btn_preview_proxies.setEnabled(bool(self._inspector_entries))

    def _on_proxy_preview_failed(self, message: str) -> None:
        self._preview_worker = None
        self._preview_active = False
        self._preview_paused = False
        self.set_job_paused(False)
        for row in list(self._preview_queue_rows):
            if row not in self._proxy_pixmaps:
                item = self.member_table.item(row, INS_COL_PREV)
                if item and item.text() == "queue":
                    self._set_prev_cell(row, state="none")
        self._preview_trace_i_rows = set()
        self._preview_queue_rows = set()
        self.btn_preview_proxies.setText(tr("Preview"))
        self.btn_abort.setEnabled(self._busy)
        if hasattr(self, "btn_pause"):
            self.btn_pause.setEnabled(self._busy)
        self.preview_finished.emit()
        self.proxy_viewer.setText(tr('Preview impossible : {0}').format(message))
        self.btn_preview_proxies.setEnabled(bool(self._inspector_entries))
        self.log.emit("warn", tr('Preview archive : {0}').format(message))

    def clear_inspector_member_selection(self) -> None:
        self._clear_member_selection()

    def _clear_member_selection(self) -> None:
        self._member_selected_row = None
        self.member_table.clearSelection()

    def _widget_is_inside(self, widget: QWidget | None, ancestor: QWidget) -> bool:
        w = widget
        while w is not None:
            if w is ancestor:
                return True
            w = w.parentWidget()
        return False

    def eventFilter(self, obj, event) -> bool:
        proxy_viewer = getattr(self, "proxy_viewer", None)
        if (
            proxy_viewer is not None
            and obj is proxy_viewer
            and event.type() == QEvent.Type.Resize
        ):
            if self._viewer_source_pixmap is not None:
                self._apply_viewer_pixmap()
            return super().eventFilter(obj, event)
        if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            if obj is getattr(self, "_drop_hint_label", None):
                self.clear_run_selection()
                return super().eventFilter(obj, event)
            if obj is self.btn_preview_proxies:
                return super().eventFilter(obj, event)
            if obj is self.member_table.viewport():
                if not self.member_table.indexAt(event.pos()).isValid():
                    self._clear_member_selection()
                return super().eventFilter(obj, event)
            if obj is self.table.viewport():
                if not self.table.indexAt(event.pos()).isValid():
                    self.clear_run_selection()
                self._clear_member_selection()
                return super().eventFilter(obj, event)
            if proxy_viewer is not None and obj is proxy_viewer:
                row = self._viewer_display_row
                if row is not None and row in self._proxy_pixmaps:
                    self._open_preview_overlay(row)
                    return True
                self._clear_member_selection()
                return super().eventFilter(obj, event)
            inspector_host = getattr(self, "inspector_host", None)
            if inspector_host is not None and obj is inspector_host:
                pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
                child = self.inspector_host.childAt(pos)
                if self._widget_is_inside(child, self.btn_preview_proxies):
                    return super().eventFilter(obj, event)
                if self._widget_is_inside(child, self.member_table):
                    return super().eventFilter(obj, event)
                if self._widget_is_inside(child, self.btn_run):
                    return super().eventFilter(obj, event)
                if self._widget_is_inside(child, self.btn_unzip):
                    return super().eventFilter(obj, event)
                if self._widget_is_inside(child, self.btn_select_all):
                    return super().eventFilter(obj, event)
                if self._widget_is_inside(child, self.btn_select_page):
                    return super().eventFilter(obj, event)
                if self._widget_is_inside(child, self.btn_abort):
                    return super().eventFilter(obj, event)
                if self._widget_is_inside(child, self.btn_pause):
                    return super().eventFilter(obj, event)
                self.clear_run_selection()
                self._clear_member_selection()
        return super().eventFilter(obj, event)

    def _on_member_row_clicked(self, row: int, _col: int) -> None:
        if row < 0 or row >= len(self._inspector_entries):
            return
        self._member_selected_row = row
        self.member_table.selectRow(row)
        entry = self._inspector_entries[row]
        if not self._entry_is_trace_i_row(entry):
            self._show_media_type_preview(entry, row)
            return
        pix = self._proxy_pixmaps.get(row)
        if pix is not None and isinstance(pix, QPixmap):
            self._show_proxy_pixmap(pix, row=row)
            return
        self.proxy_viewer.setText(
            tr("Pas encore décodé — bouton Preview pour générer la miniature")
        )

    def _update_corpus_scale_label(self) -> None:
        self.corpus_changed.emit()

    def _on_select(self) -> None:
        if self._building:
            return
        self._clear_member_selection()
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            if not self._setting_run_scope:
                self._run_scope = None
            self._selected_id = None
            self._update_action_buttons()
            return
        if not self._setting_run_scope:
            self._run_scope = None
        fid = self._row_file_id(rows[0].row())
        if fid is None:
            self._update_action_buttons()
            return
        self._selected_id = int(fid)
        f = self._files_by_id().get(int(fid))
        if f and self._is_archive_row(f):
            self._populate_inspector(f)
        self._update_action_buttons()

    def _get_selected_ids(self) -> list[int]:
        ids: list[int] = []
        for idx in self.table.selectionModel().selectedRows():
            fid = self._row_file_id(idx.row())
            if fid is not None:
                ids.append(fid)
        return ids

    def _get_highlighted_file_ids(self) -> list[int]:
        ids: list[int] = []
        files_by_id = self._files_by_id()
        for fid in self._get_selected_ids():
            row = files_by_id.get(fid)
            if row and row.get("entry_kind") != ENTRY_FOLDER:
                ids.append(fid)
        return ids

    def _notice_paths_for_file_ids(
        self,
        file_ids: list[int],
        *,
        verify_disk: bool = True,
    ) -> list[str]:
        files_by_id = self._files_by_id()
        paths: list[str] = []
        for fid in file_ids:
            f = files_by_id.get(fid)
            if not f:
                continue
            raw = f.get("full_path") or f.get("path")
            if not raw:
                continue
            p = Path(str(raw))
            if verify_disk and not p.is_file():
                continue
            paths.append(str(p.resolve()))
        return paths

    def _update_send_controls(self) -> None:
        if not hasattr(self, "btn_send_to"):
            return
        n = self._send_target_count()
        self.btn_send_to.setText(tr('Send to ({0})').format(n))

    def _on_send_clicked(self) -> None:
        pass

    def _update_action_buttons(self) -> None:
        viewing_archive = False      # l'ancien inspecteur n'est plus affiché : il ne bloque plus l'archivage
        archive_ids, _ = self._resolve_archive_targets()
        unzip_ids, _ = self._resolve_unzip_targets()
        preview_running = self._preview_active or self._preview_worker_running()
        manifest_loading = self._manifest_worker is not None and self._manifest_worker.isRunning()
        # ARCHIVE ne s'allume que quand on a désigné des notices : lignes surlignées, ou Tous / Page cliqué
        chosen = bool(self._get_highlighted_file_ids()) or getattr(self, "_scope_explicit", False)
        self.btn_run.setEnabled(
            not viewing_archive and not self._busy and bool(archive_ids) and not preview_running and chosen
        )
        if viewing_archive:
            self.btn_run.setToolTip(
                tr("Une archive est ouverte à droite — sélectionnez des notices libres pour en créer une autre")
            )
        else:
            self.btn_run.setToolTip(tr("Regroupe les notices ciblées en un fichier .tar.zst"))
        self._sync_archive_button_labels()
        if hasattr(self, "unpack"):
            n_un = self.unpack.describe_selection()
            self.btn_unzip.setText(tr('UNPACK ({0})').format(n_un) if n_un != "0" else "UNPACK")
            # UNPACK ne s'allume que quand une archive ou une notice est cliquée (dans ARCHIVES ou UNPACK)
            picked = bool(self.unpack.tree.selectedItems()) or bool(self.archives_box.selected())
            self.btn_unzip.setEnabled(not self.unpack.busy() and n_un != "0" and picked)
            self.btn_unzip.setToolTip(
                tr("Extrait vers archived/extracted/ les archives ou notices sélectionnées dans UNPACK "
                "(toutes les archives ouvertes si rien n'est sélectionné)")
            )
            highlighted = bool(self._get_highlighted_file_ids())
            self.btn_scope_sel.setEnabled(highlighted)
            n_sel = len(self._filter_packable_ids(self._get_highlighted_file_ids())) if highlighted else 0
            self.btn_scope_sel.setText(tr('Sélection ({0})').format(n_sel) if highlighted else tr("Sélection"))
            target = self.btn_scope_sel if highlighted else (self.btn_scope_page if self._run_scope == "page" else self.btn_scope_all)
            if not target.isChecked():
                target.setChecked(True)
            n_all = len(self._filter_packable_ids(self._all_queue_file_ids()))
            n_page = len(self._filter_packable_ids(self._current_page_file_ids()))
            self.btn_scope_all.setText(tr('Tous ({0})').format(n_all))
            self.btn_scope_page.setText(tr('Page ({0})').format(n_page))
        has_queue = bool(self._filter_packable_ids(self._all_queue_file_ids()))
        has_page = bool(self._filter_packable_ids(self._current_page_file_ids()))
        self.btn_select_all.setEnabled(not self._busy and has_queue)
        self.btn_select_page.setEnabled(not self._busy and has_page)
        self.btn_abort.setEnabled(self._busy or preview_running)
        if hasattr(self, "btn_pause"):
            self.btn_pause.setEnabled(self._busy or preview_running)
        if hasattr(self, "btn_preview_proxies"):
            has_trace_i = any(
                _entry_codec(e) == "TRACE-I"
                for e in self._inspector_entries
            )
            can_preview = bool(self._inspector_entries) and has_trace_i
            queued = bool(self._pending_preview_rows())
            if manifest_loading:
                self.btn_preview_proxies.setEnabled(False)
                self.btn_preview_proxies.setText(tr("chargement…"))
            elif preview_running or queued:
                self.btn_preview_proxies.setEnabled(can_preview)
                self._sync_preview_progress_ui()
            else:
                self.btn_preview_proxies.setText(tr("Preview"))
                self.btn_preview_proxies.setEnabled(can_preview)
        self._update_send_controls()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        if not busy:
            self._scope_explicit = False      # après un archivage, il faut de nouveau désigner des notices
        self._update_action_buttons()
        if not busy:
            self._try_start_preview_worker()

    def _on_table_row_reorder(self, entry_id: int, target_display_index: int) -> None:
        if move_queue_entry_to_display_index(entry_id, target_display_index, self.queue_mode):
            self._queue_snapshot = None
            self.refresh()

    def _on_move_queue(self, file_id: int, direction: int) -> None:
        if move_queue_entry(file_id, direction, self.queue_mode):
            self._queue_snapshot = None
            self.refresh()

    def _on_remove_btn(self) -> None:
        btn = self.sender()
        if btn is None:
            return
        fid = btn.property("file_id")
        if fid is not None:
            self._remove(int(fid))

    def _remove(self, file_id: int) -> None:
        files = self._files_by_id()
        name = files.get(file_id, {}).get("name", str(file_id))
        if remove_file(file_id, mode=self.queue_mode):
            self.log.emit("info", tr('Retiré : {0}').format(name))
            self._queue_snapshot = None
            self.refresh()
        else:
            self.log.emit("warn", tr('Impossible de retirer : {0}').format(name))

    def _clear(self) -> None:
        clear_queue(mode=self.queue_mode)
        self._page = 0
        self._selected_id = None
        self.table.clearSelection()
        self._reset_inspector()
        self.refresh()
        self.log.emit("info", tr("Liste vidée"))

    def _clear_done(self) -> None:
        n = clear_done(mode=self.queue_mode)
        self._queue_snapshot = None
        self.refresh()
        if n:
            self.log.emit("info", tr('{0} entrée(s) archivée(s) retirée(s)').format(n))
        else:
            self.log.emit("info", tr("Aucune entrée terminée à retirer"))

    def _open_folder(self, path: Path) -> None:
        ensure_runtime_dirs()
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))

    def _on_send_codebook_study_toggled(self, checked: bool) -> None:
        cfg = load_config()
        cfg["archive_send_codebook_to_study"] = checked
        save_config(cfg)
        if checked:
            self.log.emit(
                "ok",
                tr("Codebooks d'archivage copiés dans {0}/ après chaque lot").format(CODEBOOKS.name),
            )
        else:
            self.log.emit("info", tr("Copie codebook → study désactivée"))

    def _on_archive_solid_deep_toggled(self, checked: bool) -> None:
        cfg = load_config()
        cfg["archive_solid_deep"] = checked
        save_config(cfg)
        if checked:
            pct = cfg.get("archive_dict_corpus_pct_max", 50)
            cap = cfg.get("archive_dict_max_mb", 128)
            min_occ = cfg.get("archive_dict_min_segment_occurrences", 2)
            tiers_s = format_motif_tiers(motif_tiers_from_cfg(cfg))
            self.log.emit(
                "ok",
                tr("ARCHIVE deep — dict jusqu'à {0} % du lot (max {1} Mo), motifs paliers {2}, algo cover").format(pct, cap, tiers_s),
            )
        else:
            self.log.emit("info", tr("ARCHIVE solid standard (TRACE-X classique)"))

    def _on_archive_solid_cas_toggled(self, checked: bool) -> None:
        cfg = load_config()
        cfg["archive_solid_cas"] = checked
        if checked and not cfg.get("archive_solid_deep"):
            cfg["archive_solid_deep"] = True
            self.cb_archive_solid_deep.blockSignals(True)
            self.cb_archive_solid_deep.setChecked(True)
            self.cb_archive_solid_deep.blockSignals(False)
        save_config(cfg)
        if checked:
            self.log.emit(
                "ok",
                tr("ARCHIVE deep+cas — motifs 16o/8o/4o en refs explicites (choix auto vs zstd direct)"),
            )
        else:
            self.log.emit("info", tr("PNAK-CHUNK désactivé"))

    def _open_motif_lab(self) -> None:
        from pnakotus.gui.motif_lab_dialog import MotifLabDialog

        ids = self._send_target_file_ids() or self._all_queue_file_ids()
        if not ids:
            self.log.emit("warn", tr("Motif lab : sélectionnez au moins une notice"))
            return
        rows = self._files_by_id()
        paths = [
            str(rows[fid]["full_path"])
            for fid in ids
            if fid in rows and rows[fid].get("full_path")
        ]
        if not paths:
            self.log.emit("warn", tr("Motif lab : aucun chemin valide"))
            return
        dlg = MotifLabDialog(paths, self)
        dlg.exec()

    def _add_files(self) -> None:
        paths = pick_files(
            self,
            title=tr("Notices à archiver"),
            start_dir=self._add_start_dir,
        )
        if paths:
            self._add_start_dir = str(Path(paths[0]).parent)
            self._ingest(paths)

    def _add_folder(self) -> None:
        folder = pick_folder(self, title=tr("Dossier de notices"), start_dir=self._add_start_dir)
        if folder:
            self._add_start_dir = folder
            self._ingest([folder])

    def _ingest(self, paths: list[str]) -> None:
        from pnakotus.gui.archive_blocks import is_archive_file

        archives = [Path(p) for p in paths if is_archive_file(Path(p))]
        if archives:      # une archive déposée s'ouvre dans UNPACK, elle ne va pas dans la file
            self.unpack.open_archives(archives, replace=False)
            paths = [p for p in paths if Path(p) not in archives]
            if not paths:
                return
        added = add_paths(paths, mode=self.queue_mode)
        self._queue_snapshot = None
        self.refresh()
        if added:
            self.log.emit("ok", tr('{0} notice(s) ajoutée(s) à ARCHIVE').format(len(added)))
        else:
            self.log.emit("info", tr("Aucune notice nouvelle (déjà en liste ou format refusé)"))

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        paths = paths_from_drop(event.mimeData())
        if paths:
            self._ingest(paths)
            event.acceptProposedAction()

    def _on_drop(self, paths: list[str]) -> None:
        self._ingest(paths)

    def _unzip_primary(self) -> None:
        self._clear_member_selection()
        ids, _ = self._resolve_unzip_targets()
        if not ids:
            self.log.emit("warn", tr("Aucune archive .tar.zst à extraire"))
            return
        if self._busy:
            return
        self.unarchive_requested.emit(ids)

    def _run_primary(self) -> None:
        self._clear_member_selection()
        ids, _ = self._resolve_archive_targets()
        if not ids:
            self.log.emit(
                "warn",
                tr("Aucune notice archivable (les archives se décompressent via Unzip)"),
            )
            return
        self._start(ids)

    def _on_double_click(self, row: int, col: int) -> None:
        if col in (COL_MOVE, COL_NAME, COL_REMOVE):
            return
        fid = self._row_file_id(row)
        if fid is None:
            return
        f = self._files_by_id().get(fid)
        if f and self._is_archive_row(f):
            return
        if fid not in self._filter_packable_ids([fid]):
            return
        self._start([fid])

    def _start(self, file_ids: list[int]) -> None:
        if self._busy:
            return
        self.run_requested.emit(self.job_mode, file_ids)

    def notify_backend_phase(self) -> None:
        self._update_action_buttons()
