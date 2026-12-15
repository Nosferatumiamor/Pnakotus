"""
sam2_tipex.py — gommage hybride SAM2 + aplats (patates) + LaMa résiduel

Par zone :
  1. SAM2 silhouette bulle (bbox texte élargie)
  2. Masque encre : luminance + SAM2 sur bbox texte serrée (N&B)
  3. Patate centrale couleur fond + pastilles sur l'encre
  4. LaMa uniquement si fond non plat OU encre résiduelle (masque encre, pas bulle entière)
"""

from __future__ import annotations

import os
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from bubble_analysis import effective_bg_is_flat
from bubble_mask import (
    _luminance,
    _paint_round_patches,
    fill_mask_pixels,
    ink_ratio,
    sample_fill_color,
    scrub_ink_pixels,
)
from sam2_bubble_mask import SAM2_ERODE_PX, segment_bubble_crop, segment_ink_crop, sam2_available

LAMA_RESIDUAL = os.environ.get("SAM2_LAMA_RESIDUAL", "auto").strip().lower()
LAMA_INK_DILATE = int(os.environ.get("SAM2_LAMA_INK_DILATE", "4"))
INK_LUM_THRESH = float(os.environ.get("SAM2_INK_LUM", "185"))
PATCH_FILL_FRAC = float(os.environ.get("SAM2_PATCH_FILL", "0.84"))
PATCH_ERODE = int(os.environ.get("SAM2_PATCH_ERODE", "2"))
CROP_MARGIN_X = float(os.environ.get("SAM2_CROP_MARGIN_X", "0.90"))
CROP_MARGIN_Y = float(os.environ.get("SAM2_CROP_MARGIN_Y", "1.05"))


def _sam_clean_crop_box(
    bbox: list[int],
    iw: int,
    ih: int,
    sx: float,
    sy: float,
) -> tuple[int, int, int, int]:
    """Crop large pour que SAM voie la bulle entière (pas seulement la bbox OCR)."""
    x0, y0, x1, y1 = bbox
    bw = max(1, int((x1 - x0) * sx))
    bh = max(1, int((y1 - y0) * sy))
    px = max(28, int(bw * CROP_MARGIN_X))
    pt = max(32, int(bh * CROP_MARGIN_Y))
    pb = max(24, int(bh * 0.85))
    return (
        max(0, int(x0 * sx) - px),
        max(0, int(y0 * sy) - pt),
        min(iw, int(x1 * sx) + px),
        min(ih, int(y1 * sy) + pb),
    )


def _erode_mask(mask: np.ndarray, pixels: int) -> np.ndarray:
    if pixels <= 0:
        return mask.copy()
    out = mask.copy()
    for _ in range(pixels):
        edge = out.copy()
        edge[1:, :] &= out[:-1, :]
        edge[:-1, :] &= out[1:, :]
        edge[:, 1:] &= out[:, :-1]
        edge[:, :-1] &= out[:, 1:]
        out = edge
    return out


def _dilate_mask(mask: np.ndarray, pixels: int) -> np.ndarray:
    if pixels <= 0:
        return mask
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (pixels * 2 + 1, pixels * 2 + 1))
    return cv2.dilate(mask.astype(np.uint8), k, iterations=1).astype(bool)


