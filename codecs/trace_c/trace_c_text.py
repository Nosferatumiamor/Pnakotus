"""
trace_c_text.py — extraction texte planches BD (Surya → EasyOCR → VLM fallback)

Produit un JSON figé par planche, prêt pour patches tipex au encode TRACE-C.

Usage:
    py trace_c_text.py extract <planche.jpg> [--out dir]
    py trace_c_text.py batch <dossier> [--out dir] [--workers 1]
    py trace_c_text.py extract <planche.jpg> --no-vlm
    py trace_c_text.py extract <planche.jpg> --vlm-threshold 0.55
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps

from crop_utils import upscale_for_vlm

_REPO_ROOT = Path(__file__).resolve().parents[2]
_TRACE_C_DIR = Path(__file__).resolve().parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if str(_TRACE_C_DIR) not in sys.path:
    sys.path.insert(0, str(_TRACE_C_DIR))

TEXT_VERSION = 1
DEFAULT_VLM_THRESHOLD = 0.55
DEFAULT_MIN_ZONE_AREA = 0.00025
DEFAULT_VLM_BASE = "http://127.0.0.1:1234/v1"
DEFAULT_VLM_MODEL = "google/gemma-4-e2b"
INPUT_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}


def _load_sibling(name: str):
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"trace_c_{name}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Module introuvable : {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_surya = _load_sibling("ocr_test_surya")
_vlm = _load_sibling("vlm_transcribe")


def _vlm_defaults() -> tuple[str, str]:
    try:
        from pnakotus.vlm_service import get_vlm_settings
        s = get_vlm_settings()
        return s["base_url"], s["model"]
    except ImportError:
        return DEFAULT_VLM_BASE, DEFAULT_VLM_MODEL


def vlm_available(base_url: str | None = None, timeout: float = 3.0) -> bool:
    try:
        from pnakotus.vlm_service import vlm_available as _svc_available
        base, _ = _vlm_defaults()
        return _svc_available(base_url or base, timeout=timeout)
    except ImportError:
        pass
    url = (base_url or DEFAULT_VLM_BASE).rstrip("/").removesuffix("/v1") + "/v1/models"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return bool(body.get("data"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return False


def _zone_area_ratio(bbox: list[int], img_w: int, img_h: int) -> float:
    x0, y0, x1, y1 = bbox
    return max(0, x1 - x0) * max(0, y1 - y0) / max(img_w * img_h, 1)


def _ocr_looks_bad(text: str) -> bool:
    """EasyOCR peut scorer haut sur du charabia (polices BD)."""
    t = text.strip()
    if not t:
        return False
    if any(c in t for c in "<>|`"):
        return True
    if t.count("?") >= 2:
        return True
    words = [w for w in t.split() if any(c.isalpha() for c in w)]
    messy = 0
    for w in words:
        letters = [c for c in w if c.isalpha()]
        if len(letters) < 3:
            continue
        up = sum(c.isupper() for c in letters) / len(letters)
        lo = sum(c.islower() for c in letters) / len(letters)
        if up >= 0.35 and lo >= 0.35:
            messy += 1
    return messy >= 2


def _needs_vlm(
    easy_text: str,
    easy_conf: float,
    *,
    threshold: float,
    bbox: list[int],
    img_w: int,
    img_h: int,
    min_area: float,
) -> bool:
    if _zone_area_ratio(bbox, img_w, img_h) < min_area:
        return False
    if not easy_text.strip():
        return True
    if _ocr_looks_bad(easy_text):
        return True
    if _ocr_looks_partial(easy_text, bbox):
        return True
    return easy_conf < threshold


def _ocr_looks_partial(text: str, bbox: list[int]) -> bool:
    """EasyOCR peut lire le milieu d'une phrase (gros mots, polices BD)."""
    t = text.strip()
    if not t:
        return False
    words = t.split()
    if len(words) < 2:
        return False
    x0, y0, x1, y1 = bbox
    bh, bw = max(y1 - y0, 1), max(x1 - x0, 1)
    # casse interne bizarre (ex. COnTINUES)
    for w in words:
        letters = [c for c in w if c.isalpha()]
        if len(letters) >= 4:
            inner = letters[1:]
            if any(c.islower() for c in inner) and any(c.isupper() for c in inner):
                return True
    # bulle haute mais peu de mots → ligne probablement tronquée
    if bh >= 48 and len(words) <= 3 and not t.endswith(("!", "?", ".", "…")):
        return True
    # petite bulle ovale sans ponctuation finale (ex. « MIKE, When Arent You » sans « Starving? »)
    if len(words) >= 2 and not t.rstrip().endswith(("!", "?", ".", "…", ":", "'")):
        if bh <= 130 and bw <= 240:
            return True
    # phrase qui commence au milieu (pas de début de phrase évident)
    starters = (
        "si ", "ce ", "ces ", "c'", "j'", "l'", "n'", "qu'", "on ", "il ", "le ", "la ", "les ",
        "tu ", "un ", "une ", "des ", "par ", "mais ", "et ", "ou ", "en ", "de ",
    )
    low = t.lower()
    if len(t) >= 10 and not any(low.startswith(s) for s in starters):
        if not t[0].isupper() and not t.startswith(("!", "?", "-")):
            return True
    return False


