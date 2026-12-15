"""
pierce_compose.py — perce la planche (alpha) + sous-calque couleur dominante
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
from PIL import Image

from bubble_analysis import DEFAULT_FLAT_VARIANCE, effective_bg_is_flat, enrich_zone_appearance
from bubble_mask import _dilate_mask, _erode_mask, bubble_interior_mask, bubble_paste_mask


def _load_tipex_dots():
    path = Path(__file__).resolve().parent / "tipex_dots.py"
    spec = importlib.util.spec_from_file_location("tipex_dots", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"tipex_dots introuvable : {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _zone_masks(
    crop: Image.Image,
    *,
    polygon: list | None,
    pierce_erode: int,
    fill_dilate: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Trou = paste érodé ; pastille = paste dilaté (reste dans la bulle)."""
    paste = bubble_paste_mask(crop, polygon=polygon)
    interior = bubble_interior_mask(crop, polygon=polygon)
    pierce = interior if interior.sum() >= max(24, paste.sum() // 2) else paste
    fill = _dilate_mask(pierce, max(3, fill_dilate - 2)) & interior
    return pierce, fill


def _pierce_crop_box(
    bbox: list[int],
    iw: int,
    ih: int,
    sx: float,
    sy: float,
) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = bbox
    bw = max(1, int((x1 - x0) * sx))
    bh = max(1, int((y1 - y0) * sy))
    px = max(4, int(bw * 0.05))
    py = max(5, int(bh * 0.10))
    return (
        max(0, int(x0 * sx) - px),
        max(0, int(y0 * sy) - py),
        min(iw, int(x1 * sx) + px),
        min(ih, int(y1 * sy) + py),
    )


def _paste_underlay_patch(
    underlay: Image.Image,
    bbox: tuple[int, int, int, int],
    fill_mask: np.ndarray,
    color: tuple[int, int, int],
) -> None:
    x0, y0, x1, y1 = bbox
    patch = underlay.crop(bbox)
    arr = np.array(patch)
    m = fill_mask
    if m.shape[:2] != arr.shape[:2]:
        return
    arr[m] = color
    underlay.paste(Image.fromarray(arr), bbox)


def _punch_alpha_hole(
    alpha: Image.Image,
    bbox: tuple[int, int, int, int],
    pierce_mask: np.ndarray,
) -> None:
    x0, y0, x1, y1 = bbox
    hole = Image.fromarray(pierce_mask.astype(np.uint8) * 255, mode="L")
    region = alpha.crop(bbox)
    cleared = Image.composite(Image.new("L", region.size, 0), region, hole)
    alpha.paste(cleared, bbox)


def compose_pierced_bubbles(
    img: Image.Image,
    zones: list[dict],
    from_size: tuple[int, int],
    *,
    pierce_erode: int = 5,
    fill_dilate: int = 7,
) -> Image.Image:
    """Bulles mono : trou alpha net + pastille couleur dominante en dessous."""
    tipex = _load_tipex_dots()
    rgb = img.convert("RGB")
    w, h = rgb.size
    underlay = rgb.copy()
    alpha = Image.new("L", (w, h), 255)
    ow, oh = from_size
    sx = w / max(ow, 1)
    sy = h / max(oh, 1)

    flat_n = 0
    for zone in zones:
        if not effective_bg_is_flat(zone):
            continue
        bbox = zone.get("bbox")
        if not bbox:
            continue
        bx0, by0, bx1, by1 = _pierce_crop_box(bbox, w, h, sx, sy)
        if bx1 <= bx0 or by1 <= by0:
            continue
        crop = rgb.crop((bx0, by0, bx1, by1))
        local_poly = tipex._local_polygon(zone.get("polygon"), bx0, by0, sx, sy)
        pierce, fill = _zone_masks(
            crop, polygon=local_poly,
            pierce_erode=pierce_erode, fill_dilate=fill_dilate,
        )
        if not pierce.any():
            continue
        bg = zone.get("bg_color") or zone.get("appearance", {}).get("bg_color") or [255, 255, 255]
        color = tuple(int(c) for c in bg[:3])
        _paste_underlay_patch(underlay, (bx0, by0, bx1, by1), fill, color)
        _punch_alpha_hole(alpha, (bx0, by0, bx1, by1), pierce)
        flat_n += 1

    plate = rgb.copy().convert("RGBA")
    plate.putalpha(alpha)
    out = Image.new("RGB", (w, h))
    out.paste(underlay, (0, 0))
    out.paste(plate, (0, 0), plate)
    print(f"  Pierce    : {flat_n}/{len(zones)} bulle(s) mono", flush=True)
    return out


def compose_page(
    img: Image.Image,
    zones: list[dict],
    from_size: tuple[int, int],
) -> Image.Image:
    """
    Compose la page lavée :
      - bulles plates → perce + sous-calque
      - bulles texturées → gommage dots (fallback)
    """
    tipex = _load_tipex_dots()
    enriched = [
        enrich_zone_appearance(img, z, from_size) if not z.get("appearance") else z
        for z in zones
    ]
    flat = [z for z in enriched if effective_bg_is_flat(z)]
    textured = [z for z in enriched if not effective_bg_is_flat(z)]
    out = compose_pierced_bubbles(img, flat, from_size)
    if textured:
        print(f"  Pierce    : {len(textured)} bulle(s) texturée(s) → dots", flush=True)
        out = tipex.apply_dot_tipex(out, textured, from_size)
    return out
