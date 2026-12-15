"""Aperçu proxy TRACE-I sans upscale (CompressAI decode uniquement)."""

from __future__ import annotations

import importlib.util
import struct
import time
from collections.abc import Callable
from functools import lru_cache

from pnakotus.paths import codec_script

# Aperçu inspecteur : résolution réduite pour l'affichage (le décode neuronal reste à taille proxy)
PREVIEW_PROXY_SCALE = 0.5

# Preview via sous-processus isolé après warmup : GPU OK (opt-out via PNAK_PREVIEW_CPU=1).
PREVIEW_FORCE_CPU = False


def preview_device(ti) -> str:
    """Device pour les previews GUI."""
    import os

    if os.environ.get("PNAK_PREVIEW_CPU", "").strip().lower() in ("1", "true", "yes"):
        return "cpu"
    if PREVIEW_FORCE_CPU:
        return "cpu"
    return ti.pick_device()


@lru_cache(maxsize=1)
def load_trace_i_runtime():
    spec = importlib.util.spec_from_file_location(
        "pnak_trace_i_preview",
        codec_script("trace_i", "trace_i.py"),
    )
    if spec is None or spec.loader is None:
        raise ImportError("Module TRACE-I introuvable")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def trace_i_proxy_image_from_info(
    ti,
    pnak_bytes: bytes,
    device: str | None = None,
    *,
    scale: float = PREVIEW_PROXY_SCALE,
    log: Callable[[str, str], None] | None = None,
):
    """Retourne une PIL.Image du proxy décodé, ou None."""
    if not pnak_bytes or not pnak_bytes.startswith(b"PNKI"):
        return None
    try:
        info = ti.load_pnak_bytes(pnak_bytes)
    except (AssertionError, OSError, ValueError, struct.error) as exc:
        if log:
            log("warn", f"Preview — notice illisible : {exc}")
        return None
    proxy_w, proxy_h = info["proxy_size"]
    dev = device or ti.pick_device()
    t0 = time.perf_counter()
    if log:
        log(
            "info",
            f"Preview — décodage MS-ILLM q{info['quality']} "
            f"({proxy_w}×{proxy_h} → ×{scale:.0%}, {dev})…",
        )
    img = ti.decode_info_image(info, dev)      # morceaux (visages) recollés au bon endroit
    if img is None:
        return None
    if scale and 0.0 < scale < 1.0:
        from PIL import Image

        w, h = img.size
        img = img.resize(
            (max(1, int(w * scale)), max(1, int(h * scale))),
            Image.Resampling.LANCZOS,
        )
    if log:
        ms = int((time.perf_counter() - t0) * 1000)
        log("info", f"Preview — décodé en {ms} ms ({img.size[0]}×{img.size[1]})")
    return img


def trace_i_proxy_image(pnak_bytes: bytes):
    """Retourne une PIL.Image RGB du proxy décodé, ou None."""
    try:
        ti = load_trace_i_runtime()
        return trace_i_proxy_image_from_info(ti, pnak_bytes, ti.pick_device())
    except Exception:
        return None


def trace_i_proxy_png_bytes(pnak_bytes: bytes) -> bytes | None:
    img = trace_i_proxy_image(pnak_bytes)
    if img is None:
        return None
    import io

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()
