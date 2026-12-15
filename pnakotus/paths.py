"""Chemins portables — le repo peut vivre n'importe où."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"


def get_root() -> Path:
    env = os.environ.get("PNAKOTUS_ROOT")
    if env:
        return Path(env).resolve()
    # pnakotus/paths.py → racine du repo
    return Path(__file__).resolve().parent.parent


ROOT = get_root()
CODECS = ROOT / "codecs"
TOOLS = ROOT / "tools"
PAPERDATA_TOOL = TOOLS / "paper-data"
IMAGEMAGICK = TOOLS / "imagemagick"

USER_CONFIG = Path.home() / ".pnakotus" / "config.json"
DEFAULT_OUTPUTS = ROOT / "OUTPUTS"


def configured_outputs_dir() -> Path | None:
    """Dossier des sorties choisi par l'utilisateur (réglage « outputs_dir » de ~/.pnakotus/config.json)."""
    try:
        import json

        value = json.loads(USER_CONFIG.read_text(encoding="utf-8")).get("outputs_dir")
    except (OSError, ValueError):
        return None
    return Path(value).expanduser() if value else None


def set_outputs_dir(path: Path | None) -> None:
    """Enregistre le dossier des sorties (None = retour au défaut). Pris en compte au prochain démarrage."""
    import json

    try:
        cfg = json.loads(USER_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    if path is None:
        cfg.pop("outputs_dir", None)
    else:
        cfg["outputs_dir"] = str(Path(path).resolve())
    USER_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    USER_CONFIG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def _resolve_outputs_root() -> Path:
    """Ordre : variable PNAKOTUS_OUTPUTS, puis réglage de l'application, puis <dossier du programme>/OUTPUTS."""
    env = os.environ.get("PNAKOTUS_OUTPUTS") or os.environ.get("PNAKOTUS_DATA")
    if env:
        return Path(env).resolve()
    chosen = configured_outputs_dir()
    if chosen is not None:
        try:
            chosen.mkdir(parents=True, exist_ok=True)
            return chosen.resolve()
        except OSError:
            pass                      # disque débranché, droits… : on retombe sur le défaut
    outputs = DEFAULT_OUTPUTS
    legacy = ROOT / "data"
    if outputs.is_dir():
        return outputs
    if legacy.is_dir():
        return legacy
    outputs.mkdir(parents=True, exist_ok=True)
    return outputs


OUTPUTS = _resolve_outputs_root()
DATA = OUTPUTS  # compat interne (queue, work, logs…)
TRONCS = OUTPUTS / "troncs"
ENCODED = OUTPUTS / "encoded"
DECODED = OUTPUTS / "decoded"
PAPERDATA_PRINTS = OUTPUTS / "paper_prints"
PAPERDATA_SCANS = OUTPUTS / "paper_scans"
PAPERDATA_RESTORED = DECODED / "Paper Data Restored"
ARCHIVED = OUTPUTS / "archived"
CODEBOOKS = OUTPUTS / "codebooks"
LOGS = OUTPUTS / "logs"
WORK = OUTPUTS / "work"
QUEUE_CORRUPT = OUTPUTS / "queue_corrupt"



def venv_python(venv_dir: Path) -> Path:
    """Interpréteur d'un venv : Scripts/python.exe (Windows), bin/python ailleurs."""
    return venv_dir / "Scripts" / "python.exe" if IS_WINDOWS else venv_dir / "bin" / "python"


VENV_PYTHON = venv_python(ROOT / ".venv")
MANIFEST = TOOLS / "manifest.yaml"


def ensure_runtime_dirs() -> None:
    for d in (
        OUTPUTS, TRONCS, ENCODED, DECODED, PAPERDATA_PRINTS, PAPERDATA_SCANS, PAPERDATA_RESTORED,
        ARCHIVED, CODEBOOKS, LOGS, WORK, QUEUE_CORRUPT,
    ):
        d.mkdir(parents=True, exist_ok=True)


# Applications macOS dont le binaire n'est pas dans le PATH.
_MAC_APP_BINARIES = {
    "soffice": "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    "ebook-convert": "/Applications/calibre.app/Contents/MacOS/ebook-convert",
}


def tool(*parts: str) -> Path:
    """Chemin d'un outil sous tools/. Les chemins sont écrits pour Windows (xxx.exe) :
    ailleurs, on prend le même binaire sans .exe dans tools/, sinon celui du système."""
    p = TOOLS.joinpath(*parts)
    if IS_WINDOWS or not p.name.lower().endswith(".exe"):
        return p
    bare = p.with_name(p.name[:-4])
    if bare.is_file():
        return bare
    found = shutil.which(bare.name)
    if found:
        return Path(found)
    mac = _MAC_APP_BINARIES.get(bare.name)
    if sys.platform == "darwin" and mac and Path(mac).is_file():
        return Path(mac)
    return bare


def tool_exe(name: str, *subpath: str) -> Path:
    """Résout un binaire listé dans manifest.yaml (ex: ffmpeg → tools/ffmpeg/bin/ffmpeg.exe)."""
    from pnakotus.tools_manifest import resolve_tool

    return resolve_tool(name, *subpath)


def codec_script(codec: str, filename: str) -> Path:
    return CODECS / codec / filename


def python_exe() -> str:
    if VENV_PYTHON.exists():
        return str(VENV_PYTHON)
    return sys.executable


def bootstrap_sys_path() -> None:
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
