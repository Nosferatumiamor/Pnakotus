"""
bubble_mask.py — masque intérieur bulle + gommage (tipex / overlay)

Stratégie :
  1. Intérieur bulle via flood papier + extension sur le texte
  2. Remplissage couleur fond dans l'intérieur bulle
  3. Pastilles rondes sur résidus ; collage masqué sur l'intérieur bulle
"""

from __future__ import annotations

from collections import deque
from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw


def _luminance(rgb: np.ndarray) -> np.ndarray:
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    return (0.299 * r + 0.587 * g + 0.114 * b).astype(np.float32)


def _wall_mask(lum: np.ndarray, *, thresh: float = 92.0) -> np.ndarray:
    h, w = lum.shape
    dark = lum < thresh
    wall = np.zeros((h, w), dtype=bool)
    seen = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()
    for x in range(w):
        if dark[0, x]:
            q.append((0, x))
        if dark[h - 1, x]:
            q.append((h - 1, x))
    for y in range(h):
        if dark[y, 0]:
            q.append((y, 0))
        if dark[y, w - 1]:
            q.append((y, w - 1))
    while q:
        y, x = q.popleft()
        if y < 0 or y >= h or x < 0 or x >= w or seen[y, x] or not dark[y, x]:
            continue
        seen[y, x] = True
        wall[y, x] = True
        q.extend(((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)))
    return wall


def _flood_from_seeds(wall: np.ndarray, seeds: set[tuple[int, int]]) -> np.ndarray:
    h, w = wall.shape
    interior = np.zeros((h, w), dtype=bool)
    seen = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()
    for sy, sx in seeds:
        if 0 <= sy < h and 0 <= sx < w and not wall[sy, sx]:
            q.append((sy, sx))
    while q:
        y, x = q.popleft()
        if y < 0 or y >= h or x < 0 or x >= w or seen[y, x] or wall[y, x]:
            continue
        seen[y, x] = True
        interior[y, x] = True
        q.extend(((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)))
    return interior


def _flood_allowed(allowed: np.ndarray, seeds: set[tuple[int, int]]) -> np.ndarray:
    h, w = allowed.shape
    out = np.zeros((h, w), dtype=bool)
    seen = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()
    for sy, sx in seeds:
        if 0 <= sy < h and 0 <= sx < w and allowed[sy, sx]:
            q.append((sy, sx))
    while q:
        y, x = q.popleft()
        if y < 0 or y >= h or x < 0 or x >= w or seen[y, x] or not allowed[y, x]:
            continue
        seen[y, x] = True
        out[y, x] = True
        q.extend(((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)))
    return out


def _dilate_mask(mask: np.ndarray, pixels: int) -> np.ndarray:
    if pixels <= 0:
        return mask.copy()
    out = mask.copy()
    for _ in range(pixels):
        grown = out.copy()
        grown[1:, :] |= out[:-1, :]
        grown[:-1, :] |= out[1:, :]
        grown[:, 1:] |= out[:, :-1]
        grown[:, :-1] |= out[:, 1:]
        out = grown
    return out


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


def _ellipse_mask(
    w: int,
    h: int,
    *,
    inset_x: float = 0.025,
    inset_y: float = 0.035,
) -> np.ndarray:
    if w < 4 or h < 4:
        return np.ones((h, w), dtype=bool)
    mx = max(1, int(w * inset_x))
    my = max(1, int(h * inset_y))
    layer = Image.new("L", (w, h), 0)
    ImageDraw.Draw(layer).ellipse([mx, my, w - mx - 1, h - my - 1], fill=255)
    return np.array(layer, dtype=bool)