def cached_report_needs_text_refresh(data: dict) -> bool:
    """True si le JSON en cache a du texte partiel ou illisible réparable par VLM."""
    items: list[dict] = []
    if data.get("bubbles"):
        items.extend(data["bubbles"])
    else:
        items.extend(data.get("zones") or [])
    for item in items:
        text = (item.get("text") or "").strip()
        bbox = item.get("bbox") or [0, 0, 0, 0]
        source = str(item.get("source") or "")
        if text and source != "vlm" and _ocr_looks_partial(text, bbox):
            return True
        vlm = str((item.get("vlm") or {}).get("text") or "").strip()
        if vlm == "[unreadable]" and not text:
            x0, y0, x1, y1 = bbox
            if max(y1 - y0, 1) <= 80 and max(x1 - x0, 1) <= 120:
                return True
    return False


def _pick_text(
    easy_text: str,
    easy_conf: float,
    vlm_text: str | None,
    *,
    threshold: float,
    vlm_used: bool,
) -> tuple[str, str]:
    easy = easy_text.strip()
    vlm = (vlm_text or "").strip()
    if vlm == "[unreadable]":
        vlm = ""

    if vlm_used and vlm and (not easy or easy_conf < threshold or _ocr_looks_bad(easy)):
        return vlm, "vlm"
    if easy and easy_conf >= threshold and not _ocr_looks_bad(easy):
        return easy, "easyocr"
    if vlm_used and vlm:
        return vlm, "vlm"
    if easy:
        return easy, "easyocr"
    return "", "none"