def _bubble_clip_patch(
    bubble_mask: np.ndarray,
    text_bb: tuple[int, int, int, int],
    *,
    fill_frac: float = PATCH_FILL_FRAC,
) -> np.ndarray:
    """
    Patate elliptique centrée sur le texte, dimensionnée sur la bulle SAM
  (pas sur la bbox OCR) et rognée à l'intérieur de la bulle.
    """
    h, w = bubble_mask.shape
    ys, xs = np.where(bubble_mask)
    if len(ys) < 8:
        return _central_patate_mask(bubble_mask, text_bb, scale=1.05)

    by0, by1 = int(ys.min()), int(ys.max())
    bx0, bx1 = int(xs.min()), int(xs.max())
    bw = max(12, bx1 - bx0 + 1)
    bh = max(12, by1 - by0 + 1)

    lx0, ly0, lx1, ly1 = text_bb
    cx = (lx0 + lx1) / 2.0
    cy = (ly0 + ly1) / 2.0
  # ellipse calée sur la bulle, centrée sur le texte détecté
    rx = max(bw * fill_frac * 0.52, (lx1 - lx0) * 0.62, 14.0)
    ry = max(bh * fill_frac * 0.52, (ly1 - ly0) * 0.68, 12.0)

    out = np.zeros((h, w), dtype=bool)
    y0, y1 = max(0, int(cy - ry)), min(h, int(cy + ry) + 1)
    x0, x1 = max(0, int(cx - rx)), min(w, int(cx + rx) + 1)
    for yy in range(y0, y1):
        dy = (yy - cy) / max(ry, 1)
        for xx in range(x0, x1):
            dx = (xx - cx) / max(rx, 1)
            if dx * dx + dy * dy <= 1.0 and bubble_mask[yy, xx]:
                out[yy, xx] = True

    if PATCH_ERODE > 0:
        out = _erode_mask(out, PATCH_ERODE)
    if out.sum() < max(24, int(bubble_mask.sum() * 0.18)):
        out = _erode_mask(bubble_mask, max(1, PATCH_ERODE))
    return out


def _central_patate_mask(
    bubble_mask: np.ndarray,
    text_bb: tuple[int, int, int, int],
    *,
    scale: float = 0.72,
) -> np.ndarray:
    """Ellipse centrale couvrant le bloc texte (dans la bulle SAM)."""
    h, w = bubble_mask.shape
    lx0, ly0, lx1, ly1 = text_bb
    cx = (lx0 + lx1) / 2.0
    cy = (ly0 + ly1) / 2.0
    bw = max(8, lx1 - lx0)
    bh = max(8, ly1 - ly0)
    rx = max(10, bw * scale)
    ry = max(8, bh * scale)
    out = np.zeros((h, w), dtype=bool)
    y0, y1 = max(0, int(cy - ry)), min(h, int(cy + ry) + 1)
    x0, x1 = max(0, int(cx - rx)), min(w, int(cx + rx) + 1)
    for yy in range(y0, y1):
        dy = (yy - cy) / max(ry, 1)
        for xx in range(x0, x1):
            dx = (xx - cx) / max(rx, 1)
            if dx * dx + dy * dy <= 1.0 and bubble_mask[yy, xx]:
                out[yy, xx] = True
    return out


def _ink_mask_luminance(
    arr: np.ndarray,
    bubble_mask: np.ndarray,
    text_bb: tuple[int, int, int, int],
    *,
    thresh: float = INK_LUM_THRESH,
) -> np.ndarray:
    lum = _luminance(arr)
    h, w = lum.shape
    lx0, ly0, lx1, ly1 = text_bb
    pad_x = max(4, int((lx1 - lx0) * 0.12))
    pad_y = max(4, int((ly1 - ly0) * 0.15))
    tx0 = max(0, lx0 - pad_x)
    ty0 = max(0, ly0 - pad_y)
    tx1 = min(w, lx1 + pad_x)
    ty1 = min(h, ly1 + pad_y)

    dark = bubble_mask & (lum < thresh)
    band = np.zeros((h, w), dtype=bool)
    band[ty0:ty1, tx0:tx1] = True
    seed = dark & band
    if not seed.any():
        seed = dark
    if not seed.any():
        return np.zeros((h, w), dtype=bool)

    ink = np.zeros((h, w), dtype=bool)
    visited = np.zeros((h, w), dtype=bool)
    stack = list(zip(*np.where(seed)))
    while stack:
        y, x = stack.pop()
        if y < 0 or y >= h or x < 0 or x >= w or visited[y, x]:
            continue
        if not bubble_mask[y, x] or lum[y, x] >= thresh:
            continue
        visited[y, x] = True
        ink[y, x] = True
        stack.extend(((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)))
    return ink


def _combine_ink_masks(*masks: np.ndarray) -> np.ndarray:
    out = np.zeros_like(masks[0], dtype=bool)
    for m in masks:
        out |= m
    return out


