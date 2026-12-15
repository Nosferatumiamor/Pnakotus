"""
vlm_service.py — serveur VLM local (llama-server / llama.cpp) pour TRACE-C

Expose une API OpenAI-compatible (/v1/chat/completions + /v1/models)
utilisée par vlm_transcribe.py. Remplace LM Studio.

Modèle : Gemma 4 E2B vision instruct + mmproj (tools/vlm/, voir setup_vlm.ps1).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from pnakotus.paths import LOGS, TOOLS, ensure_runtime_dirs

DEFAULT_VLM_PORT = 1234
DEFAULT_VLM_MODEL = "google/gemma-4-e2b"
DEFAULT_VLM_HOST = "127.0.0.1"
DEFAULT_VLM_HF_REPO = "ggml-org/gemma-4-E2B-it-GGUF"
DEFAULT_VLM_QUANT = "Q8_0"

_SERVER_PROC: subprocess.Popen | None = None
_RESOLVED_MODEL: str | None = None
_LOG_FILE: Path | None = None


def _vlm_dir() -> Path:
    return TOOLS / "vlm"


def _llama_cpp_roots() -> list[Path]:
    roots = [TOOLS / "llama.cpp", TOOLS]
    return [r for r in roots if r.is_dir()]


def llama_server_exe() -> Path | None:
    for rel in (
        "llama.cpp/llama-server.exe",
        "llama.cpp/llama-server",
        "llama-server.exe",
        "llama-server",
    ):
        p = TOOLS / rel
        if p.is_file():
            return p
    for root in _llama_cpp_roots():
        for name in ("llama-server.exe", "llama-server"):
            for p in root.rglob(name):
                if p.is_file():
                    return p
    return None


def _list_vlm_ggufs() -> list[Path]:
    d = _vlm_dir()
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob("*.gguf") if p.is_file())


def vision_model_gguf() -> Path | None:
    for name in (
        "gemma-4-e2b-it.gguf",
        "gemma-4-e2b.gguf",
        "google_gemma-4-e2b-it.gguf",
    ):
        p = _vlm_dir() / name
        if p.is_file():
            return p
    models: list[Path] = []
    for p in _list_vlm_ggufs():
        low = p.name.lower()
        if "mmproj" in low:
            continue
        if "gemma" in low and p.stat().st_size > 500_000_000:
            models.append(p)
    if not models:
        return None
    return max(models, key=lambda x: x.stat().st_size)


def _paired_mmproj(model: Path) -> Path | None:
    for name in (
        "mmproj-gemma-4-e2b.gguf",
        "gemma-4-e2b-mmproj.gguf",
        "mmproj.gguf",
    ):
        p = model.parent / name
        if p.is_file():
            return p
    m = re.search(r"-((?:Q\d[\w_.]+)|bf16)$", model.stem, re.I)
    if m:
        quant = m.group(1)
        for p in model.parent.glob(f"mmproj*{quant}*.gguf"):
            return p
    for p in model.parent.glob("mmproj*.gguf"):
        return p
    return None


def vision_mmproj() -> Path | None:
    for name in (
        "mmproj-gemma-4-e2b.gguf",
        "gemma-4-e2b-mmproj.gguf",
        "mmproj.gguf",
    ):
        p = _vlm_dir() / name
        if p.is_file():
            return p
    model = vision_model_gguf()
    if model:
        return _paired_mmproj(model)
    for p in _list_vlm_ggufs():
        if "mmproj" in p.name.lower():
            return p
    return None


def vlm_installed() -> bool:
    if llama_server_exe() is None:
        return False
    return vision_model_gguf() is not None and vision_mmproj() is not None


def vlm_install_hint() -> str:
    if vlm_installed():
        return "VLM installé (llama-server + Gemma 4 E2B)"
    missing: list[str] = []
    if llama_server_exe() is None:
        missing.append("llama-server (scripts\\setup_vlm.ps1)")
    if vision_model_gguf() is None or vision_mmproj() is None:
        missing.append("Gemma 4 E2B + mmproj dans tools\\vlm\\")
    return "VLM incomplet — " + ", ".join(missing)


def get_vlm_settings(cfg: dict[str, Any] | None = None) -> dict[str, str]:
    if cfg is None:
        from pnakotus.config import load_config
        cfg = load_config()
    host = str(cfg.get("vlm_host", DEFAULT_VLM_HOST))
    port = int(cfg.get("vlm_port", DEFAULT_VLM_PORT))
    base = str(cfg.get("vlm_base_url") or f"http://{host}:{port}/v1").rstrip("/")
    if not base.endswith("/v1"):
        base = base + "/v1"
    model = _RESOLVED_MODEL or str(cfg.get("vlm_model", DEFAULT_VLM_MODEL))
    return {"base_url": base, "model": model, "host": host, "port": str(port)}


def _models_url(base_url: str) -> str:
    return base_url.rstrip("/").removesuffix("/v1") + "/v1/models"


def list_vlm_models(base_url: str | None = None, timeout: float = 2.5) -> list[str]:
    settings = get_vlm_settings()
    url = _models_url(base_url or settings["base_url"])
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return []
    out: list[str] = []
    for item in body.get("data") or []:
        mid = item.get("id")
        if mid:
            out.append(str(mid))
    return out


def resolve_vlm_model(
    base_url: str | None = None,
    preferred: str | None = None,
    *,
    timeout: float = 2.5,
) -> str | None:
    settings = get_vlm_settings()
    pref = (preferred or settings["model"]).lower()
    models = list_vlm_models(base_url, timeout=timeout)
    if not models:
        return None
    for m in models:
        if m.lower() == pref:
            return m
    for m in models:
        ml = m.lower()
        if pref in ml or "gemma-4" in ml or "gemma" in ml:
            return m
    return models[0]


def vlm_available(base_url: str | None = None, timeout: float = 2.5) -> bool:
    return bool(list_vlm_models(base_url, timeout=timeout))


def _vlm_log_path() -> Path:
    ensure_runtime_dirs()
    return LOGS / "vlm_server.log"


def _server_env(exe: Path) -> dict[str, str]:
    env = os.environ.copy()
    bindir = str(exe.parent)
    env["PATH"] = bindir + os.pathsep + env.get("PATH", "")
    return env


def _gpu_layers(cfg: dict[str, Any]) -> int:
    layers = int(cfg.get("vlm_n_gpu_layers", 99))
    if cfg.get("vlm_force_cpu"):
        return 0
    return max(0, layers)


def start_vlm_server(
    cfg: dict[str, Any] | None = None,
    *,
    log: Callable[[str, str], None] | None = None,
) -> bool:
    """Démarre llama-server en arrière-plan si binaire + modèle présents."""
    global _SERVER_PROC, _RESOLVED_MODEL, _LOG_FILE

    if vlm_available():
        _RESOLVED_MODEL = resolve_vlm_model()
        return True
    if _SERVER_PROC is not None and _SERVER_PROC.poll() is None:
        return vlm_available()

    exe = llama_server_exe()
    model = vision_model_gguf()
    mmproj = vision_mmproj()
    if not exe:
        if log:
            log("warn", "VLM : llama-server absent — scripts\\setup_vlm.ps1")
        return False
    if not model or not mmproj:
        if log:
            log("warn", "VLM : modèle Gemma 4 / mmproj absent dans tools\\vlm\\")
        return False

    from pnakotus.config import load_config
    c = cfg or load_config()
    settings = get_vlm_settings(c)
    host = settings["host"]
    port = settings["port"]
    n_gpu = _gpu_layers(c)

    cmd = [
        str(exe),
        "--model", str(model),
        "--mmproj", str(mmproj),
        "--host", host,
        "--port", port,
        "--ctx-size", str(int(c.get("vlm_ctx_size", 4096))),
        "--n-gpu-layers", str(n_gpu),
        "--parallel", str(int(c.get("vlm_parallel", 1))),
    ]
    if n_gpu > 0 and c.get("vlm_flash_attn", True):
        cmd.append("--flash-attn")

    log_path = _vlm_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)

    def _launch(cmd_list: list[str]) -> bool:
        global _SERVER_PROC, _LOG_FILE
        try:
            log_fh = open(log_path, "a", encoding="utf-8", errors="replace")
        except OSError:
            log_fh = subprocess.DEVNULL  # type: ignore[assignment]
        try:
            _SERVER_PROC = subprocess.Popen(
                cmd_list,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                cwd=str(exe.parent),
                env=_server_env(exe),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            _LOG_FILE = log_path
            return True
        except OSError as exc:
            if log:
                log("warn", f"VLM : impossible de lancer llama-server — {exc}")
            return False

    if log:
        device = f"GPU ({n_gpu} couches)" if n_gpu > 0 else "CPU"
        log(
            "info",
            f"VLM : démarrage llama-server ({device}) — {model.name} — log {log_path}",
        )

    if not _launch(cmd):
        return False

    import time
    wait_s = float(c.get("vlm_startup_timeout", 180))
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if _SERVER_PROC.poll() is not None:
            if "--flash-attn" in cmd and log:
                log("info", "VLM : retry sans --flash-attn…")
                cmd = [x for x in cmd if x != "--flash-attn"]
                if not _launch(cmd):
                    return False
                deadline = time.monotonic() + wait_s
                continue
            tail = ""
            try:
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
            except OSError:
                pass
            if log:
                log("warn", "VLM : llama-server s'est arrêté — voir data/logs/vlm_server.log")
                if tail.strip():
                    for line in tail.strip().splitlines()[-4:]:
                        log("info", f"  llama-server> {line}")
            return False
        if vlm_available(settings["base_url"], timeout=1.5):
            _RESOLVED_MODEL = resolve_vlm_model(settings["base_url"])
            if log and _RESOLVED_MODEL:
                log("ok", f"VLM prêt : {_RESOLVED_MODEL} @ {settings['base_url']}")
            return True
        time.sleep(1.0)

    if log:
        log("warn", f"VLM : timeout ({int(wait_s)}s) — modèle encore en chargement ou GPU saturé")
    return vlm_available(settings["base_url"], timeout=2.0)


def ensure_vlm(
    cfg: dict[str, Any] | None = None,
    *,
    auto_start: bool = True,
    log: Callable[[str, str], None] | None = None,
) -> bool:
    if vlm_available():
        global _RESOLVED_MODEL
        _RESOLVED_MODEL = resolve_vlm_model()
        return True
    if not auto_start:
        return False
    from pnakotus.config import load_config
    c = cfg or load_config()
    if not c.get("vlm_auto_start", True):
        return False
    return start_vlm_server(c, log=log)


def stop_vlm_server() -> None:
    global _SERVER_PROC, _RESOLVED_MODEL
    if _SERVER_PROC is not None and _SERVER_PROC.poll() is None:
        _SERVER_PROC.terminate()
        try:
            _SERVER_PROC.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _SERVER_PROC.kill()
    _SERVER_PROC = None
    _RESOLVED_MODEL = None


def vlm_status() -> dict[str, Any]:
    settings = get_vlm_settings()
    exe = llama_server_exe()
    model = vision_model_gguf()
    mmproj = vision_mmproj()
    running = vlm_available()
    resolved = resolve_vlm_model() if running else _RESOLVED_MODEL
    return {
        "installed": vlm_installed(),
        "running": running,
        "base_url": settings["base_url"],
        "model": settings["model"],
        "model_resolved": resolved,
        "llama_server": str(exe) if exe else None,
        "vision_gguf": str(model) if model else None,
        "mmproj": str(mmproj) if mmproj else None,
        "log_file": str(_vlm_log_path()),
        "hint": vlm_install_hint(),
    }