def extract_plate(
    image_path: Path,
    *,
    out_dir: Path | None = None,
    save_crops: bool = False,
    save_preview: bool = True,
    use_vlm: bool = True,
    vlm_threshold: float = DEFAULT_VLM_THRESHOLD,
    vlm_base_url: str | None = None,
    vlm_model: str | None = None,
    min_zone_area: float = DEFAULT_MIN_ZONE_AREA,
    vlm_on_empty: bool = True,
) -> dict[str, Any]:
    """Détecte les zones texte et produit le rapport JSON."""
    def_base, def_model = _vlm_defaults()
    vlm_base_url = vlm_base_url or def_base
    vlm_model = vlm_model or def_model
    if use_vlm:
        try:
            from pnakotus.vlm_service import ensure_vlm, resolve_vlm_model
            if ensure_vlm():
                resolved = resolve_vlm_model(vlm_base_url, vlm_model)
                if resolved:
                    vlm_model = resolved
        except ImportError:
            pass

    image_path = Path(image_path)
    img = ImageOps.exif_transpose(Image.open(image_path)).convert("RGB")
    stem = image_path.stem

    if out_dir is None:
        out_dir = image_path.parent
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    crops_dir = out_dir / stem / "crops" if save_crops else None
    if crops_dir:
        crops_dir.mkdir(parents=True, exist_ok=True)

    vlm_ok = use_vlm and vlm_available(vlm_base_url)
    if use_vlm and not vlm_ok:
        print("  WARN VLM : llama-server injoignable (tools/vlm + setup_vlm.ps1), EasyOCR seul")

    det = _surya.get_det()
    print(f"\n=== {image_path.name} ({img.width}x{img.height}) ===")
    results = det([img])
    bboxes = results[0].bboxes
    print(f"  -> {len(bboxes)} zone(s) Surya")

    vis = img.copy()
    draw = ImageDraw.Draw(vis)
    zones: list[dict[str, Any]] = []
    vlm_calls = 0

    with tempfile.TemporaryDirectory(prefix="trace_c_text_") as tmp:
        tmp_dir = Path(tmp)
        for i, box in enumerate(bboxes, 1):
            poly = box.polygon
            bbox = _surya._bbox_from_polygon(poly)
            crop = _surya._crop_polygon(img, poly)
            easy_text, easy_conf = _surya.ocr_crop(crop)

            vlm_block: dict[str, Any] | None = None
            vlm_text = ""
            vlm_used = False
            want_vlm = vlm_ok and (
                _needs_vlm(
                    easy_text, easy_conf,
                    threshold=vlm_threshold,
                    bbox=bbox,
                    img_w=img.width,
                    img_h=img.height,
                    min_area=min_zone_area,
                )
                if vlm_on_empty
                else vlm_ok and easy_text.strip() and easy_conf < vlm_threshold
            )
            if want_vlm:
                vlm_crop = upscale_for_vlm(crop)
                crop_path = (
                    crops_dir / f"zone_{i:03d}.png"
                    if crops_dir
                    else tmp_dir / f"zone_{i:03d}.png"
                )
                vlm_crop.save(crop_path)
                try:
                    vlm_text, vlm_raw = _vlm.transcribe_bubble(
                        crop_path, base_url=vlm_base_url, model=vlm_model,
                    )
                    vlm_used = True
                    vlm_calls += 1
                    vlm_block = {
                        "text": vlm_text,
                        "raw": vlm_raw,
                    }
                except RuntimeError as exc:
                    vlm_block = {"error": str(exc)}
                    print(f"  zone {i:3d} VLM erreur : {exc}")
            elif crops_dir:
                crop.save(crops_dir / f"zone_{i:03d}.png")

            final_text, source = _pick_text(
                easy_text, easy_conf, vlm_text,
                threshold=vlm_threshold, vlm_used=vlm_used,
            )
            color = (0, 180, 0) if source == "easyocr" else (220, 120, 0) if source == "vlm" else (200, 0, 0)
            draw.polygon([tuple(p) for p in poly], outline=color, width=2)

            zone = {
                "index": i,
                "bbox": bbox,
                "polygon": poly,
                "text": final_text,
                "source": source,
                "easyocr": {
                    "text": easy_text,
                    "confidence": round(easy_conf, 3),
                },
            }
            if vlm_block is not None:
                zone["vlm"] = vlm_block
            zones.append(zone)

            preview = (final_text[:72] + "…") if len(final_text) > 72 else final_text
            print(f"  zone {i:3d} [{source:7s}] conf={easy_conf:.2f}  {preview!r}")

    if save_preview:
        preview_path = out_dir / stem / "text_zones.png"
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        vis.save(preview_path)

    with_text = sum(1 for z in zones if z["text"])
    bubble_input = [
        {
            "bbox": z["bbox"],
            "polygon": z.get("polygon"),
            "text": z["text"],
            "source": z["source"],
            "easyocr_confidence": z["easyocr"]["confidence"],
            "vlm": z.get("vlm"),
        }
        for z in zones
    ]
    bubbles = merge_bubble_clusters(bubble_input, img.height)
    if vlm_ok:
        bubbles, refine_calls = _refine_bubbles_vlm(
            img, bubbles, vlm_base_url=vlm_base_url, vlm_model=vlm_model,
        )
        vlm_calls += refine_calls
    from bubble_analysis import appearance_for_zone

    enriched_bubbles: list[dict[str, Any]] = []
    for b in bubbles:
        out = dict(b)
        app = appearance_for_zone(img, b, (img.width, img.height))
        out["appearance"] = app
        out["bg_color"] = app["bg_color"]
        out["bg_is_flat"] = app["bg_is_flat"]
        out["text_color"] = app["text_color"]
        enriched_bubbles.append(out)
    bubbles = enriched_bubbles
    report: dict[str, Any] = {
        "version": TEXT_VERSION,
        "source": image_path.name,
        "size": [img.width, img.height],
        "pipeline": "surya_detection + easyocr_crop + vlm_fallback",
        "options": {
            "vlm_threshold": vlm_threshold,
            "vlm_base_url": vlm_base_url,
            "vlm_model": vlm_model,
            "use_vlm": use_vlm and vlm_ok,
            "min_zone_area": min_zone_area,
        },
        "stats": {
            "zones_detected": len(zones),
            "zones_with_text": with_text,
            "bubbles_merged": len(bubbles),
            "vlm_calls": vlm_calls,
        },
        "bubbles": bubbles,
        "zones": zones,
    }

    json_path = out_dir / f"{stem}_text.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  -> {with_text}/{len(zones)} zones texte, {vlm_calls} appel(s) VLM")
    print(f"  JSON : {json_path}")
    return report


