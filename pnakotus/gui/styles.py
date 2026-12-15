"""Thème sombre type client P2P / FTP classique."""

DARK_QSS = """
QMainWindow, QWidget {
    background-color: #1a1a1a;
    color: #e0e0e0;
    font-family: "Segoe UI", system-ui, sans-serif;
    font-size: 12px;
}
QMenuBar {
    background-color: #222;
    border-bottom: 1px solid #383838;
    padding: 2px;
}
QMenuBar::item:selected { background-color: #333; }
QMenu {
    background-color: #2a2a2a;
    border: 1px solid #484848;
}
QMenu::item:selected { background-color: #534AB7; }
QToolBar {
    background-color: #222;
    border-bottom: 1px solid #383838;
    spacing: 6px;
    padding: 4px;
}
QToolButton {
    background-color: #2a2a2a;
    border: 1px solid #484848;
    border-radius: 4px;
    padding: 5px 10px;
    color: #e0e0e0;
}
QToolButton:hover { background-color: #333; }
QToolButton:pressed { background-color: #534AB7; }
QSplitter::handle { background-color: #383838; width: 3px; }
QTreeWidget, QTableWidget, QTextEdit {
    font-family: Consolas, "Cascadia Mono", monospace;
    font-size: 11px;
    background-color: #141414;
}
QTableWidget {
    background-color: #1a1a1a;
    alternate-background-color: #222;
    border: 1px solid #383838;
    gridline-color: #383838;
    selection-background-color: #231f42;
    selection-color: #EEEDFE;
}
QTableWidget::item:selected {
    background-color: #231f42;
    color: #EEEDFE;
}
QTableWidget::item:selected:!active {
    background-color: #2d2855;
    color: #c8c4e8;
}
QTreeWidget, QListWidget {
    background-color: #1a1a1a;
    alternate-background-color: #222;
    border: 1px solid #383838;
    gridline-color: #383838;
    selection-background-color: #231f42;
    selection-color: #EEEDFE;
}
QHeaderView::section {
    background-color: #222;
    color: #aaa;
    border: none;
    border-right: 1px solid #383838;
    border-bottom: 1px solid #383838;
    padding: 4px 6px;
    font-size: 11px;
}
QPushButton {
    background-color: #2a2a2a;
    border: 1px solid #484848;
    border-radius: 5px;
    padding: 6px 12px;
    color: #e0e0e0;
}
QPushButton:hover { background-color: #333; }
QPushButton#primary {
    background-color: #534AB7;
    border-color: #534AB7;
    color: #EEEDFE;
}
QPushButton#primary:hover { background-color: #6058cc; }
QPushButton#secondaryAction {
    font-size: 11px;
    padding: 5px 10px;
    color: #bbb;
}
QPushButton#secondaryAction:disabled {
    color: #555;
    border-color: #333;
}
QPushButton#abortBtn {
    background-color: #2a2218;
    border: 1px solid #5a4030;
    color: #c87840;
    font-size: 10px;
    padding: 4px 8px;
    min-width: 0;
}
QPushButton#jobCtrlBtn {
    background-color: #222;
    border: 1px solid #444;
    color: #bbb;
    font-size: 10px;
    padding: 4px 8px;
    min-width: 0;
}
QPushButton#jobCtrlBtn:hover:enabled {
    background-color: #2e2e2e;
    border-color: #666;
    color: #eee;
}
QPushButton#jobCtrlBtn:disabled {
    color: #555;
    border-color: #333;
}
QPushButton#abortBtn:hover:enabled {
    background-color: #3a2e20;
    border-color: #8a5838;
    color: #e09050;
}
QPushButton#abortBtn:disabled {
    background-color: #222;
    border-color: #333;
    color: #555;
}
QPushButton#clearList {
    background-color: #1a1a1a;
    border: 1px solid #333;
    border-radius: 4px;
    color: #666;
    padding: 3px 12px;
    font-size: 11px;
    margin-left: 24px;
}
QPushButton#clearList:hover {
    background-color: #281010;
    border-color: #5a3a3a;
    color: #c87070;
}
QPushButton#removeBtn {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 4px;
    color: #888;
    padding: 0;
    min-width: 22px;
    max-width: 22px;
    min-height: 22px;
    max-height: 22px;
    font-size: 14px;
    font-weight: bold;
}
QPushButton#removeBtn:hover {
    background-color: #281010;
    border-color: #5a1a1a;
    color: #E24B4A;
}
QLabel#rankHandle {
    color: #888;
    font-size: 11px;
    font-weight: 600;
    font-family: Consolas, "Cascadia Mono", monospace;
}
QLabel#rankHandle:hover {
    color: #c8c4e8;
}
QToolButton#moveBtn {
    border: none;
    background: transparent;
    color: #666;
    font-size: 8px;
    padding: 0;
    margin: 0;
}
QToolButton#moveBtn:hover {
    color: #ccc;
    background-color: #333;
    border-radius: 2px;
}
QToolButton#folderToggle {
    border: none;
    background: transparent;
    color: #aaa;
    font-size: 10px;
    padding: 0;
}
QToolButton#folderToggle:hover {
    color: #e0e0e0;
    background-color: #333;
    border-radius: 3px;
}
QWidget#tabBarRow {
    background-color: #1a1a1a;
    border-bottom: 1px solid #383838;
}
QPushButton#workTab {
    background-color: #252238;
    color: #a8a4c8;
    border: 1px solid #3d3858;
    border-bottom: none;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    padding: 7px 18px;
    font-weight: 600;
    min-width: 72px;
}
QPushButton#workTab:hover:!checked {
    background-color: #2c2844;
    color: #c8c4e8;
}
QPushButton#workTab:checked {
    background-color: #342f5c;
    color: #EEEDFE;
    border: 1px solid #534AB7;
    border-bottom: 2px solid #7F77DD;
}
QPushButton#archiveTab {
    background-color: #2a2218;
    color: #c8a080;
    border: 1px solid #4a3828;
    border-bottom: none;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    padding: 7px 18px;
    font-weight: 600;
    min-width: 72px;
}
QPushButton#archiveTab:hover:!checked {
    background-color: #342a20;
    color: #e0b090;
}
QPushButton#archiveTab:checked {
    background-color: #3d2e22;
    color: #f0d8c0;
    border: 1px solid #8a5838;
    border-bottom: 2px solid #c87840;
}
QPushButton#paperTab {
    background-color: #1a2820;
    color: #88c8a0;
    border: 1px solid #2a4838;
    border-bottom: none;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    padding: 7px 18px;
    font-weight: 600;
    min-width: 72px;
}
QPushButton#paperTab:hover:!checked {
    background-color: #223028;
    color: #a8e0b8;
}
QPushButton#paperTab:checked {
    background-color: #243830;
    color: #d0f0d8;
    border: 1px solid #3a7850;
    border-bottom: 2px solid #58a870;
}
QWidget#tabGap {
    background: transparent;
}
QPushButton#archivePrimary {
    background-color: #8a5838;
    border-color: #8a5838;
    color: #fff5eb;
    font-weight: 600;
}
QPushButton#archivePrimary:hover:enabled {
    background-color: #a06848;
    border-color: #a06848;
}
QPushButton#archivePrimary:disabled {
    background-color: #3a2e28;
    border-color: #4a3828;
    color: #666;
}
QPushButton#archiveSecondary {
    font-size: 11px;
    padding: 5px 10px;
    color: #c8a080;
    border-color: #5a4030;
}
QPushButton#archiveSecondary:hover:enabled {
    background-color: #342a20;
    color: #e0b090;
}
QPushButton#archiveSecondary:disabled {
    color: #555;
    border-color: #333;
}
QPushButton#decodePrimary {
    background-color: #534AB7;
    border-color: #534AB7;
    color: #EEEDFE;
    font-weight: 600;
}
QPushButton#decodePrimary:hover:enabled {
    background-color: #6058cc;
    border-color: #6058cc;
}
QPushButton#decodePrimary:disabled {
    background-color: #2a2844;
    border-color: #3d3858;
    color: #666;
}
QPushButton#decodeSecondary {
    font-size: 11px;
    padding: 5px 10px;
    color: #c8c4e8;
    border-color: #534AB7;
}
QPushButton#decodeSecondary:hover:enabled {
    background-color: #2c2844;
    color: #EEEDFE;
}
QPushButton#decodeSecondary:disabled {
    color: #555;
    border-color: #333;
}
QPushButton#infoTab {
    background-color: transparent;
    color: #777;
    border: 1px solid transparent;
    border-bottom: none;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    padding: 7px 14px;
}
QPushButton#infoTab:hover:!checked {
    color: #aaa;
    background-color: #222;
}
QPushButton#infoTab:checked {
    background-color: #262626;
    color: #ccc;
    border: 1px solid #383838;
    border-bottom: 2px solid #555;
}
QWidget#codecNav {
    background-color: #1a1a1a;
    border: 1px solid #383838;
    border-radius: 4px;
}
QScrollArea#codecNavScroll {
    background: transparent;
    border: none;
}
QWidget#codecNavList {
    background: transparent;
}
QWidget#codecNavRow, QWidget#codecNavRowActive {
    border-radius: 3px;
}
QWidget#codecNavRowActive {
    background-color: #2a2848;
}
QLabel#codecNavRowLabel {
    font-size: 10px;
    color: #ccc;
}
QPushButton#codecNavClear {
    font-size: 9px;
    color: #c87840;
    background: transparent;
    border: 1px solid #484848;
    border-radius: 3px;
    padding: 0 5px;
}
QPushButton#codecNavClear:hover {
    background-color: #3a2820;
    border-color: #c87840;
}
QToolButton#codecSortReverse {
    font-size: 10px;
    color: #aaa;
    background: transparent;
    border: none;
}
QToolButton#codecSortReverse:hover {
    color: #ddd;
}
QLabel#codecNavPos {
    color: #aaa;
    font-size: 11px;
}
QComboBox#codecNavFilter {
    background-color: #222;
    border: 1px solid #484848;
    border-radius: 4px;
    padding: 3px 6px;
    min-height: 22px;
}
QSplitter#consoleSplit::handle {
    background-color: #383838;
    width: 3px;
}
QStackedWidget#mainStack {
    border: none;
    background: #1a1a1a;
}
QWidget#sidePanel, QStackedWidget#sidePanelStack {
    background-color: #1e1e1e;
    border-left: 1px solid #383838;
}
QWidget#sidePanel QPushButton#primary,
QWidget#sidePanel QPushButton#archivePrimary,
QWidget#sidePanel QPushButton#decodePrimary {
    min-height: 30px;
    padding: 7px 12px;
    font-size: 12px;
}
QWidget#sidePanel QPushButton#secondaryAction,
QWidget#sidePanel QPushButton#archiveSecondary,
QWidget#sidePanel QPushButton#decodeSecondary {
    min-height: 28px;
    padding: 6px 12px;
    font-size: 11px;
}
QWidget#sidePanel QPushButton#abortBtn,
QWidget#sidePanel QPushButton#jobCtrlBtn {
    min-height: 26px;
    min-width: 52px;
    padding: 5px 10px;
    font-size: 11px;
}
QLabel#previewThumb {
    background-color: #141414;
    border: 1px solid #383838;
    border-radius: 4px;
    color: #555;
    min-height: 120px;
    padding: 6px;
}
QStatusBar {
    background-color: #222;
    border-top: 1px solid #383838;
    color: #888;
}
QProgressBar {
    border: 1px solid #383838;
    border-radius: 3px;
    background: #333;
    text-align: center;
    color: #aaa;
    max-height: 14px;
}
QProgressBar::chunk { background-color: #7F77DD; border-radius: 2px; }
QFrame#encodeStats {
    border: 1px solid #484848;
    border-radius: 4px;
    background-color: #1e1e1e;
    padding: 0 8px;
}
QLabel#encodeStatsText {
    color: #b8b8b8;
    font-size: 11px;
    padding: 2px 0;
}
QLabel#title { font-weight: 600; letter-spacing: 0.08em; font-size: 13px; }
QLabel#muted { color: #888; font-size: 11px; }
QLabel#codecReminder { color: #666; font-size: 9px; }
QCheckBox#toolbarCheck {
    font-size: 10px;
    color: #777;
    spacing: 3px;
}
QPushButton#advancedBtn {
    font-size: 10px;
    letter-spacing: 0.06em;
    padding: 5px 12px;
    color: #999;
    background-color: #242424;
    border: 1px solid #444;
    border-radius: 4px;
}
QPushButton#advancedBtn:hover {
    color: #ddd;
    background-color: #2e2e2e;
}
#advancedOverlay {
    background-color: rgba(8, 8, 12, 0.82);
}
#advancedOverlayPanel {
    background-color: #222;
    border: 1px solid #484848;
    border-radius: 8px;
    min-width: 360px;
    max-width: 420px;
}
QLabel#advancedOverlayTitle {
    font-weight: 600;
    letter-spacing: 0.08em;
    font-size: 12px;
    color: #ddd;
}
QLabel#advancedOverlayDisclaimer {
    color: #888;
    font-size: 10px;
    line-height: 1.35;
}
QPushButton#advancedOverlayClose {
    background: rgba(0,0,0,0.35);
    color: #eee;
    border: 1px solid #555;
    border-radius: 14px;
    font-size: 16px;
}
QToolButton#sendAction, QToolButton#openOutputsBtn, QToolButton#addFilesBtn {
    font-size: 11px;
    padding: 5px 10px;
    min-width: 96px;
    background-color: #2a2a2a;
    border: 1px solid #484848;
    border-radius: 4px;
}
QToolButton#sendAction::menu-indicator, QToolButton#openOutputsBtn::menu-indicator,
QToolButton#addFilesBtn::menu-indicator {
    image: none;
    width: 0px;
}
QToolButton#sendAction:disabled, QToolButton#openOutputsBtn:disabled,
QToolButton#addFilesBtn:disabled {
    color: #555;
}
QComboBox#sendAction {
    font-size: 11px;
    min-width: 168px;
    padding: 4px 8px;
    background-color: #2a2a2a;
    border: 1px solid #484848;
    border-radius: 4px;
}
QComboBox#sendAction:disabled {
    color: #555;
}
QComboBox#sendAction QAbstractItemView {
    background-color: #2a2a2a;
    border: 1px solid #484848;
    selection-background-color: #534AB7;
}
QComboBox#sendAction QAbstractItemView::item:disabled {
    color: #555;
}
QPushButton#sendGo {
    font-size: 11px;
    padding: 5px 12px;
    min-width: 52px;
}
QPushButton#sendGo:disabled {
    color: #555;
    border-color: #333;
}
QLabel#pageRange {
    color: #888;
    font-size: 11px;
    min-width: 120px;
}
QPushButton#pageNav {
    background-color: #1a1a1a;
    border: 1px solid #383838;
    border-radius: 4px;
    color: #aaa;
    padding: 2px 8px;
    font-size: 13px;
    min-width: 26px;
    max-width: 26px;
}
QPushButton#pageNav:hover:enabled {
    background-color: #2a2a2a;
    color: #e0e0e0;
}
QPushButton#pageNav:disabled {
    color: #444;
    border-color: #2a2a2a;
}
QPushButton#pageBtn, QPushButton#pageBtnActive {
    background-color: #1a1a1a;
    border: 1px solid #383838;
    border-radius: 4px;
    color: #aaa;
    padding: 2px 0;
    font-size: 11px;
    min-height: 22px;
}
QPushButton#pageBtn:hover {
    background-color: #2a2a2a;
    color: #e0e0e0;
}
QPushButton#pageBtnActive {
    background-color: #534AB7;
    border-color: #534AB7;
    color: #EEEDFE;
}
QSpinBox#pageJump {
    min-width: 48px;
    max-width: 56px;
    padding: 2px 4px;
    font-size: 11px;
    background-color: #2a2a2a;
    border: 1px solid #484848;
    border-radius: 4px;
}
QPushButton#pageGo {
    font-size: 11px;
    padding: 3px 10px;
    min-width: 36px;
}
QGroupBox {
    border: 1px solid #383838;
    border-radius: 6px;
    margin-top: 8px;
    padding-top: 8px;
    color: #aaa;
}
QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; }
QLabel#paperTitle {
    font-size: 16px;
    font-weight: 600;
    color: #a8e0b8;
}
QLabel#paperStatus {
    color: #88c8a0;
    font-size: 11px;
}
QLabel#paperIntro, QLabel#paperHint {
    color: #888;
    font-size: 11px;
}
QLabel#paperDragHint {
    color: #a8d8b8;
    font-size: 14px;
    font-weight: 600;
    letter-spacing: 0.3px;
}
QWidget#paperDoneNotice {
    background-color: #2a2418;
    border: 1px solid #6a5030;
    border-radius: 4px;
}
QLabel#paperDoneNoticeText {
    color: #d8b870;
    font-size: 10px;
}
QGroupBox#paperGroup {
    border-color: #2a4838;
    color: #88c8a0;
}
QPushButton#paperPrimary {
    background-color: #3a7850;
    border-color: #3a7850;
    color: #e8f8ec;
    font-weight: 600;
    padding: 8px 16px;
}
QPushButton#paperPrimary:hover:enabled {
    background-color: #489060;
    border-color: #489060;
}
QPushButton#paperPrimary:disabled {
    background-color: #243028;
    border-color: #2a4838;
    color: #666;
}
QPushButton#paperSecondary {
    font-size: 11px;
    padding: 5px 10px;
    color: #88c8a0;
    border-color: #3a7850;
}
QPushButton#paperSecondary:hover:enabled {
    background-color: #223028;
    color: #a8e0b8;
}
QPushButton#paperAction {
    font-size: 10px;
    font-weight: 600;
    padding: 2px 4px;
    min-width: 48px;
    max-width: 52px;
    min-height: 22px;
    max-height: 24px;
    color: #88c8a0;
    border-color: #3a7850;
}
QPushButton#paperAction:hover:enabled {
    background-color: #223028;
    color: #a8e0b8;
}
QPushButton#paperAction:disabled {
    color: #555;
    border-color: #333;
}
QComboBox#paperActionCombo {
    font-size: 10px;
    font-weight: 600;
    min-height: 22px;
    max-height: 24px;
    padding: 1px 4px;
    color: #88c8a0;
    border-color: #3a7850;
    background-color: #1a2420;
}
QComboBox#paperActionCombo:hover:enabled {
    background-color: #223028;
    color: #a8e0b8;
}
QComboBox#paperActionCombo::drop-down {
    border: none;
    width: 14px;
}
QComboBox#paperActionCombo:disabled {
    color: #555;
    border-color: #333;
}
QPushButton#paperActionGo {
    font-size: 10px;
    font-weight: 600;
    padding: 1px 4px;
    min-width: 26px;
    max-width: 30px;
    min-height: 22px;
    max-height: 24px;
    color: #88c8a0;
    border-color: #3a7850;
}
QPushButton#paperActionGo:hover:enabled {
    background-color: #223028;
    color: #a8e0b8;
}
QPushButton#paperActionGo:disabled {
    color: #555;
    border-color: #333;
}
QWidget#paperSectionHeader {
    background-color: #1a2820;
}
QPushButton#paperSectionBtn {
    font-size: 9px;
    padding: 2px 5px;
    color: #88c8a0;
    border-color: #3a7850;
}
QPushButton#paperSectionBtn:hover:enabled {
    background-color: #223028;
    color: #a8e0b8;
}
"""
