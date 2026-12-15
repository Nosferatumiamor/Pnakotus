"""
lettering.py — TRACE-C : lettrage gardé sans perte
=================================================

Le codec image (TRACE-I) rend le dessin très bien mais réduit le petit lettrage en bouillie. On détecte donc
les pixels de texte (bulles, récitatifs, onomatopées) avec le détecteur DBNet de manga-image-translator
(modèle local tools/manga-image-translator/models/detection/detect-20241225.ckpt), et on les range à part :

  calque lettrage : pixels de texte (masque légèrement dilaté pour l'anticrénelage), palette réduite,
                    transparent ailleurs → WebP sans perte (quelques dizaines de Ko par planche)
  dessin          : la planche avec le texte bouché (inpaint OpenCV), confiée à TRACE-I

Au décodage, le calque est reposé tel quel sur le dessin : le lettrage d'origine, à l'identique de la
palette près, quelle que soit la langue ou la police, sans OCR ni réécriture.
"""

from __future__ import annotations

import importlib.util
import io
import os
import sys
import types
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

_REPO = Path(__file__).resolve().parents[2]
MIT_ROOT = Path(os.environ.get("MIT_ROOT", _REPO / "tools" / "manga-image-translator"))
DET_CKPT = MIT_ROOT / "models" / "detection" / "detect-20241225.ckpt"
_DBU = MIT_ROOT / "manga_translator" / "detection" / "default_utils"

DETECT_SIZE = 1536          # côté long vu par le détecteur
MASK_THRESHOLD = 0.5
DILATE_PX = 2               # marge autour des traits (anticrénelage)
PALETTE = 16                # couleurs du calque

_NET = None


def available() -> bool:
    return DET_CKPT.is_file() and (_DBU / "DBNet_resnet34.py").is_file()


def _net():
    """DBNet chargé seul (sans le paquet manga_translator et ses dépendances)."""
    global _NET
    if _NET is None:
        import torch

        if "pnak_dbu" not in sys.modules:
            pkg = types.ModuleType("pnak_dbu")
            pkg.__path__ = [str(_DBU)]
            sys.modules["pnak_dbu"] = pkg
        mods = {}
        for name in ("DBHead", "DBNet_resnet34"):
            full = f"pnak_dbu.{name}"
            if full not in sys.modules:
                spec = importlib.util.spec_from_file_location(full, _DBU / f"{name}.py")
                m = importlib.util.module_from_spec(spec)
                sys.modules[full] = m
                spec.loader.exec_module(m)
            mods[name] = sys.modules[full]
        net = mods["DBNet_resnet34"].TextDetection()
        sd = torch.load(DET_CKPT, map_location="cpu")
        net.load_state_dict(sd["model"] if "model" in sd else sd)
        dev = "cuda" if torch.cuda.is_available() else "cpu"
        _NET = (net.eval().to(dev), dev)
    return _NET


def text_mask(rgb: np.ndarray) -> np.ndarray:
    """Masque booléen des pixels de texte, à la taille de l'image."""
    import einops
    import torch

    net, dev = _net()
    h, w = rgb.shape[:2]
    s = DETECT_SIZE / max(h, w)
    nh = max(256, int(round(h * s / 256) * 256))     # le réseau veut des côtés multiples de 256
    nw = max(256, int(round(w * s / 256) * 256))
    x = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    b = torch.from_numpy(einops.rearrange(x.astype(np.float32) / 127.5 - 1, "h w c -> 1 c h w")).to(dev)
    with torch.no_grad():
        _db, mask = net(b)
    m = cv2.resize(mask[0, 0].float().cpu().numpy(), (w, h), interpolation=cv2.INTER_LINEAR) > MASK_THRESHOLD
    if DILATE_PX:
        k = np.ones((2 * DILATE_PX + 1, 2 * DILATE_PX + 1), np.uint8)
        m = cv2.dilate(m.astype(np.uint8), k) > 0
    return m


def build(img: Image.Image) -> tuple[bytes | None, Image.Image, float]:
    """(calque WebP sans perte ou None, dessin avec le texte bouché, part de la page couverte)."""
    rgb = np.asarray(img.convert("RGB"))
    m = text_mask(rgb)
    share = float(m.mean())
    if share < 1e-4:
        return None, img.convert("RGB"), share
    pix = Image.fromarray(rgb[m][None, :, :]).quantize(PALETTE, method=Image.Quantize.MEDIANCUT)
    q = np.asarray(Image.fromarray(rgb).quantize(palette=pix, dither=Image.Dither.NONE))
    pal = np.asarray(pix.getpalette()[: 3 * PALETTE], np.uint8).reshape(-1, 3)
    layer = np.zeros((*rgb.shape[:2], 4), np.uint8)
    layer[m, :3] = pal[np.minimum(q[m], len(pal) - 1)]
    layer[m, 3] = 255
    buf = io.BytesIO()
    Image.fromarray(layer, "RGBA").save(buf, "WEBP", lossless=True, quality=100, method=6, exact=False)
    art = cv2.inpaint(rgb, m.astype(np.uint8) * 255, 3, cv2.INPAINT_TELEA)
    return buf.getvalue(), Image.fromarray(art), share


def apply(page: Image.Image, layer_bytes: bytes) -> Image.Image:
    """Repose le calque lettrage sur le dessin décodé (mis à la taille du calque)."""
    layer = Image.open(io.BytesIO(layer_bytes)).convert("RGBA")
    base = page.convert("RGBA")
    if base.size != layer.size:
        base = base.resize(layer.size, Image.LANCZOS)
    base.alpha_composite(layer)
    return base.convert("RGB")
