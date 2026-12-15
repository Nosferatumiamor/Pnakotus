"""
bubble_analysis.py — couleurs encre/fond et planéité par bulle (extract + decode)
"""

from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image

from bubble_mask import _luminance, bubble_interior_mask, sample_fill_color

# Écart-type luminance fond : sous ce seuil → aplat monochrome (perce + pastille)
DEFAULT_FLAT_VARIANCE = 28.0


def _median_rgb(pixels: np.ndarray) -> list[int]:
    if len(pixels) < 1:
        return [255, 255, 255]
    return [int(np.median(pixels[:, i])) for i in range(3)]


def analyze_bubble_appearance(
    crop: Image.Image,
    *,
    polygon: list | None = None,
    flat_variance: float = DEFAULT_FLAT_VARIANCE,
) -> dict[str, Any]:
    """
    Mesure encre / fond / variabilité dans l'intérieur bulle.
    Retourne text_color, bg_color, bg_is_flat, bg_lum_variance.
    """
    arr = np.array(crop.convert("RGB"))
    lum = _luminance(arr)
    interior = bubble_interior_mask(crop, polygon=polygon)
    if not interior.any():
        fill = sample_fill_color(crop, None)
        return {
            "text_color": [20, 20, 20],
            "bg_color": list(fill),
            "bg_is_flat": True,
            "bg_lum_variance": 0.0,
        }

    ink = interior & (lum < 168.0)
    bg = interior & ~ink
    bg_bright = bg & (lum >= 95.0)
    if bg_bright.sum() >= 24:
        bg = bg_bright
    elif bg.sum() < 16:
        med = float(np.median(lum[interior]))
        bg = interior & (lum >= max(70.0, med - 35.0))

    text_color = _median_rgb(arr[ink]) if ink.sum() >= 6 else [18, 18, 18]
    bg_color = _median_rgb(arr[bg]) if bg.sum() >= 6 else list(sample_fill_color(crop, interior))

    bg_lum = lum[bg] if bg.sum() >= 4 else lum[interior]
    if bg_lum.size >= 8:
        bright = bg_lum[bg_lum >= float(np.percentile(bg_lum, 40))]
        measure = bright if bright.size >= 4 else bg_lum
    else:
        measure = bg_lum
    variance = float(np.std(measure)) if measure.size >= 2 else 0.0
    med_lum = float(np.median(measure)) if measure.size else 255.0
    bg_is_flat = variance < flat_variance or (med_lum >= 185.0 and variance < flat_variance + 10.0)

    return {
        "text_color": text_color,
        "bg_color": bg_color,
        "bg_is_flat": bg_is_flat,
        "bg_lum_variance": round(variance, 2),
    }


def appearance_for_zone(
    img: Image.Image,
    zone: dict,
    from_size: tuple[int, int],
    *,
    pad: int = 12,
) -> dict[str, Any]:
    """Analyse une zone page entière (bbox + polygone JSON)."""
    if zone.get("appearance"):
        return zone["appearance"]
    ow, oh = from_size
    iw, ih = img.size
    sx, sy = iw / max(ow, 1), ih / max(oh, 1)
    bbox = zone.get("bbox")
    if not bbox or len(bbox) < 4:
        return analyze_bubble_appearance(img)
    x0, y0, x1, y1 = bbox
    px0 = max(0, int(x0 * sx) - pad)
    py0 = max(0, int(y0 * sy) - pad)
    px1 = min(iw, int(x1 * sx) + pad)
    py1 = min(ih, int(y1 * sy) + pad)
    if px1 <= px0 or py1 <= py0:
        return analyze_bubble_appearance(img)
    crop = img.crop((px0, py0, px1, py1))
    poly = zone.get("polygon")
    local_poly = None
    if poly and len(poly) >= 3:
        local_poly = [[p[0] * sx - px0, p[1] * sy - py0] for p in poly]
    return analyze_bubble_appearance(crop, polygon=local_poly)


def effective_bg_is_flat(zone: dict, *, flat_variance: float = DEFAULT_FLAT_VARIANCE) -> bool:
    """Décision mono à partir des métadonnées stockées (seuil ajustable au decode)."""
    app = zone.get("appearance") or {}
    var = app.get("bg_lum_variance")
    if var is not None:
        bg = zone.get("bg_color") or app.get("bg_color", [255, 255, 255])
        med = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
        return var < flat_variance or (med >= 185.0 and var < flat_variance + 10.0)
    return bool(zone.get("bg_is_flat", True))


def enrich_zone_appearance(
    img: Image.Image,
    zone: dict,
    from_size: tuple[int, int],
) -> dict:
    """Ajoute appearance + raccourcis bg_color / bg_is_flat sur la zone."""
    out = dict(zone)
    app = appearance_for_zone(img, zone, from_size)
    out["appearance"] = app
    out["bg_color"] = app["bg_color"]
    out["bg_is_flat"] = app["bg_is_flat"]
    out["text_color"] = app["text_color"]
    return out
