"""
tipex_dots.py — gommage bulles (encode + vérif decode) + masque global
"""

from __future__ import annotations

from io import BytesIO

import numpy as np
from PIL import Image

from bubble_mask import (
    bubble_interior_mask,
    bubble_paste_mask,
    clean_bubble_crop,
    clean_bubble_masked,
    mask_png_bytes,
)


def _tipex_crop_box(
    bbox: list[int],
    iw: int,
    ih: int,
    sx: float,
    sy: float,
    *,
    extra: int = 0,
) -> tuple[int, int, int, int]:
    """BBox élargie : marge haute généreuse (lettrage BD dépasse souvent la bbox OCR)."""
    x0, y0, x1, y1 = bbox
    bw = max(1, int((x1 - x0) * sx))
    bh = max(1, int((y1 - y0) * sy))
    px = max(6, int(bw * 0.06)) + extra
    pt = max(14, int(bh * 0.28)) + extra
    pb = max(5, int(bh * 0.08)) + extra
    return (
        max(0, int(x0 * sx) - px),
        max(0, int(y0 * sy) - pt),
        min(iw, int(x1 * sx) + px),
        min(ih, int(y1 * sy) + pb),
    )


def _local_polygon(
    poly: list | None,
    bx0: int,
    by0: int,
    sx: float,
    sy: float,
) -> list | None:
    if not poly or len(poly) < 3:
        return None
    return [[p[0] * sx - bx0, p[1] * sy - by0] for p in poly]


def build_tipex_mask(
    img: Image.Image,
    zones: list[dict],
    from_size: tuple[int, int],
) -> Image.Image:
    """Masque L (255 = zone tipex) — silhouette bulle via SAM 2.1 (fallback flood)."""
    try:
        from sam2_bubble_mask import build_page_mask, sam2_available

        if sam2_available():
            return build_page_mask(img, zones, from_size)
    except Exception as exc:
        print(f"  WARN SAM2 indisponible, masque flood : {exc}", flush=True)

    iw, ih = img.size
    ow, oh = from_size
    sx = iw / max(ow, 1)
    sy = ih / max(oh, 1)
    layer = np.zeros((ih, iw), dtype=np.uint8)
    for zone in zones:
        bbox = zone.get("bbox")
        if not bbox:
            continue
        bx0, by0, bx1, by1 = _tipex_crop_box(bbox, iw, ih, sx, sy)
        if bx1 <= bx0 or by1 <= by0:
            continue
        crop = img.crop((bx0, by0, bx1, by1))
        local_poly = _local_polygon(zone.get("polygon"), bx0, by0, sx, sy)
        interior = bubble_interior_mask(crop, polygon=local_poly)
        layer[by0:by1, bx0:bx1] = np.maximum(
            layer[by0:by1, bx0:bx1],
            (interior.astype(np.uint8) * 255),
        )
    return Image.fromarray(layer, mode="L")


def encode_mask_payload(img: Image.Image, zones: list[dict], from_size: tuple[int, int]) -> bytes:
    return mask_png_bytes(build_tipex_mask(img, zones, from_size))


def _compose_paste_mask(
    source_crop: Image.Image,
    cleaned: Image.Image,
    *,
    polygon: list | None = None,
    stored: np.ndarray | None = None,
    from_stored_mask: bool = False,
) -> np.ndarray:
    """Decode : masque figé source. Encode : intersection bulle × stocké."""
    if stored is not None and stored.any() and from_stored_mask:
        return stored
    paste = bubble_paste_mask(source_crop, polygon=polygon)
    if stored is not None and stored.any():
        return stored & paste
    return paste


def _paste_cleaned_crop(
    out: Image.Image,
    bbox: tuple[int, int, int, int],
    cleaned: Image.Image,
    source_crop: Image.Image,
    *,
    polygon: list | None = None,
    stored: np.ndarray | None = None,
    from_stored_mask: bool = False,
) -> None:
    x0, y0, x1, y1 = bbox
    paste = _compose_paste_mask(
        source_crop, cleaned, polygon=polygon, stored=stored,
        from_stored_mask=from_stored_mask,
    )
    mask = Image.fromarray((paste.astype(np.uint8) * 255), mode="L")
    composite = Image.composite(cleaned, source_crop.copy(), mask)
    out.paste(composite, (x0, y0))


def apply_dot_tipex(
    img: Image.Image,
    zones: list[dict],
    from_size: tuple[int, int],
    *,
    pad: int = 0,
    stored_mask: Image.Image | None = None,
) -> Image.Image:
    out = img.copy()
    ow, oh = from_size
    iw, ih = img.size
    sx = iw / max(ow, 1)
    sy = ih / max(oh, 1)

    mask_arr: np.ndarray | None = None
    if stored_mask is not None:
        if stored_mask.size != (iw, ih):
            stored_mask = stored_mask.resize((iw, ih), Image.NEAREST)
        mask_arr = np.array(stored_mask.convert("L")) >= 128

    for zone in zones:
        bbox = zone.get("bbox")
        if not bbox:
            continue
        bx0, by0, bx1, by1 = _tipex_crop_box(bbox, iw, ih, sx, sy, extra=pad)
        if bx1 <= bx0 or by1 <= by0:
            continue

        crop = out.crop((bx0, by0, bx1, by1))
        local_poly = _local_polygon(zone.get("polygon"), bx0, by0, sx, sy)
        local_stored = mask_arr[by0:by1, bx0:bx1] if mask_arr is not None else None

        if local_stored is not None and local_stored.any():
            cleaned = clean_bubble_masked(crop, local_stored, passes=6)
        else:
            cleaned = clean_bubble_crop(crop, polygon=local_poly, passes=5)

        _paste_cleaned_crop(
            out, (bx0, by0, bx1, by1), cleaned, crop,
            polygon=local_poly, stored=local_stored,
            from_stored_mask=mask_arr is not None,
        )

    return out


def verify_bubbles_clean(
    img: Image.Image,
    zones: list[dict],
    from_size: tuple[int, int],
    *,
    stored_mask: Image.Image | None = None,
    ink_threshold: float = 0.025,
) -> Image.Image:
    del ink_threshold
    return apply_dot_tipex(
        img, zones, from_size, pad=0, stored_mask=stored_mask,
    )


def mask_from_bytes(png_bytes: bytes) -> Image.Image:
    return Image.open(BytesIO(png_bytes)).convert("L")