def _manga_white_bubble_mask(
    arr: np.ndarray,
    text_bb: tuple[int, int, int, int],
) -> np.ndarray:
    """Flood papier clair depuis le texte — complète SAM sur bulles N&B."""
    h, w = arr.shape[:2]
    lum = _luminance(arr)
    lx0, ly0, lx1, ly1 = text_bb
    cx = int((lx0 + lx1) / 2)
    cy = int((ly0 + ly1) / 2)
    cx = max(0, min(w - 1, cx))
    cy = max(0, min(h - 1, cy))

    paper_thresh = max(175.0, float(np.percentile(lum, 55)))
    wall = lum < 78.0
    allowed = lum >= paper_thresh

    interior = np.zeros((h, w), dtype=bool)
    seen = np.zeros((h, w), dtype=bool)
    stack = [(cy, cx)]
    while stack:
        y, x = stack.pop()
        if y < 0 or y >= h or x < 0 or x >= w or seen[y, x]:
            continue
        seen[y, x] = True
        if wall[y, x]:
            continue
        if not allowed[y, x] and not (abs(x - cx) < 6 and abs(y - cy) < 6):
            continue
        interior[y, x] = True
        stack.extend(((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)))

    if interior.sum() < max(32, int(h * w * 0.04)):
        return interior
    return _erode_mask(interior, 1)


def _segment_bubble_robust(
    crop: Image.Image,
    text_bbox_local: tuple[int, int, int, int],
) -> np.ndarray:
    """SAM bulle + flood blanc manga si SAM trop petit."""
    arr = np.array(crop.convert("RGB"))
    bubble = segment_bubble_crop(
        crop, text_bbox_local=text_bbox_local, erode_px=2,
    )
    flood = _manga_white_bubble_mask(arr, text_bbox_local)
    if flood.sum() > bubble.sum() * 1.15:
        bubble = flood | bubble
    frac = bubble.sum() / max(bubble.size, 1)
    if frac >= 0.12:
        return bubble
    bubble2 = segment_bubble_crop(
        crop, text_bbox_local=text_bbox_local, erode_px=1, box_margin=0.45,
    )
    if bubble2.sum() > bubble.sum():
        bubble = bubble2
    if flood.sum() > bubble.sum():
        bubble = flood | bubble
    return bubble


def _flat_clean_crop(
    crop: Image.Image,
    bubble_mask: np.ndarray,
    ink_mask: np.ndarray,
    text_bb: tuple[int, int, int, int],
    *,
    fill: tuple[int, int, int] | None = None,
    zone: dict | None = None,
) -> np.ndarray:
    arr = np.array(crop.convert("RGB"))
    if fill is None:
        fill = sample_fill_color(crop, bubble_mask)

    if zone is not None and effective_bg_is_flat(zone):
        patch = _erode_mask(bubble_mask, max(1, PATCH_ERODE))
    else:
        patch = _bubble_clip_patch(bubble_mask, text_bb)
    lum = _luminance(arr)
    ink_in_patch = patch & (lum < INK_LUM_THRESH)
    ink = ink_mask | ink_in_patch
    scrub = (patch | ink) & bubble_mask

    arr = fill_mask_pixels(arr, scrub, fill)
    for dark in (155.0, 175.0, 195.0, 215.0, 235.0, 252.0):
        arr = scrub_ink_pixels(arr, scrub, fill, dark=dark)
        arr = scrub_ink_pixels(arr, patch, fill, dark=min(252.0, dark + 12))
        arr = _paint_round_patches(
            arr, ink_mask & patch, fill, dark=dark + 4, scale=0.95, min_r=6,
        )
    arr = _paint_round_patches(arr, patch, fill, dark=252.0, scale=1.05, min_r=8)
    return arr


def _should_lama(zone: dict, residual: float) -> bool:
    if LAMA_RESIDUAL in ("0", "false", "no", "off"):
        return False
    if LAMA_RESIDUAL in ("1", "true", "yes", "on"):
        return residual > 0.008
    if effective_bg_is_flat(zone):
        return residual > 0.035
    return residual > 0.012


