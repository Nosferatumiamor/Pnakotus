"""Lance l'application bureau."""

from __future__ import annotations

from pnakotus.i18n import tr

import sys
import traceback

from PySide6.QtCore import QElapsedTimer, Qt, QTimer
from PySide6.QtWidgets import QApplication, QSplashScreen

from pnakotus.branding import apply_windows_taskbar_identity, load_app_icon, load_splash_pixmap
from pnakotus.gui.main_window import MainWindow
from pnakotus.gui.styles import DARK_QSS
from pnakotus.paths import DATA, ensure_runtime_dirs

LOG_FILE = DATA / "launcher.log"
MIN_SPLASH_MS = 1800


def _fatal(msg: str) -> None:
    ensure_runtime_dirs()
    try:
        LOG_FILE.write_text(msg + "\n", encoding="utf-8")
    except OSError:
        pass
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, msg[:2000], tr("Pnakotus — erreur"), 0x10)
        except Exception:
            print(msg, file=sys.stderr)
    else:
        print(msg, file=sys.stderr)


def run_gui() -> int:
    apply_windows_taskbar_identity()
    app = QApplication(sys.argv)
    app.setApplicationName("Pnakotus")
    app.setApplicationDisplayName("Pnakotus")
    app.setStyle("Fusion")
    app.setStyleSheet(DARK_QSS)

    icon = load_app_icon()
    if icon is not None:
        app.setWindowIcon(icon)

    splash: QSplashScreen | None = None
    splash_t0 = QElapsedTimer()
    splash_t0.start()

    def splash_msg(msg: str) -> None:
        if splash is None:
            return
        splash.showMessage(
            msg,
            Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
            Qt.GlobalColor.white,
        )
        app.processEvents()

    try:
        splash_pix = load_splash_pixmap()
        if splash_pix is not None:
            splash = QSplashScreen(splash_pix)
            if icon is not None:
                splash.setWindowIcon(icon)
            splash.show()
            app.processEvents()

        splash_msg("Initialisation…")
        win = MainWindow()
        win.startup_splash_message.connect(splash_msg)
    except Exception:
        if splash is not None:
            splash.close()
            app.processEvents()
        raise

    def present_main() -> None:
        delay = max(0, MIN_SPLASH_MS - splash_t0.elapsed())

        def show() -> None:
            if icon is not None:
                win.setWindowIcon(icon)
            win.show()
            if splash is not None:
                splash.finish(win)

        QTimer.singleShot(delay, show)

    win.startup_ready.connect(present_main)
    return app.exec()


def main_entry() -> None:
    try:
        sys.exit(run_gui())
    except Exception:
        _fatal(traceback.format_exc())
        sys.exit(1)
