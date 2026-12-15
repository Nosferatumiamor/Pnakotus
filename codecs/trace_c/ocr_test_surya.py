"""
ocr_test_surya.py — détection lignes Surya + EasyOCR sur crops
(Surya 2 OCR complet requiert Docker/vllm ou llama-server + modèle GGUF)

Usage: py ocr_test_surya.py [--bd-dir test/BD] [--out test/BD/ocr_test_surya]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from crop_utils import upscale_crop

_REPO_ROOT = Path(__file__).resolve().parents[2]
_TRACE_C_DIR = Path(__file__).resolve().parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if str(_TRACE_C_DIR) not in sys.path:
    sys.path.insert(0, str(_TRACE_C_DIR))

DEFAULT_PLATES = [
    "PlancheA_378743.jpg",
    "PlancheS_59.jpg",
    "122640-planche-bd-berserk.jpg",
]


def _crop_polygon(img: Image.Image, polygon: list, pad: int = 6) -> Image.Image:
    xs = [p[0] for p in polygon]
    ys = [p[1] for p in polygon]
    x0 = max(0, int(min(xs)) - pad)
    y0 = max(0, int(min(ys)) - pad)
    x1 = min(img.width, int(max(xs)) + pad)
    y1 = min(img.height, int(max(ys)) + pad)
    if x1 <= x0 or y1 <= y0:
        return img.crop((0, 0, 1, 1))
    return img.crop((x0, y0, x1, y1))


def _bbox_from_polygon(polygon: list) -> list[int]:
    xs = [p[0] for p in polygon]
    ys = [p[1] for p in polygon]
    return [int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))]


_EASY = None
_DET = None


def get_det():
    global _DET
    if _DET is None:
        from surya.detection import DetectionPredictor
        print("  Chargement Surya DetectionPredictor…")
        _DET = DetectionPredictor()
    return _DET


def get_easy():
    global _EASY
    if _EASY is None:
        import easyocr
        import torch

        gpu = bool(torch.cuda.is_available())
        print(f"  Chargement EasyOCR ({'GPU' if gpu else 'CPU'})…")
        _EASY = easyocr.Reader(["fr", "en"], gpu=gpu, verbose=False)
    return _EASY


def ocr_crop(crop: Image.Image) -> tuple[str, float]:
    w, h = crop.size
    if w < 8 or h < 8:
        return "", 0.0
    crop, _scale = upscale_crop(crop)
    arr = np.array(crop.convert("RGB"))
    lines = get_easy().readtext(arr, paragraph=False, min_size=4)
    texts = [t for _, t, c in lines if c > 0.2]
    confs = [c for _, t, c in lines if c > 0.2]
    if not texts:
        return "", 0.0
    return " ".join(texts), sum(confs) / len(confs)


def test_plate(path: Path, out_dir: Path) -> dict:
    img = Image.open(path).convert("RGB")
    det = get_det()
    print(f"\n=== {path.name} ({img.width}x{img.height}) — Surya détection ===")
    results = det([img])
    bboxes = results[0].bboxes
    print(f"  -> {len(bboxes)} zone(s) texte détectée(s)")

    vis = img.copy()
    draw = ImageDraw.Draw(vis)
    blocks: list[dict] = []
    crops_dir = out_dir / path.stem / "crops"
    crops_dir.mkdir(parents=True, exist_ok=True)

    for i, box in enumerate(bboxes, 1):
        poly = box.polygon
        bbox = _bbox_from_polygon(poly)
        crop = _crop_polygon(img, poly)
        crop.save(crops_dir / f"zone_{i:03d}.png")
        text, conf = ocr_crop(crop)
        draw.polygon([tuple(p) for p in poly], outline=(255, 0, 0), width=2)
        blocks.append({
            "index": i,
            "bbox": bbox,
            "polygon": poly,
            "easyocr": {"text": text, "confidence": round(conf, 3)},
        })
        preview = (text[:70] + "…") if len(text) > 70 else text
        print(f"  zone {i:3d} conf={conf:.2f}  {preview!r}")

    vis.save(out_dir / path.stem / "surya_zones.png")

    with_text = sum(1 for b in blocks if b["easyocr"]["text"])
    report = {
        "file": path.name,
        "size": [img.width, img.height],
        "pipeline": "surya_detection + easyocr_crop",
        "zones_detected": len(bboxes),
        "zones_with_text": with_text,
        "blocks": blocks,
    }
    (out_dir / f"{path.stem}_surya.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    return report


def main() -> None:
    p = argparse.ArgumentParser(description="Test Surya détection + EasyOCR")
    p.add_argument("--bd-dir", default=str(_REPO_ROOT / "test" / "BD"))
    p.add_argument("--out", default=str(_REPO_ROOT / "test" / "BD" / "ocr_test_surya"))
    p.add_argument("--plates", nargs="*", default=DEFAULT_PLATES)
    args = p.parse_args()

    bd = Path(args.bd_dir)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    summaries = []
    for name in args.plates:
        src = bd / name
        if not src.is_file():
            print(f"SKIP {name}")
            continue
        rep = test_plate(src, out)
        summaries.append({
            "file": name,
            "zones": rep["zones_detected"],
            "with_text": rep["zones_with_text"],
        })

    (out / "summary.json").write_text(json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRapports -> {out}")
    for s in summaries:
        print(f"  {s['file']}: {s['with_text']}/{s['zones']} zones avec texte")


if __name__ == "__main__":
    main()
