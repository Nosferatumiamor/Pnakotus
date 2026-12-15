"""Fenêtre principale — onglets ENCODE / DECODE / ARCHIVE + console intégrée."""

from __future__ import annotations

from pnakotus.i18n import tr

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal, QEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtGui import QColor, QDesktopServices, QFont

from pnakotus.archive_stats import (
    archive_batch_bytes,
    format_archive_idle_stats,
    format_archive_stats,
)
from pnakotus.encode_stats import encode_batch_bytes, format_encode_stats, format_job_eta
from pnakotus.queue import MODE_ARCHIVE, MODE_DECODE, MODE_ENCODE, add_paths, list_files, prepare_job_start
from pnakotus.session_log import build_console_summary, month_logs_dir, write_session_log
from pnakotus.tools_manifest import tool_status
from pnakotus.gui.about_tabs import build_licenses_panel, build_support_tab
from pnakotus.gui.paperdata_panel import PaperDataPanel
from pnakotus.gui.codec_navigator import CodecNavigatorBar
from pnakotus.gui.archive_panel import ArchivePanel
from pnakotus.gui.mode_panel import ModePanel
from pnakotus.gui.queue_pagination import QueuePaginationBar
from pnakotus.runner import (
    abort_job,
    file_idle_done_batches,
    is_job_paused,
    request_pause,
    request_resume,
    rotate_encode_batch,
)
from pnakotus.gui.workers import BackendWarmupWorker, JobWorker, QueueStartupWorker


