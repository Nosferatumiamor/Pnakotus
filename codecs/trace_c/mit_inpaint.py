"""
mit_inpaint.py — effacement texte via LaMa (manga-image-translator)

Stratégie « guidée » (défaut) :
  masque bulle SAM 2.1 depuis le JSON TRACE-C (bbox texte en prompt),
  puis inpaint LaMa direct — sans détection MIT (rate les bulles BD).

Fallback auto : pipeline MIT CLI complet si pas de zones fournies.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

_TRACE_C_DIR = Path(__file__).resolve().parent
_REPO = _TRACE_C_DIR.parents[1]
MIT_ROOT = Path(os.environ.get("MIT_ROOT", _REPO / "tools" / "manga-image-translator"))
MIT_CONFIG = _TRACE_C_DIR / "mit_config_inpaint.json"
DEFAULT_BASE_URL = os.environ.get("MIT_BASE_URL", "http://127.0.0.1:5003")
DEFAULT_TIMEOUT = float(os.environ.get("MIT_TIMEOUT", "600"))
MIT_PYTHON = Path(os.environ.get(
    "MIT_PYTHON",
    _REPO / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python"),
))
MASK_DILATE_PX = int(os.environ.get("MIT_MASK_DILATE", "2"))


def _load_config() -> dict:
    if MIT_CONFIG.is_file():
        return json.loads(MIT_CONFIG.read_text(encoding="utf-8"))
    return {
        "translator": {"translator": "original", "target_lang": "FRA"},
        "render": {"renderer": "none"},
        "inpainter": {"inpainter": "lama_large", "inpainting_size": 1536},
        "detector": {"detector": "default", "detection_size": 1536},
        "mask_dilation_offset": 22,
        "kernel_size": 3,
    }


def _load_tipex_dots():
    path = _TRACE_C_DIR / "tipex_dots.py"
    spec = importlib.util.spec_from_file_location("tipex_dots", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"tipex_dots introuvable : {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build_zone_mask(
    img: Image.Image,
    zones: list[dict],
    from_size: tuple[int, int],
    *,
    dilate_px: int = MASK_DILATE_PX,
) -> np.ndarray:
    """Masque 0/255 — intérieur de chaque bulle connue (JSON TRACE-C)."""
    tipex = _load_tipex_dots()
    mask_img = tipex.build_tipex_mask(img, zones, from_size)
    mask = np.array(mask_img.convert("L"), dtype=np.uint8)
    if dilate_px > 0 and mask.any():
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dilate_px * 2 + 1, dilate_px * 2 + 1))
        mask = cv2.dilate(mask, k, iterations=1)
    return mask


def available(base_url: str | None = None, *, timeout: float = 3.0) -> bool:
    if _cli_ready():
        return True
    url = (base_url or DEFAULT_BASE_URL).rstrip("/")
    for path in ("/docs", "/queue-size", "/"):
        try:
            with urllib.request.urlopen(f"{url}{path}", timeout=timeout) as resp:
                if resp.status < 500:
                    return True
        except (urllib.error.URLError, TimeoutError, OSError):
            continue
    return False


def _cli_ready() -> bool:
    if not MIT_ROOT.is_dir():
        return False
    main_py = MIT_ROOT / "manga_translator" / "__main__.py"
    py = MIT_PYTHON if MIT_PYTHON.is_file() else Path(sys.executable)
    runner = _TRACE_C_DIR / "mit_lama_runner.py"
    return main_py.is_file() and py.is_file() and runner.is_file()


def _encode_multipart(fields: dict[str, str], files: list[tuple[str, str, bytes, str]]) -> tuple[bytes, str]:
    boundary = f"----Pnakotus{secrets.token_hex(12)}"
    chunks: list[bytes] = []
    crlf = b"\r\n"
    for name, value in fields.items():
        chunks.extend([
            f"--{boundary}".encode(),
            f'Content-Disposition: form-data; name="{name}"'.encode(),
            b"",
            value.encode("utf-8"),
        ])
    for name, filename, data, mime in files:
        chunks.extend([
            f"--{boundary}".encode(),
            (
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"'
            ).encode(),
            f"Content-Type: {mime}".encode(),
            b"",
            data,
        ])
    chunks.append(f"--{boundary}--".encode())
    body = crlf.join(chunks) + crlf
    return body, boundary


def _inpaint_api(
    img: Image.Image,
    *,
    base_url: str | None,
    config: dict,
    timeout: float,
) -> Image.Image:
    url = (base_url or DEFAULT_BASE_URL).rstrip("/") + "/translate/with-form/image"
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    body, boundary = _encode_multipart(
        {"config": json.dumps(config, ensure_ascii=False)},
        [("image", "page.png", buf.getvalue(), "image/png")],
    )
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            out = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:800]
        raise RuntimeError(f"MIT HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"MIT API injoignable ({url})") from exc
    return Image.open(io.BytesIO(out)).convert("RGB")


def _lama_guided(
    img: Image.Image,
    mask: np.ndarray,
    *,
    config: dict,
    timeout: float,
    debug_dir: Path | None = None,
) -> Image.Image:
    if not _cli_ready():
        raise RuntimeError(
            f"LaMa MIT indisponible — repo {MIT_ROOT} + deps (scripts/setup_mit.ps1)."
        )
    if not mask.any():
        raise RuntimeError("Masque bulle vide — aucune zone à inpainter.")
    py = str(MIT_PYTHON if MIT_PYTHON.is_file() else Path(sys.executable))
    runner = str(_TRACE_C_DIR / "mit_lama_runner.py")
    with tempfile.TemporaryDirectory(prefix="pnakotus_lama_") as tmp:
        tmp_path = Path(tmp)
        src = tmp_path / "input.png"
        mask_path = tmp_path / "mask.png"
        cfg_path = tmp_path / "config.json"
        out_path = tmp_path / "output.png"
        img.convert("RGB").save(src, format="PNG")
        cv2.imwrite(str(mask_path), mask)
        cfg_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        if debug_dir is not None:
            debug_dir.mkdir(parents=True, exist_ok=True)
            img.convert("RGB").save(debug_dir / "mit_input.png", "PNG")
            cv2.imwrite(str(debug_dir / "mit_mask.png"), mask)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(MIT_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONUTF8"] = "1"
        cmd = [py, runner, str(src), str(mask_path), str(out_path), str(cfg_path)]
        print(
            f"RUN LaMa guidé : {len(np.unique(mask))} niveaux masque, "
            f"{np.count_nonzero(mask)} px — {runner}",
            flush=True,
        )
        proc = subprocess.run(
            cmd,
            cwd=str(MIT_ROOT),
            env=env,
            capture_output=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace") if proc.stderr else ""
            out = proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""
            tail = (err or out)[-2500:]
            raise RuntimeError(f"LaMa MIT échec (code {proc.returncode}):\n{tail}")
        if not out_path.is_file():
            raise RuntimeError("LaMa n'a pas produit output.png")
        with Image.open(out_path).convert("RGB") as result:
            if debug_dir is not None:
                result.save(debug_dir / "mit_inpainted.png", "PNG")
            return result.copy()


def _inpaint_cli_auto(img: Image.Image, *, config: dict, timeout: float) -> Image.Image:
    """Pipeline MIT complet (détection auto) — fallback sans zones JSON."""
    py = str(MIT_PYTHON if MIT_PYTHON.is_file() else Path(sys.executable))
    with tempfile.TemporaryDirectory(prefix="pnakotus_mit_") as tmp:
        tmp_path = Path(tmp)
        src = tmp_path / "input.png"
        cfg_path = tmp_path / "config.json"
        img.convert("RGB").save(src, format="PNG")
        cfg_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(MIT_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONUTF8"] = "1"
        cmd = [
            py, "-m", "manga_translator", "local",
            "-i", str(src),
            "--config-file", str(cfg_path),
            "--overwrite",
        ]
        print("RUN MIT auto:", " ".join(cmd), flush=True)
        proc = subprocess.run(
            cmd,
            cwd=str(MIT_ROOT),
            env=env,
            capture_output=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace") if proc.stderr else ""
            out = proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""
            tail = (err or out)[-2000:]
            raise RuntimeError(f"MIT CLI échec (code {proc.returncode}):\n{tail}")
        out_path = MIT_ROOT / "result" / "final.png"
        if not out_path.is_file():
            raise RuntimeError(f"MIT n'a pas produit {out_path}")
        with Image.open(out_path).convert("RGB") as out:
            return out.copy()


def _assert_changed(before: Image.Image, after: Image.Image) -> None:
    a = np.array(before.convert("RGB"))
    b = np.array(after.convert("RGB"))
    if np.array_equal(a, b):
        raise RuntimeError(
            "Inpaint sans effet (image identique). Vérifiez zones JSON et masque bulle."
        )


def inpaint_masked(
    img: Image.Image,
    mask: np.ndarray,
    *,
    config: dict | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    debug_dir: Path | None = None,
) -> Image.Image:
    """LaMa sur masque explicite (ex. encre résiduelle SAM2)."""
    cfg = config or _load_config()
    result = _lama_guided(img, mask, config=cfg, timeout=timeout, debug_dir=debug_dir)
    return result


def inpaint_pil(
    img: Image.Image,
    *,
    zones: list[dict] | None = None,
    from_size: tuple[int, int] | None = None,
    base_url: str | None = None,
    config: dict | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    prefer_api: bool = False,
    debug_dir: Path | None = None,
) -> Image.Image:
    """
    Inpaint LaMa.
    Si zones + from_size : masque bulle TRACE-C puis LaMa direct.
    Sinon : détection MIT automatique (souvent insuffisante sur BD franco-belge).
    """
    cfg = config or _load_config()
    if zones and from_size:
        mask = build_zone_mask(img, zones, from_size)
        result = _lama_guided(img, mask, config=cfg, timeout=timeout, debug_dir=debug_dir)
        _assert_changed(img, result)
        return result

    api_up = False
    if prefer_api or not _cli_ready():
        url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        try:
            with urllib.request.urlopen(f"{url}/docs", timeout=3.0):
                api_up = True
        except (urllib.error.URLError, TimeoutError, OSError):
            api_up = False
    if api_up:
        result = _inpaint_api(img, base_url=base_url, config=cfg, timeout=timeout)
    else:
        result = _inpaint_cli_auto(img, config=cfg, timeout=timeout)
    _assert_changed(img, result)
    return result


def inpaint_file(
    path: Path,
    *,
    zones: list[dict] | None = None,
    from_size: tuple[int, int] | None = None,
    base_url: str | None = None,
    config: dict | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> Image.Image:
    with Image.open(path).convert("RGB") as img:
        return inpaint_pil(
            img,
            zones=zones,
            from_size=from_size,
            base_url=base_url,
            config=config,
            timeout=timeout,
        )
