"""Panneau Encode ou Decode — liste, cases, drag-and-drop."""

from __future__ import annotations

from pnakotus.i18n import tr

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal, QUrl, QEvent, QPoint
from PySide6.QtCore import QItemSelectionModel
from PySide6.QtGui import (
    QDesktopServices,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QColor,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from pnakotus.backend_readiness import backend_wait_message, is_codec_backend_ready
from pnakotus.codec_quality import (
    codec_supports_quality,
    quality_detail_hint,
    quality_ratio_hint,
    is_trace_e_quality_codec,
    trace_e_quality_hint,
    trace_e_uses_neural,
    ui_profile_label,
    visible_profile_keys_for_codec,
)
from pnakotus.compression_profiles import (
    AGGRESSIVE_PROFILE_KEY,
    DEFAULT_PROFILE,
    HIGH_FIDELITY_PROFILE_KEY,
    PER_FILE_PROFILE,
    profile_label,
    ratio_hint,
    visible_folder_profile_keys,
    visible_profile_keys,
)
from pnakotus.config import load_config, save_config
from pnakotus.output_batches import batch_folder_sidebar_line
from pnakotus.paths import ARCHIVED, DECODED, ENCODED, ensure_runtime_dirs
from pnakotus.notice_locate import resolve_encode_output_path
from pnakotus.notices import decode_hint
from pnakotus.deps import codec_deps_message
from pnakotus.queue import (
    ENTRY_FOLDER,
    MODE_DECODE,
    MODE_ENCODE,
    add_paths,
    attach_files_to_queue_folder,
    clear_queue,
    clear_done,
    display_rows,
    effective_compression_profile,
    list_files,
    move_queue_entry,
    move_queue_entry_to_display_index,
    reconcile_stale_done,
    reconcile_selected_batches,
    reconcile_decode_metadata,
    reconcile_encode_profiles,
    reconcile_encode_codecs,
    remove_file,
    sort_file_ids_by_display,
    toggle_folder,
    update_file,
)
from pnakotus.star_rating import (
    DEFAULT_STAR_RATING,
    effective_star_rating,
    profile_for_star_rating,
    star_for_profile,
    star_tier_name,
)
from pnakotus.gui.workers import QueuePnakPreviewWorker
from pnakotus.gui.add_paths_dialog import pick_files, remember_browse_dir
from pnakotus.gui.drop_paths import paths_from_drop
from pnakotus.gui.file_table import EncodeTableHeaderView, FileQueueTable
from pnakotus.gui.codec_combo import RowCodecCombo
from pnakotus.gui.preview_thumb import (
    PreviewThumbLabel,
    OVERLAY_PREVIEW_MAX_SIDE,
    load_image_proxy,
    resolve_file_path,
    _IMAGE_EXTS,
)
from pnakotus.gui.fs_reveal import reveal_path_in_explorer
from pnakotus.gui.advanced_overlay import AdvancedOverlay
from pnakotus.gui.proxy_preview_overlay import ProxyPreviewOverlay
from pnakotus.gui.quality_cell import QualityCellWidget, TraceEQualityCellWidget
from pnakotus.gui.queue_widgets import (
    CHILD_INDENT_PX,
    FolderNameCell,
    IndentedNameCell,
    IndentedTypeCell,
    RankCellWidget,
    SelectCellWidget,
)

CODEC_CHOICE_PENDING = frozenset({"B ou D", "B/D/C"})
IMAGE_SWITCHABLE_CODECS = frozenset({"TRACE-I", "TRACE-C"})

DECODE_FORMAT_OPTIONS: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "TRACE-B": ("decode_trace_b_format", [
        (tr("PDF + EPUB"), "both"),
        (tr("PDF (mise en page d'origine)"), "pdf"),
        ("EPUB", "epub"),
    ]),
    "TRACE-E": ("decode_book_format", [
        ("EPUB", "epub"),
        (tr("PDF (Calibre)"), "pdf"),
        (tr("EPUB + PDF (Calibre)"), "both"),
    ]),
    "TRACE-D": ("decode_admin_format", [("PDF", "pdf"), ("DOCX", "docx")]),
}

STATE_COLORS = {
    "queue": "#888",
    "work": "#7F77DD",
    "done": "#97C459",
    "error": "#E24B4A",
    "reject": "#E24B4A",
    "limit": "#EF9F27",
    "choice": "#E24B4A",
}

CHOICE_ROW_BG = QColor("#351818")
DONE_ROW_BG = QColor("#17301f")       # fichier traité : reste dans la liste, teinté vert
FRESH_ROW_BG = QColor("#4d4210")      # tout juste envoyé depuis une autre page : jaune jusqu'au premier clic
CHILD_ROW_BG = QColor("#262626")
CHILD_ROW_BG_ALT = QColor("#2e2e2e")
SEL_ROW_BG = "#231f42"

COL_MOVE = 0
COL_TYPE = 1
COL_NAME = 2
COL_PATH = 3

STATE_LABELS = {
    "reject": "NON",
    "choice": "CHOIX",
}

DEFAULT_QUEUE_PAGE_SIZE = 100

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


def _fmt_kb(n: int) -> str:
    return f"{n / 1024:.1f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


