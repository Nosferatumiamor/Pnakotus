"""Point d'entrée : python -m pnakotus"""

from __future__ import annotations

import os

from pnakotus.paths import ROOT, bootstrap_sys_path, ensure_runtime_dirs


def main() -> None:
    bootstrap_sys_path()
    os.environ.setdefault("PNAKOTUS_ROOT", str(ROOT))
    ensure_runtime_dirs()

    try:
        from pnakotus.gui.app import main_entry
    except Exception:
        # avant l'interface (module manquant…) : sous pythonw, sans ça rien ne s'affiche
        _fatal_before_gui()
        raise

    main_entry()


def _fatal_before_gui() -> None:
    import sys
    import traceback

    from pnakotus.paths import DATA

    msg = "Pnakotus n'a pas pu démarrer.\n\n" + traceback.format_exc()
    try:
        (DATA / "launcher.log").write_text(msg, encoding="utf-8")
    except OSError:
        pass
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, msg[-2000:], "Pnakotus — erreur", 0x10)
    else:
        print(msg, file=sys.stderr)


if __name__ == "__main__":
    main()