def clean_zone_crop(
    crop: Image.Image,
    *,
    text_bbox_local: tuple[int, int, int, int],
    zone: dict | None = None,
    bubble_erode: int = SAM2_ERODE_PX,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Retourne (rgb array nettoyé, masque bulle, masque encre pour LaMa résiduel).
    """
    bubble = _segment_bubble_robust(crop, text_bbox_local)
    arr = np.array(crop.convert("RGB"))

    ink_lum = _ink_mask_luminance(arr, bubble, text_bbox_local)
    ink_sam = np.zeros_like(bubble)
    if sam2_available():
        try:
            ink_sam = segment_ink_crop(crop, text_bbox_local=text_bbox_local)
            ink_sam &= bubble
        except Exception:
            ink_sam = np.zeros_like(bubble)
    ink = _combine_ink_masks(ink_lum, ink_sam)

    cleaned = _flat_clean_crop(crop, bubble, ink, text_bbox_local, zone=zone)
    residual_mask = _dilate_mask(ink & bubble, LAMA_INK_DILATE)

    if zone is not None and not _should_lama(
        zone, ink_ratio(Image.fromarray(cleaned), _bubble_clip_patch(bubble, text_bbox_local)),
    ):
        residual_mask = np.zeros_like(bubble)

    return cleaned, bubble, residual_mask


def clean_page(
    img: Image.Image,
    zones: list[dict],
    from_size: tuple[int, int],
    *,
    lama_callback=None,
    debug_dir: Path | None = None,
) -> Image.Image:
    """
    Nettoie toutes les zones. lama_callback(img, mask_uint8) optionnel pour résidu LaMa.
    """
    from tipex_dots import _local_polygon
    from sam2_bubble_mask import _bbox_local, _fallback_interior

    out = img.copy()
    iw, ih = img.size
    ow, oh = from_size
    sx = iw / max(ow, 1)
    sy = ih / max(oh, 1)
    lama_layer = np.zeros((ih, iw), dtype=np.uint8)

    for zi, zone in enumerate(zones):
        bbox = zone.get("bbox")
        if not bbox:
            continue
        bx0, by0, bx1, by1 = _sam_clean_crop_box(bbox, iw, ih, sx, sy)
        if bx1 <= bx0 or by1 <= by0:
            continue
        crop = out.crop((bx0, by0, bx1, by1))
        local_poly = _local_polygon(zone.get("polygon"), bx0, by0, sx, sy)
        local_bb = _bbox_local(bbox, bx0, by0, sx, sy)
        try:
            cleaned, bubble, residual = clean_zone_crop(
                crop, text_bbox_local=local_bb, zone=zone,
            )
        except Exception as exc:
            print(f"  WARN SAM2 clean zone {zi} fallback : {exc}", flush=True)
            interior = _fallback_interior(crop, local_poly)
            fill = sample_fill_color(crop, interior)
            arr = np.array(crop.convert("RGB"))
            cleaned = _flat_clean_crop(
                crop, interior,
                _ink_mask_luminance(arr, interior, local_bb),
                local_bb, fill=fill, zone=zone,
            )
            bubble = interior
            residual = np.zeros_like(interior)

        source_crop = out.crop((bx0, by0, bx1, by1))
        paste_mask = Image.fromarray((bubble.astype(np.uint8) * 255), mode="L")
        composite = Image.composite(
            Image.fromarray(cleaned.astype(np.uint8), mode="RGB"),
            source_crop,
            paste_mask,
        )
        out.paste(composite, (bx0, by0))
        lama_layer[by0:by1, bx0:bx1] = np.maximum(
            lama_layer[by0:by1, bx0:bx1],
            (residual.astype(np.uint8) * 255),
        )

    if debug_dir is not None:
        debug_dir.mkdir(parents=True, exist_ok=True)
        out.save(debug_dir / "sam2_flat_clean.png", "PNG")
        cv2.imwrite(str(debug_dir / "sam2_lama_ink_mask.png"), lama_layer)

    if lama_layer.any() and lama_callback is not None:
        out = lama_callback(out, lama_layer)

    return out