def batch_extract(
    input_dir: Path,
    *,
    out_dir: Path | None = None,
    pattern: str = "*",
    **kwargs: Any,
) -> list[dict[str, Any]]:
    input_dir = Path(input_dir)
    out_dir = Path(out_dir) if out_dir else input_dir
    reports: list[dict[str, Any]] = []
    files = sorted(
        p for p in input_dir.glob(pattern)
        if p.is_file() and p.suffix.lower() in INPUT_EXT
    )
    if not files:
        print(f"Aucune image dans {input_dir}")
        return reports

    summaries = []
    for path in files:
        rep = extract_plate(path, out_dir=out_dir, **kwargs)
        reports.append(rep)
        summaries.append({
            "file": path.name,
            "zones": rep["stats"]["zones_detected"],
            "with_text": rep["stats"]["zones_with_text"],
            "vlm_calls": rep["stats"]["vlm_calls"],
        })

    summary_path = out_dir / "text_summary.json"
    summary_path.write_text(json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRésumé -> {summary_path}")
    return reports


# ── Utilitaires pour TRACE-C encode (tipex) ─────────────────

def _bbox_area(bbox: list[int]) -> int:
    return max(0, bbox[2] - bbox[0]) * max(0, bbox[3] - bbox[1])


def _h_overlap_ratio(a: list[int], b: list[int]) -> float:
    ix0, ix1 = max(a[0], b[0]), min(a[2], b[2])
    if ix1 <= ix0:
        return 0.0
    return (ix1 - ix0) / max(min(a[2] - a[0], b[2] - b[0]), 1)


def _v_overlap_ratio(a: list[int], b: list[int]) -> float:
    iy0, iy1 = max(a[1], b[1]), min(a[3], b[3])
    if iy1 <= iy0:
        return 0.0
    return (iy1 - iy0) / max(min(a[3] - a[1], b[3] - b[1]), 1)


def _vertical_gap(a: list[int], b: list[int]) -> float:
    if a[3] < b[1]:
        return float(b[1] - a[3])
    if b[3] < a[1]:
        return float(a[1] - b[3])
    return 0.0


def _union_bbox(a: list[int], b: list[int]) -> list[int]:
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _zones_same_bubble(
    z1: dict,
    z2: dict,
    *,
    img_h: int,
    max_gap: int | None = None,
) -> bool:
    """Lignes Surya d'une même bulle : chevauchement ou empilement vertical."""
    gap_lim = max_gap if max_gap is not None else max(16, int(img_h * 0.028))
    b1, b2 = z1["bbox"], z2["bbox"]
    if _bbox_iou(b1, b2) >= 0.12:
        return True
    gap = _vertical_gap(b1, b2)
    ho = _h_overlap_ratio(b1, b2)
    if gap <= gap_lim and ho >= 0.28:
        return True
    if _v_overlap_ratio(b1, b2) >= 0.45 and ho >= 0.18:
        return True
    # même bulle large : l'une contient largement l'autre
    if _bbox_area(b1) > 0 and _bbox_area(b2) > 0:
        smaller, larger = (b1, b2) if _bbox_area(b1) < _bbox_area(b2) else (b2, b1)
        ix0, iy0 = max(smaller[0], larger[0]), max(smaller[1], larger[1])
        ix1, iy1 = min(smaller[2], larger[2]), min(smaller[3], larger[3])
        if ix1 > ix0 and iy1 > iy0:
            contained = (ix1 - ix0) * (iy1 - iy0) / _bbox_area(smaller)
            if contained >= 0.55:
                return True
    return False


def _zone_transcript(z: dict) -> str:
    """Meilleure transcription disponible pour une ligne Surya."""
    candidates: list[str] = []
    for key in ("text",):
        val = (z.get(key) or "").strip()
        if val and val != "[unreadable]":
            candidates.append(val)
    vlm = z.get("vlm")
    if isinstance(vlm, dict):
        val = (vlm.get("text") or "").strip()
        if val and val != "[unreadable]":
            candidates.append(val)
    if not candidates:
        return ""
    return max(candidates, key=lambda s: sum(c.isalpha() for c in s))


def _group_zones_by_y(cluster: list[dict], *, gap: float = 16.0) -> list[list[dict]]:
    ordered = sorted(cluster, key=lambda z: (z["bbox"][1], z["bbox"][0]))
    groups: list[list[dict]] = []
    for z in ordered:
        cy = (z["bbox"][1] + z["bbox"][3]) / 2
        if groups:
            prev_cy = sum((p["bbox"][1] + p["bbox"][3]) / 2 for p in groups[-1]) / len(groups[-1])
            if abs(cy - prev_cy) <= gap:
                groups[-1].append(z)
                continue
        groups.append([z])
    return groups


def _line_mostly_in_text(line: str, text: str) -> bool:
    ln = _normalize_text(line)
    tn = _normalize_text(text)
    if not ln or not tn:
        return False
    if ln in tn:
        return True
    words = [w for w in ln.split() if len(w) > 2]
    if len(words) < 2:
        return ln in tn
    return sum(1 for w in words if w in tn) / len(words) >= 0.72


def _merge_cluster_text(cluster: list[dict]) -> str:
    """Assemble les lignes d'une bulle (une entrée par bande Y, sans doublons)."""
    lines: list[str] = []
    for band in _group_zones_by_y(cluster):
        best = max((_zone_transcript(z) for z in band), key=lambda s: sum(c.isalpha() for c in s), default="")
        best = best.strip()
        if not best:
            continue
        if lines and _line_mostly_in_text(best, lines[-1]):
            if sum(c.isalpha() for c in best) > sum(c.isalpha() for c in lines[-1]):
                lines[-1] = best
            continue
        if lines and _line_mostly_in_text(lines[-1], best):
            lines[-1] = best
            continue
        nt = _normalize_text(best)
        if lines:
            prev = lines[-1]
            prev_nt = _normalize_text(prev)
            core_prev = re.sub(r"[^a-z0-9]+", " ", prev_nt).strip()
            core_new = re.sub(r"[^a-z0-9]+", " ", nt).strip()
            if nt == prev_nt or (core_prev and core_prev == core_new):
                if "..." not in prev:
                    lines[-1] = prev.rstrip(".") + "... " + best
                continue
        lines.append(best)
    return " ".join(lines)


def _supplement_vlm_with_merged(vlm: str, merged: str) -> str:
    """Complète une transcription VLM tronquée avec les segments OCR absents."""
    v_norm = _normalize_text(vlm)
    extras: list[str] = []
    for chunk in re.split(r"(?<=[!?…])\s+", merged):
        chunk = chunk.strip(" .")
        if len(chunk) < 4:
            continue
        cn = _normalize_text(chunk)
        if not cn or cn in v_norm:
            continue
        words = [w for w in cn.split() if len(w) > 2]
        if words and sum(1 for w in words if w in v_norm) / len(words) >= 0.72:
            continue
        if any(_line_mostly_in_text(chunk, e) for e in extras):
            continue
        extras.append(chunk)
    if not extras:
        return vlm
    return (vlm.rstrip() + " " + " ".join(extras)).strip()


def _finalize_bubble_text(merged: str, vlm: str) -> str:
    """Choisit ou combine OCR fusionné et transcription VLM bulle."""
    merged = merged.strip()
    vlm = (vlm or "").strip()
    if not vlm or vlm == "[unreadable]":
        return merged
    if not merged:
        return vlm
    ma = sum(c.isalpha() for c in merged)
    va = sum(c.isalpha() for c in vlm)
    mw = len(merged.split())
    vw = len(vlm.split())
    vlm_done = vlm.rstrip().endswith(("!", "?", "…", ".")) or vw >= max(8, int(mw * 0.7))

    if va >= ma * 0.88 and vw >= max(mw * 0.82, mw - 2):
        return vlm
    if va >= ma * 0.72 and vlm_done:
        return vlm
    if va < ma * 0.82 or vw < mw * 0.65:
        if vlm_done and va >= ma * 0.68:
            return vlm
        supplemented = _supplement_vlm_with_merged(vlm, merged)
        if sum(c.isalpha() for c in supplemented) > va + 3:
            return supplemented
        if ma > va + 8:
            return merged
    return vlm if va >= ma else merged


def _vlm_transcribe_crop(
    crop: Image.Image,
    *,
    vlm_base_url: str,
    vlm_model: str,
) -> tuple[str, str]:
    vlm_crop = upscale_for_vlm(crop)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        vlm_crop.save(tmp_path)
        return _vlm.transcribe_bubble(tmp_path, base_url=vlm_base_url, model=vlm_model)
    finally:
        tmp_path.unlink(missing_ok=True)


def _convex_hull(points: list[tuple[float, float]]) -> list[list[float]]:
    """Enveloppe convexe (monotone chain)."""
    pts = sorted(set(points))
    if len(pts) <= 2:
        return [[p[0], p[1]] for p in pts]

    def cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    return [[p[0], p[1]] for p in hull]


def _cluster_hull_polygon(cluster: list[dict], bbox: list[int]) -> list[list[float]]:
    pts: list[tuple[float, float]] = []
    for z in cluster:
        poly = z.get("polygon")
        if poly:
            for p in poly:
                pts.append((float(p[0]), float(p[1])))
    if len(pts) < 3:
        x0, y0, x1, y1 = bbox
        return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    return _convex_hull(pts)


def _merge_cluster(cluster: list[dict]) -> dict:
    bbox = cluster[0]["bbox"]
    for z in cluster[1:]:
        bbox = _union_bbox(bbox, z["bbox"])
    text = _merge_cluster_text(cluster)
    if not text:
        best = max(cluster, key=lambda z: sum(c.isalpha() for c in z.get("text", "")))
        text = best.get("text", "")
    return {
        "bbox": bbox,
        "polygon": _cluster_hull_polygon(cluster, bbox),
        "text": text,
        "source": "merged",
        "easyocr_confidence": max(float(z.get("easyocr_confidence", 0)) for z in cluster),
        "merged_lines": len(cluster),
    }


def merge_bubble_clusters(zones: list[dict], img_h: int) -> list[dict]:
    """Regroupe les lignes Surya d'une même bulle en une seule zone."""
    items = [z for z in zones if (z.get("text") or "").strip()]
    if len(items) <= 1:
        return items

    n = len(items)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        parent[find(i)] = find(j)

    for i in range(n):
        for j in range(i + 1, n):
            if _zones_same_bubble(items[i], items[j], img_h=img_h):
                union(i, j)

    clusters: dict[int, list[dict]] = {}
    for i in range(n):
        clusters.setdefault(find(i), []).append(items[i])

    merged = [_merge_cluster(c) for c in clusters.values()]
    merged.sort(key=lambda z: (z["bbox"][1], z["bbox"][0]))
    return merged


def _refine_bubbles_vlm(
    img: Image.Image,
    bubbles: list[dict],
    *,
    vlm_base_url: str,
    vlm_model: str,
    pad: int = 12,
) -> tuple[list[dict], int]:
    """Re-transcrit les bulles multi-lignes sur le crop union (phrase complète)."""
    refined: list[dict] = []
    calls = 0
    for b in bubbles:
        merged_lines = int(b.get("merged_lines", 1))
        old_text = (b.get("text") or "").strip()
        old_alpha = sum(c.isalpha() for c in old_text)
        bbox = b["bbox"]
        needs = merged_lines >= 2 or (
            old_text.endswith(("...", "…"))
            and not old_text.endswith(("!", "?"))
        ) or _ocr_looks_partial(old_text, bbox)
        if not needs:
            refined.append(b)
            continue

        pads = [pad, max(pad * 2, 20)]
        vlm_text = ""
        vlm_raw = ""
        for attempt, p in enumerate(pads):
            x0 = max(0, int(bbox[0]) - p)
            y0 = max(0, int(bbox[1]) - p)
            x1 = min(img.width, int(bbox[2]) + p)
            y1 = min(img.height, int(bbox[3]) + p)
            if x1 <= x0 or y1 <= y0:
                continue
            try:
                vlm_text, vlm_raw = _vlm_transcribe_crop(
                    img.crop((x0, y0, x1, y1)),
                    vlm_base_url=vlm_base_url,
                    vlm_model=vlm_model,
                )
                calls += 1
            except RuntimeError as exc:
                print(f"  bubble VLM erreur : {exc}")
                break
            vlm_text = (vlm_text or "").strip()
            if not vlm_text or vlm_text == "[unreadable]":
                continue
            final = _finalize_bubble_text(old_text, vlm_text)
            if (
                attempt == len(pads) - 1
                or sum(c.isalpha() for c in final) >= old_alpha * 0.82
            ):
                break

        if not vlm_text or vlm_text == "[unreadable]":
            refined.append(b)
            continue

        final_text = _finalize_bubble_text(old_text, vlm_text)
        if sum(c.isalpha() for c in final_text) < 6:
            refined.append(b)
            continue

        out = dict(b)
        out["text"] = final_text
        out["source"] = "vlm_bubble"
        out["vlm_bubble"] = {"raw": vlm_raw, "merged_lines": merged_lines, "merged_ocr": old_text}
        refined.append(out)
    return refined, calls


def _bbox_iou(a: list[int], b: list[int]) -> float:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = _bbox_area(a) + _bbox_area(b) - inter
    return inter / max(union, 1)


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().strip())