def bubble_paste_mask(crop: Image.Image, *, polygon: list | None = None) -> np.ndarray:
    """
    Masque de collage : clip érodé (+ ellipse légère si trop rectangulaire).
    Le gommage utilise l'intérieur complet ; seul le collage est rogné.
    """
    _, _, interior, clip = _compute_masks(crop, polygon=polygon)
    h, w = clip.shape
    erode = max(2, min(h, w) // 20)
    paste = _erode_mask(clip, erode)
    if paste.sum() > max(32, int(h * w * 0.78)):
        paste &= _ellipse_mask(w, h)
    if paste.sum() < max(16, int(interior.sum() * 0.40)):
        paste = _erode_mask(interior, max(1, erode - 1))
    return paste


def _trim_bbox_corner_ears(interior: np.ndarray, arr: np.ndarray | None = None) -> np.ndarray:
    h, w = interior.shape
    out = interior.copy()
    margin = max(2, min(h, w) // 12)
    if margin <= 0:
        return out
    corners = (
        (slice(None, margin), slice(None, margin)),
        (slice(None, margin), slice(-margin, None)),
        (slice(-margin, None), slice(None, margin)),
        (slice(-margin, None), slice(-margin, None)),
    )
    if arr is not None:
        lum = _luminance(arr)
        r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
        green = (g.astype(int) > r.astype(int) + 8) & (g.astype(int) > b.astype(int) + 8)
        for ys, xs in corners:
            drop = out[ys, xs] & (green[ys, xs] | (lum[ys, xs] > 205))
            out[ys, xs] &= ~drop
    else:
        for ys, xs in corners:
            out[ys, xs] = False
    return out


def _trim_green_corner_pixels(interior: np.ndarray, arr: np.ndarray) -> np.ndarray:
    h, w = interior.shape
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    green = (g.astype(int) > r.astype(int) + 8) & (g.astype(int) > b.astype(int) + 8)
    margin = max(2, min(h, w) // 8)
    out = interior.copy()
    for y in range(h):
        for x in range(w):
            if not out[y, x] or not green[y, x]:
                continue
            if (y < margin or y >= h - margin) and (x < margin or x >= w - margin):
                out[y, x] = False
    return out


def _trim_border_green_leaks(interior: np.ndarray, arr: np.ndarray) -> np.ndarray:
    """Retire l'intérieur bulle qui déborde sur le fond vert en bord du crop."""
    h, w = interior.shape
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    green = (g.astype(int) > r.astype(int) + 8) & (g.astype(int) > b.astype(int) + 8)
    border = max(2, min(h, w) // 14)
    out = interior.copy()
    for y in range(h):
        for x in range(w):
            if not out[y, x] or not green[y, x]:
                continue
            if y < border or y >= h - border or x < border or x >= w - border:
                out[y, x] = False
    return out


def _bubble_interior_mask_from_lum(
    lum: np.ndarray,
    wall: np.ndarray,
    arr: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    h, w = lum.shape
    seeds = {(h // 2, w // 2)}
    step_y = max(1, h // 5)
    step_x = max(1, w // 5)
    for y in range(step_y, h, step_y):
        for x in range(step_x, w, step_x):
            seeds.add((y, x))

    paper_thresh = max(110, float(np.percentile(lum, 40)))
    paper_in = _flood_allowed(lum >= paper_thresh, seeds)

    if paper_in.sum() < max(16, int(h * w * 0.06)):
        interior = _flood_from_seeds(wall, seeds)
        interior = _dilate_mask(interior, max(6, min(h, w) // 10))
    else:
        text_rad = max(12, min(h, w) // 5)
        attach_rad = max(14, min(h, w) // 5)
        text = lum < 178
        interior = _dilate_mask(paper_in, text_rad)
        interior |= text & _dilate_mask(paper_in, attach_rad)

    top_margin = max(14, int(h * 0.26))
    if top_margin > 0:
        top_band = np.zeros((h, w), dtype=bool)
        top_band[:top_margin, :] = True
        r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
        green = (g.astype(int) > r.astype(int) + 8) & (g.astype(int) > b.astype(int) + 8)
        interior |= top_band & (lum < 190) & ~wall & ~green

    interior = _trim_bbox_corner_ears(interior, arr)
    interior = _trim_green_corner_pixels(interior, arr)
    interior = _trim_border_green_leaks(interior, arr)

    stroke = (lum < 72) & interior & ~_dilate_mask(paper_in, 2)
    clip = interior & ~stroke
    if clip.sum() < max(16, int(interior.sum() * 0.45)):
        clip = interior

    return interior, clip


def _is_stored_bbox_polygon(polygon: list | None) -> bool:
    if not polygon or len(polygon) != 4:
        return False
    xs = sorted({float(p[0]) for p in polygon})
    ys = sorted({float(p[1]) for p in polygon})
    return len(xs) == 2 and len(ys) == 2


def _polygon_mask_local(
    w: int,
    h: int,
    polygon: list | None,
    *,
    inset: int = 2,
) -> np.ndarray | None:
    if not polygon or len(polygon) < 3:
        return None
    pts = [(float(p[0]), float(p[1])) for p in polygon]
    layer = Image.new("L", (w, h), 0)
    ImageDraw.Draw(layer).polygon(pts, fill=255)
    mask = np.array(layer, dtype=bool)
    if inset > 0 and mask.any():
        eroded = _erode_mask(mask, inset)
        if eroded.sum() >= mask.sum() * 0.35:
            mask = eroded
    return mask


def _compute_masks(
    crop: Image.Image,
    *,
    polygon: list | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    arr = np.array(crop.convert("RGB"))
    h, w = arr.shape[:2]
    lum = _luminance(arr)
    if h < 4 or w < 4:
        full = np.ones((h, w), dtype=bool)
        return lum, np.zeros((h, w), dtype=bool), full, full

    wall = _wall_mask(lum)
    interior, clip = _bubble_interior_mask_from_lum(lum, wall, arr)

    if polygon and not _is_stored_bbox_polygon(polygon):
        poly_mask = _polygon_mask_local(w, h, polygon, inset=2)
        if poly_mask is not None and poly_mask.any():
            interior &= poly_mask
            clip &= poly_mask

    if clip.sum() < max(16, int(h * w * 0.15)):
        clip = interior

    return lum, wall, interior, clip


def bubble_interior_mask(crop: Image.Image, *, polygon: list | None = None) -> np.ndarray:
    _, _, interior, _ = _compute_masks(crop, polygon=polygon)
    return interior


def bubble_clip_mask(crop: Image.Image, *, polygon: list | None = None) -> np.ndarray:
    _, _, _, clip = _compute_masks(crop, polygon=polygon)
    return clip


def bubble_ring_mask(
    crop: Image.Image,
    *,
    polygon: list | None = None,
    band: int = 4,
) -> np.ndarray:
    lum, wall, interior, clip = _compute_masks(crop, polygon=polygon)
    inner = _erode_mask(clip, max(2, band))
    ring = interior & ~inner & ~wall
    ring &= lum < 238
    return ring


def bubble_content_mask(crop: Image.Image, **kwargs) -> np.ndarray:
    return bubble_clip_mask(crop, **kwargs)


def ink_ratio(
    crop: Image.Image,
    mask: np.ndarray | None = None,
    *,
    dark: float = 165.0,
) -> float:
    arr = np.array(crop.convert("RGB"))
    lum = _luminance(arr)
    use = mask if mask is not None else np.ones(lum.shape, dtype=bool)
    region = lum[use]
    if region.size < 8:
        return 0.0
    return float((region < dark).sum() / region.size)


def sample_fill_color(
    crop: Image.Image,
    mask: np.ndarray | None = None,
) -> tuple[int, int, int]:
    arr = np.array(crop.convert("RGB"))
    lum = _luminance(arr)
    use = mask if mask is not None else np.ones(lum.shape, dtype=bool)
    bg = use & (lum >= 140)
    if bg.sum() < 10:
        bg = use & (lum >= 110)
    if bg.sum() < 8:
        h, w = arr.shape[:2]
        corners = np.zeros_like(use)
        r = max(2, min(h, w) // 5)
        corners[:r, :r] = corners[:r, -r:] = True
        corners[-r:, :r] = corners[-r:, -r:] = True
        bg = corners & use
    pixels = arr[bg] if bg.sum() >= 4 else arr[use]
    if len(pixels) < 4:
        pixels = arr.reshape(-1, 3)
    return tuple(int(np.median(pixels[:, i])) for i in range(3))


def fill_mask_pixels(arr: np.ndarray, mask: np.ndarray, fill: tuple[int, int, int]) -> np.ndarray:
    out = arr.copy()
    if mask.any():
        out[mask] = fill
    return out


def scrub_ink_pixels(
    arr: np.ndarray,
    mask: np.ndarray,
    fill: tuple[int, int, int],
    *,
    dark: float = 175.0,
) -> np.ndarray:
    out = arr.copy()
    lum = _luminance(out)
    ink = mask & (lum < dark)
    if ink.any():
        out[ink] = fill
    return out


def _ink_clusters(ink: np.ndarray, *, min_pixels: int = 2) -> list[tuple[float, float, int, int]]:
    h, w = ink.shape
    seen = np.zeros((h, w), dtype=bool)
    clusters: list[tuple[float, float, int, int]] = []
    for sy, sx in np.argwhere(ink):
        if seen[sy, sx]:
            continue
        q: deque[tuple[int, int]] = deque([(int(sy), int(sx))])
        pts: list[tuple[int, int]] = []
        while q:
            y, x = q.popleft()
            if y < 0 or y >= h or x < 0 or x >= w or seen[y, x] or not ink[y, x]:
                continue
            seen[y, x] = True
            pts.append((y, x))
            q.extend(((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)))
        if len(pts) < min_pixels:
            continue
        ys = [p[0] for p in pts]
        xs = [p[1] for p in pts]
        clusters.append((
            float(sum(ys) / len(ys)),
            float(sum(xs) / len(xs)),
            max(xs) - min(xs) + 1,
            max(ys) - min(ys) + 1,
        ))
    return clusters


def _paint_round_patches(
    arr: np.ndarray,
    mask: np.ndarray,
    fill: tuple[int, int, int],
    *,
    dark: float = 178.0,
    scale: float = 0.62,
    min_r: int = 4,
) -> np.ndarray:
    out = arr.copy()
    lum = _luminance(out)
    ink = mask & (lum < dark)
    h, w = out.shape[:2]
    for cy, cx, rw, rh in _ink_clusters(ink):
        r = max(min_r, int(max(rw, rh) * scale))
        y0, y1 = max(0, int(cy - r)), min(h, int(cy + r) + 1)
        x0, x1 = max(0, int(cx - r)), min(w, int(cx + r) + 1)
        rr = r * r
        for yy in range(y0, y1):
            dy = yy - cy
            for xx in range(x0, x1):
                if (xx - cx) ** 2 + dy * dy <= rr and mask[yy, xx]:
                    out[yy, xx] = fill
    return out


def clean_bubble_crop(
    crop: Image.Image,
    *,
    polygon: list | None = None,
    passes: int = 5,
) -> Image.Image:
    _, _, interior, clip = _compute_masks(crop, polygon=polygon)
    if not clip.any():
        return crop

    fill = sample_fill_color(crop, interior)
    arr = np.array(crop.convert("RGB"))
    arr = fill_mask_pixels(arr, interior, fill)

    thresholds = (155.0, 175.0, 195.0, 215.0, 240.0)
    ring = bubble_ring_mask(crop, polygon=polygon)

    for i in range(passes):
        dark = thresholds[min(i, len(thresholds) - 1)]
        arr = scrub_ink_pixels(arr, interior, fill, dark=dark)
        arr = scrub_ink_pixels(arr, clip, fill, dark=min(248.0, dark + 8))
        arr = _paint_round_patches(arr, interior, fill, dark=dark + 4, scale=0.85, min_r=5)
        if ring.any():
            arr = scrub_ink_pixels(arr, ring, fill, dark=min(248.0, dark + 20))
            arr = _paint_round_patches(arr, ring, fill, dark=248.0, scale=1.0, min_r=6)

    return Image.fromarray(arr)


def clean_bubble_masked(
    crop: Image.Image,
    allowed: np.ndarray,
    *,
    passes: int = 6,
) -> Image.Image:
    """Gommage dans une zone explicite (masque .cpnak figé à l'encode)."""
    if not allowed.any():
        return crop
    fill = sample_fill_color(crop, allowed)
    arr = np.array(crop.convert("RGB"))
    arr = fill_mask_pixels(arr, allowed, fill)
    thresholds = (145.0, 165.0, 185.0, 205.0, 225.0, 245.0, 252.0)
    for i in range(passes):
        dark = thresholds[min(i, len(thresholds) - 1)]
        arr = scrub_ink_pixels(arr, allowed, fill, dark=dark)
        arr = _paint_round_patches(arr, allowed, fill, dark=dark + 4, scale=0.88, min_r=5)
    return Image.fromarray(arr)


def clean_bubble_region(
    img: Image.Image,
    bbox: tuple[int, int, int, int],
    *,
    polygon: list | None = None,
    ink_threshold: float = 0.02,
    force: bool = True,
) -> tuple[Image.Image, float]:
    x0, y0, x1, y1 = bbox
    if x1 <= x0 or y1 <= y0:
        return img, 0.0
    out = img.copy()
    crop = out.crop((x0, y0, x1, y1))
    local_poly = None
    if polygon and len(polygon) >= 3:
        local_poly = [[p[0] - x0, p[1] - y0] for p in polygon]

    clip = bubble_clip_mask(crop, polygon=local_poly)
    before = ink_ratio(crop, clip)
    if not force and before < ink_threshold:
        return out, before

    cleaned = clean_bubble_crop(crop, polygon=local_poly, passes=5)
    paste = bubble_paste_mask(crop, polygon=local_poly)
    mask = Image.fromarray((paste.astype(np.uint8) * 255), mode="L")
    composite = Image.composite(cleaned, crop, mask)
    out.paste(composite, (x0, y0))
    final = ink_ratio(out.crop((x0, y0, x1, y1)), clip)
    return out, final


def mask_png_bytes(mask: Image.Image) -> bytes:
    buf = BytesIO()
    mask.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