class ModePanel(QWidget):
    """Zone de travail pour un mode (encode ou decode)."""

    log = Signal(str, str)
    run_requested = Signal(str, list, str)  # job_mode, file_ids, batch_kind
    abort_requested = Signal()
    pause_requested = Signal()
    file_batch_requested = Signal()
    send_to_decode = Signal(list)  # chemins notices (.pnak, etc.)
    send_to_archive = Signal(list)
    send_to_paper = Signal(list)
    pagination_changed = Signal(int, int, int, int)  # page, total_pages, total_rows, page_size
    selection_changed = Signal(dict)
    preview_progress = Signal(int, int)
    preview_finished = Signal()

    def __init__(self, queue_mode: str, action_label: str, parent=None) -> None:
        super().__init__(parent)
        self.queue_mode = queue_mode
        self.job_mode = queue_mode
        self.action_label = action_label
        self._selected_id: int | None = None
        self._busy = False
        self._building = False
        self._fresh_ids: set[int] = set()
        self._encode_cols = queue_mode == MODE_ENCODE
        self._queue_snapshot: tuple | None = None
        self._pinned_selection: list[int] = []
        self._bg_selected_rows: set[int] = set()
        self._files_cache: list[dict] | None = None
        self._deferred_sidebar_fid: int | None = None
        self._deferred_sidebar_multi = 1
        self._page = 0
        self._page_size = int(load_config().get("queue_page_size", DEFAULT_QUEUE_PAGE_SIZE))
        self._display_sort_mode = "import"
        self._display_sort_reverse = False
        self._job_paused = False
        self._total_display_rows = 0
        self._pending_focus_id: int | None = None
        self._run_scope: str | None = None  # None | "page" — cible virtuelle sans surbrillance
        self._setting_run_scope = False
        self._sidebar_timer = QTimer(self)
        self._sidebar_timer.setSingleShot(True)
        self._sidebar_timer.setInterval(0)
        self._sidebar_timer.timeout.connect(self._apply_deferred_sidebar)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(0)
        self._refresh_timer.timeout.connect(self.refresh)
        self._preview_overlay: ProxyPreviewOverlay | None = None
        self._advanced_overlay: AdvancedOverlay | None = None
        self._encode_gallery_pixmaps: dict[int, QPixmap] = {}
        self._encode_overlay_pixmaps: dict[int, QPixmap] = {}
        self._proxy_pixmaps: dict[int, QPixmap] = {}
        self._preview_worker: QueuePnakPreviewWorker | None = None
        self._preview_active = False
        self._preview_paused = False
        self._preview_token = 0
        self._preview_queue_ids: set[int] = set()
        self._viewer_display_fid: int | None = None
        self._viewer_source_pixmap: QPixmap | None = None
        self._last_preview_fid: int | None = None
        self.proxy_viewer: QLabel | None = None
        self.btn_preview = None
        style = QApplication.style()
        self._icon_file = style.standardIcon(QStyle.SP_FileIcon)
        self._icon_dir = style.standardIcon(QStyle.SP_DirIcon)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        hint = QLabel(
            tr("Glissez-déposez fichiers ou dossiers ici")
            if queue_mode == MODE_ENCODE
            else decode_hint()
        )
        hint.setObjectName("muted")
        hint.installEventFilter(self)
        self._drop_hint_label = hint
        root.addWidget(hint)

        self.setAcceptDrops(True)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        btn_add = QToolButton()
        btn_add.setObjectName("addFilesBtn")
        btn_add.setText(tr("ADD FILES") if self._encode_cols else tr("ADD NOTICES"))
        btn_add.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        btn_add.setToolTip(
            tr("Add files to the encode queue")
            if self._encode_cols
            else tr("Add notice files to the decode queue")
        )
        btn_add.clicked.connect(self._add_files)
        bar.addWidget(btn_add)
        self.btn_open_outputs = QToolButton()
        self.btn_open_outputs.setObjectName("openOutputsBtn")
        self.btn_open_outputs.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_open_outputs.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._open_outputs_menu = QMenu(self.btn_open_outputs)
        self.btn_open_outputs.setMenu(self._open_outputs_menu)
        self._init_open_outputs_menu()
        self.btn_open_outputs.setText(tr("Open outputs"))
        bar.addWidget(self.btn_open_outputs)
        self.btn_send_to = QToolButton()
        self.btn_send_to.setObjectName("sendAction")
        self.btn_send_to.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_send_to.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._send_menu = QMenu(self.btn_send_to)
        self.btn_send_to.setMenu(self._send_menu)
        self._send_menu.aboutToShow.connect(self._rebuild_send_menu)
        self.btn_send_to.setText(tr("Send to (0)"))
        self.btn_send_to.setToolTip(
            tr("Send targeted done notices — click to choose destination")
        )
        bar.addWidget(self.btn_send_to)
        self.btn_send_to.hide()  # envois depuis l'onglet ENCODED (clic droit), pas depuis le traitement
        bar.addSpacing(8)
        bar.addStretch(1)
        if self._encode_cols:
            self.btn_advanced = QPushButton("ADVANCED")
            self.btn_advanced.setObjectName("advancedBtn")
            self.btn_advanced.setToolTip(tr("Unlock aggressive and high fidelity quality modes"))
            self.btn_advanced.clicked.connect(self._open_advanced_overlay)
            bar.addWidget(self.btn_advanced)
            self.btn_advanced.hide()  # plus de modes « avancés » : les trois niveaux sont toujours là
        bar.addStretch(2)
        self.spin_workers = QSpinBox()
        self.spin_workers.setRange(0, 8)
        self.spin_workers.setSpecialValueText("Auto")
        self.spin_workers.setToolTip(
            tr("0 = auto (2 workers si GPU CUDA, sinon 2–4 CPU). "
            "Montez à 3–4 pour exploiter la RTX si la VRAM le permet.")
        )
        self.spin_workers.setValue(int(load_config().get("parallel_workers", 0)))
        self.spin_workers.valueChanged.connect(self._on_workers_changed)
        workers_lbl = QLabel(tr("Workers"))
        workers_lbl.setObjectName("muted")
        bar.addWidget(workers_lbl)
        bar.addWidget(self.spin_workers)
        root.addLayout(bar)

        col_count = 12
        if self._encode_cols:
            headers = ["", "Type", "Name", "File", "Size", "Notice", "Codec",
                       "Quality", "State", "Ratio", "Output", ""]
        else:
            headers = ["", "Type", "Name", "File", "Notice", "Restauré", "Codec",
                       "Quality", "State", "Info", "Output", ""]
        self.table = FileQueueTable(0, col_count)
        self.table.rank_column = COL_MOVE
        self.table.row_reorder_requested.connect(self._on_table_row_reorder)
        if self._encode_cols:
            select_hdr = EncodeTableHeaderView(Qt.Horizontal, self.table)
            select_hdr.codec_column = self._col("codec")
            select_hdr.sort_mode_changed.connect(self._on_display_sort_mode)
            select_hdr.sort_reverse_toggled.connect(self._on_display_sort_reverse)
            select_hdr.set_sort_state(self._display_sort_mode, self._display_sort_reverse)
            self._table_header = select_hdr
        else:
            from pnakotus.gui.file_table import SelectAllHeaderView

            select_hdr = SelectAllHeaderView(Qt.Horizontal, self.table)
            self._table_header = select_hdr
        select_hdr.check_column = COL_MOVE
        select_hdr.check_changed.connect(self._on_header_check)
        self.table.setHorizontalHeader(select_hdr)
        self.table.setHorizontalHeaderLabels([tr(h) for h in headers])
        if self._encode_cols:
            codec_hdr = self.table.horizontalHeaderItem(self._col("codec"))
            if codec_hdr is not None:
                codec_hdr.setToolTip(
                    tr("Clic : Import order → Codec type → File size  ·  "
                    "Clic droit : menu  ·  ↕ : inverser l'ordre")
                )
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setCascadingSectionResizes(True)
        hdr.setMinimumSectionSize(24)
        fixed_widths = {
            COL_MOVE: 34,
            COL_TYPE: 46,
            self._col("remove"): 34,
        }
        for col, width in fixed_widths.items():
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col, width)
        hdr.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        interactive_widths = {
            COL_PATH: 148,
            self._col("size"): 64,
            self._col("notice"): 62,
            self._col("codec"): 78,
            self._col("quality"): 104,
            self._col("state"): 58,
            self._col("info"): 54,
            self._col("output"): 104,
        }
        for col, width in interactive_widths.items():
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(col, width)
        # le dossier source est dans la colonne de droite : la colonne « File » laisse la place
        self.table.setColumnHidden(COL_PATH, True)
        if self._encode_cols:
            # TO ENCODE : le type se lit dans le codec ; poids de la notice et ratio sont dans ENCODED
            for col in (COL_TYPE, self._col("notice"), self._col("info"), self._col("output")):
                self.table.setColumnHidden(col, True)
        else:
            out_hdr = self.table.horizontalHeaderItem(self._col("output"))
            if out_hdr is not None:
                out_hdr.setToolTip(tr("Format du fichier restauré, ligne par ligne.\n"
                                      "Sans choix sur la ligne : la sortie par défaut, à droite."))
        self.table.itemSelectionChanged.connect(self._on_select)
        self.table.cellClicked.connect(self._on_table_cell_clicked)
        self.table.cellPressed.connect(lambda r, _c: self._unfresh_row(r))
        self.table.files_dropped.connect(self._on_drop)
        self.table.cellDoubleClicked.connect(self._on_double_click)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.table.viewport().installEventFilter(self)
        root.addWidget(self.table, stretch=1)

        side = QVBoxLayout()
        side.setContentsMargins(8, 8, 8, 8)
        self.sidebar_widget = QWidget()
        self.sidebar_widget.setObjectName("sidePanel")
        self.sidebar_widget.setLayout(side)
        self.sidebar_widget.setMinimumWidth(260)
        self.sidebar_widget.setMaximumWidth(360)

        run_verb = "Encode" if self._encode_cols else "Decode"
        from pnakotus.gui.job_button import JobRunButton

        self.btn_run = JobRunButton(f"▶ {run_verb}")
        self.btn_run.setMinimumHeight(46)
        self.btn_run.pause_clicked.connect(self._on_pause_clicked)
        self.btn_run.abort_clicked.connect(self._on_abort_clicked)
        self.btn_run.setObjectName(
            "primary" if self._encode_cols else "decodePrimary"
        )
        self.btn_run.setEnabled(False)
        self.btn_run.clicked.connect(self._run_primary)
        side.addWidget(self.btn_run)

        select_row = QHBoxLayout()
        select_row.setSpacing(6)
        select_style = "secondaryAction" if self._encode_cols else "decodeSecondary"
        self.btn_select_all = QPushButton(tr("Select all"))
        self.btn_select_all.setObjectName(select_style)
        self.btn_select_all.setToolTip(
            tr("Cible toute la file (hors fichiers déjà terminés) — sans surbrillance dans le tableau")
        )
        self.btn_select_all.clicked.connect(self._select_all_for_run)
        self.btn_select_page = QPushButton(tr("Select page"))
        self.btn_select_page.setObjectName(select_style)
        self.btn_select_page.setToolTip(
            tr("Cible la page courante (hors terminés) — sans surbrillance dans le tableau")
        )
        self.btn_select_page.clicked.connect(self._select_page_for_run)
        for btn in (self.btn_select_all, self.btn_select_page):
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            select_row.addWidget(btn)
        side.addLayout(select_row)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)
        self.btn_abort = QPushButton(tr("Abort"))
        self.btn_abort.setObjectName("abortBtn")
        self.btn_abort.setEnabled(False)
        self.btn_abort.setToolTip(tr("Interrompt le traitement ou la preview en cours"))
        self.btn_abort.clicked.connect(self._on_abort_clicked)
        self.btn_abort.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.btn_abort.setFixedWidth(72)
        ctrl_row.addWidget(self.btn_abort)
        self.btn_abort.hide()   # remplacé par ✕ sur le bouton principal pendant un traitement
        if self._encode_cols:
            self.btn_pause = QPushButton(tr("Pause"))
            self.btn_pause.setObjectName("jobCtrlBtn")
            self.btn_pause.setEnabled(False)
            self.btn_pause.setToolTip(tr("Met en pause entre deux fichiers"))
            self.btn_pause.clicked.connect(self._on_pause_clicked)
            ctrl_row.addWidget(self.btn_pause)
            self.btn_pause.hide()   # remplacé par ⏸ / ▶ sur le bouton principal
            for i in range(ctrl_row.count()):
                item = ctrl_row.itemAt(i)
                w = item.widget() if item is not None else None
                if w is not None and w is not self.btn_abort:
                    w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        else:
            self.btn_preview = QPushButton(tr("Preview"))
            self.btn_preview.setObjectName("decodeSecondary")
            self.btn_preview.setEnabled(False)
            self.btn_preview.setToolTip(
                tr("Décode les proxies TRACE-I de la sélection surlignée "
                "(ou toute la file si rien n'est surligné) — aperçu basse résolution")
            )
            self.btn_preview.clicked.connect(self._preview_decode_pnaks)
            self.btn_preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            ctrl_row.addWidget(self.btn_preview, stretch=1)
            self._preview_count_label = QLabel("—")
            self._preview_count_label.setObjectName("muted")
            ctrl_row.addWidget(self._preview_count_label)

        if self._encode_cols:
            # une seule vue : la source, le rendu, ou les deux avec un rideau
            from pnakotus.gui.compare_view import CompareView

            self.compare_view = CompareView()
            self.compare_view.expand_requested.connect(self._open_compare_window)
            self.compare_view.setMinimumHeight(260)
            side.addWidget(self.compare_view, stretch=10)
            render_row = QHBoxLayout()
            render_row.setSpacing(4)
            self.btn_render = QPushButton(tr("Aperçu du rendu"))
            self.btn_render.setToolTip(
                tr("Encode puis restaure l'image au niveau choisi, sans rien écrire,\n"
                "et l'affiche dans la vue au-dessus : rideau ⇆, molette pour zoomer, 🔍 pour la loupe")
            )
            self.btn_render.setEnabled(False)
            self.btn_render.clicked.connect(self._render_preview)
            render_row.addWidget(self.btn_render, stretch=1)
            self.btn_levels = QPushButton(tr("Bracketing"))
            self.btn_levels.setToolTip(tr("Encoder à tous les niveaux et les comparer côte à côte (image, son, vidéo)"))
            self.btn_levels.setEnabled(False)
            self.btn_levels.clicked.connect(self._open_compression_preview)
            render_row.addWidget(self.btn_levels)
            side.addLayout(render_row)
            self._render_worker = None
            self._render_cache: dict[str, tuple] = {}
            self._source_cache: dict[str, object] = {}
            self._compare_window = None
            self.preview_thumb = None
        else:
            self.proxy_viewer = QLabel(tr("Sélectionnez une notice TRACE-I puis Preview"))
            self.proxy_viewer.setObjectName("previewThumb")
            self.proxy_viewer.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.proxy_viewer.setMinimumHeight(120)
            self.proxy_viewer.setWordWrap(True)
            side.addWidget(self.proxy_viewer, stretch=1)
            self.proxy_viewer.hide()
            from pnakotus.gui.compare_view import CompareView

            self.compare_view = CompareView()
            self.compare_view.setMinimumHeight(260)
            self.compare_view.expand_requested.connect(self._open_compare_window)
            self.compare_view.clear(tr("Sélectionnez une notice"))
            self._compare_window = None
            side.addWidget(self.compare_view, stretch=10)
            side.addLayout(ctrl_row)      # Preview sous l'image, comme « Aperçu du rendu » dans ENCODED
            self.proxy_viewer.installEventFilter(self)
            self.preview_thumb = None

        info = QVBoxLayout()            # nom, puis « dossier · taille » : bloc serré, comme dans ENCODED
        info.setSpacing(4)
        side.addLayout(info)
        self.detail_name = QLabel("—")
        self.detail_name.setWordWrap(True)
        self.detail_name.setObjectName("title")
        info.addWidget(self.detail_name)
        self.detail_path = QLabel("—")
        self.detail_path.setObjectName("muted")
        self.detail_path.setWordWrap(False)       # une ligne ; le chemin complet est dans l'infobulle
        self.detail_path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info.addWidget(self.detail_path)
        self.detail_meta = QLabel("—")
        self.detail_meta.setWordWrap(True)
        info.addWidget(self.detail_meta)
        open_row = QHBoxLayout()
        open_row.setSpacing(6)
        self.btn_open_file = QPushButton(tr("Open"))
        self.btn_open_file.clicked.connect(lambda: self._open_selected(reveal=False))
        self.btn_show_folder = QPushButton(tr("Show in folder"))
        self.btn_show_folder.clicked.connect(lambda: self._open_selected(reveal=True))
        for b in (self.btn_open_file, self.btn_show_folder):
            b.setEnabled(False)
            open_row.addWidget(b)

        if self._encode_cols:
            self.export_layout_combo = QComboBox()  # ancien réglage, masqué : rangement unique
            self.export_layout_combo.addItem(tr("Per-quality folders"), "tiered")
            self.export_layout_combo.addItem(tr("Main encoded folder"), "flat")
            layout_val = load_config().get("encode_output_layout", "tiered")
            layout_idx = self.export_layout_combo.findData(layout_val)
            self.export_layout_combo.setCurrentIndex(layout_idx if layout_idx >= 0 else 0)
            self.export_layout_combo.setToolTip(
                tr("Per-quality folders : encoded/PnaksNNN-DD-MM-YY/3star standard/, etc.\n"
                "Main encoded folder : all outputs in the batch folder (no star subfolders)")
            )
            self.export_layout_combo.currentIndexChanged.connect(self._on_export_layout_changed)
            self.export_layout_combo.hide()
            self._quality_title = QLabel("QUALITY")
            side.addWidget(self._quality_title)
            self._quality_title.hide()   # la qualité se règle dans la colonne Quality
            self._sidebar_quality_holder = QWidget()
            self._sidebar_quality_layout = QHBoxLayout(self._sidebar_quality_holder)
            self._sidebar_quality_layout.setContentsMargins(0, 0, 0, 0)
            self._sidebar_quality_layout.setSpacing(0)
            self._sidebar_quality_mode: str | None = None
            side.addWidget(self._sidebar_quality_holder)
            self._sidebar_quality_holder.hide()
            self._ensure_sidebar_quality_widget("stars")
            self.quality_hint = QLabel(
                tr("« Aperçu du rendu » montre ce niveau dans la vue ; « Bracketing » les compare tous.")
            )
            self.quality_hint.setObjectName("muted")
            self.quality_hint.setWordWrap(True)
            side.addWidget(self.quality_hint)
            self.quality_hint.hide()
            self.btn_compression_preview = QPushButton(tr("Aperçu du rendu…"))
            self.btn_compression_preview.setToolTip(
                tr("Encode puis restaure le fichier sélectionné à chaque niveau pour comparer avant de choisir\n"
                "(image : les 3 niveaux ; son : extrait de 12 s ; vidéo : extrait de 6 s)")
            )
            self.btn_compression_preview.setEnabled(False)
            self.btn_compression_preview.clicked.connect(self._open_compression_preview)
            self.btn_compression_preview.hide()   # remplacé par la vue partagée et « Niveaux… »

        else:
            side.addSpacing(8)
            self.decode_format_holder = QWidget()
            decode_fmt_layout = QVBoxLayout(self.decode_format_holder)
            decode_fmt_layout.setContentsMargins(0, 0, 0, 0)
            decode_fmt_layout.setSpacing(4)
            self.decode_format_label = QLabel(tr("SORTIE PAR DÉFAUT"))
            decode_fmt_layout.addWidget(self.decode_format_label)
            self.decode_format_combo = QComboBox()
            self.decode_format_combo.currentIndexChanged.connect(self._on_decode_format_changed)
            decode_fmt_layout.addWidget(self.decode_format_combo)
            self.cb_cover_full = QCheckBox(tr("Couverture en pleine page"))
            self.cb_cover_full.setToolTip(
                tr("TRACE-E : la page de couverture est refaite pour remplir l'écran.\n"
                   "Le reste du livre reste identique à l'original. Décoché : livre rendu tel quel.")
            )
            self.cb_cover_full.setChecked(bool(load_config().get("decode_trace_e_cover_full", False)))
            self.cb_cover_full.toggled.connect(self._on_cover_full_toggled)
            self.cb_cover_full.setVisible(False)
            decode_fmt_layout.addWidget(self.cb_cover_full)
            self.decode_format_holder.setVisible(False)
            side.addWidget(self.decode_format_holder)
            self._decode_format_cfg_key: str | None = None

        side.addLayout(open_row)   # en bas, juste au-dessus de la console : l'aperçu prend la place

        self.codec_reminder = QLabel(
            tr("• Use TRACE-I for pictures.\n"
            "• Use TRACE-A for audio files.\n"
            "• Use TRACE-V for videos.\n"
            "• Use TRACE-D for documents.\n"
            "• Use TRACE-B for PDF books.\n"
            "• Use TRACE-C for comics panels and PDFs.\n"
            "• Use TRACE-E for EPUBs.")
        )
        self.codec_reminder.setObjectName("codecReminder")
        self.codec_reminder.setWordWrap(True)
        self.codec_reminder.hide()  # la console occupe désormais le bas de la colonne de droite

        self.sidebar_widget.installEventFilter(self)

    def clear_table_row_selection(self) -> None:
        """Désélectionne les lignes surlignées (retour mode « toute la file »)."""
        self._clear_table_row_selection()

    def clear_run_selection(self) -> None:
        """Efface surbrillance et scope virtuel (page / sélection ciblée)."""
        self._apply_run_scope(None)

    def _clear_table_row_selection(self) -> None:
        if not self.table.selectionModel().hasSelection():
            return
        self.table.clearSelection()

    def _widget_is_inside(self, widget: QWidget | None, ancestor: QWidget) -> bool:
        w = widget
        while w is not None:
            if w is ancestor:
                return True
            w = w.parentWidget()
        return False

    def _sidebar_click_preserves_selection(self, pos) -> bool:
        child = self.sidebar_widget.childAt(pos)
        if child is None:
            return False
        preserve_types = (QPushButton, QComboBox, QCheckBox, QSpinBox, PreviewThumbLabel)
        w: QWidget | None = child
        while w is not None:
            if isinstance(w, preserve_types):
                return True
            proxy_viewer = getattr(self, "proxy_viewer", None)
            if proxy_viewer is not None and w is proxy_viewer:
                return True
            if w is self.sidebar_widget:
                break
            w = w.parentWidget()
        return False

    def _all_queue_file_ids(self) -> list[int]:
        return [
            int(f["id"])
            for f in self._cached_files_list()
            if f.get("entry_kind") != ENTRY_FOLDER and f.get("id") is not None
        ]

    def _filter_runnable_ids(self, file_ids: list[int], *, include_done: bool = False) -> list[int]:
        rows = self._files_by_id()
        runnable: list[int] = []
        for fid in file_ids:
            row = rows.get(fid, {})
            if row.get("entry_kind") == ENTRY_FOLDER:
                continue
            if row.get("state") == "done" and not include_done:
                continue
            if row.get("state") == "reject":
                continue
            if row.get("state") == "choice" or row.get("codec") in CODEC_CHOICE_PENDING:
                continue
            codec = row.get("codec", "")
            if codec and codec not in ("—", *CODEC_CHOICE_PENDING):
                if not is_codec_backend_ready(codec):
                    continue
            runnable.append(int(fid))
        return runnable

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

    def _page_runnable_ids(self) -> list[int]:
        return self._filter_runnable_ids(self._current_page_file_ids())

    def _queue_runnable_ids(self) -> list[int]:
        return self._filter_runnable_ids(self._all_queue_file_ids())

    def _resolve_run_targets(self) -> tuple[list[int], str]:
        """Retourne (ids prêts à traiter, batch_kind) sans surbrigner le tableau."""
        highlighted = self._get_highlighted_file_ids()
        if highlighted:
            # sélection explicite : les fichiers déjà traités sont refaits (autre qualité, essai…)
            return self._filter_runnable_ids(highlighted, include_done=True), "selected"
        if self._run_scope == "page":
            return self._page_runnable_ids(), "selected"
        return self._queue_runnable_ids(), "lot"

    def _run_target_file_ids(self) -> list[int]:
        """Ids pour preview — surbrillance runnable ou file / page entière."""
        highlighted = self._get_highlighted_file_ids()
        if highlighted:
            return highlighted
        if self._run_scope == "page":
            return self._current_page_file_ids()
        return self._all_queue_file_ids()

    def _get_send_highlighted_file_ids(self) -> list[int]:
        """Fichiers surlignés pour Send (inclut done)."""
        ids: list[int] = []
        files_by_id = self._files_by_id()
        for fid in self._get_selected_ids():
            row = files_by_id.get(fid)
            if row and row.get("entry_kind") != ENTRY_FOLDER:
                ids.append(fid)
        return ids

    def _send_scope_file_ids(self) -> list[int]:
        """Cible Send : surbrillance, page virtuelle, ou toute la file."""
        highlighted = self._get_send_highlighted_file_ids()
        if highlighted:
            return highlighted
        if self._run_scope == "page":
            return self._current_page_file_ids()
        return self._all_queue_file_ids()

    def _sync_run_button_label(self) -> None:
        run_ids, batch_kind = self._resolve_run_targets()
        if self._encode_cols:
            base, queue_lbl, sel_lbl = "Encode", tr("Encode queue"), tr("Encode selection")
        else:
            base, queue_lbl, sel_lbl = "Decode", tr("Decode queue"), tr("Decode selection")
        if batch_kind == "selected" and run_ids:
            self.btn_run.setText(f"▶ {sel_lbl} ({len(run_ids)})")
        elif run_ids:
            self.btn_run.setText(f"▶ {queue_lbl} ({len(run_ids)})")
        else:
            self.btn_run.setText(f"▶ {base}")

    def _apply_run_scope(self, scope: str | None) -> None:
        """Scope virtuel (queue / page) sans sélectionner des milliers de lignes."""
        self._setting_run_scope = True
        try:
            self._run_scope = scope
            if self.table.selectionModel().hasSelection():
                self.table.clearSelection()
        finally:
            self._setting_run_scope = False
        self._update_action_buttons()

    def _select_all_for_run(self) -> None:
        self._apply_run_scope(None)

    def _select_page_for_run(self) -> None:
        self._apply_run_scope("page")

    def _on_abort_clicked(self) -> None:
        if not self._encode_cols and self._preview_worker_running():
            self._stop_preview_worker()
            self._finish_preview_session()
            return
        self.abort_requested.emit()

    def _on_pause_clicked(self) -> None:
        self.pause_requested.emit()

    def set_job_paused(self, paused: bool) -> None:
        self._job_paused = paused
        if hasattr(self, "btn_pause"):
            self.btn_pause.setText(tr("Resume") if paused else tr("Pause"))
        self.btn_run.set_paused(paused)

    def _aggressive_unlocked(self) -> bool:
        return True  # SMALL / STANDARD / HD toujours proposés (plus de mode ADVANCED)

    def _high_fidelity_unlocked(self) -> bool:
        return True

    def _profile_unlock_flags(self) -> tuple[bool, bool]:
        return self._aggressive_unlocked(), self._high_fidelity_unlocked()

    def _on_workers_changed(self, value: int) -> None:
        cfg = load_config()
        cfg["parallel_workers"] = int(value)
        save_config(cfg)

    def _on_decode_format_changed(self, _index: int) -> None:
        if not getattr(self, "decode_format_combo", None):
            return
        fmt = self.decode_format_combo.currentData()
        if not fmt:
            return
        cfg_key = self._decode_format_cfg_key or "decode_book_format"
        cfg = load_config()
        cfg[cfg_key] = str(fmt)
        save_config(cfg)
        self._queue_snapshot = None
        self.refresh()                  # les lignes sans choix propre affichent la nouvelle sortie par défaut

    def _on_cover_full_toggled(self, on: bool) -> None:
        cfg = load_config()
        cfg["decode_trace_e_cover_full"] = bool(on)
        save_config(cfg)

    def _update_decode_format_sidebar(self, codec: str | None) -> None:
        if getattr(self, "cb_cover_full", None) is not None:
            self.cb_cover_full.setVisible(codec == "TRACE-E")
        holder = getattr(self, "decode_format_holder", None)
        combo = getattr(self, "decode_format_combo", None)
        if holder is None or combo is None:
            return
        spec = DECODE_FORMAT_OPTIONS.get(codec or "")
        if not spec:
            holder.setVisible(False)
            self._decode_format_cfg_key = None
            return
        cfg_key, options = spec
        self._decode_format_cfg_key = cfg_key
        combo.blockSignals(True)
        combo.clear()
        for label, value in options:
            combo.addItem(label, value)
        fmt_val = load_config().get(cfg_key, options[0][1])
        idx = combo.findData(fmt_val)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)
        if codec == "TRACE-B":
            combo.setToolTip(
                tr("PDF : fac-similé refait avec la mise en page d'origine.\n"
                "EPUB : livre reconstruit depuis cette mise en page.\n"
                "PDF + EPUB : les deux, depuis la même notice.")
            )
        elif codec == "TRACE-E":
            combo.setToolTip(
                tr("Livre restauré en EPUB ou converti en PDF.\n"
                "PDF nécessite Calibre (ebook-convert).")
            )
        elif codec == "TRACE-D":
            combo.setToolTip(tr("Document admin restauré en PDF (Typst) ou DOCX."))
        holder.setVisible(True)

    def _init_open_outputs_menu(self) -> None:
        self._open_outputs_menu.clear()
        for label, folder in (
            ("Encoded", ENCODED),
            ("Decoded", DECODED),
            ("Archived", ARCHIVED),
        ):
            act = self._open_outputs_menu.addAction(label)
            act.setToolTip(str(folder.resolve()))
            act.triggered.connect(
                lambda _checked=False, path=folder: self._open_folder(path),
            )

    def _location_file_for_row(self, row: dict | None) -> Path | None:
        if not row:
            return None
        if row.get("state") == "done" and row.get("output_dir"):
            out = Path(str(row["output_dir"]))
            if out.suffix:
                if out.exists():
                    return out
                if self._encode_cols:
                    resolved = resolve_encode_output_path(row)
                    if resolved is not None and resolved.exists():
                        return resolved
                return out
        src = resolve_file_path(row)
        if src is not None:
            return src
        full = row.get("full_path")
        if full:
            p = Path(str(full))
            if p.is_file():
                return p
        return None

    def _location_folder_for_row(self, row: dict | None) -> Path | None:
        if not row:
            return None
        if row.get("state") == "done" and row.get("output_dir"):
            out = Path(str(row["output_dir"]))
            if out.suffix:
                return out.parent
            if out.is_dir():
                return out
        folder = row.get("path")
        if folder:
            p = Path(str(folder))
            if p.is_dir():
                return p
        full = row.get("full_path")
        if full:
            parent = Path(str(full)).parent
            if parent.is_dir():
                return parent
        return None

    def _open_location_for_file_ids(self, file_ids: list[int]) -> None:
        files_by_id = self._files_by_id()
        opened = 0
        seen: set[str] = set()
        for fid in file_ids:
            row = files_by_id.get(fid)
            target = self._location_file_for_row(row)
            if target is not None:
                key = str(target)
                if key in seen:
                    continue
                seen.add(key)
                if reveal_path_in_explorer(target):
                    opened += 1
                continue
            folder = self._location_folder_for_row(row)
            if folder is None:
                continue
            key = str(folder.resolve())
            if key in seen:
                continue
            seen.add(key)
            self._open_folder(folder)
            opened += 1
        if opened <= 0:
            self.log.emit("warn", tr("Emplacement introuvable"))

    def _source_paths_for_file_ids(
        self,
        file_ids: list[int],
        *,
        verify_disk: bool = True,
    ) -> list[str]:
        files_by_id = self._files_by_id()
        paths: list[str] = []
        for fid in file_ids:
            row = files_by_id.get(fid)
            if not row or row.get("entry_kind") == ENTRY_FOLDER:
                continue
            if row.get("state") == "done":
                continue
            p = resolve_file_path(row)
            if p is None:
                continue
            if verify_disk and not p.is_file():
                continue
            paths.append(str(p.resolve()))
        return paths

    def _pending_send_file_ids(self, file_ids: list[int]) -> list[int]:
        files_by_id = self._files_by_id()
        out: list[int] = []
        seen: set[int] = set()
        for fid in file_ids:
            row = files_by_id.get(fid)
            if not row:
                continue
            if row.get("entry_kind") == ENTRY_FOLDER:
                for child in files_by_id.values():
                    cid = child.get("id")
                    if (
                        child.get("parent_id") == fid
                        and child.get("entry_kind") != ENTRY_FOLDER
                        and child.get("state") != "done"
                        and cid is not None
                    ):
                        icid = int(cid)
                        if icid not in seen:
                            seen.add(icid)
                            out.append(icid)
                continue
            if row.get("state") == "done":
                continue
            if fid not in seen:
                seen.add(fid)
                out.append(fid)
        return out

    def _dedupe_paths(self, paths: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in paths:
            if raw in seen:
                continue
            seen.add(raw)
            out.append(raw)
        return out

    def _paper_paths_for_file_ids(
        self,
        file_ids: list[int],
        *,
        verify_disk: bool = True,
    ) -> list[str]:
        if not self._encode_cols:
            return self._notice_paths_for_file_ids(file_ids, verify_disk=verify_disk)
        done_paths = self._output_paths_for_file_ids(
            self._encode_send_file_ids(file_ids),
            verify_disk=verify_disk,
        )
        pending_paths = self._source_paths_for_file_ids(
            self._pending_send_file_ids(file_ids),
            verify_disk=verify_disk,
        )
        return self._dedupe_paths(done_paths + pending_paths)

    def _archive_paths_for_file_ids(
        self,
        file_ids: list[int],
        *,
        verify_disk: bool = True,
    ) -> list[str]:
        if not self._encode_cols:
            return self._notice_paths_for_file_ids(file_ids, verify_disk=verify_disk)
        done_paths = self._output_paths_for_file_ids(
            self._encode_send_file_ids(file_ids),
            verify_disk=verify_disk,
        )
        pending_paths = self._source_paths_for_file_ids(
            self._pending_send_file_ids(file_ids),
            verify_disk=verify_disk,
        )
        return self._dedupe_paths(done_paths + pending_paths)

    def _context_file_ids(self, row: int) -> list[int]:
        scope = self._context_send_scope_ids(row)
        files_by_id = self._files_by_id()
        return [
            int(fid)
            for fid in scope
            if files_by_id.get(fid, {}).get("entry_kind") != ENTRY_FOLDER
        ]

    def _send_target_count(self) -> int:
        scope = self._send_scope_file_ids()
        files_by_id = self._files_by_id()
        return sum(
            1
            for fid in scope
            if files_by_id.get(fid, {}).get("entry_kind") != ENTRY_FOLDER
        )

    def _rebuild_send_menu(self) -> None:
        self._send_menu.clear()
        scope_ids = self._send_scope_file_ids()
        entries: list[tuple[str, str]] = [("paper", tr("Send to Paper Data"))]
        if self._encode_cols:
            entries.append(("decode", tr("Send to decode")))
        entries.append(("archive", tr("Send to archive")))
        for key, label in entries:
            if key == "folder":
                n = len(self._folder_send_file_ids(scope_ids))
                enabled = self.queue_mode == MODE_ENCODE and (self._busy or n > 0)
            else:
                n = len(self._send_paths_for_ids(key, scope_ids, verify_disk=False))
                enabled = self._send_action_enabled(key, n)
            if not enabled:
                continue
            text = f"{label} ({n})" if n > 0 else label
            act = self._send_menu.addAction(text)
            act.triggered.connect(
                lambda _checked=False, a=key, ids=list(scope_ids): self._trigger_send_action(
                    a, ids,
                ),
            )

    def _send_action_enabled(self, action: str, count: int) -> bool:
        if self._busy:
            return False
        if count <= 0:
            return False
        if action == "decode":
            return self.queue_mode == MODE_ENCODE
        return True

    def _ensure_advanced_overlay(self) -> AdvancedOverlay:
        if self._advanced_overlay is None:
            host = self.window()
            self._advanced_overlay = AdvancedOverlay(host)
            self.cb_unlock_aggressive = self._advanced_overlay.cb_unlock_aggressive
            self.cb_unlock_high_fidelity = self._advanced_overlay.cb_unlock_high_fidelity
            self.cb_unlock_aggressive.toggled.connect(self._on_aggressive_unlock_toggled)
            self.cb_unlock_high_fidelity.toggled.connect(self._on_high_fidelity_unlock_toggled)
        return self._advanced_overlay

    def _open_advanced_overlay(self) -> None:
        overlay = self._ensure_advanced_overlay()
        cfg = load_config()
        overlay.cb_unlock_aggressive.blockSignals(True)
        overlay.cb_unlock_high_fidelity.blockSignals(True)
        overlay.cb_unlock_aggressive.setChecked(bool(cfg.get("aggressive_unlocked")))
        overlay.cb_unlock_high_fidelity.setChecked(bool(cfg.get("high_fidelity_unlocked")))
        overlay.cb_unlock_aggressive.blockSignals(False)
        overlay.cb_unlock_high_fidelity.blockSignals(False)
        overlay.open_overlay()

    def _open_folder(self, folder: Path) -> None:
        ensure_runtime_dirs()
        folder.mkdir(parents=True, exist_ok=True)
        url = QUrl.fromLocalFile(str(folder.resolve()))
        if not QDesktopServices.openUrl(url):
            self.log.emit("warn", tr("Impossible d'ouvrir : {0}").format(folder))

    def _on_aggressive_unlock_toggled(self, checked: bool) -> None:
        cfg = load_config()
        cfg["aggressive_unlocked"] = checked
        save_config(cfg)
        if not checked:
            for f in list_files(self.queue_mode):
                if f.get("compression_profile") != AGGRESSIVE_PROFILE_KEY:
                    continue
                fid = f.get("id")
                if fid is not None:
                    update_file(int(fid), mode=self.queue_mode, compression_profile=DEFAULT_PROFILE)
            self.log.emit("info", tr("Mode Agressif masqué — profils repassés en Qualité"))
        else:
            self.log.emit("ok", tr("Mode Agressif disponible dans Qualité"))
        self._rebuild_sidebar_quality_keys()
        self._queue_snapshot = None
        self.refresh()

    def _on_high_fidelity_unlock_toggled(self, checked: bool) -> None:
        cfg = load_config()
        cfg["high_fidelity_unlocked"] = checked
        save_config(cfg)
        if not checked:
            for f in list_files(self.queue_mode):
                if f.get("compression_profile") != HIGH_FIDELITY_PROFILE_KEY:
                    continue
                fid = f.get("id")
                if fid is not None:
                    update_file(
                        int(fid),
                        mode=self.queue_mode,
                        compression_profile=DEFAULT_PROFILE,
                        star_rating=DEFAULT_STAR_RATING,
                    )
            self.log.emit("info", tr("Haute fidélité masquée — profils repassés en Qualité (standard)"))
        else:
            self.log.emit("ok", tr("Haute fidélité disponible dans Qualité"))
        self._rebuild_sidebar_quality_keys()
        self._queue_snapshot = None
        self.refresh()

    def _profile_keys_for_folder(self) -> list[str]:
        return [
            k
            for k in visible_folder_profile_keys(
                aggressive_unlocked=self._aggressive_unlocked(),
                high_fidelity_unlocked=self._high_fidelity_unlocked(),
            )
            if k != PER_FILE_PROFILE
        ]

    def _profile_keys_for_file(self, codec: str | None = None) -> list[str]:
        if codec and codec_supports_quality(codec):
            return visible_profile_keys_for_codec(
                codec,
                aggressive_unlocked=self._aggressive_unlocked(),
                high_fidelity_unlocked=self._high_fidelity_unlocked(),
            )
        return visible_profile_keys(
            aggressive_unlocked=self._aggressive_unlocked(),
            high_fidelity_unlocked=self._high_fidelity_unlocked(),
        )

    def _profile_keys_for_codec(self, codec: str | None) -> list[str]:
        return self._profile_keys_for_file(codec)

    def _ensure_sidebar_quality_widget(self, mode: str) -> None:
        """mode: 'stars' | 'trace_e'"""
        if not self._encode_cols or not hasattr(self, "_sidebar_quality_holder"):
            return
        if self._sidebar_quality_mode == mode:
            return
        while self._sidebar_quality_layout.count():
            item = self._sidebar_quality_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        if mode == "trace_e":
            self.sidebar_quality = TraceEQualityCellWidget(
                file_id=0,
                on_profile_change=self._on_sidebar_profile_changed,
                on_collective_toggle=self._on_sidebar_collective_toggle,
            )
            self.sidebar_quality.setToolTip(tr("TRACE-E : texte xz, sans perte"))
        else:
            self.sidebar_quality = QualityCellWidget(
                file_id=0,
                profile_keys=self._profile_keys_for_folder(),
                on_stars_change=self._on_batch_star_changed,
                on_profile_change=self._on_sidebar_profile_changed,
                on_collective_toggle=self._on_sidebar_collective_toggle,
            )
            self.sidebar_quality.setToolTip(
                tr("★ + profil de compression — clic sur le libellé pour changer de profil")
            )
        self._sidebar_quality_layout.addWidget(self.sidebar_quality)
        self._sidebar_quality_mode = mode

    def _quality_ui_mode_for_row(self, file_row: dict) -> str:
        if file_row.get("entry_kind") == ENTRY_FOLDER:
            return "stars"
        if is_trace_e_quality_codec(file_row.get("codec")):
            return "trace_e"
        return "stars"

    def _rebuild_sidebar_quality_keys(self) -> None:
        if not self._encode_cols or not hasattr(self, "sidebar_quality"):
            return
        f = self._files_by_id().get(self._selected_id) if self._selected_id else None
        if f and f.get("entry_kind") == ENTRY_FOLDER:
            keys = self._profile_keys_for_folder()
        elif f:
            keys = self._profile_keys_for_codec(f.get("codec"))
        else:
            keys = self._profile_keys_for_file()
        self.sidebar_quality.set_profile_keys(keys)

    def _on_export_layout_changed(self, _index: int) -> None:
        if not hasattr(self, "export_layout_combo"):
            return
        val = self.export_layout_combo.currentData()
        if not val:
            return
        cfg = load_config()
        cfg["encode_output_layout"] = val
        save_config(cfg)

    def _on_sidebar_profile_changed(self, _file_id: int, profile_key: str) -> None:
        if self._building or self._busy or not self._encode_cols:
            return
        ids = self._get_selected_ids() or self._pinned_selection
        if not ids:
            self.log.emit("warn", tr("Sélectionnez une ou plusieurs lignes pour appliquer la qualité"))
            return
        rows = self._files_by_id()
        folder_ids = [fid for fid in ids if rows.get(fid, {}).get("entry_kind") == ENTRY_FOLDER]
        file_ids = [fid for fid in ids if fid not in folder_ids]
        if folder_ids:
            self._apply_profile(folder_ids, profile_key)
        if file_ids and profile_key != PER_FILE_PROFILE:
            self._apply_profile(file_ids, profile_key)

    # ── vue partagée source / rendu ───────────────────────────
    def _render_key(self, f: dict, all_files: list[dict] | None = None) -> tuple[str, str, str] | None:
        """(clé du cache, chemin, profil) pour une image TRACE-I ; None sinon."""
        from pnakotus.codec_quality import trace_i_mode
        from pnakotus.gui.preview_thumb import _IMAGE_EXTS, resolve_file_path

        if f.get("entry_kind") == ENTRY_FOLDER or f.get("codec") != "TRACE-I":
            return None
        path = resolve_file_path(f)
        if path is None or path.suffix.lower() not in _IMAGE_EXTS or not path.is_file():
            return None
        prof = trace_i_mode(self._row_effective_profile(f, all_files or list(self._files_by_id().values())))
        return f"{path}|{path.stat().st_mtime_ns}|{prof}", str(path), prof

    @staticmethod
    def _court(prof: str) -> str:
        return {"low": "LOW", "aggressive": "SMALL", "compact": "SMALL", "high_fidelity": "HD"}.get(prof, "STANDARD")

    def _show_in_compare(self, f: dict, all_files: list[dict]) -> None:
        from pnakotus.gui.compare_view import load_image, placeholder_icon
        from pnakotus.gui.preview_thumb import _IMAGE_EXTS, resolve_file_path

        view = self.compare_view
        self._compare_fid = int(f["id"]) if f.get("id") is not None else None
        path = resolve_file_path(f)
        style = QApplication.style()
        rk = self._render_key(f, all_files)
        if path is not None and path.suffix.lower() in _IMAGE_EXTS and path.is_file():
            skey = f"{path}|{path.stat().st_mtime_ns}"
            img = self._source_cache.get(skey)
            if img is None:
                img = load_image(path)
                if len(self._source_cache) > 8:
                    self._source_cache.clear()
                self._source_cache[skey] = img
            if img is not None:
                if view.source_image() is not img:
                    view.set_source(img, tr('SOURCE · {0}').format(_fmt_kb(path.stat().st_size)))
                    self._encode_gallery_pixmaps[int(f["id"])] = QPixmap.fromImage(
                        img.scaled(256, 256, Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation))
                cached = self._render_cache.get(rk[0]) if rk else None
                if cached:
                    view.set_preview(cached[0], cached[1])
                else:
                    view.set_preview(None)
            else:
                view.clear(tr("Image illisible"))
        else:
            letter = str(f.get("type", "")).upper()
            sp = (QStyle.StandardPixmap.SP_MediaVolume if letter == "A" else
                  QStyle.StandardPixmap.SP_MediaPlay if letter in ("V", "Q") else
                  QStyle.StandardPixmap.SP_DirIcon if f.get("entry_kind") == ENTRY_FOLDER else
                  QStyle.StandardPixmap.SP_FileIcon)
            view.set_placeholder(placeholder_icon(style, sp), f.get("codec") or "")
        busy = self._render_worker is not None and self._render_worker.isRunning()
        if rk:
            done = rk[0] in self._render_cache
            self.btn_render.setText(tr("Rendu en cours…") if busy else
                                    tr('Aperçu du rendu ({0})').format(self._court(rk[2])) + (" ✓" if done else ""))
            self.btn_render.setEnabled(not busy and not done)
        else:
            self.btn_render.setText(tr("Aperçu du rendu"))
            self.btn_render.setEnabled(False)

    def _render_preview(self) -> None:
        from pnakotus.gui.compare_view import RenderPreviewWorker

        fid = self._selected_id if self._selected_id is not None else getattr(self, "_compare_fid", None)
        f = self._files_by_id().get(fid) if fid is not None else None
        if self._render_worker is not None and self._render_worker.isRunning():
            return
        rk = self._render_key(f) if f else None
        if not rk:
            self.log.emit("warn", tr("Aperçu du rendu : sélectionnez une image TRACE-I dans TO ENCODE"))
            return
        key, path, prof = rk
        self.btn_render.setText(tr("Rendu en cours…"))
        self.btn_render.setEnabled(False)
        self.log.emit("info", tr('Aperçu du rendu : {0} en {1}…').format(Path(path).name, self._court(prof)))
        w = RenderPreviewWorker(path, prof, key, self)
        w.done.connect(self._on_render_done)
        w.failed.connect(lambda msg, _k: (self.log.emit("warn", tr('Aperçu du rendu impossible : {0}').format(msg)),
                                          self._refresh_compare()))
        w.finished.connect(w.deleteLater)
        self._render_worker = w
        w.start()

    def _on_render_done(self, img, nbytes: int, key: str, secs: float) -> None:
        prof = key.rsplit("|", 1)[-1]
        label = f"{self._court(prof)} · {nbytes / 1024:.1f} KB"
        self._render_cache[key] = (img, label)
        self.log.emit("ok", tr('Aperçu du rendu prêt : notice {0:.1f} Ko ({1:.0f} s)').format(nbytes / 1024, secs))
        self._render_worker = None
        self._refresh_compare()

    def _refresh_compare(self) -> None:
        if self._render_worker is not None and not self._render_worker.isRunning():
            self._render_worker = None
        fid = self._selected_id if self._selected_id is not None else getattr(self, "_compare_fid", None)
        f = self._files_by_id().get(fid) if fid is not None else None
        if f:
            self._show_in_compare(f, list(self._files_by_id().values()))
            if self._overlay_alive():
                self._compare_window.view.copy_state_from(self.compare_view)

    def _open_compare_window(self) -> None:
        from pnakotus.gui.compare_view import open_overlay

        self._compare_window = open_overlay(self.compare_view, self.sidebar_widget)

    def _overlay_alive(self) -> bool:
        import shiboken6

        w = getattr(self, "_compare_window", None)
        return w is not None and shiboken6.isValid(w) and w.isVisible()

    def _open_target(self, f: dict) -> Path | None:
        """ENCODE : la source. DECODE : le fichier restauré s'il existe, sinon la notice."""
        if not self._encode_cols and f.get("state") == "done" and f.get("output_dir"):
            out = Path(f["output_dir"])
            if out.exists():
                return out
        raw = f.get("full_path") or (Path(f.get("path", "")) / f.get("name", ""))
        p = Path(raw)
        return p if p.exists() else None

    def _sync_open_buttons(self, f: dict | None) -> None:
        target = self._open_target(f) if f else None
        is_notice = target is not None and not self._encode_cols and target.suffix.lower() in (".pnak", ".pnaka")
        self.btn_open_file.setEnabled(target is not None and target.is_file() and not is_notice)
        self.btn_open_file.setToolTip(str(target) if target else "")
        self.btn_show_folder.setEnabled(target is not None)

    def _open_selected(self, *, reveal: bool) -> None:
        fid = self._selected_id if self._selected_id is not None else getattr(self, "_compare_fid", None)
        f = self._files_by_id().get(fid) if fid is not None else None
        target = self._open_target(f) if f else None
        if target is None:
            return
        if reveal:
            from pnakotus.gui.fs_reveal import reveal_path_in_explorer

            reveal_path_in_explorer(target)
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _open_compression_preview(self) -> None:
        from pnakotus.gui.compression_preview import CompressionPreviewDialog

        fid = self._selected_id
        f = self._files_by_id().get(fid) if fid is not None else None
        if not f:
            return
        path = f.get("full_path") or f.get("path")
        if not path or not Path(path).is_file():
            self.log.emit("warn", tr("Aperçu : fichier introuvable sur le disque"))
            return
        all_list = list(self._files_by_id().values())
        current = self._row_effective_profile(f, all_list)

        def choose(profile_key: str) -> None:
            self._apply_profile([fid], profile_key)
            self.log.emit("ok", tr('Aperçu : {0} → {1}').format(f.get('name'), ui_profile_label(f.get('codec'), profile_key)))

        CompressionPreviewDialog(path, f.get("codec"), current, choose, self).exec()

    def _on_sidebar_collective_toggle(self, _folder_id: int, collective: bool) -> None:
        if self._building or self._busy or self._selected_id is None:
            return
        row = self._files_by_id().get(self._selected_id)
        if not row or row.get("entry_kind") != ENTRY_FOLDER:
            return
        self._set_folder_collective_mode(self._selected_id, collective)

    def _folder_child_ids(self, folder_id: int) -> list[int]:
        return [
            int(f["id"])
            for f in self._cached_files_list()
            if f.get("parent_id") == folder_id and f.get("id") is not None
        ]

    def _set_folder_collective_mode(self, folder_id: int, collective: bool) -> None:
        rows = self._files_by_id()
        folder = rows.get(folder_id, {})
        if not folder or folder.get("entry_kind") != ENTRY_FOLDER:
            return

        if collective:
            all_list = list(rows.values())
            stars = effective_star_rating(folder, all_list)
            profile_key = folder.get("compression_profile", DEFAULT_PROFILE)
            if profile_key == PER_FILE_PROFILE:
                profile_key = profile_for_star_rating(stars)
            update_file(
                folder_id,
                mode=self.queue_mode,
                compression_profile=profile_key,
                star_rating=stars,
            )
            self.log.emit("info", tr("Notation collective du dossier — tous les fichiers héritent de cette qualité"))
        else:
            update_file(folder_id, mode=self.queue_mode, compression_profile=PER_FILE_PROFILE)
            self.log.emit("info", tr("Notation individuelle — chaque fichier du dossier peut avoir sa propre note"))

        self._invalidate_files_cache()
        self._queue_snapshot = None
        sync_ids = [folder_id, *self._folder_child_ids(folder_id)]
        updated = self._files_by_id().get(folder_id, folder)
        all_list = list(self._files_by_id().values())
        stars = effective_star_rating(updated, all_list)
        if collective:
            pk = updated.get("compression_profile", DEFAULT_PROFILE)
            self._sync_quality_widgets(sync_ids, stars=stars, profile_key=pk, collective_mode=True)
        else:
            self._sync_quality_widgets(
                sync_ids, profile_key=PER_FILE_PROFILE, collective_mode=False,
            )
        if self._selected_id == folder_id:
            if collective:
                self._sync_sidebar_quality_widget(
                    updated.get("compression_profile", DEFAULT_PROFILE),
                    stars=stars,
                )
            else:
                self._sync_sidebar_quality_widget(PER_FILE_PROFILE)

    def _row_effective_profile(self, file_row: dict, all_files: list[dict]) -> str | None:
        if file_row.get("entry_kind") == ENTRY_FOLDER:
            return file_row.get("compression_profile", DEFAULT_PROFILE)
        if not codec_supports_quality(file_row.get("codec")):
            return None
        return effective_compression_profile(file_row, all_files)

    def _add_title(self) -> str:
        return (
            tr("Add files to queue")
            if self._encode_cols
            else tr("Add notices to queue")
        )

    def _add_files(self) -> None:
        paths = pick_files(self, title=self._add_title())
        if not paths:
            return
        remember_browse_dir(paths[0])
        self._ingest(paths)

    def _ingest(self, paths: list[str]) -> None:
        before = len(list_files(self.queue_mode))
        added = add_paths(paths, mode=self.queue_mode)
        after = list_files(self.queue_mode)

        if self.queue_mode == MODE_ENCODE:
            folders_n = sum(1 for f in added if f.get("entry_kind") == ENTRY_FOLDER)
            files_n = sum(1 for f in added if f.get("entry_kind", "file") != ENTRY_FOLDER)
            choice_n = sum(1 for f in added if f.get("state") == "choice")
            bad_n = sum(1 for f in added if f.get("state") in ("unpnak", "reject"))
            if folders_n:
                self.log.emit("ok", tr('{0} dossier(s) ajouté(s)').format(folders_n))
            if files_n:
                self.log.emit("ok", tr('{0} fichier(s) ajouté(s)').format(files_n))
            if choice_n:
                self.log.emit(
                    "warn",
                    tr('{0} PDF/texte — choisissez TRACE-B (livre) ou TRACE-D (admin), lignes surlignées').format(choice_n),
                )
            if bad_n:
                self.log.emit("warn", tr('{0} fichier(s) non pris en charge').format(bad_n))
        else:
            ok_n = sum(1 for f in added if f.get("state") != "reject")
            bad_n = sum(1 for f in added if f.get("state") == "reject")
            if ok_n:
                self.log.emit("ok", tr('{0} notice(s) décodable(s) ajoutée(s)').format(ok_n))
            if bad_n:
                self.log.emit("warn", tr('{0} fichier(s) incompatible(s) — état NON, ignorés au décodage').format(bad_n))

        if not added and before == len(after):
            self.log.emit("warn", tr("Aucun élément nouveau (déjà en liste ou dossier vide ?)"))
        self._queue_snapshot = None
        self.refresh()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        md = event.mimeData()
        if md.hasUrls() or md.hasText() or md.hasFormat("text/uri-list"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        md = event.mimeData()
        if md.hasUrls() or md.hasText() or md.hasFormat("text/uri-list"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = paths_from_drop(event)
        if paths:
            self._on_drop(paths)
            event.acceptProposedAction()
        else:
            event.ignore()

    def _on_drop(self, paths: list[str]) -> None:
        self._ingest(paths)

    def _col(self, name: str) -> int:
        return {
            "path": 3,
            "size": 4,
            "notice": 5,
            "codec": 6,
            "quality": 7,
            "state": 8,
            "info": 9,
            "output": 10,
            "remove": 11,
        }[name]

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

    def _queue_signature(self, files: list[dict]) -> tuple:
        return tuple(
            (
                f.get("id"),
                f.get("entry_kind"),
                f.get("parent_id"),
                f.get("collapsed"),
                f.get("state"),
                f.get("codec"),
                f.get("ratio"),
                f.get("notice"),
                f.get("compression_profile"),
                f.get("star_rating"),
                f.get("checked"),
                f.get("queue_pos"),
                f.get("name"),
            )
            for f in files
        )

    def _page_count(self, total_rows: int | None = None) -> int:
        n = self._total_display_rows if total_rows is None else total_rows
        if n <= 0:
            return 1
        return (n + self._page_size - 1) // self._page_size

    def pagination_state(self) -> tuple[int, int, int, int]:
        total_pages = self._page_count()
        page = min(self._page + 1, total_pages)
        return page, total_pages, self._total_display_rows, self._page_size

    def set_page(self, page_1based: int) -> None:
        total_pages = self._page_count()
        new_page = max(0, min(page_1based - 1, total_pages - 1))
        if new_page == self._page:
            return
        self._page = new_page
        if self._run_scope == "page":
            self._run_scope = None
        self._bg_selected_rows = set()
        self.refresh()

    def _display_rows_sorted(self, files: list[dict], *, respect_collapse: bool = True) -> list[dict]:
        return display_rows(
            files,
            respect_collapse=respect_collapse,
            sort_mode=self._display_sort_mode if self._encode_cols else "import",
            sort_reverse=self._display_sort_reverse if self._encode_cols else False,
        )

    def _on_display_sort_mode(self, mode: str) -> None:
        self._display_sort_mode = mode
        if isinstance(self._table_header, EncodeTableHeaderView):
            self._table_header.set_sort_state(mode, self._display_sort_reverse)
        self._queue_snapshot = None
        self.refresh()

    def _on_display_sort_reverse(self) -> None:
        if isinstance(self._table_header, EncodeTableHeaderView):
            _, self._display_sort_reverse = self._table_header.sort_state()
        else:
            self._display_sort_reverse = not self._display_sort_reverse
        self._queue_snapshot = None
        self.refresh()

    def focus_folder_id(self, folder_id: int) -> bool:
        """Affiche la page du dossier lot et le sélectionne (page 1 si en tête)."""
        all_files = self._cached_files_list() if self._files_cache else list_files(self.queue_mode)
        visible = self._display_rows_sorted(all_files)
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
            self._bg_selected_rows = set()
            self.refresh()
        else:
            self._restore_selection([int(folder_id)])
            row = self._files_by_id().get(int(folder_id))
            if row:
                self._sync_sidebar_for_file_id(int(folder_id))
        return True

    def focus_file_id(self, file_id: int) -> bool:
        """Affiche la page contenant le fichier et le sélectionne."""
        all_files = self._cached_files_list() if self._files_cache else list_files(self.queue_mode)
        visible = self._display_rows_sorted(all_files)
        display_idx = None
        for i, f in enumerate(visible):
            if f.get("entry_kind") == ENTRY_FOLDER:
                continue
            if f.get("id") == file_id:
                display_idx = i
                break
        if display_idx is None:
            return False
        self._pending_focus_id = int(file_id)
        target_page = display_idx // self._page_size
        if target_page != self._page:
            self._page = target_page
            self._bg_selected_rows = set()
            self.refresh()
        else:
            self._restore_selection([int(file_id)])
            self._sync_sidebar_for_file_id(int(file_id))
            row = self._row_for_file_id(int(file_id))
            if row is not None:
                anchor = self.table.item(row, COL_PATH)
                if anchor is not None:
                    self.table.scrollToItem(anchor, QAbstractItemView.ScrollHint.PositionAtCenter)
            self._pending_focus_id = None
        return True

    def _row_for_file_id(self, file_id: int) -> int | None:
        for row in range(self.table.rowCount()):
            fid = self._row_file_id(row)
            if fid == file_id:
                return row
        return None

    def _apply_pending_focus(self) -> None:
        fid = self._pending_focus_id
        if fid is None:
            return
        self._restore_selection([fid])
        self._sync_sidebar_for_file_id(fid, multi_count=1)
        row = self._row_for_file_id(fid)
        if row is not None:
            anchor = self.table.item(row, COL_PATH)
            if anchor is not None:
                self.table.scrollToItem(anchor, QAbstractItemView.ScrollHint.PositionAtCenter)
        self._pending_focus_id = None

    def _emit_pagination(self) -> None:
        page, total_pages, total_rows, page_size = self.pagination_state()
        self.pagination_changed.emit(page, total_pages, total_rows, page_size)

    def _invalidate_files_cache(self) -> None:
        self._files_cache = None

    def _cached_files_list(self, *, force: bool = False) -> list[dict]:
        if force or self._files_cache is None:
            self._files_cache = list_files(self.queue_mode)
        return self._files_cache

    def _files_by_id(self, files: list[dict] | None = None) -> dict[int, dict]:
        rows = files if files is not None else self._cached_files_list()
        return {int(f["id"]): f for f in rows if f.get("id") is not None}

    def _widget_bg_columns(self) -> tuple[int, ...]:
        """Colonnes décorées à la sélection — pas Quality (widget interactif)."""
        return (
            COL_MOVE,
            COL_TYPE,
            COL_NAME,
            self._col("codec"),
            self._col("remove"),
        )

    def _schedule_refresh(self) -> None:
        """Évite refresh() synchrone pendant un clic widget (plantages Qt)."""
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _parent_profile(self, file_row: dict, files_by_id: dict[int, dict]) -> str | None:
        pid = file_row.get("parent_id")
        if pid is None:
            return None
        parent = files_by_id.get(int(pid))
        if parent and parent.get("entry_kind") == ENTRY_FOLDER:
            return parent.get("compression_profile", DEFAULT_PROFILE)
        return None

    def _is_folder_child(self, f: dict) -> bool:
        return f.get("parent_id") is not None and f.get("entry_kind") != ENTRY_FOLDER

    def _style_cell_widget(self, widget: QWidget, selected: bool) -> None:
        """Les cellules avec widget masquent la surbrillance Qt — on la peint à la main."""
        if isinstance(widget, (QualityCellWidget, TraceEQualityCellWidget)):
            return
        if widget.property("_pnak_sel") == selected:
            return
        widget.setProperty("_pnak_sel", selected)
        widget.setStyleSheet(
            f"background-color: {SEL_ROW_BG};" if selected else ""
        )

    def _apply_row_bg(self, row: int, f: dict) -> None:
        from PySide6.QtGui import QBrush

        sm = self.table.selectionModel()
        selected = bool(sm and sm.isRowSelected(row, self.table.rootIndex()))
        widget_cols = self._widget_bg_columns()
        if selected:
            for col in widget_cols:
                widget = self.table.cellWidget(row, col)
                if widget is not None:
                    self._style_cell_widget(widget, True)
            for col in range(self.table.columnCount()):
                if col in widget_cols:
                    continue
                item = self.table.item(row, col)
                if item is not None:
                    item.setBackground(QBrush())
            return

        for col in widget_cols:
            widget = self.table.cellWidget(row, col)
            if widget is not None:
                self._style_cell_widget(widget, False)

        is_choice = f.get("state") == "choice" or f.get("codec") in CODEC_CHOICE_PENDING
        is_child = self._is_folder_child(f)

        if is_choice:
            bg = CHOICE_ROW_BG
        elif f.get("id") is not None and int(f["id"]) in self._fresh_ids:
            bg = FRESH_ROW_BG
        elif f.get("state") == "done" and f.get("entry_kind") != ENTRY_FOLDER:
            bg = DONE_ROW_BG
        elif is_child:
            bg = CHILD_ROW_BG if row % 2 == 0 else CHILD_ROW_BG_ALT
        else:
            bg = None

        for col in range(self.table.columnCount()):
            item = self.table.item(row, col)
            if item is not None:
                item.setBackground(bg if bg else QBrush())

    def _row_file_at(self, row: int, files_by_id: dict[int, dict] | None = None) -> dict | None:
        fid = self._row_file_id(row)
        if fid is None:
            return None
        lookup = files_by_id if files_by_id is not None else self._files_by_id()
        return lookup.get(fid)

    def _sync_bg_selected_rows(self) -> None:
        sm = self.table.selectionModel()
        if sm is None:
            self._bg_selected_rows = set()
            return
        self._bg_selected_rows = {idx.row() for idx in sm.selectedRows()}

    def _update_selection_row_backgrounds(self) -> None:
        """Ne repeint que les lignes dont l'état sélectionné a changé (pas toute la table)."""
        sm = self.table.selectionModel()
        current: set[int] = set()
        if sm is not None:
            current = {idx.row() for idx in sm.selectedRows()}
        changed = self._bg_selected_rows ^ current
        self._bg_selected_rows = current
        if not changed:
            return
        files_by_id = self._files_by_id()
        for row in changed:
            f = self._row_file_at(row, files_by_id)
            if f:
                self._apply_row_bg(row, f)

    def _update_all_row_backgrounds(self) -> None:
        files_by_id = self._files_by_id()
        for row in range(self.table.rowCount()):
            f = self._row_file_at(row, files_by_id)
            if f:
                self._apply_row_bg(row, f)
        self._sync_bg_selected_rows()

    def _row_select(self, row: int, modifiers: Qt.KeyboardModifiers) -> None:
        self.table._apply_row_selection(row, modifiers)

    def _quality_row_select(self, row: int) -> None:
        """Clic Quality : garde la sélection multiple si la ligne en fait déjà partie."""
        sm = self.table.selectionModel()
        if sm is not None and sm.isRowSelected(row, self.table.rootIndex()):
            return
        self._row_select(row, Qt.NoModifier)

    def _quality_apply_targets(self, file_id: int) -> list[int]:
        """Étoile / profil : applique à toute la sélection si la ligne cliquée est dedans."""
        selected = self._get_selected_ids()
        if len(selected) > 1 and file_id in selected:
            return list(selected)
        return [file_id]

    def mark_fresh(self, paths: list) -> None:
        """Lignes des fichiers tout juste envoyés ici : surlignées en jaune jusqu'à ce qu'on clique dessus."""
        wanted = {str(Path(p).resolve()).lower() for p in paths}
        for f in list_files(self.queue_mode):
            raw = f.get("full_path") or str(Path(f.get("path", "")) / f.get("name", ""))
            try:
                key = str(Path(raw).resolve()).lower()
            except OSError:
                continue
            if key in wanted and f.get("id") is not None:
                self._fresh_ids.add(int(f["id"]))
        self._queue_snapshot = None
        self.refresh()

    def mark_fresh_ids(self, ids) -> None:
        """Lignes tout juste traitées : même jaune que les fichiers fraîchement envoyés."""
        self._fresh_ids.update(int(i) for i in ids)
        self._queue_snapshot = None
        self.refresh()

    def _unfresh_row(self, row: int) -> None:
        fid = self._row_file_id(row)
        if fid is not None and fid in self._fresh_ids:
            self._fresh_ids.discard(fid)
            f = self._row_file_at(row)
            if f is not None:
                self._apply_row_bg(row, f)

    def _on_table_cell_clicked(self, row: int, col: int) -> None:
        """Colonnes texte (chemin, état, taille…) : pas de widget, le clic doit sélectionner la ligne."""
        self._unfresh_row(row)
        if self.table.cellWidget(row, col) is not None:
            return
        self._row_select(row, QApplication.keyboardModifiers())

    def _child_indent(self, f: dict) -> int:
        return CHILD_INDENT_PX if self._is_folder_child(f) else 0

    def _set_type_cell(self, row: int, f: dict, letter: str, color: str) -> None:
        self.table.setCellWidget(
            row,
            COL_TYPE,
            IndentedTypeCell(
                letter,
                color,
                indent_px=self._child_indent(f),
                row=row,
                on_row_click=self._row_select,
            ),
        )

    def _display_size_text(self, f: dict) -> str:
        """Taille de l'entrée (source à l'encode, notice au décode)."""
        return str(f.get("size") or "")

    def _display_output_size_text(self, f: dict) -> str:
        """Taille de la sortie : notice à l'encode, fichier restauré au décode."""
        if f.get("state") != "done" or f.get("entry_kind") == ENTRY_FOLDER:
            return "—" if f.get("entry_kind") != ENTRY_FOLDER else ""
        if f.get("notice_size"):
            return str(f["notice_size"])
        out = f.get("output_dir")
        if out:
            try:
                from pnakotus.router import fmt_size

                p = Path(str(out))
                if p.is_file():
                    return fmt_size(p.stat().st_size)
            except OSError:
                pass
        return "✓"

    def _set_name_cell(self, row: int, f: dict, *, muted: bool = False) -> None:
        if f.get("entry_kind") == ENTRY_FOLDER:
            self.table.setCellWidget(
                row,
                COL_NAME,
                FolderNameCell(
                    self._icon_dir,
                    f.get("name", ""),
                    int(f.get("child_count") or 0),
                    collapsed=bool(f.get("collapsed")),
                    folder_id=int(f["id"]),
                    on_toggle=self._toggle_folder_row,
                    on_rename=self._rename_folder_row,
                    row=row,
                    on_row_click=self._row_select,
                ),
            )
            return
        icon = self._icon_file
        text = f.get("name", "")
        indent = self._child_indent(f)
        muted = muted or self._is_folder_child(f) or f.get("state") == "done"
        self.table.setCellWidget(
            row,
            COL_NAME,
            IndentedNameCell(
                icon,
                text,
                indent_px=indent,
                muted=muted,
                row=row,
                on_row_click=self._row_select,
            ),
        )

    def _rename_folder_row(self, folder_id: int) -> None:
        if self._busy:
            return
        f = self._files_by_id().get(folder_id)
        if not f or f.get("entry_kind") != ENTRY_FOLDER:
            return
        current = str(f.get("name") or "")
        text, ok = QInputDialog.getText(
            self,
            tr("Rename folder"),
            tr("Folder name:"),
            text=current,
        )
        new_name = text.strip()
        if not ok or not new_name or new_name == current:
            return
        update_file(folder_id, mode=self.queue_mode, name=new_name)
        self._queue_snapshot = None
        self.refresh()
        self.log.emit("info", tr('Dossier renommé : {0}').format(new_name))

    def _is_star_inherited(self, file_row: dict, files_by_id: dict[int, dict] | None = None) -> bool:
        if not self._is_folder_child(file_row):
            return False
        parent_prof = self._parent_profile(
            file_row,
            files_by_id if files_by_id is not None else self._files_by_id(),
        )
        return parent_prof is not None and parent_prof != PER_FILE_PROFILE

    def _detach_from_folder_batch_if_needed(self, file_ids: list[int]) -> bool:
        """Passe le dossier parent en « fichier par fichier » avant un réglage enfant individuel."""
        rows = self._files_by_id()
        parent_ids: set[int] = set()
        for fid in file_ids:
            row = rows.get(fid)
            if not row or row.get("entry_kind") == ENTRY_FOLDER:
                continue
            pid = row.get("parent_id")
            if pid is None:
                continue
            parent = rows.get(int(pid))
            if not parent or parent.get("entry_kind") != ENTRY_FOLDER:
                continue
            if parent.get("compression_profile", DEFAULT_PROFILE) == PER_FILE_PROFILE:
                continue
            parent_ids.add(int(pid))
        if not parent_ids:
            return False
        for pid in parent_ids:
            update_file(pid, mode=self.queue_mode, compression_profile=PER_FILE_PROFILE)
        self._invalidate_files_cache()
        sync_ids: list[int] = []
        for pid in parent_ids:
            sync_ids.append(pid)
            sync_ids.extend(self._folder_child_ids(pid))
        self._sync_quality_widgets(
            sync_ids, profile_key=PER_FILE_PROFILE, collective_mode=False,
        )
        self.log.emit(
            "info",
            tr("Notation collective désactivée — ce fichier a sa propre note"),
        )
        return True

    def _quality_can_interact(self, file_row: dict) -> bool:
        """Fichiers avec réglage qualité (I/A/B/D/V) et dossiers en encode.

        Un fichier déjà traité reste réglable : on change le niveau puis on le relance."""
        if file_row.get("state") == "work":
            return False
        if not self._encode_cols:
            return False
        if file_row.get("entry_kind") == ENTRY_FOLDER:
            return True
        return codec_supports_quality(file_row.get("codec"))

    def _quality_cell_state(
        self,
        file_row: dict,
        all_files: list[dict],
        files_by_id: dict[int, dict],
    ) -> dict:
        is_folder = file_row.get("entry_kind") == ENTRY_FOLDER
        codec = file_row.get("codec", "")
        stars = effective_star_rating(file_row, all_files)
        interactive = self._quality_can_interact(file_row)
        if is_folder:
            profile_key = file_row.get("compression_profile", DEFAULT_PROFILE)
            per_file_mode = profile_key == PER_FILE_PROFILE
            inherited = False
            profile_keys = self._profile_keys_for_folder()
            if per_file_mode:
                display_profile = PER_FILE_PROFILE
            else:
                display_profile = profile_key
        elif not self._encode_cols:
            profile_key = self._row_effective_profile(file_row, all_files)
            if not profile_key:
                profile_key = file_row.get("compression_profile", DEFAULT_PROFILE)
            per_file_mode = False
            inherited = False
            profile_keys = []
            display_profile = profile_key
        elif not codec_supports_quality(codec):
            per_file_mode = False
            inherited = False
            profile_keys = []
            display_profile = ""
        else:
            parent_prof = self._parent_profile(file_row, files_by_id)
            inherited = parent_prof is not None and parent_prof != PER_FILE_PROFILE
            per_file_mode = False
            profile_key = file_row.get("compression_profile", DEFAULT_PROFILE)
            display_profile = (
                effective_compression_profile(file_row, all_files)
                if inherited
                else profile_key
            )
            profile_keys = self._profile_keys_for_codec(codec)
        neutral = display_profile == AGGRESSIVE_PROFILE_KEY
        profile_display = ""
        if display_profile:
            label_codec = None if is_folder else codec
            profile_display = ui_profile_label(label_codec, display_profile)
        return {
            "stars": stars,
            "profile_key": display_profile,
            "profile_display": profile_display,
            "per_file_mode": per_file_mode,
            "collective_mode": not per_file_mode,
            "inherited": inherited,
            "interactive": interactive,
            "neutral": neutral,
            "is_folder": is_folder,
            "profile_keys": profile_keys,
            "read_only": not interactive,
            "ui_mode": self._quality_ui_mode_for_row(file_row),
            "codec": codec,
        }

    def _ensure_output_cell(self, row: int, file_id: int, f: dict) -> None:
        """DECODE : menu du format de sortie de la ligne (livres, documents) ; « — » pour les autres codecs."""
        col = self._col("output")
        spec = DECODE_FORMAT_OPTIONS.get(f.get("codec") or "")
        if not spec or f.get("entry_kind") == ENTRY_FOLDER:
            self.table.removeCellWidget(row, col)
            self.table.setItem(row, col, QTableWidgetItem("—"))
            return
        cfg_key, options = spec
        chosen = f.get("output_format")
        value = chosen or load_config().get(cfg_key, options[0][1])
        busy = f.get("state") == "work"
        widget = self.table.cellWidget(row, col)
        if not (isinstance(widget, QComboBox) and widget.property("file_id") == file_id):
            widget = QComboBox()
            widget.setFocusPolicy(Qt.NoFocus)
            for label, data in options:
                widget.addItem(label, data)
            widget.setProperty("file_id", file_id)
            widget.activated.connect(lambda _i, cb=widget: self._on_row_output_activated(cb))
            self.table.setItem(row, col, QTableWidgetItem(""))
            self.table.setCellWidget(row, col, widget)
        widget.blockSignals(True)
        idx = widget.findData(value)
        widget.setCurrentIndex(idx if idx >= 0 else 0)
        widget.blockSignals(False)
        widget.setEnabled(not busy)
        widget.setToolTip(tr("Choisi pour ce fichier") if chosen else tr("Sortie par défaut (réglage à droite)"))

    def _on_row_output_activated(self, combo: QComboBox) -> None:
        if self._building:
            return
        file_id = combo.property("file_id")
        fmt = combo.currentData()
        if file_id is None or not fmt:
            return
        current = self._files_by_id().get(int(file_id), {})
        if current.get("state") == "work":
            return
        fields: dict = {"output_format": fmt}
        if current.get("state") in ("done", "error", "failed"):
            fields.update(state="queue", error=None)     # nouvelle sortie : à redécoder
        update_file(int(file_id), mode=self.queue_mode, **fields)
        self._queue_snapshot = None
        self.refresh()

    def _ensure_quality_cell(
        self,
        row: int,
        file_id: int,
        file_row: dict,
        all_files: list[dict],
        files_by_id: dict[int, dict],
    ) -> None:
        col = self._col("quality")
        state = self._quality_cell_state(file_row, all_files, files_by_id)
        interactive = state["interactive"]
        on_row = (lambda r=row: self._quality_row_select(r)) if row >= 0 else None
        handlers = dict(
            on_stars_change=self._on_row_star_changed if interactive else None,
            on_profile_change=self._on_row_profile_changed if interactive else None,
            on_collective_toggle=(
                self._on_row_collective_toggle
                if state["is_folder"] and self._encode_cols
                else None
            ),
            on_row_select=on_row,
        )
        widget = self.table.cellWidget(row, col)
        ui_mode = state["ui_mode"]
        trace_e_row = ui_mode == "trace_e"
        if (
            trace_e_row
            and isinstance(widget, TraceEQualityCellWidget)
            and widget.property("file_id") == file_id
        ):
            widget.set_handlers(**handlers)
            widget.update_state(
                profile_key=state["profile_key"],
                collective_mode=state["collective_mode"],
                inherited=state["inherited"],
                read_only=state["read_only"],
            )
            return
        if (
            not trace_e_row
            and isinstance(widget, QualityCellWidget)
            and widget.property("file_id") == file_id
        ):
            widget.set_profile_keys(state["profile_keys"])
            widget.set_handlers(**handlers)
            widget.update_state(
                stars=state["stars"],
                profile_key=state["profile_key"],
                profile_display=state.get("profile_display"),
                collective_mode=state["collective_mode"],
                inherited=state["inherited"],
                neutral=state["neutral"],
                read_only=state["read_only"],
            )
            return
        if trace_e_row:
            w = TraceEQualityCellWidget(
                file_id=file_id,
                profile_key=state["profile_key"],
                is_folder=state["is_folder"],
                collective_mode=state["collective_mode"],
                inherited=state["inherited"],
                read_only=state["read_only"],
                row=row,
                on_profile_change=handlers.get("on_profile_change"),
                on_collective_toggle=handlers.get("on_collective_toggle"),
                on_row_select=handlers.get("on_row_select"),
            )
        else:
            w = QualityCellWidget(
                file_id=file_id,
                stars=state["stars"],
                profile_key=state["profile_key"],
                profile_keys=state["profile_keys"],
                is_folder=state["is_folder"],
                collective_mode=state["collective_mode"],
                inherited=state["inherited"],
                read_only=state["read_only"],
                neutral=state["neutral"],
                row=row,
                on_stars_change=handlers.get("on_stars_change"),
                on_profile_change=handlers.get("on_profile_change"),
                on_collective_toggle=handlers.get("on_collective_toggle"),
                on_row_select=handlers.get("on_row_select"),
            )
        w.setProperty("file_id", file_id)
        self.table.setCellWidget(row, col, w)

    def _sync_quality_widgets(
        self,
        file_ids: list[int],
        *,
        stars: int | None = None,
        profile_key: str | None = None,
        neutral: bool = False,
        per_file_mode: bool | None = None,
        collective_mode: bool | None = None,
    ) -> None:
        targets = set(file_ids)
        col = self._col("quality")
        files_by_id = self._files_by_id()
        all_files = list(files_by_id.values())
        for row in range(self.table.rowCount()):
            widget = self.table.cellWidget(row, col)
            if not isinstance(widget, (QualityCellWidget, TraceEQualityCellWidget)):
                continue
            fid = widget.property("file_id")
            if fid not in targets:
                continue
            file_row = files_by_id.get(int(fid), {})
            if not file_row:
                continue
            state = self._quality_cell_state(file_row, all_files, files_by_id)
            if stars is not None:
                state["stars"] = stars
            if profile_key is not None:
                state["profile_key"] = profile_key
                state["neutral"] = profile_key == AGGRESSIVE_PROFILE_KEY
            if collective_mode is not None:
                state["collective_mode"] = collective_mode
                state["per_file_mode"] = not collective_mode
                if not collective_mode:
                    state["profile_key"] = PER_FILE_PROFILE
            elif per_file_mode is not None:
                state["per_file_mode"] = per_file_mode
                state["collective_mode"] = not per_file_mode
                if per_file_mode:
                    state["profile_key"] = PER_FILE_PROFILE
            if neutral:
                state["neutral"] = True
            widget.update_state(
                stars=state["stars"],
                profile_key=state["profile_key"],
                profile_display=state.get("profile_display"),
                collective_mode=state["collective_mode"],
                inherited=state["inherited"],
                neutral=state["neutral"],
                read_only=state["read_only"],
            )

    def _apply_stars(self, file_ids: list[int], rating: int) -> None:
        profile_key = profile_for_star_rating(rating)
        rows = self._files_by_id()
        folder_ids = [
            fid for fid in file_ids
            if rows.get(fid, {}).get("entry_kind") == ENTRY_FOLDER
        ]
        file_ids_only = [fid for fid in file_ids if fid not in folder_ids]
        if file_ids_only:
            self._detach_from_folder_batch_if_needed(file_ids_only)
        for fid in file_ids:
            row = rows.get(fid, {})
            if (
                row.get("entry_kind") == ENTRY_FOLDER
                and row.get("compression_profile") == PER_FILE_PROFILE
            ):
                update_file(fid, mode=self.queue_mode, star_rating=rating)
            else:
                update_file(
                    fid,
                    mode=self.queue_mode,
                    star_rating=rating,
                    compression_profile=profile_key,
                )
        self._invalidate_files_cache()
        self._queue_snapshot = None
        sync_ids = list(file_ids)
        for fid in folder_ids:
            folder = self._files_by_id().get(fid, {})
            if folder.get("compression_profile") != PER_FILE_PROFILE:
                sync_ids.extend(self._folder_child_ids(fid))
        self._sync_quality_widgets(sync_ids, stars=rating, profile_key=profile_key)
        if self._selected_id in file_ids:
            self._sync_sidebar_quality_widget(profile_key, stars=rating)

    def _on_row_star_changed(self, file_id: int, rating: int) -> None:
        if self._building or self._busy:
            return
        targets = self._quality_apply_targets(file_id)
        rows = self._files_by_id()
        children = [
            fid for fid in targets
            if rows.get(fid, {}).get("entry_kind") != ENTRY_FOLDER
            and rows.get(fid, {}).get("parent_id") is not None
        ]
        if children:
            self._detach_from_folder_batch_if_needed(children)
        self._apply_stars(targets, rating)

    def _on_batch_star_changed(self, _file_id: int, rating: int) -> None:
        if self._building or self._busy or not self._encode_cols:
            return
        ids = self._get_selected_ids() or self._pinned_selection
        if not ids:
            self.log.emit("warn", tr("Sélectionnez une ou plusieurs lignes pour appliquer la qualité"))
            if hasattr(self, "sidebar_quality"):
                self.sidebar_quality.update_state(stars=3, profile_key=DEFAULT_PROFILE)
            return
        self._apply_stars(ids, rating)

    def _toggle_folder_row(self, folder_id: int) -> None:
        if toggle_folder(folder_id, mode=self.queue_mode):
            self._queue_snapshot = None
            self.refresh()

    def _set_move_cell(self, row: int, file_id: int, rank_num: int) -> None:
        sm = self.table.selectionModel()
        checked = bool(sm and sm.isRowSelected(row))
        self.table.setCellWidget(row, COL_MOVE, SelectCellWidget(file_id, checked))

    def _sync_check_cells(self) -> None:
        """Les cases suivent la sélection des lignes ; l'en-tête coche / décoche tout."""
        sm = self.table.selectionModel()
        n_rows = self.table.rowCount()
        n_sel = 0
        for row in range(n_rows):
            w = self.table.cellWidget(row, COL_MOVE)
            on = bool(sm and sm.isRowSelected(row))
            n_sel += on
            if isinstance(w, SelectCellWidget):
                w.set_checked(on)
        hdr = self._table_header
        if hasattr(hdr, "set_check_state"):
            hdr.set_check_state(all_checked=n_rows > 0 and n_sel == n_rows,
                                partial=0 < n_sel < n_rows)

    def _on_header_check(self, state) -> None:
        if Qt.CheckState(state) == Qt.CheckState.Unchecked or (
            self.table.selectionModel() is not None
            and len(self.table.selectionModel().selectedRows()) == self.table.rowCount()
        ):
            self.table.clearSelection()
        else:
            self.table.selectAll()
        self._sync_check_cells()

    def _on_table_row_reorder(self, file_id: int, to_row: int, insert_after: bool) -> None:
        drop_fid = self._row_file_id(to_row)
        if drop_fid is not None:
            drop_row = self._files_by_id().get(drop_fid)
            drag_row = self._files_by_id().get(file_id)
            if (
                drop_row
                and drop_row.get("entry_kind") == ENTRY_FOLDER
                and drag_row
                and drag_row.get("entry_kind") != ENTRY_FOLDER
                and drag_row.get("state") == "done"
            ):
                n = attach_files_to_queue_folder(
                    self.queue_mode,
                    int(drop_fid),
                    [int(file_id)],
                )
                if n:
                    self._queue_snapshot = None
                    self.refresh()
                    self.log.emit(
                        "info",
                        tr('{0} → dossier {1}').format(drag_row.get('name', '?'), drop_row.get('name', '?')),
                    )
                else:
                    self.log.emit("warn", tr("Impossible de déposer dans ce dossier"))
                return
        all_visible = display_rows(list_files(self.queue_mode), respect_collapse=True)
        from_global = next(
            (i for i, f in enumerate(all_visible) if f.get("id") == file_id),
            None,
        )
        if from_global is None:
            return
        page_start = self._page * self._page_size
        to_global = page_start + to_row + (1 if insert_after else 0)
        to_global = max(0, min(to_global, len(all_visible)))
        if from_global < to_global:
            to_global -= 1
        to_global = max(0, min(to_global, len(all_visible) - 1))
        if from_global == to_global:
            return
        if move_queue_entry_to_display_index(file_id, to_global, mode=self.queue_mode, final_index=True):
            self._queue_snapshot = None
            self.refresh()
        else:
            self.log.emit(
                "info",
                tr("Impossible de déplacer ici (limite de liste ou autre dossier)"),
            )

    def _on_move_queue(self, file_id: int, direction: int) -> None:
        if move_queue_entry(file_id, direction, mode=self.queue_mode):
            self._queue_snapshot = None
            self.refresh()
        else:
            self.log.emit("info", tr("Impossible de déplacer plus loin dans la liste"))

    def _on_row_profile_changed(self, file_id: int, profile_key: str) -> None:
        if self._building or self._busy:
            return
        targets = self._quality_apply_targets(file_id)
        rows = self._files_by_id()
        if len(targets) == 1:
            row = rows.get(targets[0])
            if row and row.get("entry_kind") == ENTRY_FOLDER:
                if profile_key == PER_FILE_PROFILE:
                    self._set_folder_collective_mode(targets[0], False)
                    return
                self._apply_profile(targets, profile_key)
                return
        if profile_key != PER_FILE_PROFILE:
            children = [
                fid for fid in targets
                if rows.get(fid, {}).get("entry_kind") != ENTRY_FOLDER
                and rows.get(fid, {}).get("parent_id") is not None
            ]
            if children:
                self._detach_from_folder_batch_if_needed(children)
        self._apply_profile(targets, profile_key)

    def _on_row_collective_toggle(self, folder_id: int, collective: bool) -> None:
        if self._building or self._busy:
            return
        self._set_folder_collective_mode(folder_id, collective)

    @staticmethod
    def _codec_choice_variant(f: dict) -> str | None:
        """Menu de codec à proposer sur la ligne : à choisir (PDF, texte), ou déjà choisi mais encore modifiable
        (sauf pendant le traitement), comme la qualité. None : codec fixe."""
        codec = f.get("codec", "")
        if codec in CODEC_CHOICE_PENDING:
            return "pdf" if codec == "B/D/C" else "book"
        if f.get("state") == "work" or f.get("entry_kind") == ENTRY_FOLDER:
            return None
        name = str(f.get("name") or f.get("full_path") or "")
        suffix = Path(name).suffix.lower()
        if suffix == ".pdf" and codec in ("TRACE-B", "TRACE-D", "TRACE-C"):
            return "pdf"
        if suffix == ".epub" and codec in ("TRACE-E", "TRACE-B"):
            return "epub"
        if f.get("codec_user_chosen") and codec in ("TRACE-B", "TRACE-D"):
            return "book"
        return None

    def _ensure_codec_combo(self, row: int, file_id: int, codec: str, variant: str | None = None) -> None:
        col = self._col("codec")
        if variant is None:
            if codec not in CODEC_CHOICE_PENDING:
                self.table.removeCellWidget(row, col)
                return
            variant = "pdf" if codec == "B/D/C" else "book"
        widget = self.table.cellWidget(row, col)
        if (
            isinstance(widget, RowCodecCombo)
            and widget.property("file_id") == file_id
            and widget.variant() == variant
            and (widget.currentData() or "") == ("" if codec in CODEC_CHOICE_PENDING else codec)
        ):
            widget._row = row
            return
        combo = RowCodecCombo(
            self.table, row, variant=variant, on_before_open=self._pin_table_selection,
        )
        combo.setProperty("file_id", file_id)
        combo.blockSignals(True)
        idx = combo.findData(codec) if codec not in CODEC_CHOICE_PENDING else -1
        combo.setCurrentIndex(max(0, idx))
        combo.blockSignals(False)
        combo.activated.connect(lambda _i, cb=combo: self._on_row_codec_activated(cb))
        self.table.setCellWidget(row, col, combo)

    def _ensure_image_codec_combo(self, row: int, file_id: int, codec: str) -> None:
        col = self._col("codec")
        if codec not in IMAGE_SWITCHABLE_CODECS:
            return
        widget = self.table.cellWidget(row, col)
        if (
            isinstance(widget, RowCodecCombo)
            and widget.property("file_id") == file_id
            and widget.variant() == "image"
        ):
            widget._row = row
            idx = widget.findData(codec)
            widget.blockSignals(True)
            widget.setCurrentIndex(idx if idx >= 0 else 0)
            widget.blockSignals(False)
            return
        combo = RowCodecCombo(
            self.table, row, variant="image", on_before_open=self._pin_table_selection,
        )
        combo.setProperty("file_id", file_id)
        idx = combo.findData(codec)
        combo.blockSignals(True)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)
        combo.activated.connect(lambda _i, cb=combo: self._on_row_codec_activated(cb))
        self.table.setCellWidget(row, col, combo)

    def refresh_if_changed(self) -> None:
        reconcile_stale_done(self.queue_mode)
        if self.queue_mode == MODE_ENCODE:
            reconcile_selected_batches(self.queue_mode)
        files = list_files(self.queue_mode)
        sig = self._queue_signature(files)
        if sig == self._queue_snapshot:
            return
        self._queue_snapshot = sig
        self.refresh()

    def _on_row_codec_activated(self, combo: RowCodecCombo) -> None:
        if self._building:
            return
        file_id = combo.property("file_id")
        codec = combo.currentData()
        if file_id is None or not codec:      # l'id 0 (premier fichier de la file) est valide
            return
        type_map = {
            "TRACE-B": "B",
            "TRACE-D": "D",
            "TRACE-I": "I",
            "TRACE-C": "C",
            "TRACE-E": "E",
        }
        type_letter = type_map.get(codec)
        if not type_letter:
            return
        current = self._files_by_id().get(int(file_id), {})
        if current.get("state") == "work":
            return
        if current.get("codec") == codec and current.get("state") not in ("choice", "error", "failed"):
            return                                  # même codec : rien à refaire
        update_file(
            int(file_id),
            mode=self.queue_mode,
            codec=codec,
            type=type_letter,
            state="queue",
            cat="auto",
            codec_user_chosen=True,
            error=None,
        )
        self._queue_snapshot = None
        self.refresh()

    def _apply_profile(self, file_ids: list[int], profile_key: str) -> None:
        rows = self._files_by_id()
        folder_ids = [
            fid for fid in file_ids
            if rows.get(fid, {}).get("entry_kind") == ENTRY_FOLDER
        ]
        file_ids_only = [fid for fid in file_ids if fid not in folder_ids]
        if file_ids_only and profile_key != PER_FILE_PROFILE:
            self._detach_from_folder_batch_if_needed(file_ids_only)
        stars = star_for_profile(profile_key)
        neutral = profile_key == AGGRESSIVE_PROFILE_KEY
        for fid in file_ids:
            fields: dict = {"compression_profile": profile_key}
            if stars is not None:
                fields["star_rating"] = stars
            update_file(fid, mode=self.queue_mode, **fields)
        self._invalidate_files_cache()
        self._queue_snapshot = None
        sync_ids = list(file_ids)
        for fid in folder_ids:
            folder = self._files_by_id().get(fid, {})
            if folder.get("compression_profile") != PER_FILE_PROFILE:
                sync_ids.extend(self._folder_child_ids(fid))
        self._sync_quality_widgets(
            sync_ids,
            stars=stars,
            profile_key=profile_key,
            neutral=neutral,
            collective_mode=profile_key != PER_FILE_PROFILE,
        )
        if self._selected_id in file_ids:
            self._sync_sidebar_quality_widget(
                profile_key if not neutral else AGGRESSIVE_PROFILE_KEY,
                stars=stars,
            )

    def _pin_table_selection(self) -> None:
        self._pinned_selection = self._get_selected_ids()

    def _sync_sidebar_quality_widget(
        self,
        profile_key: str,
        *,
        stars: int | None = None,
    ) -> None:
        if not self._encode_cols or not hasattr(self, "sidebar_quality"):
            return
        if stars is None:
            stars = star_for_profile(profile_key) or 3
        neutral = profile_key == AGGRESSIVE_PROFILE_KEY
        collective = profile_key != PER_FILE_PROFILE
        self.sidebar_quality.update_state(
            stars=stars,
            profile_key=profile_key,
            collective_mode=collective,
            neutral=neutral,
            read_only=False,
            inherited=False,
        )

    def _get_selected_ids(self) -> list[int]:
        ids: list[int] = []
        for idx in self.table.selectionModel().selectedRows():
            fid = self._row_file_id(idx.row())
            if fid is not None:
                ids.append(fid)
        return ids

    def _get_highlighted_file_ids(self) -> list[int]:
        """Fichiers sélectionnés (hors dossiers ; les terminés compris, pour pouvoir les refaire)."""
        ids: list[int] = []
        rows = self._files_by_id()
        for fid in self._get_selected_ids():
            row = rows.get(fid)
            if not row or row.get("entry_kind") == ENTRY_FOLDER:
                continue
            ids.append(fid)
        return ids

    def _restore_selection(self, file_ids: list[int]) -> None:
        if not file_ids:
            return
        self.table.clearSelection()
        sm = self.table.selectionModel()
        for row in range(self.table.rowCount()):
            fid = self._row_file_id(row)
            if fid is not None and fid in file_ids:
                idx = self.table.model().index(row, COL_MOVE)
                sm.select(idx, QItemSelectionModel.Select | QItemSelectionModel.Rows)

    def done_count(self) -> int:
        """Fichiers traités encore affichés (pour allumer « Clear done »)."""
        return sum(1 for f in self._cached_files_list()
                   if f.get("state") == "done" and f.get("entry_kind") != ENTRY_FOLDER)

    def refresh(self) -> None:
        reconcile_stale_done(self.queue_mode)
        if self.queue_mode == MODE_ENCODE:
            reconcile_selected_batches(self.queue_mode)
        reconcile_decode_metadata(self.queue_mode)
        reconcile_encode_codecs(self.queue_mode)
        reconcile_encode_profiles(self.queue_mode)
        selected_ids = self._get_selected_ids()
        self._building = True
        self._invalidate_files_cache()
        all_files = self._cached_files_list(force=True)
        files_by_id = self._files_by_id(all_files)
        visible = self._display_rows_sorted(all_files)
        self._total_display_rows = len(visible)
        total_pages = self._page_count(self._total_display_rows)
        if self._page >= total_pages:
            self._page = max(0, total_pages - 1)
        page_start = self._page * self._page_size
        page_rows = visible[page_start : page_start + self._page_size]
        page_fids = {f.get("id") for f in page_rows}

        self.table.setRowCount(0)
        self.table.setRowCount(len(page_rows))

        for row, f in enumerate(page_rows):
            fid = f.get("id")
            is_folder = f.get("entry_kind") == ENTRY_FOLDER
            tc = TYPE_COLORS.get(f.get("type", "?"), "#888") if not is_folder else "#C9A227"

            is_child = self._is_folder_child(f)

            self._set_move_cell(row, int(fid), page_start + row + 1)

            letter = "📁" if is_folder else f.get("type", "?")
            tc = TYPE_COLORS.get(f.get("type", "?"), "#888") if not is_folder else "#C9A227"
            self._set_type_cell(row, f, letter, tc)

            self._set_name_cell(row, f)

            path_item = QTableWidgetItem(f.get("path", ""))
            path_item.setData(Qt.UserRole, fid)
            if is_child:
                path_item.setForeground(QColor("#999"))
            self.table.setItem(row, COL_PATH, path_item)
            self.table.setItem(row, self._col("size"), QTableWidgetItem(self._display_size_text(f)))
            out_item = QTableWidgetItem(self._display_output_size_text(f))
            if f.get("state") == "done":
                out_item.setForeground(QColor("#7FD49B"))
                if f.get("output_dir"):
                    out_item.setToolTip(str(f["output_dir"]))
            self.table.setItem(row, self._col("notice"), out_item)

            codec = f.get("codec", "")
            codec_col = self._col("codec")
            if self._encode_cols and codec in IMAGE_SWITCHABLE_CODECS:
                self.table.setItem(row, codec_col, QTableWidgetItem(""))
                self._ensure_image_codec_combo(row, fid, codec)
            elif (variant := self._codec_choice_variant(f)) is not None:
                self.table.setItem(row, codec_col, QTableWidgetItem(""))
                self._ensure_codec_combo(row, fid, codec, variant)
            else:
                self.table.removeCellWidget(row, codec_col)
                self.table.setItem(row, codec_col, QTableWidgetItem(codec))

            self._ensure_quality_cell(
                row,
                int(fid),
                f,
                all_files,
                files_by_id,
            )
            if not self._encode_cols:
                self._ensure_output_cell(row, int(fid), f)

            state = f.get("state", "queue")
            state_label = STATE_LABELS.get(state, state)
            st = QTableWidgetItem(state_label)
            st.setForeground(QColor(STATE_COLORS.get(state, "#888")))
            if f.get("error"):
                st.setToolTip(str(f["error"]))
            self.table.setItem(row, self._col("state"), st)

            if is_folder:
                info = f"{f.get('child_count', 0)} fich."
                path_tip = f.get("full_path") or f.get("path")
                if path_tip:
                    st.setToolTip(tr('Lot sur disque :\n{0}').format(path_tip))
            elif f.get("state") == "reject":
                info = f.get("error") or "NON"
            elif f.get("ratio"):
                info = f"{f['ratio']}%"
            else:
                info = f.get("notice") or "—"
            info_item = QTableWidgetItem(str(info))
            if f.get("state") in ("reject", "choice") or codec in CODEC_CHOICE_PENDING:
                info_item.setForeground(QColor("#E24B4A"))
            self.table.setItem(row, self._col("info"), info_item)

            self._apply_row_bg(row, f)

            rm_col = self._col("remove")
            btn = QPushButton("×")
            btn.setObjectName("removeBtn")
            btn.setProperty("file_id", fid)
            btn.clicked.connect(self._on_remove_btn)
            self.table.setCellWidget(row, rm_col, btn)

        self._building = False
        sm = self.table.selectionModel()
        if sm is not None:
            sm.blockSignals(True)
        selected_on_page = [sid for sid in selected_ids if sid in page_fids]
        try:
            self._restore_selection(selected_on_page)
            self._update_all_row_backgrounds()
        finally:
            if sm is not None:
                sm.blockSignals(False)
        if selected_on_page:
            self._sync_sidebar_for_file_id(
                selected_on_page[0],
                multi_count=len(selected_on_page),
            )
        elif self._selected_id is not None and self._selected_id in files_by_id:
            self._sync_sidebar_for_file_id(self._selected_id)
        else:
            self._selected_id = None
        if not self._queue_snapshot:
            self._queue_snapshot = self._queue_signature(all_files)
        self._update_action_buttons()
        self._update_send_controls()
        self._emit_pagination()
        self._apply_pending_focus()

    def _send_target_file_ids(self) -> list[int]:
        return self._send_scope_file_ids()

    def _encode_send_paths_for_scope(self, *, verify_disk: bool = True) -> list[str]:
        if not self._encode_cols:
            return []
        return self._output_paths_for_file_ids(
            self._encode_send_file_ids(self._send_scope_file_ids()),
            verify_disk=verify_disk,
        )

    def _decode_archive_send_paths_for_scope(self, *, verify_disk: bool = True) -> list[str]:
        return self._notice_paths_for_file_ids(
            self._send_scope_file_ids(),
            verify_disk=verify_disk,
        )

    def _paper_send_paths_for_scope(self, *, verify_disk: bool = True) -> list[str]:
        if self.queue_mode == MODE_ENCODE:
            return self._paper_paths_for_file_ids(
                self._send_scope_file_ids(),
                verify_disk=verify_disk,
            )
        return self._decode_archive_send_paths_for_scope(verify_disk=verify_disk)

    def _sync_sidebar_for_file_id(self, fid: int, *, multi_count: int = 1) -> dict | None:
        self._selected_id = fid
        files = {f["id"]: f for f in self._cached_files_list()}
        f = files.get(fid)
        if not f:
            return None
        name = f.get("name", "—")
        if multi_count > 1:
            name = f"{name}  (+{multi_count - 1} autre(s))"
        self.detail_name.setText(name)
        self.detail_path.setText(f.get("path", "—"))
        self.detail_path.setToolTip(f.get("path", ""))
        meta = f"Codec : {f.get('codec')}\nTaille : {f.get('size')}\nÉtat : {f.get('state')}\n"
        codec = f.get("codec", "")
        if hasattr(self, "btn_compression_preview"):
            from pnakotus.gui.compression_preview import supports_preview

            self.btn_compression_preview.setEnabled(
                multi_count == 1 and f.get("entry_kind") != ENTRY_FOLDER and supports_preview(codec)
            )
            self.btn_levels.setEnabled(self.btn_compression_preview.isEnabled())
        if codec_supports_quality(codec) or f.get("entry_kind") == ENTRY_FOLDER:
            all_list = list(files.values())
            pk = (
                effective_compression_profile(f, all_list)
                if f.get("parent_id") and codec_supports_quality(codec)
                else f.get("compression_profile", DEFAULT_PROFILE)
            )
            if f.get("entry_kind") == ENTRY_FOLDER:
                pk = f.get("compression_profile", DEFAULT_PROFILE)
            prof = self._row_effective_profile(f, all_list)
            label_codec = None if f.get("entry_kind") == ENTRY_FOLDER else codec
            if prof == AGGRESSIVE_PROFILE_KEY and label_codec not in ("TRACE-E", "TRACE-T"):
                meta += tr('Qualité : SMALL ({0})\n').format(quality_ratio_hint(label_codec, AGGRESSIVE_PROFILE_KEY))
            elif pk == PER_FILE_PROFILE:
                meta += tr("Quality : fichier par fichier\n")
            elif label_codec in ("TRACE-E", "TRACE-T"):
                pl = ui_profile_label(label_codec, pk)
                hint = quality_ratio_hint(label_codec, pk)
                meta += f"Mode : {pl} ({hint})\n"
                meta += f"{trace_e_quality_hint(pk) if label_codec == 'TRACE-E' else quality_detail_hint(label_codec)}\n"
            else:
                court = {"low": "LOW", "aggressive": "SMALL", "compact": "SMALL",
                         "high_fidelity": "HD"}.get(pk, "STANDARD")
                hint = quality_ratio_hint(label_codec, pk)
                meta += f"Qualité : {court} ({hint})\n"
        if f.get("output_dir"):
            batch_line = batch_folder_sidebar_line(f["output_dir"])
            if batch_line:
                meta += f"{batch_line}\n"
            meta += f"Sortie : {f['output_dir']}\n"
        if f.get("error"):
            meta += f"Erreur : {f['error']}\n"
        # dossier d'origine et taille sur une ligne ; le reste est dans les colonnes
        self.detail_path.setText(f"{f.get('path', '—')}  ·  {f.get('size') or '—'}")
        self.detail_meta.setText(tr('Erreur : {0}').format(f['error']) if f.get("error") else "")
        self.detail_meta.setVisible(bool(f.get("error")))
        self._sync_open_buttons(f)
        if self._encode_cols and hasattr(self, "compare_view"):
            self._show_in_compare(f, list(files.values()))
        elif not self._encode_cols:
            self._update_decode_proxy_viewer(f, int(fid))
        if self._encode_cols and hasattr(self, "sidebar_quality"):
            self._sync_sidebar_stars_profile(f, list(files.values()))
        elif not self._encode_cols:
            self._update_decode_format_sidebar(codec if f.get("entry_kind") != ENTRY_FOLDER else None)
        return f

    def _sync_sidebar_stars_profile(self, f: dict, all_files: list[dict]) -> None:
        if not self._encode_cols or not hasattr(self, "sidebar_quality"):
            return
        is_folder = f.get("entry_kind") == ENTRY_FOLDER
        codec = f.get("codec") if not is_folder else None
        sidebar_mode = "trace_e" if is_trace_e_quality_codec(codec) else "stars"
        self._ensure_sidebar_quality_widget(sidebar_mode)
        files_by_id = {int(x["id"]): x for x in all_files if x.get("id") is not None}
        state = self._quality_cell_state(f, all_files, files_by_id)
        if is_folder:
            self.sidebar_quality.set_profile_keys(self._profile_keys_for_folder())
        elif sidebar_mode == "stars":
            self.sidebar_quality.set_profile_keys(self._profile_keys_for_codec(codec))
        self.sidebar_quality.set_folder_mode(
            is_folder,
            collective_mode=state["collective_mode"],
        )
        self.sidebar_quality.update_state(
            stars=state["stars"],
            profile_key=state["profile_key"],
            profile_display=state.get("profile_display"),
            collective_mode=state["collective_mode"],
            inherited=state["inherited"],
            neutral=state["neutral"],
            read_only=not state["interactive"],
        )
        if hasattr(self, "quality_hint") and not is_folder and codec_supports_quality(f.get("codec")):
            codec = f.get("codec")
            pk = self._row_effective_profile(f, all_files)
            if codec == "TRACE-E":
                self.quality_hint.setText(trace_e_quality_hint(pk))
            else:
                self.quality_hint.setText(quality_detail_hint(codec))
        elif hasattr(self, "quality_hint"):
            self.quality_hint.setText(
                tr("« Aperçu du rendu » montre ce niveau dans la vue ; « Bracketing » les compare tous.")
            )

    def _clear_sidebar(self) -> None:
        self._selected_id = None
        if self._encode_cols and hasattr(self, "compare_view"):
            self.compare_view.clear()
            self._compare_fid = None
            self.btn_render.setText(tr("Aperçu du rendu"))
            self.btn_render.setEnabled(False)
            self.btn_levels.setEnabled(False)
        elif self.proxy_viewer is not None:
            if hasattr(self, "compare_view"):
                self.compare_view.clear(tr("Sélectionnez une notice"))
            self._viewer_source_pixmap = None
            self._viewer_display_fid = None
            self.proxy_viewer.setPixmap(QPixmap())
            self.proxy_viewer.setText(tr("Sélectionnez une notice TRACE-I puis Preview"))
            self.proxy_viewer.setCursor(Qt.CursorShape.ArrowCursor)
        self.detail_name.setText("—")
        self.detail_path.setText("—")
        self.detail_meta.setText("—")
        self._sync_open_buttons(None)
        if self._encode_cols and hasattr(self, "sidebar_quality"):
            self.sidebar_quality.set_folder_mode(False)
            self.sidebar_quality.update_state(
                stars=3,
                profile_key=DEFAULT_PROFILE,
                collective_mode=True,
                inherited=False,
                neutral=False,
                read_only=True,
            )
        elif not self._encode_cols:
            self._update_decode_format_sidebar(None)

    def _apply_deferred_sidebar(self) -> None:
        deferred = self._deferred_sidebar_fid
        if deferred is None:
            return
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        fid = self._row_file_id(rows[0].row())
        if fid is None or fid != deferred:
            return
        f = self._sync_sidebar_for_file_id(fid, multi_count=len(rows))
        if f:
            self.selection_changed.emit(f)

    def _on_select(self) -> None:
        if self._building:
            return
        self._sync_check_cells()
        rows = self.table.selectionModel().selectedRows()
        self._update_selection_row_backgrounds()
        if not rows:
            if not self._setting_run_scope:
                self._run_scope = None
            self._sidebar_timer.stop()
            self._deferred_sidebar_fid = None
            self._clear_sidebar()
            self._update_action_buttons()
            return
        if not self._setting_run_scope:
            self._run_scope = None
        fid = self._row_file_id(rows[0].row())
        if fid is None:
            self._update_action_buttons()
            return
        self._deferred_sidebar_fid = int(fid)
        self._deferred_sidebar_multi = len(rows)
        self._update_action_buttons()
        self._sidebar_timer.start()

    def _notice_paths_for_file_ids(
        self,
        file_ids: list[int],
        *,
        verify_disk: bool = True,
    ) -> list[str]:
        """Chemins notice (full_path) pour decode / archive send."""
        files_by_id = self._files_by_id()
        paths: list[str] = []
        for fid in file_ids:
            f = files_by_id.get(fid)
            if not f or f.get("entry_kind") == ENTRY_FOLDER:
                continue
            raw = f.get("full_path") or f.get("path")
            if not raw:
                continue
            p = Path(str(raw))
            if verify_disk and not p.is_file():
                continue
            paths.append(str(p.resolve()))
        return paths

    def _folder_done_child_ids(self, folder_id: int) -> list[int]:
        files_by_id = self._files_by_id()
        return [
            int(f["id"])
            for f in files_by_id.values()
            if f.get("parent_id") == folder_id
            and f.get("entry_kind") != ENTRY_FOLDER
            and f.get("state") == "done"
            and f.get("output_dir")
            and f.get("id") is not None
        ]

    def _encode_send_file_ids(self, file_ids: list[int]) -> list[int]:
        """Déplie un dossier lot → notices done de ses enfants."""
        files_by_id = self._files_by_id()
        out: list[int] = []
        seen: set[int] = set()
        for fid in file_ids:
            row = files_by_id.get(fid)
            if not row:
                continue
            if row.get("entry_kind") == ENTRY_FOLDER:
                for cid in self._folder_done_child_ids(fid):
                    if cid not in seen:
                        seen.add(cid)
                        out.append(cid)
            elif row.get("state") == "done" and row.get("output_dir"):
                if fid not in seen:
                    seen.add(fid)
                    out.append(fid)
        return out

    def _folder_send_file_ids(self, file_ids: list[int]) -> list[int]:
        """Fichiers done non classés dans un dossier lot."""
        out: list[int] = []
        for fid in self._encode_send_file_ids(file_ids):
            row = self._files_by_id().get(fid)
            if row and row.get("parent_id") is None:
                out.append(fid)
        return out

    def _has_unfiled_done(self) -> bool:
        if not self._encode_cols:
            return False
        for f in self._cached_files_list():
            if f.get("entry_kind") == ENTRY_FOLDER:
                continue
            if f.get("parent_id") is not None:
                continue
            if f.get("state") == "done" and f.get("output_dir"):
                return True
        return False

    def _output_paths_for_file_ids(
        self,
        file_ids: list[int],
        *,
        verify_disk: bool = True,
    ) -> list[str]:
        """Chemins .pnak pour des file_ids done dans encoded/."""
        if not self._encode_cols:
            return []
        encoded_root = ENCODED.resolve()
        files_by_id = self._files_by_id()
        paths: list[str] = []
        for fid in file_ids:
            f = files_by_id.get(fid)
            if not f or f.get("entry_kind") == ENTRY_FOLDER:
                continue
            if f.get("state") != "done":
                continue
            p = resolve_encode_output_path(f)
            if p is None and f.get("output_dir"):
                cand = Path(str(f["output_dir"]))
                if cand.suffix:
                    p = cand
            if p is None:
                continue
            if verify_disk:
                if not p.is_file():
                    continue
                try:
                    p.resolve().relative_to(encoded_root)
                except ValueError:
                    continue
            paths.append(str(p.resolve()))
        return paths

    def _update_send_controls(self) -> None:
        if not hasattr(self, "btn_send_to"):
            return
        n = self._send_target_count()
        self.btn_send_to.setText(tr('Send to ({0})').format(n))

    def _context_send_scope_ids(self, row: int) -> list[int]:
        fid = self._row_file_id(row)
        if fid is None:
            return []
        row_data = self._files_by_id().get(fid, {})
        if row_data.get("entry_kind") == ENTRY_FOLDER:
            return [fid]
        sm = self.table.selectionModel()
        if sm is not None and sm.hasSelection():
            highlighted = self._get_send_highlighted_file_ids()
            if highlighted:
                return highlighted
        return [fid]

    def _sendable_file_ids(self, file_ids: list[int]) -> list[int]:
        if self._encode_cols:
            return self._encode_send_file_ids(file_ids)
        files_by_id = self._files_by_id()
        out: list[int] = []
        for fid in file_ids:
            row = files_by_id.get(fid)
            if not row or row.get("entry_kind") == ENTRY_FOLDER:
                continue
            if row.get("state") == "done":
                out.append(fid)
        return out

    def _send_paths_for_ids(
        self,
        action: str,
        file_ids: list[int],
        *,
        verify_disk: bool = True,
    ) -> list[str]:
        if action == "paper":
            if self._encode_cols:
                return self._paper_paths_for_file_ids(file_ids, verify_disk=verify_disk)
            return self._notice_paths_for_file_ids(file_ids, verify_disk=verify_disk)
        if action == "decode":
            return self._output_paths_for_file_ids(
                self._encode_send_file_ids(file_ids),
                verify_disk=verify_disk,
            )
        if action == "archive":
            if self._encode_cols:
                return self._archive_paths_for_file_ids(file_ids, verify_disk=verify_disk)
            return self._notice_paths_for_file_ids(file_ids, verify_disk=verify_disk)
        return []

    def _trigger_send_action(self, action: str, scope_ids: list[int]) -> None:
        if action == "paper":
            paths = self._send_paths_for_ids("paper", scope_ids)
            if not paths:
                self.log.emit("warn", tr("No targeted file to send to PAPER DATA"))
                return
            self.send_to_paper.emit(paths)
            return
        if action == "decode":
            if self.queue_mode != MODE_ENCODE:
                return
            paths = self._send_paths_for_ids("decode", scope_ids)
            if not paths:
                self.log.emit(
                    "warn",
                    tr("No done notice ready to send (missing file in encoded/)"),
                )
                return
            self.send_to_decode.emit(paths)
            return
        if action == "archive":
            paths = self._send_paths_for_ids("archive", scope_ids)
            if not paths:
                self.log.emit("warn", tr("No targeted file to send to ARCHIVE"))
                return
            self.send_to_archive.emit(paths)
            return
        if action == "folder":
            self._trigger_send_to_folder(scope_ids)
            return

    def _trigger_send_to_folder(self, scope_ids: list[int]) -> None:
        if self.queue_mode != MODE_ENCODE:
            return
        if self._busy:
            self.file_batch_requested.emit()
            return
        from pnakotus.runner import file_done_batches_for_ids

        ids = self._folder_send_file_ids(scope_ids)
        if not ids:
            self.log.emit("warn", tr("No unfiled done file to group into a folder"))
            return
        info = file_done_batches_for_ids(
            MODE_ENCODE,
            ids,
            log=lambda level, msg: self.log.emit(level, msg),
        )
        if not info:
            return
        self._queue_snapshot = None
        self.refresh()
        folder_ids = info.get("folder_ids") or []
        if folder_ids:
            self.focus_folder_id(int(folder_ids[0]))

    def _on_table_context_menu(self, pos: QPoint) -> None:
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        row = index.row()
        sm = self.table.selectionModel()
        if sm is not None and not sm.isRowSelected(row, index.model().index(row, 0)):
            sm.clearSelection()
            sm.select(
                index,
                QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Rows,
            )
        file_ids = self._context_file_ids(row)
        if not file_ids:
            return
        scope_ids = self._context_send_scope_ids(row)
        files_by_id = self._files_by_id()
        rows = [files_by_id[fid] for fid in file_ids if fid in files_by_id]
        not_done_ids = [fid for fid, r in zip(file_ids, rows) if r.get("state") != "done"]
        sendable = self._sendable_file_ids(scope_ids)

        menu = QMenu(self)
        added = False

        verb = "Encode" if self._encode_cols else "Decode"
        n = len(file_ids)
        act = menu.addAction(verb if n == 1 else f"{verb} ({n})")
        act.setEnabled(not self._busy)
        act.triggered.connect(lambda _checked=False, ids=list(file_ids): self._start(ids, "selected"))
        if not self._encode_cols:
            # DECODE : une notice peut partir telle quelle sur papier
            menu.addAction(tr("Send to Paper Data")).triggered.connect(
                lambda _checked=False, ids=list(file_ids): self._trigger_send_action("paper", ids),
            )
            menu.addAction(tr("Send to archive")).triggered.connect(
                lambda _checked=False, ids=list(file_ids): self._trigger_send_action("archive", ids),
            )
        menu.addSeparator()
        rm = menu.addAction(tr("Remove file") if n == 1 else tr('Remove files ({0})').format(n))
        rm.triggered.connect(lambda _checked=False, ids=list(file_ids): self._remove_many(ids))
        n_done = self.done_count()
        if n_done:
            menu.addAction(tr('Clear done ({0})').format(n_done)).triggered.connect(lambda _checked=False: self._clear_done())
        menu.addAction(tr("Open location")).triggered.connect(
            lambda _checked=False, ids=list(file_ids): self._open_location_for_file_ids(ids),
        )

        menu.exec(self.table.mapToGlobal(pos))

    def _update_action_buttons(self) -> None:
        run_ids, _ = self._resolve_run_targets()
        preview_running = (
            not self._encode_cols
            and (self._preview_active or self._preview_worker_running())
        )
        can_run = bool(run_ids)
        if self._busy or preview_running:
            verb = ("Encoding…" if self._encode_cols else "Decoding…") if self._busy else "Preview…"
            self.btn_run.set_can_pause(self._busy)
            self.btn_run.set_busy(True, verb)
        else:
            self.btn_run.set_busy(False)
            self.btn_run.setEnabled(can_run)
        self._sync_run_button_label()
        has_queue = bool(self._queue_runnable_ids())
        has_page = bool(self._page_runnable_ids())
        self.btn_select_all.setEnabled(not self._busy and has_queue)
        self.btn_select_page.setEnabled(not self._busy and has_page)
        if hasattr(self, "btn_abort"):
            self.btn_abort.setEnabled(self._busy or preview_running)
        if hasattr(self, "btn_pause"):
            self.btn_pause.setEnabled(self._busy)
        if self.btn_preview is not None:
            targets = self._decode_preview_target_ids()
            self.btn_preview.setEnabled(
                not self._busy and bool(targets) and not preview_running,
            )
        self._update_send_controls()

    def _on_remove_btn(self) -> None:
        btn = self.sender()
        if btn is None:
            return
        fid = btn.property("file_id")
        if fid is not None:
            self._remove(int(fid))

    def _remove(self, file_id: int) -> None:
        files = {f["id"]: f for f in list_files(self.queue_mode)}
        name = files.get(file_id, {}).get("name", str(file_id))
        if remove_file(file_id, mode=self.queue_mode):
            self.log.emit("info", tr('Retiré : {0}').format(name))
            if self._selected_id == file_id:
                self._selected_id = None
            self._queue_snapshot = None
            self.refresh()
        else:
            self.log.emit("warn", tr('Impossible de retirer : {0}').format(name))

    def _remove_many(self, file_ids: list[int]) -> None:
        """Retire de la liste (le fichier sur disque n'est pas touché). Un fichier en cours reste."""
        removed = 0
        for fid in file_ids:
            row = self._files_by_id().get(fid, {})
            if row.get("state") == "work":
                self.log.emit("warn", tr('En cours, pas retiré : {0}').format(row.get('name', fid)))
                continue
            if remove_file(fid, mode=self.queue_mode):
                removed += 1
                if self._selected_id == fid:
                    self._selected_id = None
        if removed:
            self.log.emit("info", tr('{0} fichier(s) retiré(s) de la liste').format(removed))
            self._queue_snapshot = None
            self._files_cache = None
            self.refresh()

    def _clear(self) -> None:
        clear_queue(mode=self.queue_mode)
        self._page = 0
        self.refresh()
        self.log.emit("info", tr("Liste vidée"))

    def _clear_done(self) -> None:
        n = clear_done(mode=self.queue_mode)
        self._queue_snapshot = None
        self.refresh()
        if n:
            self.log.emit("info", tr('{0} entrée(s) terminée(s) retirée(s)').format(n))
        else:
            self.log.emit("info", tr("Aucune entrée terminée à retirer"))

    def _check_deps(self, codec: str) -> bool:
        from PySide6.QtWidgets import QMessageBox

        msg = codec_deps_message(codec)
        if not msg:
            return True
        QMessageBox.warning(self, tr("Dépendances manquantes"), msg)
        self.log.emit("warn", msg.split("\n")[0])
        return False

    def _run_primary(self) -> None:
        ids, batch_kind = self._resolve_run_targets()
        if not ids:
            self.log.emit("warn", tr("Aucun fichier prêt à traiter"))
            return
        self._start(ids, batch_kind)

    def _on_double_click(self, row: int, col: int) -> None:
        if self._encode_cols:
            return          # ENCODE : un double-clic ne lance jamais un encodage (bouton « Encoder » pour ça)
        fid = self._row_file_id(row)
        if fid is None:
            return
        f = self._files_by_id().get(fid)
        if f and f.get("entry_kind") == ENTRY_FOLDER:
            return
        skip = {COL_MOVE, COL_NAME, self._col("remove"), self._col("quality"), self._col("output")}
        if col in skip:
            return
        if col == self._col("codec") and f and (
            f.get("codec") in CODEC_CHOICE_PENDING
            or (self._encode_cols and f.get("codec") in IMAGE_SWITCHABLE_CODECS)
        ):
            return
        self._start([fid], "selected")

    def _expand_run_ids(self, file_ids: list[int]) -> list[int]:
        rows = {f["id"]: f for f in list_files(self.queue_mode)}
        expanded: list[int] = []
        seen: set[int] = set()
        for fid in file_ids:
            row = rows.get(fid, {})
            if row.get("entry_kind") == ENTRY_FOLDER:
                folder_id = int(fid)
                children = sorted(
                    (f for f in rows.values() if f.get("parent_id") == folder_id),
                    key=lambda f: (f.get("queue_pos", f.get("id", 0)), (f.get("name") or "").lower()),
                )
                for child in children:
                    cid = int(child["id"])
                    if cid not in seen:
                        seen.add(cid)
                        expanded.append(cid)
            else:
                cid = int(fid)
                if cid not in seen:
                    seen.add(cid)
                    expanded.append(cid)
        return expanded

    def _start(self, file_ids: list[int], batch_kind: str = "lot") -> None:
        file_ids = self._expand_run_ids(file_ids)
        rows = {f["id"]: f for f in list_files(self.queue_mode)}
        runnable: list[int] = []
        skipped = 0
        done_skipped = 0
        choice_skipped = 0
        redo: list[int] = []
        order = {fid: i for i, fid in enumerate(file_ids)}
        for fid in sorted(file_ids, key=lambda i: order[i]):
            row = rows.get(fid, {})
            if row.get("entry_kind") == ENTRY_FOLDER:
                continue
            if row.get("state") == "done":
                if batch_kind != "selected":
                    done_skipped += 1
                    continue
                redo.append(fid)
            if row.get("state") == "reject":
                skipped += 1
                continue
            if row.get("state") == "choice" or row.get("codec") in CODEC_CHOICE_PENDING:
                choice_skipped += 1
                continue
            codec = row.get("codec", "")
            if codec and codec not in ("—", *CODEC_CHOICE_PENDING):
                if not self._check_deps(codec):
                    return
                if not is_codec_backend_ready(codec):
                    wait_msg = backend_wait_message(codec)
                    if wait_msg:
                        self.log.emit("warn", wait_msg)
                    continue
            runnable.append(fid)
        if done_skipped:
            self.log.emit("info", tr('{0} fichier(s) déjà traité(s) — ignorés (sélectionnez-les pour les refaire)').format(done_skipped))
        for fid in redo:
            if fid in runnable:
                update_file(fid, mode=self.queue_mode, state="queue", prog=0, error=None,
                            output_dir=None, notice_size=None, notice_bytes=0, ratio=None,
                            force_reencode=True)
        if redo:
            self._queue_snapshot = None
            self._files_cache = None
            self.log.emit("info", tr('{0} fichier(s) déjà traité(s) — refaits').format(len(redo)))
        if choice_skipped:
            self.log.emit(
                "warn",
                tr('{0} fichier(s) en attente — choisissez le codec (lignes rouges)').format(choice_skipped),
            )
        if skipped:
            self.log.emit("warn", tr('{0} fichier(s) NON — non décodables, ignorés').format(skipped))
        if not runnable:
            if self.queue_mode == MODE_ENCODE:
                self.log.emit(
                    "warn",
                    tr("Aucun fichier à encoder — cochez des fichiers ou ajoutez-en"),
                )
            else:
                self.log.emit(
                    "warn",
                    tr("Aucun fichier à décoder — cochez des fichiers ou ajoutez-en"),
                )
            return
        ordered = sort_file_ids_by_display(runnable, self.queue_mode)
        self.run_requested.emit(self.job_mode, ordered, batch_kind)

    # —— Preview overlay (encode) / proxy decode (decode) ——

    def eventFilter(self, obj, event) -> bool:
        proxy_viewer = getattr(self, "proxy_viewer", None)
        if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            if obj is getattr(self, "_drop_hint_label", None):
                self.clear_run_selection()
                return super().eventFilter(obj, event)
            if obj is self.table.viewport():
                if not self.table.indexAt(event.pos()).isValid():
                    self.clear_run_selection()
                return super().eventFilter(obj, event)
            if obj is self.sidebar_widget:
                pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
                if not self._sidebar_click_preserves_selection(pos):
                    self.clear_run_selection()
                return super().eventFilter(obj, event)
        if (
            not self._encode_cols
            and proxy_viewer is not None
            and obj is proxy_viewer
            and event.type() == QEvent.Type.Resize
        ):
            if self._viewer_source_pixmap is not None:
                self._apply_decode_viewer_pixmap()
            return super().eventFilter(obj, event)
        if (
            not self._encode_cols
            and proxy_viewer is not None
            and obj is proxy_viewer
            and event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            fid = self._viewer_display_fid
            if fid is not None and fid in self._proxy_pixmaps:
                self._open_decode_preview_overlay(fid)
                return True
        return super().eventFilter(obj, event)

    def _encode_overlay_gallery_ids(self) -> list[int]:
        """Images navigables dans l'overlay (page courante si sélection unique)."""
        rows = self._files_by_id()

        def _image_fid(fid: int) -> bool:
            row = rows.get(fid)
            if not row or row.get("entry_kind") == ENTRY_FOLDER:
                return False
            path = resolve_file_path(row)
            return bool(path and path.suffix.lower() in _IMAGE_EXTS)

        highlighted = self._get_highlighted_file_ids()
        if len(highlighted) > 1:
            ids = [fid for fid in highlighted if _image_fid(fid)]
            if ids:
                return sort_file_ids_by_display(ids, self.queue_mode)

        page_ids = [fid for fid in self._current_page_file_ids() if _image_fid(fid)]
        if page_ids:
            return sort_file_ids_by_display(page_ids, self.queue_mode)

        target_ids = self._run_target_file_ids()
        ids = [fid for fid in target_ids if _image_fid(fid)]
        if ids:
            return sort_file_ids_by_display(ids, self.queue_mode)

        if self._selected_id is not None and _image_fid(int(self._selected_id)):
            return [int(self._selected_id)]
        return []

    def _load_encode_overlay_proxy(self, fid: int) -> QPixmap | None:
        cached = self._encode_overlay_pixmaps.get(fid)
        if cached is not None and not cached.isNull():
            return cached
        row = self._files_by_id().get(fid)
        if not row:
            return None
        path = resolve_file_path(row)
        if not path:
            return None
        pix = load_image_proxy(path, max_side=OVERLAY_PREVIEW_MAX_SIDE)
        if pix is not None and not pix.isNull():
            self._encode_overlay_pixmaps[fid] = pix
        return pix

    def _load_encode_proxy(self, fid: int, *, max_side: int = OVERLAY_PREVIEW_MAX_SIDE) -> QPixmap | None:
        cached = self._encode_gallery_pixmaps.get(fid)
        if cached is not None and not cached.isNull():
            return cached
        row = self._files_by_id().get(fid)
        if not row:
            return None
        path = resolve_file_path(row)
        if not path:
            return None
        pix = load_image_proxy(path, max_side=max_side)
        if pix is not None and not pix.isNull():
            self._encode_gallery_pixmaps[fid] = pix
        return pix

    def _gallery_image_file_ids(self) -> list[int]:
        return self._encode_overlay_gallery_ids()

    def _open_encode_preview_overlay(self, start_fid: int | None = None) -> None:
        order = self._encode_overlay_gallery_ids()
        if not order:
            return
        rows = self._files_by_id()
        labels = {fid: str(rows.get(fid, {}).get("name") or "?") for fid in order}
        start = int(start_fid) if start_fid in order else int(self._selected_id or order[0])
        if start not in order:
            start = order[0]

        start_pix = self._load_encode_overlay_proxy(start)
        if start_pix is None or start_pix.isNull():
            return

        host = self.window() or self
        if self._preview_overlay is None:
            self._preview_overlay = ProxyPreviewOverlay(host)
        self._preview_overlay.open_gallery(
            order,
            {start: start_pix},
            labels,
            start_row=start,
            loader=lambda fid: self._load_encode_overlay_proxy(int(fid)),
        )

    def _resolve_pnak_path(self, file_row: dict) -> Path | None:
        raw = file_row.get("full_path") or file_row.get("path")
        if raw:
            p = Path(str(raw))
            if p.is_file():
                return p
        return resolve_file_path(file_row)

    def _decode_preview_target_ids(self) -> list[int]:
        ids = self._run_target_file_ids()
        rows = self._files_by_id()
        out: list[int] = []
        for fid in ids:
            row = rows.get(fid)
            if not row or row.get("entry_kind") == ENTRY_FOLDER:
                continue
            if row.get("codec") != "TRACE-I":
                continue
            if self._resolve_pnak_path(row) is None:
                continue
            out.append(int(fid))
        return sort_file_ids_by_display(out, self.queue_mode)

    def _decode_preview_targets(self) -> list[tuple[int, Path]]:
        rows = self._files_by_id()
        targets: list[tuple[int, Path]] = []
        for fid in self._decode_preview_target_ids():
            row = rows.get(fid)
            if not row:
                continue
            path = self._resolve_pnak_path(row)
            if path is not None:
                targets.append((fid, path))
        return targets

    def _preview_worker_running(self) -> bool:
        return self._preview_worker is not None and self._preview_worker.isRunning()

    def _preview_row_labels(self) -> dict[int, str]:
        rows = self._files_by_id()
        return {
            fid: str(rows.get(fid, {}).get("name") or "?")
            for fid in self._proxy_pixmaps
        }

    def _gallery_decode_preview_ids(self) -> list[int]:
        return sort_file_ids_by_display(list(self._proxy_pixmaps.keys()), self.queue_mode)

    def _open_decode_preview_overlay(self, start_fid: int | None = None) -> None:
        gallery = self._gallery_decode_preview_ids()
        if not gallery:
            return
        start = start_fid if start_fid in self._proxy_pixmaps else self._viewer_display_fid
        if start not in self._proxy_pixmaps:
            start = gallery[0]
        host = self.window() or self
        if self._preview_overlay is None:
            self._preview_overlay = ProxyPreviewOverlay(host)
            self._preview_overlay.row_changed.connect(self._on_overlay_row_changed)
        self._preview_overlay.open_gallery(
            gallery,
            self._proxy_pixmaps,
            self._preview_row_labels(),
            start_row=int(start),
        )

    def _on_overlay_row_changed(self, fid: int) -> None:
        if fid in self._proxy_pixmaps:
            self._show_decode_proxy_pixmap(self._proxy_pixmaps[fid], fid=fid)

    def _apply_decode_viewer_pixmap(self) -> None:
        if self.proxy_viewer is None:
            return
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

    def _show_decode_proxy_pixmap(self, pixmap: QPixmap, *, fid: int | None = None) -> None:
        if self.proxy_viewer is None:
            return
        if fid is not None:
            self._viewer_display_fid = int(fid)
            self._last_preview_fid = int(fid)
        self._viewer_source_pixmap = pixmap
        self._apply_decode_viewer_pixmap()
        if hasattr(self, "compare_view") and not pixmap.isNull():
            self.compare_view.set_source(pixmap.toImage(), "PREVIEW")
        self.proxy_viewer.setCursor(Qt.CursorShape.PointingHandCursor)
        self.proxy_viewer.setToolTip(tr("Cliquer pour agrandir — flèches pour naviguer"))

    def _update_decode_proxy_viewer(self, file_row: dict, fid: int) -> None:
        if self.proxy_viewer is None:
            return
        # notice déjà décodée : le fichier restauré lui-même, en vraie taille
        out = file_row.get("output_dir") if file_row.get("state") == "done" else None
        if out and Path(out).is_file() and hasattr(self, "compare_view"):
            from pnakotus.gui.compare_view import load_image

            img = load_image(out)
            if img is not None:
                self._viewer_display_fid = fid
                self.compare_view.set_source(img, "DECODED")
                return
        if hasattr(self, "compare_view"):
            self.compare_view.clear(
                tr("Preview : décode une miniature") if file_row.get("codec") == "TRACE-I" else (file_row.get("codec") or "—"))
        if fid in self._proxy_pixmaps:
            self._show_decode_proxy_pixmap(self._proxy_pixmaps[fid], fid=fid)
            return
        if file_row.get("codec") == "TRACE-I":
            self._viewer_display_fid = fid
            self._viewer_source_pixmap = None
            self.proxy_viewer.setPixmap(QPixmap())
            self.proxy_viewer.setText(tr("Preview — bouton Preview pour décoder la miniature"))
            self.proxy_viewer.setCursor(Qt.CursorShape.ArrowCursor)
            return
        path = self._resolve_pnak_path(file_row)
        style = QApplication.style()
        self._viewer_display_fid = fid
        self._viewer_source_pixmap = None
        self.proxy_viewer.setPixmap(style.standardIcon(QStyle.SP_FileIcon).pixmap(72, 72))
        self.proxy_viewer.setText("")
        tip = str(path) if path else str(file_row.get("name") or "")
        self.proxy_viewer.setToolTip(tip)
        self.proxy_viewer.setCursor(Qt.CursorShape.ArrowCursor)

    def _preview_decode_pnaks(self) -> None:
        targets = self._decode_preview_targets()
        if not targets:
            self.log.emit("warn", tr("Aucune notice TRACE-I à prévisualiser"))
            return
        pending = {fid for fid, _ in targets if fid not in self._proxy_pixmaps}
        self._preview_queue_ids |= pending
        if self._preview_worker_running():
            self._sync_decode_preview_ui()
            return
        self._preview_token += 1
        session = self._preview_token
        self._preview_active = True
        self._launch_decode_preview_worker(targets, session)

    def _launch_decode_preview_worker(
        self,
        targets: list[tuple[int, Path]],
        session: int,
    ) -> None:
        if self._preview_worker_running():
            return
        pending = {fid for fid, _ in targets if fid not in self._proxy_pixmaps}
        if not pending:
            if self._preview_active:
                QTimer.singleShot(0, self._finish_preview_session)
            return
        prev = self._preview_worker
        self._preview_worker = QueuePnakPreviewWorker(
            targets,
            self,
            only_ids=pending,
            is_paused=lambda: self._preview_paused,
        )
        if prev is not None and prev is not self._preview_worker and not prev.isRunning():
            prev.deleteLater()
        worker = self._preview_worker

        def _guard(slot):
            def _wrapped(*args):
                if session != self._preview_token:
                    return
                slot(*args)
            return _wrapped

        worker.thumb_ready.connect(
            _guard(self._on_decode_thumb_ready), Qt.ConnectionType.QueuedConnection,
        )
        worker.thumb_failed.connect(
            _guard(self._on_decode_thumb_failed), Qt.ConnectionType.QueuedConnection,
        )
        worker.progress.connect(
            _guard(self._on_decode_preview_progress), Qt.ConnectionType.QueuedConnection,
        )
        worker.log.connect(self.log.emit, Qt.ConnectionType.QueuedConnection)
        worker.finished_all.connect(
            _guard(self._on_decode_preview_batch_done), Qt.ConnectionType.QueuedConnection,
        )
        worker.failed.connect(
            _guard(self._on_decode_preview_failed), Qt.ConnectionType.QueuedConnection,
        )
        worker.start()
        self._sync_decode_preview_ui()

    def _png_bytes_to_pixmap(self, payload: bytes | bytearray) -> QPixmap | None:
        if not payload:
            return None
        pixmap = QPixmap()
        if not pixmap.loadFromData(bytes(payload), "PNG"):
            return None
        return pixmap.copy()

    def _on_decode_thumb_ready(self, fid: int, payload: object) -> None:
        if isinstance(payload, (bytes, bytearray, memoryview)):
            pix = self._png_bytes_to_pixmap(bytes(payload))
        elif isinstance(payload, QPixmap):
            pix = payload.copy() if not payload.isNull() else None
        else:
            pix = None
        if pix is None or pix.isNull():
            self._on_decode_thumb_failed(fid, "?")
            return
        self._proxy_pixmaps[int(fid)] = pix
        self._preview_queue_ids.discard(int(fid))
        self._last_preview_fid = int(fid)
        if self._selected_id == int(fid) or self._viewer_display_fid is None:
            self._show_decode_proxy_pixmap(pix, fid=int(fid))
        self._sync_decode_preview_ui()

    def _on_decode_thumb_failed(self, fid: int, _label: str) -> None:
        self._preview_queue_ids.discard(int(fid))

    def _on_decode_preview_progress(self, done: int, total: int, _name: str) -> None:
        self.preview_progress.emit(done, total)
        if self.btn_preview is not None:
            self.btn_preview.setText(tr('Preview… {0}/{1}').format(done, total))

    def _sync_decode_preview_ui(self) -> None:
        if self.btn_preview is None:
            return
        targets = self._decode_preview_target_ids()
        if self._preview_active or self._preview_worker_running():
            total = len(targets) or len(self._preview_queue_ids)
            done = sum(1 for fid in targets if fid in self._proxy_pixmaps)
            self.btn_preview.setText(tr('Preview… {0}/{1}').format(done, max(total, 1)))
            self.preview_progress.emit(done, max(total, 1))
        else:
            self.btn_preview.setText(tr("Preview"))
        if self._preview_count_label is not None:
            n = len(self._proxy_pixmaps)
            self._preview_count_label.setText(tr('{0} miniature(s)').format(n) if n else "—")

    def _remaining_preview_ids(self) -> set[int]:
        return {fid for fid in self._preview_queue_ids if fid not in self._proxy_pixmaps}

    def _on_decode_preview_batch_done(self) -> None:
        QTimer.singleShot(0, self._continue_decode_preview_after_batch)

    def _continue_decode_preview_after_batch(self) -> None:
        worker = self._preview_worker
        if worker is not None and worker.isRunning():
            QTimer.singleShot(50, self._continue_decode_preview_after_batch)
            return
        remaining = self._remaining_preview_ids()
        if remaining and self._preview_active:
            targets = self._decode_preview_targets()
            pending = {fid for fid, _ in targets if fid not in self._proxy_pixmaps}
            if pending:
                self._launch_decode_preview_worker(targets, self._preview_token)
                return
        self._finish_preview_session()

    def _finish_preview_session(self) -> None:
        worker = self._preview_worker
        self._preview_worker = None
        self._preview_active = False
        self._preview_paused = False
        self._preview_queue_ids = set()
        if worker is not None:
            self._disconnect_preview_worker(worker)
            if not worker.isRunning():
                worker.deleteLater()
        if self.btn_preview is not None:
            self.btn_preview.setText(tr("Preview"))
        QTimer.singleShot(0, self.preview_finished.emit)
        if self._last_preview_fid is not None and self._last_preview_fid in self._proxy_pixmaps:
            self._show_decode_proxy_pixmap(
                self._proxy_pixmaps[self._last_preview_fid],
                fid=self._last_preview_fid,
            )
        self._sync_decode_preview_ui()
        self._update_action_buttons()

    def _disconnect_preview_worker(self, worker: QueuePnakPreviewWorker) -> None:
        for sig in (
            worker.thumb_ready,
            worker.thumb_failed,
            worker.progress,
            worker.log,
            worker.finished_all,
            worker.failed,
        ):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass

    def _on_decode_preview_failed(self, message: str) -> None:
        worker = self._preview_worker
        self._preview_worker = None
        self._preview_active = False
        self._preview_queue_ids = set()
        if worker is not None:
            self._disconnect_preview_worker(worker)
        if self.btn_preview is not None:
            self.btn_preview.setText(tr("Preview"))
        self.log.emit("warn", tr('Preview impossible : {0}').format(message))
        self.preview_finished.emit()
        if self.proxy_viewer is not None:
            self.proxy_viewer.setText(tr('Preview impossible : {0}').format(message))
        self._update_action_buttons()

    def _stop_preview_worker(self, *, wait: bool = True) -> None:
        self._preview_token += 1
        worker = self._preview_worker
        self._preview_worker = None
        if worker is not None:
            worker.kill_subprocess()
            worker.requestInterruption()
            self._disconnect_preview_worker(worker)
            if wait:
                worker.wait(3000)
            worker.deleteLater()

    def notify_backend_phase(self) -> None:
        self._update_action_buttons()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_action_buttons()
        self._update_send_controls()