class MainWindow(QMainWindow):
    TAB_ENCODE = 0
    TAB_DECODE = 1
    TAB_ARCHIVE = 2
    TAB_PAPER = 3
    TAB_COMPONENTS = 4
    TAB_SUPPORT = 5
    TAB_ENCODED = 6
    TAB_DECODED = 7

    startup_splash_message = Signal(str)
    startup_ready = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(tr("Pnakotus"))
        self.resize(1360, 780)
        self.setMinimumSize(960, 580)
        self._worker: JobWorker | None = None
        self._job_file_ids: list[int] = []
        self._job_mode: str = MODE_ENCODE
        self._job_source_bytes: int = 0
        self._last_job_tick: float = 0.0
        self._job_t0: float = 0.0
        self._job_eta_text: str = ""
        self._last_session_log: Path | None = None
        self._last_session_log_dir: Path | None = None
        self._panels_loaded: set[int] = set()

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(6, 6, 6, 6)

        self.encode_panel = ModePanel(MODE_ENCODE, tr("▶ Encoder la sélection"))
        self.decode_panel = ModePanel(MODE_DECODE, tr("▶ Décoder la sélection"))
        self.archive_panel = ArchivePanel()
        self.paper_panel = PaperDataPanel()

        from pnakotus.gui.output_browser import KIND_DECODED, KIND_ENCODED, OutputBrowser
        from pnakotus.paths import DECODED, ENCODED

        self.encoded_browser = OutputBrowser(ENCODED, KIND_ENCODED)
        self.decoded_browser = OutputBrowser(DECODED, KIND_DECODED)
        # ENCODE = file à encoder | ENCODED ; DECODE = file à décoder | DECODED
        self.encode_page = self._pair_page(self.encode_panel, tr("TO ENCODE"), self.encoded_browser, "ENCODED")
        self.decode_page = self._pair_page(self.decode_panel, tr("TO DECODE"), self.decoded_browser, "DECODED")
        self._page_panels = {self.encode_page: self.encode_panel, self.decode_page: self.decode_panel}

        self.stack = QStackedWidget()
        self.stack.setObjectName("mainStack")
        self.stack.addWidget(self.encode_page)
        self.stack.addWidget(self.decode_page)
        self.stack.addWidget(self.paper_panel)

        # ARCHIVE : QUEUE + ARCHIVES | UNPACK + aperçu | colonne d'actions étroite (console en bas de celle-ci)
        self.archive_body = QSplitter(Qt.Horizontal)
        self.archive_body.setObjectName("archiveBody")
        self.archive_body.addWidget(self.archive_panel)
        self.archive_body.addWidget(self.archive_panel.center_host)
        self.archive_body.addWidget(self.archive_panel.inspector_host)
        self.archive_body.setStretchFactor(0, 1)
        self.archive_body.setStretchFactor(1, 1)
        self.archive_body.setStretchFactor(2, 0)
        self.archive_body.setSizes([520, 520, 300])

        self.stack.addWidget(self._build_components_and_licences_tab())
        self.stack.addWidget(build_support_tab())

        tab_bar_row = QWidget()
        tab_bar_row.setObjectName("tabBarRow")
        tab_row = QHBoxLayout(tab_bar_row)
        tab_row.setContentsMargins(8, 8, 8, 0)
        tab_row.setSpacing(4)

        self._tab_group = QButtonGroup(self)
        self._tab_group.setExclusive(True)

        def _tab_btn(
            label: str,
            index: int,
            *,
            work: bool,
            archive: bool = False,
            paper: bool = False,
        ) -> QPushButton:
            btn = QPushButton(label)
            btn.setCheckable(True)
            if paper:
                btn.setObjectName("paperTab")
            elif archive:
                btn.setObjectName("archiveTab")
            else:
                btn.setObjectName("workTab" if work else "infoTab")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._tab_group.addButton(btn, index)
            return btn

        self._btn_encode = _tab_btn("ENCODE", self.TAB_ENCODE, work=True)
        self._btn_decode = _tab_btn("DECODE", self.TAB_DECODE, work=True)
        tab_row.addWidget(self._btn_encode)
        tab_row.addWidget(self._btn_decode)
        tab_gap = QWidget()
        tab_gap.setFixedWidth(56)
        tab_gap.setObjectName("tabGap")
        tab_row.addWidget(tab_gap)
        self._btn_paper = _tab_btn(
            tr("PAPER DATA"), self.TAB_PAPER, work=True, paper=True,
        )
        tab_row.addWidget(self._btn_paper)
        paper_gap = QWidget()
        paper_gap.setFixedWidth(12)
        paper_gap.setObjectName("tabGap")
        tab_row.addWidget(paper_gap)
        self._btn_archive = _tab_btn("ARCHIVE", self.TAB_ARCHIVE, work=True, archive=True)
        tab_row.addWidget(self._btn_archive)
        self._tab_deselect_zone = QWidget()
        self._tab_deselect_zone.setObjectName("tabDeselectZone")
        self._tab_deselect_zone.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred,
        )
        self._tab_deselect_zone.setCursor(Qt.CursorShape.ArrowCursor)
        self._tab_deselect_zone.installEventFilter(self)
        tab_row.addWidget(self._tab_deselect_zone, stretch=1)
        self._btn_components = _tab_btn(
            tr("Components and Licences"), self.TAB_COMPONENTS, work=False,
        )
        self._btn_support = _tab_btn(tr("Support"), self.TAB_SUPPORT, work=False)
        tab_row.addWidget(self._btn_components)
        tab_row.addWidget(self._btn_support)

        console_wrap = QWidget()
        console_layout = QVBoxLayout(console_wrap)
        console_layout.setContentsMargins(0, 0, 0, 0)
        console_layout.setSpacing(2)

        console_hdr = QHBoxLayout()
        console_hdr.setContentsMargins(0, 4, 0, 2)
        console_hdr.addWidget(QLabel("CONSOLE"))
        console_hdr.addSpacing(10)
        self.pagination = QueuePaginationBar()
        self.pagination.page_selected.connect(self._on_page_selected)
        console_hdr.addWidget(self.pagination)
        console_hdr.addSpacing(14)
        self.btn_clear_list = QPushButton(tr("Clear list"))
        self.btn_clear_list.setObjectName("clearList")
        self.btn_clear_list.setToolTip(
            tr("Remove all files from the active list (ENCODE, DECODE or ARCHIVE)"),
        )
        self.btn_clear_list.clicked.connect(self._clear_active_list)
        self.btn_clear_done = QPushButton(tr("Clear done"))
        self.btn_clear_done.setObjectName("clearList")
        self.btn_clear_done.setToolTip(
            tr("Remove finished files (done state) from the active list"),
        )
        self.btn_clear_done.clicked.connect(self._clear_done_active_list)
        self.btn_refresh_list = QPushButton(tr("Refresh"))
        self.btn_refresh_list.setObjectName("clearList")
        self.btn_refresh_list.setToolTip(
            tr("Reload the queue from disk and detect missing output files"),
        )
        self.btn_refresh_list.clicked.connect(self._force_refresh_active_list)
        console_hdr.addWidget(self.btn_clear_list)
        console_hdr.addWidget(self.btn_clear_done)
        console_hdr.addWidget(self.btn_refresh_list)
        console_hdr.addStretch(1)
        self._console_hdr = console_hdr
        console_layout.addLayout(console_hdr)

        self.console = QTextEdit()
        self.console.setReadOnly(True)
        self.console.setMinimumHeight(72)
        self.console.setFont(QFont("Consolas", 10))
        self.console.setPlaceholderText(tr("Progression encode / decode / archive…"))
        self.console.viewport().installEventFilter(self)

        self.codec_navigator = CodecNavigatorBar()
        self.codec_navigator.navigate_to.connect(self._on_codec_navigate)
        self.codec_navigator.clear_filter.connect(self._on_clear_codec_filter)

        # le décompte par codec n'était que de la déco : gardé (références) mais jamais affiché
        self.codec_navigator.setParent(console_wrap)
        self.codec_navigator.hide()
        self.console_text_wrap = QWidget()
        console_text_layout = QVBoxLayout(self.console_text_wrap)
        console_text_layout.setContentsMargins(0, 0, 0, 0)
        console_text_layout.addWidget(self.console)
        console_layout.addWidget(self.console_text_wrap, stretch=1)
        self._console_wrap_layout = console_layout

        self.console_wrap = console_wrap

        left_column = QWidget()
        left_layout = QVBoxLayout(left_column)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)
        left_layout.addWidget(tab_bar_row)
        self.v_splitter = QSplitter(Qt.Vertical)
        self.v_splitter.addWidget(self.stack)
        self.v_splitter.addWidget(self.console_wrap)
        self.v_splitter.setStretchFactor(0, 1)
        self.v_splitter.setStretchFactor(1, 0)
        self.v_splitter.setSizes([560, 180])

        self.main_body_stack = QStackedWidget()
        self.main_body_stack.setObjectName("mainBodyStack")
        self.main_body_stack.addWidget(self.v_splitter)
        self.main_body_stack.addWidget(self.archive_body)
        left_layout.addWidget(self.main_body_stack, stretch=1)

        self.sidebar_stack = QStackedWidget()
        self.sidebar_stack.setObjectName("sidePanelStack")
        self.sidebar_stack.addWidget(self.encode_panel.sidebar_widget)
        self.sidebar_stack.addWidget(self.decode_panel.sidebar_widget)
        self.sidebar_stack.addWidget(self.archive_panel.sidebar_widget)
        self.sidebar_stack.addWidget(self.encoded_browser.sidebar_widget)
        self.sidebar_stack.addWidget(self.decoded_browser.sidebar_widget)

        # colonne de droite : panneau de l'onglet en haut, console en bas
        self.right_column = QWidget()
        self.right_column.setObjectName("rightColumn")
        right_layout = QVBoxLayout(self.right_column)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(2)
        right_split = QSplitter(Qt.Vertical)
        right_split.setChildrenCollapsible(False)
        right_split.addWidget(self.sidebar_stack)
        self.right_console_host = QWidget()
        rc_layout = QVBoxLayout(self.right_console_host)
        rc_layout.setContentsMargins(4, 2, 4, 4)
        rc_layout.setSpacing(2)
        rc_layout.addWidget(QLabel("CONSOLE"))
        self._right_console_layout = rc_layout
        right_split.addWidget(self.right_console_host)
        right_split.setStretchFactor(0, 3)
        right_split.setStretchFactor(1, 2)
        right_split.setSizes([640, 150])   # l'aperçu prend la place, la console reste réglable
        right_layout.addWidget(right_split)

        self.main_h_split = QSplitter(Qt.Horizontal)
        self.main_h_split.setChildrenCollapsible(False)
        self.main_h_split.addWidget(left_column)
        self.main_h_split.addWidget(self.right_column)
        self.main_h_split.setStretchFactor(0, 1)
        self.main_h_split.setSizes([1000, 300])
        self._saved_main_split_sizes = [1000, 300]

        layout.addWidget(self.main_h_split)

        self.encode_panel.log.connect(self.log)
        self.decode_panel.log.connect(self.log)
        self.archive_panel.log.connect(self.log)
        self.paper_panel.log.connect(self.log)
        self.encode_panel.run_requested.connect(self._start_job)
        self.decode_panel.run_requested.connect(self._start_job)
        self.archive_panel.run_requested.connect(self._start_job)
        self.archive_panel.unarchive_requested.connect(self._start_unarchive_job)
        self.encode_panel.abort_requested.connect(self._abort_job)
        self.encode_panel.pause_requested.connect(self._toggle_pause_job)
        self.encode_panel.file_batch_requested.connect(self._file_encode_batch)
        self.decode_panel.abort_requested.connect(self._abort_job)
        self.decode_panel.pause_requested.connect(self._toggle_pause_job)
        self.archive_panel.abort_requested.connect(self._abort_job)
        self.archive_panel.pause_requested.connect(self._toggle_pause_job)
        self.encode_panel.send_to_decode.connect(self._send_to_decode)
        self.encoded_browser.send_to_decode.connect(self._decode_now)
        self.encoded_browser.log.connect(self.log)
        self.decoded_browser.log.connect(self.log)
        QApplication.instance().focusChanged.connect(self._on_focus_changed)
        # colonne de droite : elle suit le dernier côté cliqué (file ou résultats), pas les
        # rafraîchissements automatiques de la file
        for t in (self.encode_panel.table, self.decode_panel.table,
                  self.encoded_browser.table, self.decoded_browser.table):
            t.viewport().installEventFilter(self)
        self.encoded_browser.send_to_paper.connect(self._send_to_paper)
        self.encoded_browser.quick_send.connect(self._quick_send)
        self.paper_panel.set_encoded_source(self.encoded_browser)
        # une seule liste en surbrillance par page
        from pnakotus.gui.selection_sync import exclusive_selection

        exclusive_selection(self.encode_panel.table, self.encoded_browser.table)
        exclusive_selection(self.decode_panel.table, self.decoded_browser.table)
        exclusive_selection(self.paper_panel.inbox_table, self.paper_panel.scan_list, self.paper_panel.preview.restored)
        self.encoded_browser.send_to_archive.connect(lambda p: self._quick_send("archive", p))
        self.encode_panel.send_to_archive.connect(self._send_to_archive)
        self.encode_panel.send_to_paper.connect(self._send_to_paper)
        self.decode_panel.send_to_archive.connect(lambda p: self._quick_send("archive", p))
        self.paper_panel.send_to_archive.connect(lambda p: self._quick_send("archive", p))
        self.paper_panel.send_to_decode.connect(self._send_to_decode)
        self.paper_panel.settings_changed.connect(self.encoded_browser.refresh)   # colonne « Pages » d'ENCODED
        self.paper_panel.decode_here.connect(self._decode_for_paper)
        QApplication.instance().aboutToQuit.connect(self.paper_panel.cleanup_scans_on_exit)
        self.decode_panel.send_to_paper.connect(self._send_to_paper)
        self.archive_panel.send_to_decode.connect(self._send_to_decode)
        self.archive_panel.send_to_paper.connect(self._send_to_paper)
        self.archive_panel.corpus_changed.connect(self._sync_archive_idle_stats)
        self.archive_panel.preview_progress.connect(self._on_archive_preview_progress)
        self.archive_panel.preview_finished.connect(self._on_archive_preview_finished)
        self.encode_panel.selection_changed.connect(self._on_encode_selection_changed)
        self.encode_panel.pagination_changed.connect(self._on_panel_pagination_changed)
        self.decode_panel.pagination_changed.connect(self._on_panel_pagination_changed)
        self.decode_panel.preview_progress.connect(self._on_decode_preview_progress)
        self.decode_panel.preview_finished.connect(self._on_decode_preview_finished)
        self.archive_panel.pagination_changed.connect(self._on_panel_pagination_changed)
        self.paper_panel.pagination_changed.connect(self._on_panel_pagination_changed)
        self._poll = QTimer(self)
        self._poll.timeout.connect(self._refresh_active_panel)
        self._poll.start(2500)

        self._warmup = BackendWarmupWorker(self)
        self._warmup.log.connect(self.log)
        self._warmup.phase_changed.connect(self._on_backend_phase)
        self._warmup.finished_warmup.connect(self._on_warmup_finished)
        self._warmup.start()

        self._queue_startup = QueueStartupWorker(self)
        self._queue_startup.finished_reconcile.connect(self._on_queue_startup_done)
        self._queue_startup.start()

        sb = QStatusBar()
        self.setStatusBar(sb)
        self.status_label = QLabel(tr("Prêt"))
        sb.addWidget(self.status_label)
        self.job_progress = QProgressBar()
        self.job_progress.setFixedWidth(220)
        self.job_progress.setMinimum(0)
        self.job_progress.setMaximum(100)
        self.job_progress.setValue(0)
        self.job_progress.setFormat("%v / %m")
        self.job_progress.setValue(0)
        self.job_progress.setMaximum(1)
        sb.addWidget(self.job_progress, 1)

        self.encode_stats_frame = QFrame()
        self.encode_stats_frame.setObjectName("encodeStats")
        stats_layout = QHBoxLayout(self.encode_stats_frame)
        stats_layout.setContentsMargins(4, 0, 4, 0)
        self.encode_stats_label = QLabel(format_encode_stats(0, 0))
        self.encode_stats_label.setObjectName("encodeStatsText")
        self.encode_stats_label.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        stats_layout.addWidget(self.encode_stats_label)
        self.eta_label = QLabel("")
        self.eta_label.setObjectName("encodeStatsText")
        self.eta_label.hide()
        stats_layout.addWidget(self.eta_label)
        sb.addWidget(self.encode_stats_frame)

        self.btn_open_log = QPushButton(tr("Open log"))
        self.btn_open_log.setObjectName("clearList")
        self.btn_open_log.setToolTip(tr("Ouvre le récap de la dernière session"))
        self.btn_open_log.setEnabled(False)
        self.btn_open_log.clicked.connect(self._open_last_session_log)
        sb.addWidget(self.btn_open_log)

        self.btn_open_log_folder = QPushButton(tr("Open log folder"))
        self.btn_open_log_folder.setObjectName("clearList")
        self.btn_open_log_folder.setToolTip(tr("Dossier des logs du mois en cours"))
        self.btn_open_log_folder.clicked.connect(self._open_log_folder)
        sb.addWidget(self.btn_open_log_folder)

        self._tab_group.idClicked.connect(self._select_tab)

        self.status_label.setText(tr("Chargement liste…"))
        self.log("info", tr("Pnakotus — chargement de la file ENCODE…"))
        self.startup_splash_message.emit(tr("Chargement liste…"))

        self._select_tab(self.TAB_ENCODE)

    def _on_queue_startup_done(self, n_reconciled: int) -> None:
        self.startup_splash_message.emit(tr("Préparation interface…"))
        QApplication.processEvents()
        self.encode_panel.refresh()
        self.codec_navigator.refresh()
        self._panels_loaded.add(self.TAB_ENCODE)
        self._sync_pagination_to_active_panel()
        if n_reconciled:
            self.log("ok", tr('{0} notice(s) retrouvée(s) dans encoded/ — reprise sans ré-encodage').format(n_reconciled))
        self.log("info", tr("Liste ENCODE prête — glissez vos fichiers ou lancez un job."))
        if not (self._worker and self._worker.isRunning()):
            if self._warmup.isRunning():
                self.status_label.setText(self._warmup_status_text())
            else:
                self.status_label.setText(tr("Prêt"))
        self.startup_ready.emit()

    def _ensure_panel_loaded(self, index: int) -> None:
        if index in self._panels_loaded:
            return
        if index == self.TAB_ENCODE and getattr(self, "_queue_startup", None) is not None:
            if self._queue_startup.isRunning():
                return
        if index == self.TAB_ENCODE:
            self.encode_panel.refresh()
            self.codec_navigator.refresh()
        elif index == self.TAB_DECODE:
            self.decode_panel.refresh()
        elif index == self.TAB_ARCHIVE:
            self.archive_panel.refresh()
        elif index == self.TAB_PAPER:
            self.paper_panel.refresh_status()
        self._panels_loaded.add(index)
        if index == self.TAB_ARCHIVE:
            if self.main_body_stack.currentIndex() == 1:
                self._sync_pagination_to_active_panel()
        elif self._stack_index_for_tab(index) == self.stack.currentIndex():
            self._sync_pagination_to_active_panel()

    def _on_backend_phase(self, phase_name: str, phase: str) -> None:
        self.encode_panel.notify_backend_phase()
        self.decode_panel.notify_backend_phase()
        if self._worker and self._worker.isRunning():
            return
        self.status_label.setText(self._warmup_status_text())

    def _on_warmup_finished(self) -> None:
        self.encode_panel.notify_backend_phase()
        self.decode_panel.notify_backend_phase()
        self.archive_panel.on_backend_warmup_finished()
        if not (self._worker and self._worker.isRunning()):
            self.status_label.setText(tr("Prêt"))
        self.log("ok", tr("Backend prêt — encode / decode disponibles"))

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.MouseButtonPress and hasattr(self, "encoded_browser"):
            side = {self.encode_panel.table.viewport(): 0, self.decode_panel.table.viewport(): 1,
                    self.encoded_browser.table.viewport(): 3,
                    self.decoded_browser.table.viewport(): 4}.get(obj)
            if side is not None:
                self.sidebar_stack.setCurrentIndex(side)
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            if obj is self._tab_deselect_zone:
                self.encode_panel.clear_run_selection()
                self.decode_panel.clear_run_selection()
                self.archive_panel.clear_run_selection()
                return True
            if obj is self.console.viewport():
                self.archive_panel.clear_inspector_member_selection()
                w = self._stack_current()
                if w is self.encode_panel:
                    self.encode_panel.clear_run_selection()
                elif w is self.decode_panel:
                    self.decode_panel.clear_run_selection()
                elif self.main_body_stack.currentIndex() == 1:
                    self.archive_panel.clear_run_selection()
        return super().eventFilter(obj, event)

    def _warmup_status_text(self) -> str:
        from pnakotus.backend_readiness import backend_wait_message

        for codec in ("TRACE-C", "TRACE-I"):
            msg = backend_wait_message(codec)
            if msg:
                return msg
        return "Prêt"

    def _build_components_and_licences_tab(self) -> QWidget:
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)

        split = QSplitter(Qt.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(8, 8, 4, 8)
        self.tools_table = QTableWidget(0, 3)
        self.tools_table.setHorizontalHeaderLabels([tr("Component"), tr("Status"), tr("Path")])
        hdr = self.tools_table.horizontalHeader()
        hdr.setStretchLastSection(True)
        left_layout.addWidget(self.tools_table)
        split.addWidget(left)

        split.addWidget(build_licenses_panel())
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 5)
        split.setSizes([420, 520])

        outer.addWidget(split)
        self._refresh_tools()
        return root

    def _stack_index_for_tab(self, tab: int) -> int | None:
        if tab == self.TAB_ENCODE:
            return 0
        if tab == self.TAB_DECODE:
            return 1
        if tab == self.TAB_PAPER:
            return 2
        if tab == self.TAB_COMPONENTS:
            return 3
        if tab == self.TAB_SUPPORT:
            return 4
        return None

    def _stack_current(self):
        """Le widget actif de la pile ; pour ENCODE / DECODE, la file de gauche (le ModePanel)."""
        w = self.stack.currentWidget()
        return self._page_panels.get(w, w)

    @staticmethod
    def _pair_page(panel, left_title: str, browser, right_title: str):
        def column(title: str, body, accent: str):
            box = QWidget()
            lay = QVBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(0)
            head = QLabel(title)
            head.setStyleSheet(
                f"QLabel {{ color: {accent}; font-weight: bold; letter-spacing: 1px;"
                " padding: 4px 8px 2px 8px; }}"
            )
            lay.addWidget(head)
            lay.addWidget(body, stretch=1)
            return box

        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(column(left_title, panel, "#b9b2ff"))
        split.addWidget(column(right_title, browser, "#7FD49B"))
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        split.setSizes([530, 530])
        return split

    def _size_pair_pages(self) -> None:
        """Première mise en page : 50/50 entre la file et les résultats (réglable ensuite à la souris)."""
        self._align_pairs()
        for page in (self.encode_page, self.decode_page):
            w = page.width()
            if getattr(page, "_sized", False) or w < 600 or not page.isVisible():
                continue
            left = w // 2
            page.setSizes([left, w - left])
            page._sized = True

    def _align_pairs(self) -> None:
        """Les deux grilles d'un écran : même hauteur de départ, d'en-tête et de ligne."""
        for panel, browser in ((self.encode_panel, self.encoded_browser),
                               (self.decode_panel, self.decoded_browser)):
            if not (panel.isVisible() and browser.isVisible()):
                continue
            t = panel.table
            row_h = t.rowHeight(0) if t.rowCount() else t.verticalHeader().defaultSectionSize()
            browser.match_rows(row_h, t.horizontalHeader().height())
            dy = t.mapTo(self, t.rect().topLeft()).y() - browser.table.mapTo(self, browser.table.rect().topLeft()).y()
            if dy:
                browser.top_pad.setFixedHeight(max(0, browser.top_pad.height() + dy))

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self._size_pair_pages)

    def _pair_for_tab(self, tab: int):
        if tab == self.TAB_ENCODE:
            return self.encode_panel, self.encoded_browser, 0, 3
        if tab == self.TAB_DECODE:
            return self.decode_panel, self.decoded_browser, 1, 4
        return None

    def _on_focus_changed(self, _old, new) -> None:
        """Colonne de droite : détails de la file ou de la liste des résultats, selon où l'on clique."""
        pair = self._pair_for_tab(self._tab_group.checkedId())
        if new is None or pair is None:
            return
        panel, browser, i_panel, i_browser = pair
        if browser.isAncestorOf(new):
            self.sidebar_stack.setCurrentIndex(i_browser)
        elif panel.isAncestorOf(new):
            self.sidebar_stack.setCurrentIndex(i_panel)

    def _place_console_text(self, *, right: bool) -> None:
        """Texte de la console : en bas de la colonne de droite (ENCODE/DECODE/ENCODED/DECODED),
        sinon sous la liste (ARCHIVE, PAPER DATA, qui n'ont pas de colonne de droite)."""
        self.console_text_wrap.setParent(None)
        if right:
            self._right_console_layout.addWidget(self.console_text_wrap, stretch=1)
        else:
            self._console_wrap_layout.addWidget(self.console_text_wrap, stretch=1)
        self.console_text_wrap.show()

    def _restore_queue_buttons(self) -> None:
        """Les boutons Clear list / Clear done / Refresh reviennent dans l'en-tête de la console."""
        if self._console_hdr.indexOf(self.btn_clear_list) >= 0:
            return
        at = self._console_hdr.count() - 1      # avant l'espace extensible final
        for i, b in enumerate((self.btn_clear_list, self.btn_clear_done, self.btn_refresh_list)):
            self._console_hdr.insertWidget(at + i, b)

    def _relocate_console(self, *, archive: bool, paper: bool = False) -> None:
        self._place_console_text(right=not (archive or paper))
        self.console_wrap.setParent(None)
        if archive:
            self.paper_panel.unmount_console(self.console_wrap)
            self.codec_navigator.hide()
            self.archive_panel.mount_console(self.console_wrap)
            # la console est dans la colonne étroite : les boutons de la file vont dans le cadre QUEUE
            self.archive_panel.mount_queue_buttons([self.btn_clear_list, self.btn_clear_done, self.btn_refresh_list])
        elif paper:
            self._restore_queue_buttons()
            self.paper_panel.mount_console(self.console_wrap)
            self.codec_navigator.hide()
            self.v_splitter.setStretchFactor(0, 1)
            self.v_splitter.setStretchFactor(1, 0)
            self.v_splitter.setSizes([900, 0])
        else:
            self.paper_panel.unmount_console(self.console_wrap)
            self._restore_queue_buttons()
            self.v_splitter.addWidget(self.console_wrap)
            self.v_splitter.setStretchFactor(0, 1)
            self.v_splitter.setStretchFactor(1, 0)
            self.v_splitter.setSizes([2000, 40])

    def _select_tab(self, index: int) -> None:
        btn = self._tab_group.button(index)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        if index == self.TAB_ARCHIVE:
            self.main_body_stack.setCurrentIndex(1)
            self._relocate_console(archive=True)
            self.main_h_split.setSizes([max(400, self.width()), 0])
        elif index == self.TAB_PAPER:
            self.main_body_stack.setCurrentIndex(0)
            self._relocate_console(archive=False, paper=True)
            self.stack.setCurrentIndex(self._stack_index_for_tab(index) or 2)
            if hasattr(self, "_saved_main_split_sizes"):
                self.main_h_split.setSizes(self._saved_main_split_sizes)
        else:
            self.main_body_stack.setCurrentIndex(0)
            self._relocate_console(archive=False, paper=False)
            stack_idx = self._stack_index_for_tab(index)
            if stack_idx is not None:
                self.stack.setCurrentIndex(stack_idx)
            if hasattr(self, "_saved_main_split_sizes"):
                self.main_h_split.setSizes(self._saved_main_split_sizes)
        self._ensure_panel_loaded(index)
        self._on_tab_changed(index)

    def _active_work_panel(self):
        if self.main_body_stack.currentIndex() == 1:
            return self.archive_panel
        w = self._stack_current()
        if isinstance(w, PaperDataPanel):
            return w
        if isinstance(w, (ModePanel, ArchivePanel)):
            return w
        return None

    def _active_mode_panel(self) -> ModePanel | None:
        w = self._stack_current()
        return w if isinstance(w, ModePanel) else None

    def _sync_pagination_to_active_panel(self) -> None:
        panel = self._active_work_panel()
        is_paper = isinstance(panel, PaperDataPanel)
        self.pagination.setVisible(panel is not None and not is_paper)
        if panel is not None and not is_paper:
            page, total_pages, total_rows, page_size = panel.pagination_state()
            # ARCHIVE : la console est dans la colonne étroite, la navigation n'y apparaît que s'il y a plusieurs pages
            if panel is self.archive_panel and total_pages <= 1:
                self.pagination.setVisible(False)
            self.pagination.set_state(
                page=page,
                total_pages=total_pages,
                total_rows=total_rows,
                page_size=page_size,
            )

    def _on_tab_changed(self, index: int) -> None:
        self._sync_pagination_to_active_panel()
        QTimer.singleShot(0, self._size_pair_pages)
        side_for_tab = {self.TAB_ENCODE: 0, self.TAB_DECODE: 1}
        is_archive = index == self.TAB_ARCHIVE
        is_paper = index == self.TAB_PAPER
        has_right = index in side_for_tab
        self.right_column.setVisible(has_right)
        if has_right:
            self.sidebar_stack.setCurrentIndex(side_for_tab[index])
            self.right_column.setMinimumWidth(260)
            self.right_column.setMaximumWidth(380)
        else:
            self.right_column.setMinimumWidth(0)
            self.right_column.setMaximumWidth(0)
        if hasattr(self, "encode_stats_frame"):
            self.encode_stats_frame.setVisible(
                index in (self.TAB_ENCODE, self.TAB_ARCHIVE) and not is_paper,
            )
        if hasattr(self, "codec_navigator"):
            self.codec_navigator.setVisible(
                index == self.TAB_ENCODE and not is_archive and not is_paper,
            )
        if index == self.TAB_ENCODE and hasattr(self, "codec_navigator"):
            self.codec_navigator.refresh()
        elif index == self.TAB_ARCHIVE:
            self._sync_archive_idle_stats()
        self.codec_navigator.hide()
        if is_paper:
            self.btn_clear_list.hide()
            self.btn_clear_done.hide()
            self.btn_refresh_list.hide()
        else:
            self.btn_clear_list.show()
            self.btn_clear_done.show()
            self.btn_refresh_list.show()
            self._update_clear_done_highlight()
            if not is_archive:
                self.v_splitter.setSizes([2000, 40])

    def _update_clear_done_highlight(self) -> None:
        """« Clear done » s'allume quand la liste active contient des fichiers traités."""
        panel = self._active_mode_panel()
        n = panel.done_count() if panel is not None else 0
        self.btn_clear_done.setText(tr('Clear done ({0})').format(n) if n else tr("Clear done"))
        self.btn_clear_done.setStyleSheet(
            "QPushButton { background: #2f6b3f; color: #ffffff; border: 1px solid #7FD49B; font-weight: bold; }"
            if n else ""
        )

    def _on_panel_pagination_changed(
        self,
        page: int,
        total_pages: int,
        total_rows: int,
        page_size: int,
    ) -> None:
        sender = self.sender()
        active = self._active_work_panel()
        self._update_clear_done_highlight()
        if sender is active:
            self.pagination.set_state(
                page=page,
                total_pages=total_pages,
                total_rows=total_rows,
                page_size=page_size,
            )
            if sender is self.archive_panel:
                self.pagination.setVisible(total_pages > 1)
            if sender is self.encode_panel:
                self.codec_navigator.refresh(keep_position=True)

    def _on_page_selected(self, page: int) -> None:
        panel = self._active_work_panel()
        if panel is not None:
            panel.set_page(page)

    def _force_refresh_active_list(self) -> None:
        pair = self._pair_for_tab(self._tab_group.checkedId())
        if pair is not None:
            pair[1].refresh()      # ENCODED / DECODED, même pendant un traitement
        if self._worker and self._worker.isRunning():
            return
        if self.main_body_stack.currentIndex() == 1:
            self.archive_panel._queue_snapshot = None
            self.archive_panel.refresh()
            self._sync_archive_idle_stats()
            self.log("info", tr("ARCHIVE queue refreshed"))
            return
        current = self._stack_current()
        if isinstance(current, ModePanel):
            current._queue_snapshot = None
            current.refresh()
            if current is self.encode_panel:
                self.codec_navigator.refresh()
            label = "ENCODE" if current is self.encode_panel else "DECODE"
            self.log("info", tr('{0} queue refreshed').format(label))
        elif isinstance(current, PaperDataPanel):
            current.reload_lists()
            self.log("info", tr("Paper Data lists refreshed"))

    def _refresh_active_panel(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        if self.main_body_stack.currentIndex() == 1:
            self.archive_panel.refresh_if_changed()
            self._sync_archive_idle_stats()
            return
        current = self._stack_current()
        if current == self.encode_panel:
            self.encode_panel.refresh_if_changed()
            self.codec_navigator.refresh()
        elif current == self.decode_panel:
            self.decode_panel.refresh_if_changed()

    def _sync_archive_idle_stats(self) -> None:
        if self._tab_group.checkedId() != self.TAB_ARCHIVE:
            return
        if self._worker and self._worker.isRunning():
            return
        text = format_archive_idle_stats(MODE_ARCHIVE)
        self.encode_stats_label.setText(text)
        self.encode_stats_label.setToolTip(text)

    def _clear_active_list(self) -> None:
        panel = self._stack_current()
        if isinstance(panel, PaperDataPanel):
            panel.clear_list()
        elif isinstance(panel, (ModePanel, ArchivePanel)):
            panel._clear()
        if self._tab_group.checkedId() == self.TAB_ARCHIVE:
            self._sync_archive_idle_stats()

    def _clear_done_active_list(self) -> None:
        panel = self._stack_current()
        if isinstance(panel, PaperDataPanel):
            panel.clear_done()
        elif isinstance(panel, (ModePanel, ArchivePanel)):
            panel._clear_done()

    def _send_to_decode(self, paths: list) -> None:
        if not paths:
            return
        for raw in paths:
            self.log("info", tr('→ DECODE : {0}').format(Path(raw).name))
        added = add_paths(paths, mode=MODE_DECODE)
        self.decode_panel._queue_snapshot = None
        self.decode_panel.refresh()
        self.decode_panel.mark_fresh(paths)
        self._select_tab(self.TAB_DECODE)
        n_new = len(added)
        n_skip = len(paths) - n_new
        msg = tr('{0} notice(s) envoyée(s) vers DECODE').format(n_new)
        if n_skip:
            msg += tr(' ({0} déjà en liste)').format(n_skip)
        self.log("ok", msg)

    def _decode_now(self, paths: list) -> None:
        """Decode depuis la liste ENCODED : met les notices dans DECODE et lance le décodage."""
        self._send_to_decode(paths)
        if self._worker and self._worker.isRunning():
            self.log("info", tr("Un traitement est en cours : les notices attendent dans DECODE"))
            return
        wanted = {str(Path(p).resolve()).lower() for p in paths}
        def full(f: dict) -> str:
            raw = f.get("full_path") or str(Path(f.get("path", "")) / f.get("name", ""))
            return str(Path(raw).resolve()).lower()

        ids = [int(f["id"]) for f in list_files(MODE_DECODE)
               if f.get("id") is not None and f.get("state") != "work" and full(f) in wanted]
        if ids:
            self.decode_panel._start(ids, "selected")

    def _decode_for_paper(self, paths: list) -> None:
        """Decode depuis PAPER DATA : on reste sur la page ; le résultat s'affiche dans son aperçu à la fin du job."""
        if not paths:
            return
        add_paths(paths, mode=MODE_DECODE)
        self.decode_panel._queue_snapshot = None
        self.decode_panel.refresh()
        self.decode_panel.mark_fresh(paths)
        self._glow_tab(self._btn_decode)
        wanted = {str(Path(p).resolve()).lower(): p for p in paths}
        rows = [f for f in list_files(MODE_DECODE) if f.get("id") is not None and self._row_key(f) in wanted]
        done = {}
        for f in rows:
            if f.get("state") == "done" and (out := self._decoded_file(wanted[self._row_key(f)], f.get("output_dir"))):
                done[wanted[self._row_key(f)]] = out
        if done:
            self.paper_panel.preview.show_decoded(done)
        todo = [int(f["id"]) for f in rows if f.get("state") not in ("work", "done")]
        if not todo:
            return
        if self._worker and self._worker.isRunning():
            self.log("info", tr("Un traitement est en cours : les notices attendent dans DECODE"))
            return
        self._paper_decode_wait = wanted
        self.decode_panel._start(todo, "selected")

    @staticmethod
    def _row_key(f: dict) -> str:
        raw = f.get("full_path") or str(Path(f.get("path", "")) / f.get("name", ""))
        try:
            return str(Path(raw).resolve()).lower()
        except OSError:
            return raw.lower()

    def _paper_decode_finished(self) -> bool:
        """Decode lancé depuis PAPER DATA : le résultat va dans son aperçu, sans bandeau. True si c'était le cas."""
        wanted = getattr(self, "_paper_decode_wait", None)
        if not wanted:
            return False
        self._paper_decode_wait = None
        out = {}
        for f in list_files(MODE_DECODE):
            k = self._row_key(f)
            if k in wanted and f.get("state") == "done" and (got := self._decoded_file(wanted[k], f.get("output_dir"))):
                out[wanted[k]] = got
        self.paper_panel.preview.show_decoded(out)
        self.decoded_browser.refresh()
        return True

    def _mark_job_fresh(self, panel, job_mode: str) -> None:
        """Fin de job : les lignes traitées et leurs résultats (ENCODED / DECODED) passent en jaune."""
        if job_mode not in (MODE_ENCODE, MODE_DECODE) or not self._job_file_ids:
            return
        ids = {int(i) for i in self._job_file_ids}
        done = [f for f in list_files(job_mode) if f.get("id") is not None and int(f["id"]) in ids
                and f.get("state") == "done"]
        if not done:
            return
        panel.mark_fresh_ids(int(f["id"]) for f in done)
        outs = []
        for f in done:
            src = f.get("full_path") or str(Path(f.get("path", "")) / f.get("name", ""))
            if (out := self._decoded_file(src, f.get("output_dir"))) is not None:
                outs.append(out)
        browser = self.decoded_browser if job_mode == MODE_DECODE else self.encoded_browser
        browser.mark_fresh(outs)

    @staticmethod
    def _decoded_file(notice: str, output: str | None) -> Path | None:
        """Le fichier restauré d'une notice : output_dir est parfois le dossier, pas le fichier."""
        if not output:
            return None
        out = Path(output)
        if out.is_file():
            return out
        if not out.is_dir():
            return None
        stem = Path(notice).stem.lower()
        hits = [p for p in out.iterdir() if p.is_file() and p.name.lower().startswith(stem)]
        return max(hits, key=lambda p: p.stat().st_mtime) if hits else None

    def _on_codec_navigate(self, file_id: int) -> None:
        if self._stack_current() == self.encode_panel:
            self.encode_panel.focus_file_id(file_id)
            self.codec_navigator.note_selection(file_id)

    def _on_clear_codec_filter(self, filter_key: str) -> None:
        from pnakotus.codec_filters import FILTER_GROUPS
        from pnakotus.queue import remove_files_by_filter

        label = next((lbl for key, lbl in FILTER_GROUPS if key == filter_key), filter_key)
        removed = remove_files_by_filter(filter_key, mode=MODE_ENCODE)
        if removed <= 0:
            self.log("info", tr('Aucun fichier à retirer pour « {0} »').format(label))
            return
        self.log("ok", tr('{0} fichier(s) retiré(s) — {1}').format(removed, label))
        self.encode_panel._queue_snapshot = None
        self.encode_panel.refresh()
        self.codec_navigator.refresh(keep_position=False)

    def _on_encode_selection_changed(self, file_row: dict) -> None:
        fid = file_row.get("id")
        if fid is not None:
            self.codec_navigator.note_selection(int(fid))

    def _quick_send(self, key: str, paths: list) -> None:
        """Envoi depuis la colonne de droite : on reste sur la page, l'onglet visé s'illumine."""
        if not paths:
            return
        n = len(paths)
        if key == "decode":
            added = add_paths(paths, mode=MODE_DECODE)
            self.decode_panel._queue_snapshot = None
            self.decode_panel.refresh()
            self.decode_panel.mark_fresh(paths)
            btn, name = self._btn_decode, "DECODE"
        elif key == "archive":
            added = add_paths(paths, mode=MODE_ARCHIVE)
            self.archive_panel._queue_snapshot = None
            self.archive_panel.refresh()
            btn, name = self._btn_archive, "ARCHIVE"
        else:
            added = [None] * self.paper_panel.add_paths(paths)
            btn, name = self._btn_paper, tr("PAPER DATA")
        skip = n - len(added)
        self.log("ok", tr('{0} fichier(s) envoyé(s) vers {1}').format(len(added), name) + (tr(' ({0} déjà en liste)').format(skip) if skip else ""))
        self._glow_tab(btn)
        what = Path(paths[0]).name if n == 1 else f"{n} notices"
        self._show_toast(f"Sent to {name}", what + (tr(' — {0} already there').format(skip) if skip else ""),
                         warn=skip == n, ms=3500)

    def _glow_tab(self, btn) -> None:
        """Brève lueur autour de l'onglet qui vient de recevoir quelque chose."""
        from PySide6.QtCore import QVariantAnimation
        from PySide6.QtWidgets import QGraphicsDropShadowEffect

        color = {"paperTab": "#7fe0a0", "archiveTab": "#f0a060"}.get(btn.objectName(), "#a89bff")
        fx = QGraphicsDropShadowEffect(btn)
        fx.setOffset(0, 0)
        fx.setColor(QColor(color))
        btn.setGraphicsEffect(fx)
        anim = QVariantAnimation(btn)
        anim.setDuration(1200)
        anim.setKeyValueAt(0.0, 0.0)
        anim.setKeyValueAt(0.25, 34.0)
        anim.setKeyValueAt(0.55, 18.0)
        anim.setKeyValueAt(1.0, 0.0)
        anim.valueChanged.connect(lambda v: fx.setBlurRadius(float(v)))
        anim.finished.connect(lambda: btn.setGraphicsEffect(None))
        anim.start(QVariantAnimation.DeletionPolicy.DeleteWhenStopped)

    def _send_to_archive(self, paths: list) -> None:
        if not paths:
            return
        for raw in paths:
            self.log("info", tr('→ ARCHIVE : {0}').format(Path(raw).name))
        added = add_paths(paths, mode=MODE_ARCHIVE)
        self.archive_panel._queue_snapshot = None
        self.archive_panel.refresh()
        self._select_tab(self.TAB_ARCHIVE)
        n_new = len(added)
        n_skip = len(paths) - n_new
        msg = tr('{0} notice(s) envoyée(s) vers ARCHIVE').format(n_new)
        if n_skip:
            msg += tr(' ({0} déjà en liste)').format(n_skip)
        self.log("ok", msg)

    def _send_to_paper(self, paths: list) -> None:
        if not paths:
            return
        for raw in paths:
            self.log("info", tr('→ PAPER DATA : {0}').format(Path(raw).name))
        n_new = self.paper_panel.add_paths(paths)
        self._select_tab(self.TAB_PAPER)
        n_skip = len(paths) - n_new
        msg = tr('{0} fichier(s) envoyé(s) vers PAPER DATA').format(n_new)
        if n_skip:
            msg += tr(' ({0} déjà en file)').format(n_skip)
        self.log("ok", msg)

    def log(self, level: str, msg: str) -> None:
        colors = {"ok": "#97C459", "warn": "#EF9F27", "info": "#bbb"}
        c = colors.get(level, "#bbb")
        safe = (
            msg.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        self.console.append(f'<span style="color:{c}">{safe}</span>')
        sb = self.console.verticalScrollBar()
        sb.setValue(sb.maximum())
        # rafraîchir l'affichage, mais jamais en cascade : processEvents livrait la ligne suivante, qui
        # rappelait log(), etc. Un codec qui écrit des centaines de lignes d'un coup (T-rex : extraction des
        # images) empilait les appels jusqu'au débordement de pile, et Pnakotus fermait.
        if not getattr(self, "_in_log_refresh", False):
            self._in_log_refresh = True
            try:
                QApplication.processEvents()
            finally:
                self._in_log_refresh = False

    def _on_archive_preview_progress(self, done: int, total: int) -> None:
        total = max(1, total)
        self.status_label.setText(tr('Preview proxy {0}/{1}').format(done, total))
        self.job_progress.setMaximum(total)
        self.job_progress.setValue(min(done, total))
        self.job_progress.setFormat(tr('%v / %m — proxy'))

    def _on_archive_preview_finished(self) -> None:
        preview_running = (
            hasattr(self, "archive_panel")
            and (
                getattr(self.archive_panel, "_preview_active", False)
                or (
                    self.archive_panel._preview_worker is not None
                    and self.archive_panel._preview_worker.isRunning()
                )
            )
        )
        if self._worker and self._worker.isRunning():
            return
        if preview_running:
            return
        self._reset_preview_progress_ui()

    def _on_decode_preview_progress(self, done: int, total: int) -> None:
        total = max(1, total)
        self.status_label.setText(tr('Preview decode {0}/{1}').format(done, total))
        self.job_progress.setMaximum(total)
        self.job_progress.setValue(min(done, total))
        self.job_progress.setFormat(tr('%v / %m — preview'))

    def _on_decode_preview_finished(self) -> None:
        preview_running = (
            hasattr(self, "decode_panel")
            and (
                getattr(self.decode_panel, "_preview_active", False)
                or (
                    self.decode_panel._preview_worker is not None
                    and self.decode_panel._preview_worker.isRunning()
                )
            )
        )
        if self._worker and self._worker.isRunning():
            return
        if preview_running:
            return
        self._reset_preview_progress_ui()

    def _reset_preview_progress_ui(self) -> None:
        self.status_label.setText(tr("Prêt"))
        self.job_progress.setMaximum(1)
        self.job_progress.setValue(0)
        self.job_progress.setFormat("%v / %m")

    def _update_job_progress(self) -> None:
        if not self._job_file_ids:
            return
        rows = {f["id"]: f for f in list_files(self._job_mode)}
        total = len(self._job_file_ids)
        done = sum(
            1
            for fid in self._job_file_ids
            if rows.get(fid, {}).get("state") in ("done", "error")
        )
        if done < total and total == 1:
            self.job_progress.setRange(0, 0)  # un seul fichier : barre animée tant qu'il tourne
        else:
            self.job_progress.setRange(0, max(1, total))
            self.job_progress.setValue(min(done, total))
        self._update_job_eta(done, total)
        if self._job_mode == MODE_ENCODE:
            self._update_encode_stats(partial=True)
        elif self._job_mode == MODE_ARCHIVE:
            self._update_archive_stats(partial=True)

    def _update_encode_stats(self, *, partial: bool) -> None:
        if not self._job_file_ids or self._job_source_bytes <= 0:
            return
        _, pnak_bytes = encode_batch_bytes(
            self._job_file_ids,
            mode=MODE_ENCODE,
            source_bytes=self._job_source_bytes,
        )
        eta = self._job_eta_text or None
        if is_job_paused() and not eta:
            eta = "PAUSE"
        text = format_encode_stats(
            self._job_source_bytes,
            pnak_bytes,
            partial=partial,
            eta=eta,
        )
        self.encode_stats_label.setText(text)
        self.encode_stats_label.setToolTip(text)

    def _update_job_eta(self, done: int, total: int) -> None:
        import time

        self._job_eta_text = ""
        if self._job_mode != MODE_ENCODE or total <= 0 or done <= 0 or self._job_t0 <= 0:
            if self._worker and self._worker.isRunning() and is_job_paused():
                self._job_eta_text = "PAUSE"
                self._update_encode_stats(partial=True)
            return
        elapsed = time.monotonic() - self._job_t0
        if elapsed <= 0:
            return
        remaining = (elapsed / done) * max(0, total - done)
        eta_txt = format_job_eta(remaining)
        if is_job_paused():
            eta_txt = f"{eta_txt} · PAUSE" if eta_txt else "PAUSE"
        self._job_eta_text = eta_txt
        self._update_encode_stats(partial=True)

    def _update_archive_stats(self, *, partial: bool) -> None:
        if not self._job_file_ids:
            return
        src = self._job_source_bytes
        if src <= 0:
            src, _ = archive_batch_bytes(self._job_file_ids, mode=MODE_ARCHIVE)
            self._job_source_bytes = src
        _, arch_bytes = archive_batch_bytes(
            self._job_file_ids,
            mode=MODE_ARCHIVE,
            source_bytes=src,
        )
        self.encode_stats_label.setText(
            format_archive_stats(
                src,
                arch_bytes,
                partial=partial,
                n_files=len(self._job_file_ids),
                compact=True,
            )
        )
        self.encode_stats_label.setToolTip(self.encode_stats_label.text())

    def _reset_idle_progress(self) -> None:
        self.job_progress.setMaximum(1)
        self.job_progress.setValue(0)

    def _open_url(self, path: Path) -> None:
        url = QUrl.fromLocalFile(str(path.resolve()))
        if not QDesktopServices.openUrl(url):
            self.log("warn", tr("Impossible d'ouvrir : {0}").format(path))

    def _open_last_session_log(self) -> None:
        if self._last_session_log and self._last_session_log.is_file():
            self._open_url(self._last_session_log)
        else:
            self.log("warn", tr("Aucun log de session pour l'instant"))

    def _open_log_folder(self) -> None:
        folder = self._last_session_log_dir or month_logs_dir()
        folder.mkdir(parents=True, exist_ok=True)
        self._open_url(folder)

    def _toggle_pause_job(self) -> None:
        if not self._worker or not self._worker.isRunning():
            return
        panel = self._active_work_panel()
        mode = self._job_mode or MODE_ENCODE
        if is_job_paused():
            request_resume()
            if panel is not None and hasattr(panel, "set_job_paused"):
                panel.set_job_paused(False)
            label = {MODE_ARCHIVE: "ARCHIVE", MODE_DECODE: "Decode"}.get(mode, "Encode")
            self.log("info", tr('{0} repris').format(label))
        else:
            request_pause()
            if panel is not None and hasattr(panel, "set_job_paused"):
                panel.set_job_paused(True)
            if mode == MODE_ARCHIVE:
                self.log("warn", tr("ARCHIVE en pause (effet limité sur un lot monolithique)"))
            else:
                self.log("warn", tr('{0} en pause (après le fichier en cours)').format('Decode' if mode == MODE_DECODE else 'Encode'))

    def _file_encode_batch(self) -> None:
        if self._worker and self._worker.isRunning() and self._job_mode == MODE_ENCODE:
            info = rotate_encode_batch(MODE_ENCODE, log=self.log)
        else:
            info = file_idle_done_batches(MODE_ENCODE, log=self.log)
        if info:
            self.encode_panel._queue_snapshot = None
            self.encode_panel.refresh()
            folder_ids = info.get("folder_ids") or []
            if not folder_ids and info.get("folder_id"):
                folder_ids = [info["folder_id"]]
            if folder_ids:
                self.encode_panel.focus_folder_id(int(folder_ids[0]))

    def _abort_job(self) -> None:
        if not self._worker or not self._worker.isRunning():
            return
        mode = self._job_mode or MODE_ENCODE
        if mode == MODE_ENCODE:
            panel = self.encode_panel
        elif mode == MODE_ARCHIVE:
            panel = self.archive_panel
        else:
            panel = self.decode_panel
        self.log("warn", tr("Annulation demandée…"))
        abort_job(mode, log=self.log)
        self.encode_panel.set_job_paused(False)
        panel.refresh()

    def _start_job(self, job_mode: str, file_ids: list[int], batch_kind: str = "lot") -> None:
        if self._worker and self._worker.isRunning():
            self.log("warn", tr("Tâche déjà en cours — attendez la fin ou Annuler"))
            return

        rows = {f["id"]: f for f in list_files(job_mode)}
        names = [rows.get(fid, {}).get("name", "?") for fid in file_ids[:3]]
        if job_mode == MODE_ENCODE:
            verb = "ENCODE"
        elif job_mode == MODE_ARCHIVE:
            verb = "ARCHIVE"
        else:
            verb = "DECODE"
        self.log("info", f"▶ {verb} : {', '.join(names)}" + (f" (+{len(file_ids) - 3})" if len(file_ids) > 3 else ""))

        if job_mode == MODE_ENCODE:
            panel = self.encode_panel
        elif job_mode == MODE_ARCHIVE:
            panel = self.archive_panel
        else:
            panel = self.decode_panel
        panel.set_busy(True)
        self._job_file_ids = list(file_ids)
        self._job_mode = job_mode
        self.status_label.setText(tr("Traitement en cours…"))
        self.job_progress.setRange(0, max(1, len(file_ids)))
        self.job_progress.setValue(0)
        import time
        self._job_t0 = time.monotonic()
        self._job_eta_text = ""

        if job_mode == MODE_ENCODE:
            self._job_source_bytes, _ = encode_batch_bytes(file_ids, mode=MODE_ENCODE)
            text = format_encode_stats(self._job_source_bytes, 0, partial=True)
            self.encode_stats_label.setText(text)
            self.encode_stats_label.setToolTip(text)
        elif job_mode == MODE_ARCHIVE:
            self._job_source_bytes, _ = archive_batch_bytes(file_ids, mode=MODE_ARCHIVE)
            text = format_archive_stats(
                self._job_source_bytes,
                0,
                partial=True,
                n_files=len(file_ids),
                compact=True,
            )
            self.encode_stats_label.setText(text)
            self.encode_stats_label.setToolTip(text)
        else:
            self._job_source_bytes = 0
            self.encode_stats_label.setText(format_encode_stats(0, 0))

        worker = JobWorker(file_ids, job_mode=job_mode, queue_mode=job_mode, batch_kind=batch_kind)
        worker.log.connect(self.log, Qt.ConnectionType.QueuedConnection)
        worker.log.connect(self._on_job_log_line, Qt.ConnectionType.QueuedConnection)
        self._start_live_progress(verb)
        worker.tick.connect(lambda: self._on_job_tick(panel), Qt.ConnectionType.QueuedConnection)
        worker.finished_job.connect(
            lambda r, p=panel, m=job_mode: self._on_done(r, p, m),
            Qt.ConnectionType.QueuedConnection,
        )
        worker.finished.connect(
            lambda p=panel: self._on_worker_finished(p),
            Qt.ConnectionType.QueuedConnection,
        )
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        worker.start()

    def _start_unarchive_job(self, file_ids: list[int]) -> None:
        if self._worker and self._worker.isRunning():
            self.log("warn", tr("Tâche déjà en cours — attendez la fin ou Annuler"))
            return
        rows = {f["id"]: f for f in list_files(MODE_ARCHIVE)}
        names = [rows.get(fid, {}).get("name", "?") for fid in file_ids[:3]]
        self.log(
            "info",
            tr('▶ UNZIP : {0}').format(', '.join(names))
            + (f" (+{len(file_ids) - 3})" if len(file_ids) > 3 else ""),
        )
        panel = self.archive_panel
        panel.set_busy(True)
        self._job_file_ids = list(file_ids)
        self._job_mode = MODE_ARCHIVE
        self.status_label.setText(tr("Extraction en cours…"))
        self.job_progress.setMaximum(max(1, len(file_ids)))
        self.job_progress.setValue(0)
        import time
        self._job_t0 = time.monotonic()
        self._job_eta_text = ""
        self._job_source_bytes = 0

        worker = JobWorker(
            file_ids,
            job_mode=MODE_ARCHIVE,
            queue_mode=MODE_ARCHIVE,
            archive_op="unzip",
        )
        worker.log.connect(self.log, Qt.ConnectionType.QueuedConnection)
        worker.tick.connect(lambda: self._on_job_tick(panel), Qt.ConnectionType.QueuedConnection)
        worker.finished_job.connect(
            lambda r, p=panel, m=MODE_ARCHIVE: self._on_done(r, p, m),
            Qt.ConnectionType.QueuedConnection,
        )
        worker.finished.connect(
            lambda p=panel: self._on_worker_finished(p),
            Qt.ConnectionType.QueuedConnection,
        )
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        worker.start()

    # ── suivi en direct : temps écoulé, fichier en cours, dernière étape ──
    def _start_live_progress(self, verb: str) -> None:
        import time

        self._live_verb = verb
        self._live_t0 = time.monotonic()
        self._live_step = "démarrage…"
        if not hasattr(self, "_live_timer"):
            self._live_timer = QTimer(self)
            self._live_timer.timeout.connect(self._tick_live_progress)
        self._live_timer.start(1000)
        self._update_job_progress()
        self._tick_live_progress()

    def _stop_live_progress(self) -> None:
        if hasattr(self, "_live_timer"):
            self._live_timer.stop()
        self.job_progress.setRange(0, 1)

    def _on_job_log_line(self, _level: str, msg: str) -> None:
        line = " ".join(str(msg).split())
        if not line or line.startswith(("▶", "warnings.warn")) or "UserWarning" in line:
            return
        self._live_step = line if len(line) <= 70 else line[:67] + "…"

    def _tick_live_progress(self) -> None:
        import time

        if not self._job_file_ids:
            self._stop_live_progress()
            return
        rows = {f["id"]: f for f in list_files(self._job_mode)}
        total = len(self._job_file_ids)
        done = sum(1 for fid in self._job_file_ids
                   if rows.get(fid, {}).get("state") in ("done", "error"))
        current = next((rows[fid].get("name", "") for fid in self._job_file_ids
                        if rows.get(fid, {}).get("state") == "work"), "")
        el = int(time.monotonic() - self._live_t0)
        clock = f"{el // 60}:{el % 60:02d}"
        idx = min(done + 1, total)
        text = f"{self._live_verb} {idx}/{total}"
        if current:
            text += f" · {current if len(current) <= 40 else current[:37] + '…'}"
        text += f" · {clock} · {self._live_step}"
        self.status_label.setText(text)
        self.status_label.setToolTip(text)

    def _on_worker_finished(self, panel) -> None:
        """Filet de sécurité si finished_job n'a pas débloqué l'UI."""
        self._stop_live_progress()
        if getattr(panel, "_busy", False):
            panel.set_busy(False)
            self.status_label.setText(tr("Prêt"))
            self._reset_idle_progress()
            self._worker = None

    def _on_job_tick(self, panel) -> None:
        import time
        now = time.monotonic()
        if now - self._last_job_tick < 0.75:
            return
        self._last_job_tick = now
        panel.refresh()
        self._update_job_progress()
        if panel is self.encode_panel:
            self.codec_navigator.refresh()

    def _on_done(self, result: dict, panel, job_mode: str) -> None:
        try:
            self._finish_job_ui(result, panel, job_mode)
        except Exception as exc:
            self.log("warn", tr('Erreur clôture job : {0}').format(exc))
            panel.set_busy(False)
            self.status_label.setText(tr("Prêt"))
            self._reset_idle_progress()
            self._worker = None

    def _finish_job_ui(self, result: dict, panel, job_mode: str) -> None:
        self._stop_live_progress()
        panel.set_busy(False)
        panel.refresh()
        quiet = panel is self.decode_panel and self._paper_decode_finished()
        self._mark_job_fresh(panel, job_mode)
        self.status_label.setText(tr("Prêt"))
        file_ids_done = list(self._job_file_ids)
        pnak_bytes = 0
        if job_mode == MODE_ENCODE and file_ids_done and self._job_source_bytes > 0:
            _, pnak_bytes = encode_batch_bytes(
                file_ids_done,
                mode=MODE_ENCODE,
                source_bytes=self._job_source_bytes,
            )
            text = format_encode_stats(self._job_source_bytes, pnak_bytes)
            self.encode_stats_label.setText(text)
            self.encode_stats_label.setToolTip(text)
        elif job_mode == MODE_ARCHIVE and file_ids_done:
            src = int(result.get("source_bytes") or self._job_source_bytes or 0)
            arch = int(result.get("archived_bytes") or 0)
            if arch <= 0:
                _, arch = archive_batch_bytes(
                    file_ids_done,
                    mode=MODE_ARCHIVE,
                    source_bytes=src or None,
                )
            if src <= 0:
                src, _ = archive_batch_bytes(file_ids_done, mode=MODE_ARCHIVE)
            text = format_archive_stats(
                src,
                arch,
                payload_bytes=result.get("payload_bytes"),
                codebook_bytes=result.get("codebook_bytes"),
                codebook_embedded=bool(result.get("codebook_embedded")),
                n_files=int(result.get("n_files") or len(file_ids_done)),
                compact=True,
            )
            self.encode_stats_label.setText(text)
            self.encode_stats_label.setToolTip(text)
            pnak_bytes = arch
            self._job_source_bytes = src
        rows = {
            int(f["id"]): f
            for f in list_files(job_mode)
            if f.get("id") is not None
        }
        try:
            log_path = write_session_log(
                job_mode=job_mode,
                file_ids=file_ids_done,
                result=result,
                rows=rows,
                source_bytes=self._job_source_bytes,
                pnak_bytes=pnak_bytes,
            )
            self._last_session_log = log_path
            self._last_session_log_dir = log_path.parent
            self.btn_open_log.setEnabled(True)
        except OSError as exc:
            self.log("warn", tr('Log session non écrit : {0}').format(exc))

        self.job_progress.setValue(self.job_progress.maximum())
        self._job_file_ids = []

        if result.get("aborted"):
            self.log("warn", tr("Opération annulée"))
        elif result.get("error"):
            self.log("warn", str(result["error"]))
        else:
            main_msg, failure_lines = build_console_summary(
                job_mode=job_mode,
                result=result,
                source_bytes=self._job_source_bytes,
                pnak_bytes=pnak_bytes,
            )
            has_failures = any(not ln.startswith("COPIE") for ln in failure_lines)
            level = "warn" if has_failures else "ok"
            self.log(level, main_msg)
            for line in failure_lines:
                self.log("info" if line.startswith("COPIE") else "warn", line)

        self._job_source_bytes = 0
        self._job_eta_text = ""
        self._reset_idle_progress()
        self.encode_panel.set_job_paused(False)
        self.archive_panel.set_job_paused(False)
        self.decode_panel.set_job_paused(False)
        if job_mode not in (MODE_ENCODE, MODE_ARCHIVE):
            self.encode_stats_label.setText(format_encode_stats(0, 0))
        if job_mode == MODE_ENCODE:
            self.codec_navigator.refresh()
        if job_mode == MODE_ARCHIVE:
            self.archive_panel.on_archive_done(result.get("archive_file"))
        if not result.get("aborted") and job_mode in (MODE_ENCODE, MODE_DECODE) and not quiet:
            self._toast_job_done(job_mode, int(result.get("ok") or 0), int(result.get("fail") or 0))
        self._worker = None

    # ── bandeau de fin de traitement, en bas à droite, par-dessus la console ──
    def _toast_job_done(self, job_mode: str, ok: int, fail: int) -> None:
        if ok <= 0 and fail <= 0:
            return
        if job_mode == MODE_ENCODE:
            self.encoded_browser.refresh()
            head = tr("File encoded") if ok == 1 else tr('Queue encoded — {0} files').format(ok)
            tail = (tr("Your notice is at the top of ENCODED. Right-click it → Decode to check the result.")
                    if ok == 1 else
                    tr("The notices are at the top of ENCODED. Right-click → Decode to check the result."))
        else:
            self.decoded_browser.refresh()
            head = tr("File restored") if ok == 1 else tr('Queue decoded — {0} files').format(ok)
            tail = tr("It is at the top of DECODED. Double-click to open it.") if ok == 1 else \
                   tr("They are at the top of DECODED. Double-click to open one.")
        if fail:
            head += tr(' · {0} failed (see console)').format(fail)
        if ok <= 0:
            tail = tr("Nothing was produced: see the console for details.")
        self._show_toast(head, tail, warn=fail > 0)

    def _show_toast(self, head: str, tail: str, *, warn: bool = False, ms: int = 12000) -> None:
        if not hasattr(self, "_toast"):
            self._toast = QLabel(self)
            self._toast.setWordWrap(True)
            self._toast.setCursor(Qt.CursorShape.PointingHandCursor)
            self._toast.setToolTip(tr("Click to close"))
            self._toast.mousePressEvent = lambda _e: self._toast.hide()
            self._toast_timer = QTimer(self)
            self._toast_timer.setSingleShot(True)
            self._toast_timer.timeout.connect(self._toast.hide)
        bg, border = ("#f0a830", "#ffd27a") if warn else ("#38c172", "#a6f0c4")
        self._toast.setStyleSheet(
            f"QLabel {{ background: {bg}; color: #101010; border: 2px solid {border};"
            " border-radius: 8px; padding: 10px 14px; font-size: 13px; }}"
        )
        self._toast.setText(tr('<b>✓ {0}</b><br>{1}').format(head, tail) if not warn else tr('<b>⚠ {0}</b><br>{1}').format(head, tail))
        self._toast.setFixedWidth(360)
        self._toast.adjustSize()
        self._place_toast()
        self._toast.show()
        self._toast.raise_()
        self._toast_timer.start(ms)

    def _place_toast(self) -> None:
        if not hasattr(self, "_toast"):
            return
        sb = self.statusBar().height() if self.statusBar().isVisible() else 0
        bottom = self.status_label.mapTo(self, self.status_label.rect().topLeft()).y() \
            if self.status_label.isVisible() else self.height() - sb
        x = self.width() - self._toast.width() - 18
        y = bottom - self._toast.height() - 10
        self._toast.move(max(8, x), max(8, y))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place_toast()

    def _refresh_tools(self) -> None:
        tools = tool_status()
        self.tools_table.setRowCount(len(tools))
        for i, t in enumerate(tools):
            self.tools_table.setItem(i, 0, QTableWidgetItem(t.get("label", t["id"])))
            ok = t.get("installed")
            st = QTableWidgetItem("✓" if ok else (tr("opt.") if t.get("optional") else tr("missing")))
            st.setForeground(QColor("#97C459" if ok else ("#888" if t.get("optional") else "#E24B4A")))
            self.tools_table.setItem(i, 1, st)
            self.tools_table.setItem(i, 2, QTableWidgetItem(t.get("path", "")))

