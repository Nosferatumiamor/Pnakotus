"""
sam2_bubble_mask.py — segmentation bulles via SAM 2.1

Utilise les localisations texte TRACE-C (bbox / polygone) comme prompts :
  - box élargie autour du texte OCR
  - point positif au centroïde du texte

Produit un masque intérieur bulle (érodé) pour tipex / LaMa MIT.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from bubble_mask import _luminance

_TRACE_C_DIR = Path(__file__).resolve().parent
_REPO = _TRACE_C_DIR.parents[1]
SAM2_ROOT = Path(os.environ.get("SAM2_ROOT", _REPO / "tools" / "sam2"))
SAM2_CKPT = Path(
    os.environ.get(
        "SAM2_CHECKPOINT",
        SAM2_ROOT / "checkpoints" / "sam2.1_hiera_small.pt",
    )
)
SAM2_CFG = Path(
    os.environ.get(
        "SAM2_CONFIG",
        SAM2_ROOT / "sam2" / "configs" / "sam2.1" / "sam2.1_hiera_s.yaml",
    )
)
SAM2_ERODE_PX = int(os.environ.get("SAM2_ERODE", "4"))
SAM2_BOX_MARGIN = float(os.environ.get("SAM2_BOX_MARGIN", "0.22"))
SAM2_MIN_SCORE = float(os.environ.get("SAM2_MIN_SCORE", "0.25"))
SAM2_MAX_AREA = float(os.environ.get("SAM2_MAX_AREA", "0.88"))
SAM2_MIN_AREA = float(os.environ.get("SAM2_MIN_AREA", "0.04"))
INK_LUM_THRESH = float(os.environ.get("SAM2_INK_LUM", "172"))

_predictor = None


def sam2_available() -> bool:
    if os.environ.get("SAM2_DISABLE", "").strip().lower() in ("1", "true", "yes"):
        return False
    if not SAM2_CKPT.is_file() or not SAM2_CFG.is_file():
        return False
    try:
        import sam2  # noqa: F401
    except ImportError:
        return False
    return True


@lru_cache(maxsize=1)
def _device() -> str:
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


def _get_predictor():
    global _predictor
    if _predictor is not None:
        return _predictor
    if not sam2_available():
        raise RuntimeError(
            f"SAM2 indisponible — installer tools/sam2 + checkpoint ({SAM2_CKPT})."
        )
    from sam2.build_sam import build_sam2
    from sam2.sam2_image_predictor import SAM2ImagePredictor

    dev = _device()
    print(f"  SAM2     : chargement {SAM2_CKPT.name} ({dev})…", flush=True)
    model = build_sam2(str(SAM2_CFG), str(SAM2_CKPT), device=dev)
    _predictor = SAM2ImagePredictor(model)
    return _predictor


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


def _bbox_local(
    bbox: list[int],
    bx0: int,
    by0: int,
    sx: float,
    sy: float,
) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = bbox
    return (
        int(x0 * sx) - bx0,
        int(y0 * sy) - by0,
        int(x1 * sx) - bx0,
        int(y1 * sy) - by0,
    )


def _expand_box(
    box: tuple[int, int, int, int],
    w: int,
    h: int,
    *,
    margin: float = SAM2_BOX_MARGIN,
) -> np.ndarray:
    x0, y0, x1, y1 = box
    bw = max(1, x1 - x0)
    bh = max(1, y1 - y0)
    mx = max(10, int(bw * margin))
    my = max(12, int(bh * margin))
    return np.array(
        [
            max(0, x0 - mx),
            max(0, y0 - my),
            min(w - 1, x1 + mx),
            min(h - 1, y1 + my),
        ],
        dtype=np.float32,
    )


def _pick_mask(
    masks: np.ndarray,
    scores: np.ndarray,
    *,
    cx: int,
    cy: int,
    crop_area: int,
) -> np.ndarray:
    best_i: int | None = None
    best_rank = -1.0
    for i, (mask, score) in enumerate(zip(masks, scores)):
        if float(score) < SAM2_MIN_SCORE:
            continue
        area = int(mask.sum())
        frac = area / max(crop_area, 1)
        if frac < SAM2_MIN_AREA or frac > SAM2_MAX_AREA:
            continue
        if not mask[min(cy, mask.shape[0] - 1), min(cx, mask.shape[1] - 1)]:
            continue
        rank = float(score) - abs(frac - 0.42) * 0.15
        if rank > best_rank:
            best_rank = rank
            best_i = i
    if best_i is None:
        best_i = int(np.argmax(scores))
    return masks[best_i].astype(bool)


def segment_bubble_crop(
    crop: Image.Image | np.ndarray,
    *,
    text_bbox_local: tuple[int, int, int, int],
    erode_px: int = SAM2_ERODE_PX,
    box_margin: float | None = None,
) -> np.ndarray:
    """Masque booléen intérieur bulle pour un crop (coords locales)."""
    if isinstance(crop, Image.Image):
        arr = np.array(crop.convert("RGB"))
    else:
        arr = crop
    h, w = arr.shape[:2]
    lx0, ly0, lx1, ly1 = text_bbox_local
    lx0 = max(0, min(w - 1, lx0))
    ly0 = max(0, min(h - 1, ly0))
    lx1 = max(lx0 + 1, min(w, lx1))
    ly1 = max(ly0 + 1, min(h, ly1))

    box = _expand_box((lx0, ly0, lx1, ly1), w, h, margin=box_margin if box_margin is not None else SAM2_BOX_MARGIN)
    cx = int((lx0 + lx1) / 2)
    cy = int((ly0 + ly1) / 2)

    predictor = _get_predictor()
    dev = _device()
    predictor.set_image(arr)

    with torch.inference_mode():
        if dev == "cuda":
            with torch.autocast(dev, dtype=torch.bfloat16):
                masks, scores, _ = predictor.predict(
                    point_coords=np.array([[cx, cy]], dtype=np.float32),
                    point_labels=np.array([1], dtype=np.int32),
                    box=box,
                    multimask_output=True,
                )
        else:
            masks, scores, _ = predictor.predict(
                point_coords=np.array([[cx, cy]], dtype=np.float32),
                point_labels=np.array([1], dtype=np.int32),
                box=box,
                multimask_output=True,
            )

    mask = _pick_mask(masks, scores, cx=cx, cy=cy, crop_area=h * w)
    if erode_px > 0:
        mask = _erode_mask(mask, erode_px)
    return mask


def _dark_point_prompts(
    arr: np.ndarray,
    text_bb: tuple[int, int, int, int],
    *,
    max_points: int = 6,
    lum_thresh: float = 145.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Points positifs sur pixels sombres (encre) dans la bbox texte."""
    h, w = arr.shape[:2]
    lx0, ly0, lx1, ly1 = text_bb
    lx0 = max(0, min(w - 1, lx0))
    ly0 = max(0, min(h - 1, ly0))
    lx1 = max(lx0 + 1, min(w, lx1))
    ly1 = max(ly0 + 1, min(h, ly1))
    lum = _luminance(arr)
    region = lum[ly0:ly1, lx0:lx1]
    if region.size < 4:
        cx = (lx0 + lx1) / 2
        cy = (ly0 + ly1) / 2
        return np.array([[cx, cy]], dtype=np.float32), np.array([1], dtype=np.int32)

    sub = arr[ly0:ly1, lx0:lx1]
    dark = region < lum_thresh
    if dark.sum() < 4:
        dark = region < min(lum_thresh + 35, 200)

    coords: list[tuple[float, float]] = []
    if dark.any():
        ys, xs = np.where(dark)
        order = np.argsort(region[ys, xs])
        step = max(1, len(order) // max_points)
        for idx in order[::step][:max_points]:
            y = int(ys[idx]) + ly0
            x = int(xs[idx]) + lx0
            coords.append((float(x), float(y)))
    if not coords:
        cx = (lx0 + lx1) / 2
        cy = (ly0 + ly1) / 2
        coords.append((cx, cy))
    return (
        np.array(coords, dtype=np.float32),
        np.ones(len(coords), dtype=np.int32),
    )


def _pick_ink_mask(
    masks: np.ndarray,
    scores: np.ndarray,
    *,
    dark_frac: float,
    crop_area: int,
) -> np.ndarray:
    best_i: int | None = None
    best_rank = -1.0
    for i, (mask, score) in enumerate(zip(masks, scores)):
        if float(score) < 0.2:
            continue
        area = int(mask.sum())
        frac = area / max(crop_area, 1)
        if frac < 0.002 or frac > 0.55:
            continue
        rank = float(score) + min(frac, 0.25) * 0.35 - abs(frac - dark_frac) * 0.2
        if rank > best_rank:
            best_rank = rank
            best_i = i
    if best_i is None:
        best_i = int(np.argmax(scores))
    return masks[best_i].astype(bool)


def segment_ink_crop(
    crop: Image.Image | np.ndarray,
    *,
    text_bbox_local: tuple[int, int, int, int],
    margin: float = 0.10,
) -> np.ndarray:
    """Masque encre via SAM2 — bbox texte serrée + points sur pixels sombres."""
    if isinstance(crop, Image.Image):
        arr = np.array(crop.convert("RGB"))
    else:
        arr = crop
    h, w = arr.shape[:2]
    lx0, ly0, lx1, ly1 = text_bbox_local
    lx0 = max(0, min(w - 1, lx0))
    ly0 = max(0, min(h - 1, ly0))
    lx1 = max(lx0 + 1, min(w, lx1))
    ly1 = max(ly0 + 1, min(h, ly1))

    bw = max(1, lx1 - lx0)
    bh = max(1, ly1 - ly0)
    mx = max(4, int(bw * margin))
    my = max(4, int(bh * margin))
    box = np.array(
        [
            max(0, lx0 - mx),
            max(0, ly0 - my),
            min(w - 1, lx1 + mx),
            min(h - 1, ly1 + my),
        ],
        dtype=np.float32,
    )

    points, labels = _dark_point_prompts(arr, (lx0, ly0, lx1, ly1))
    lum = _luminance(arr)
    dark_frac = float((lum[ly0:ly1, lx0:lx1] < INK_LUM_THRESH).sum()) / max(bw * bh, 1)

    predictor = _get_predictor()
    dev = _device()
    predictor.set_image(arr)

    with torch.inference_mode():
        if dev == "cuda":
            with torch.autocast(dev, dtype=torch.bfloat16):
                masks, scores, _ = predictor.predict(
                    point_coords=points,
                    point_labels=labels,
                    box=box,
                    multimask_output=True,
                )
        else:
            masks, scores, _ = predictor.predict(
                point_coords=points,
                point_labels=labels,
                box=box,
                multimask_output=True,
            )

    return _pick_ink_mask(masks, scores, dark_frac=dark_frac, crop_area=h * w)


def _fallback_interior(crop: Image.Image, polygon: list | None) -> np.ndarray:
    from bubble_mask import bubble_interior_mask

    return bubble_interior_mask(crop, polygon=polygon)


def build_page_mask(
    img: Image.Image,
    zones: list[dict],
    from_size: tuple[int, int],
    *,
    erode_px: int = SAM2_ERODE_PX,
) -> Image.Image:
    """Masque L pleine page (255 = zone tipex / inpaint)."""
    from tipex_dots import _local_polygon, _tipex_crop_box

    iw, ih = img.size
    ow, oh = from_size
    sx = iw / max(ow, 1)
    sy = ih / max(oh, 1)
    layer = np.zeros((ih, iw), dtype=np.uint8)

    for zi, zone in enumerate(zones):
        bbox = zone.get("bbox")
        if not bbox:
            continue
        bx0, by0, bx1, by1 = _tipex_crop_box(bbox, iw, ih, sx, sy)
        if bx1 <= bx0 or by1 <= by0:
            continue
        crop = img.crop((bx0, by0, bx1, by1))
        local_poly = _local_polygon(zone.get("polygon"), bx0, by0, sx, sy)
        local_bb = _bbox_local(bbox, bx0, by0, sx, sy)
        try:
            interior = segment_bubble_crop(
                crop, text_bbox_local=local_bb, erode_px=erode_px,
            )
        except Exception as exc:
            print(f"  WARN SAM2 zone {zi} fallback flood : {exc}", flush=True)
            interior = _fallback_interior(crop, local_poly)
        layer[by0:by1, bx0:bx1] = np.maximum(
            layer[by0:by1, bx0:bx1],
            interior.astype(np.uint8) * 255,
        )

    return Image.fromarray(layer, mode="L")