def _text_overlaps(a: str, b: str) -> bool:
    na = _normalize_text(a)
    nb = _normalize_text(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if len(na) >= 6 and na in nb:
        return True
    if len(nb) >= 6 and nb in na:
        return True
    wa, wb = set(na.split()), set(nb.split())
    if len(wa) < 2 or len(wb) < 2:
        return False
    common = wa & wb
    return len(common) / min(len(wa), len(wb)) >= 0.6


def _dedupe_repeated_text(text: str) -> str:
    """Écarte « phrase phrase » quand le VLM répète une ligne."""
    t = re.sub(r"\s+", " ", text.strip())
    words = t.split()
    if len(words) >= 4 and len(words) % 2 == 0:
        mid = len(words) // 2
        if _normalize_text(" ".join(words[:mid])) == _normalize_text(" ".join(words[mid:])):
            return " ".join(words[:mid])
    return t


def dedupe_zones(zones: list[dict], *, iou_threshold: float = 0.35) -> list[dict]:
    """Écarte doublons résiduels (même texte / forte superposition)."""
    candidates = [z for z in zones if (z.get("text") or "").strip()]
    candidates.sort(key=lambda z: _bbox_area(z["bbox"]), reverse=True)
    kept: list[dict] = []
    for z in candidates:
        if any(
            _bbox_iou(z["bbox"], k["bbox"]) >= iou_threshold
            or (
                _text_overlaps(z.get("text", ""), k.get("text", ""))
                and (
                    _bbox_iou(z["bbox"], k["bbox"]) >= 0.05
                    or _h_overlap_ratio(z["bbox"], k["bbox"]) >= 0.5
                )
            )
            for k in kept
        ):
            continue
        kept.append(z)
    return kept


def eligible_for_patch(zone: dict) -> bool:
    """Exclut fragments VLM / bruit Surya (ex. panneau « L IS UP »)."""
    text = (zone.get("text") or "").strip()
    if not text or text == "[unreadable]":
        return False
    letters = sum(c.isalpha() for c in text)
    if letters < 6:
        return False
    easy_conf = float(zone.get("easyocr_confidence", 0))
    source = zone.get("source", "")
    words = text.split()
    if easy_conf < 0.15 and source == "vlm" and letters < 14:
        return False
    if easy_conf < 0.2 and len(words) <= 3 and letters < 12:
        return False
    return True


def _bright_ratio(img: Image.Image, bbox: list[int]) -> float:
    x0, y0, x1, y1 = (max(0, int(v)) for v in bbox)
    x1 = min(img.width, x1)
    y1 = min(img.height, y1)
    if x1 <= x0 or y1 <= y0:
        return 0.0
    pixels = list(img.crop((x0, y0, x1, y1)).getdata())
    if not pixels:
        return 0.0
    bright = sum(1 for r, g, b in pixels if r > 195 and g > 195 and b > 195)
    return bright / len(pixels)


def filter_patch_zones(img: Image.Image, zones: list[dict]) -> list[dict]:
    """Écarte les zones sombres (panneaux, décors) sans corroboration OCR."""
    kept: list[dict] = []
    for z in zones:
        if not eligible_for_patch(z):
            continue
        bright = _bright_ratio(img, z["bbox"])
        easy_conf = float(z.get("easyocr_confidence", 0))
        letters = sum(c.isalpha() for c in z.get("text", ""))
        if bright < 0.18 and easy_conf < 0.3 and letters < 20:
            continue
        kept.append(z)
    return kept


def load_text_json(path: Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, list):
        return {"version": 0, "zones": data, "size": [0, 0]}
    return data


def zones_for_patch(report: dict[str, Any], img: Image.Image | None = None) -> list[dict]:
    if report.get("bubbles"):
        candidates = report["bubbles"]
    else:
        zones = report.get("zones") or report.get("blocks") or []
        size = report.get("size") or [0, 0]
        img_h = img.height if img is not None else int(size[1] or 1000)
        normalized: list[dict] = []
        for z in zones:
            text = z.get("text")
            easy_conf = 0.0
            if text is None and isinstance(z.get("easyocr"), dict):
                text = z["easyocr"].get("text", "")
            if isinstance(z.get("easyocr"), dict):
                easy_conf = float(z["easyocr"].get("confidence", 0))
            normalized.append({
                "bbox": z["bbox"],
                "polygon": z.get("polygon"),
                "text": (text or "").strip(),
                "source": z.get("source", ""),
                "easyocr_confidence": easy_conf,
                "vlm": z.get("vlm"),
            })
        candidates = merge_bubble_clusters(normalized, img_h)
    deduped = dedupe_zones(candidates)
    for z in deduped:
        if z.get("text"):
            z["text"] = _dedupe_repeated_text(z["text"])
    if img is not None:
        from bubble_analysis import enrich_zone_appearance
        size = report.get("size") or [img.width, img.height]
        from_size = (int(size[0]) or img.width, int(size[1]) or img.height)
        deduped = [
            enrich_zone_appearance(img, z, from_size) if not z.get("appearance") else z
            for z in deduped
        ]
        return filter_patch_zones(img, deduped)
    return [z for z in deduped if eligible_for_patch(z)]


def resolve_text_json(
    source: Path,
    text_json: Path | None = None,
    text_dir: Path | None = None,
) -> Path | None:
    if text_json and Path(text_json).is_file():
        return Path(text_json)
    if text_dir:
        candidate = Path(text_dir) / f"{source.stem}_text.json"
        if candidate.is_file():
            return candidate
    sibling = source.parent / f"{source.stem}_text.json"
    if sibling.is_file():
        return sibling
    return None


def main() -> None:
    p = argparse.ArgumentParser(description="TRACE-C texte : Surya + EasyOCR + VLM")
    sub = p.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--out", default=None, help="Dossier sortie JSON")
    common.add_argument("--save-crops", action="store_true", help="Conserver les crops PNG")
    common.add_argument("--no-preview", action="store_true", help="Ne pas écrire text_zones.png")
    common.add_argument("--no-vlm", action="store_true", help="EasyOCR seul")
    common.add_argument("--vlm-threshold", type=float, default=DEFAULT_VLM_THRESHOLD)
    common.add_argument("--vlm-base-url", default=DEFAULT_VLM_BASE)
    common.add_argument("--vlm-model", default=DEFAULT_VLM_MODEL)
    common.add_argument("--min-zone-area", type=float, default=DEFAULT_MIN_ZONE_AREA)

    pe = sub.add_parser("extract", parents=[common], help="Une planche")
    pe.add_argument("input", help="Image planche")

    pb = sub.add_parser("batch", parents=[common], help="Dossier de planches")
    pb.add_argument("input", help="Dossier images")
    pb.add_argument("--pattern", default="*")

    args = p.parse_args()
    opts = {
        "out_dir": Path(args.out) if args.out else None,
        "save_crops": args.save_crops,
        "save_preview": not args.no_preview,
        "use_vlm": not args.no_vlm,
        "vlm_threshold": args.vlm_threshold,
        "vlm_base_url": args.vlm_base_url,
        "vlm_model": args.vlm_model,
        "min_zone_area": args.min_zone_area,
    }

    if args.cmd == "extract":
        extract_plate(Path(args.input), **opts)
    elif args.cmd == "batch":
        batch_extract(Path(args.input), pattern=args.pattern, **opts)


if __name__ == "__main__":
    main()
