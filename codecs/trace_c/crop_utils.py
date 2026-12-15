"""crop_utils.py — upscale crops pour OCR/VLM (toujours avant clamp master)."""

from __future__ import annotations

from PIL import Image


def ocr_upscale_factor(crop: Image.Image) -> float:
    m = max(crop.size)
    if m < 64:
        return 4.0
    if m < 120:
        return 3.0
    if m < 250:
        return 2.5
    if m < 500:
        return 2.0
    return 1.5


def upscale_crop(crop: Image.Image, *, min_side: int | None = None) -> tuple[Image.Image, float]:
    """Agrandit un crop bulle pour lecture OCR/VLM."""
    w, h = crop.size
    if w < 4 or h < 4:
        return crop, 1.0
    scale = ocr_upscale_factor(crop)
    if min_side:
        need = min_side / max(w, h)
        scale = max(scale, need)
    if scale <= 1.0:
        return crop, 1.0
    return crop.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS), scale


def upscale_for_vlm(crop: Image.Image, *, target_min_side: int = 384) -> Image.Image:
    """Crop agrandi pour Gemma / LM Studio (min ~384 px petit côté)."""
    up, _ = upscale_crop(crop, min_side=target_min_side)
    return up
