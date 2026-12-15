"""
text_overlay.py — réinjecte le texte des bulles sur l'image décodée
"""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont


def _load_font(size: int) -> ImageFont.ImageFont:
    candidates = (
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/Library/Fonts/Arial Bold.ttf",
        "DejaVuSans-Bold.ttf",
        "arialbd.ttf",
        "Arial Bold.ttf",
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap_words(text: str, font: ImageFont.ImageFont, max_w: int, draw: ImageDraw.ImageDraw) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current: list[str] = []
    for word in words:
        trial = " ".join(current + [word])
        if draw.textbbox((0, 0), trial, font=font)[2] <= max_w:
            current.append(word)
        else:
            if current:
                lines.append(" ".join(current))
            current = [word]
    if current:
        lines.append(" ".join(current))
    return lines or [text]


def _fit_text_in_bbox(
    text: str,
    bbox: list[int],
    draw: ImageDraw.ImageDraw,
) -> tuple[ImageFont.ImageFont, list[str], int]:
    x0, y0, x1, y1 = bbox
    bw, bh = x1 - x0, y1 - y0
    pad_x = max(4, int(bw * 0.08))
    pad_y = max(3, int(bh * 0.10))
    max_w = max(12, bw - 2 * pad_x)
    max_h = max(10, bh - 2 * pad_y)
    lo, hi = 7, max(8, max_h)
    best_font = _load_font(lo)
    best_lines = _wrap_words(text, best_font, max_w, draw)
    best_size = lo
    while lo <= hi:
        mid = (lo + hi) // 2
        font = _load_font(mid)
        lines = _wrap_words(text, font, max_w, draw)
        line_h = max(mid + 2, int(mid * 1.12))
        total_h = len(lines) * line_h
        widest = max((draw.textbbox((0, 0), ln, font=font)[2] for ln in lines), default=0)
        if total_h <= max_h and widest <= max_w:
            best_font, best_lines, best_size = font, lines, mid
            lo = mid + 1
        else:
            hi = mid - 1
    line_h = max(best_size + 2, int(best_size * 1.12))
    return best_font, best_lines, line_h


def overlay_bubble_text(
    img: Image.Image,
    zones: list[dict],
    *,
    fill: tuple[int, int, int] = (15, 15, 15),
    stroke: tuple[int, int, int] | None = None,
) -> Image.Image:
    """Dessine le texte transcrit dans chaque bbox de bulle."""
    out = img.copy()
    draw = ImageDraw.Draw(out)
    for zone in zones:
        text = (zone.get("text") or "").strip()
        bbox = zone.get("bbox")
        if not text or not bbox or len(bbox) < 4:
            continue
        x0, y0, x1, y1 = (int(v) for v in bbox)
        if x1 <= x0 or y1 <= y0:
            continue
        font, lines, line_h = _fit_text_in_bbox(text, [x0, y0, x1, y1], draw)
        total_h = len(lines) * line_h
        y = y0 + max(1, (y1 - y0 - total_h) // 2)
        pad_x = max(4, int((x1 - x0) * 0.08))
        max_w = max(12, (x1 - x0) - 2 * pad_x)
        for line in lines:
            tw = draw.textbbox((0, 0), line, font=font)[2]
            x = x0 + pad_x + max(0, (max_w - tw) // 2)
            if stroke:
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    draw.text((x + dx, y + dy), line, font=font, fill=stroke)
            draw.text((x, y), line, font=font, fill=fill)
            y += line_h
    return out
