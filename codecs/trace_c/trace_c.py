"""
trace_c.py — TRACE-C : planches BD / manga / comics
====================================================

Pipeline image TRACE-I (MS-ILLM), lettrage à part (défaut, lettering.py) :
  le texte est repéré dans sa forme graphique (DBNet local), rangé sans perte sur un calque,
  gommé de la planche avant TRACE-I, puis recollé au décodage. Pas d'OCR, pas de réécriture.
Ancienne option tipex : efface les zones texte (JSON trace_c_text) avant TRACE-I, réécrit le texte OCR.

Paliers master BD (--tier) :
    full    : 1920×1080 / 1080×1920
    half    : 960×540  / 540×960
    quarter : 480×270  / 270×480  (très agressif)

Les planches utilisent --legacy-proxy (ratio fixe, sans plancher effective_proxy_ratio).

CLI :
    py trace_c.py encode  <planche.jpg>  [--out dir] [--mode balanced] [--tier full]
    py trace_c.py encode  <planche.jpg>  --text-dir test/BD/text_extract
    py trace_c.py decode  <planche.cpnak> [--out dir]  # + fichier *_overlay.jpg
    py trace_c_text.py extract <planche.jpg>  # OCR pleine résolution (avant clamp)
    py trace_c.py batch   <dossier>      [--out dir] [--workers 2]
    py trace_c.py rip     <album.pdf>    [--out dir] [--dpi 150]
    py trace_c.py encode-album <rip_dir|pdf> [--out dir] [--pack album.cpnak] [--workers 2]
    py trace_c.py decode-album <album.cpnak|album_dir> [--out dir] [--pdf album.pdf]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import lzma
import os
import shutil
import struct
import subprocess
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from pnakotus.paths import WORK as _WORK, codec_script, python_exe  # noqa: E402
from pnakotus.safe_paths import safe_join as _safe_join  # noqa: E402

TRACE_I_PY = codec_script("trace_i", "trace_i.py")
TRACE_I_VENV = Path(python_exe())

WORK = _WORK / "trace_c"
OUTPUT = _WORK / "trace_c_out"
WORK.mkdir(parents=True, exist_ok=True)
OUTPUT.mkdir(parents=True, exist_ok=True)

INPUT_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}
PDF_EXT = {".pdf"}
DEFAULT_MODE = "high_fidelity"
DEFAULT_TIER = "full"
DEFAULT_RIP_DPI = 150
DEFAULT_WORKERS = max(1, min(4, (os.cpu_count() or 2) // 2))
RIP_JPEG_QUALITY = 92
RESTORE_JPEG_QUALITY = 95
MANIFEST_NAME = "album_manifest.json"
ALBUM_NOTICES_DIR = "notices"

# Paliers master (paysage, portrait)
COMIC_TIERS: dict[str, dict[str, tuple[int, int]]] = {
    "full":    {"landscape": (1920, 1080), "portrait": (1080, 1920)},
    "half":    {"landscape": (960, 540),   "portrait": (540, 960)},
    "quarter": {"landscape": (480, 270),   "portrait": (270, 480)},
}

CPNAK_MAGIC = b"CPNK"
CPNAK_VERSION = 4
TAG_META = b"META"
TAG_PAGE = b"PAGE"
TAG_TEXT = b"TEXT"
TAG_MASK = b"MASK"
TAG_LETR = b"LETR"          # calque lettrage sans perte (WebP RGBA), voir lettering.py


def _lettering():
    spec = importlib.util.spec_from_file_location("trace_c_lettering", Path(__file__).with_name("lettering.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_TI = None


def _ti():
    """TRACE-I chargé dans le processus (le modèle reste en mémoire d'une page à l'autre)."""
    global _TI
    if _TI is None:
        spec = importlib.util.spec_from_file_location("trace_i_c", TRACE_I_PY)
        _TI = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(TRACE_I_PY.parent))
        spec.loader.exec_module(_TI)
    return _TI
TIPEX_PAD = 0
DEFAULT_TIPEX_MODE = "mit"


def _load_pierce_compose():
    path = Path(__file__).resolve().parent / "pierce_compose.py"
    spec = importlib.util.spec_from_file_location("pierce_compose", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"pierce_compose introuvable : {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_pierce_compose_mod = None


def _pierce_compose():
    global _pierce_compose_mod
    if _pierce_compose_mod is None:
        _pierce_compose_mod = _load_pierce_compose()
    return _pierce_compose_mod


def _load_text_overlay():
    path = Path(__file__).resolve().parent / "text_overlay.py"
    spec = importlib.util.spec_from_file_location("text_overlay", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"text_overlay introuvable : {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_tipex_dots():
    path = Path(__file__).resolve().parent / "tipex_dots.py"
    spec = importlib.util.spec_from_file_location("tipex_dots", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"tipex_dots introuvable : {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_tipex_dots_mod = None
_mit_inpaint_mod = None


def _tipex_dots():
    global _tipex_dots_mod
    if _tipex_dots_mod is None:
        _tipex_dots_mod = _load_tipex_dots()
    return _tipex_dots_mod


def _load_sam2_tipex():
    path = Path(__file__).resolve().parent / "sam2_tipex.py"
    spec = importlib.util.spec_from_file_location("sam2_tipex", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"sam2_tipex introuvable : {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_sam2_tipex_mod = None


def _sam2_tipex():
    global _sam2_tipex_mod
    if _sam2_tipex_mod is None:
        _sam2_tipex_mod = _load_sam2_tipex()
    return _sam2_tipex_mod


def _load_mit_inpaint():
    path = Path(__file__).resolve().parent / "mit_inpaint.py"
    spec = importlib.util.spec_from_file_location("mit_inpaint", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"mit_inpaint introuvable : {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mit_inpaint():
    global _mit_inpaint_mod
    if _mit_inpaint_mod is None:
        _mit_inpaint_mod = _load_mit_inpaint()
    return _mit_inpaint_mod


def _load_text_module():
    path = Path(__file__).resolve().parent / "trace_c_text.py"
    spec = importlib.util.spec_from_file_location("trace_c_text", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"trace_c_text introuvable : {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_text_mod: Any | None = None


def _text():
    global _text_mod
    if _text_mod is None:
        _text_mod = _load_text_module()
    return _text_mod


def run(cmd: list, timeout: int | None = None) -> None:
    cmd = list(cmd)
    if cmd and cmd[0] in ("py", "python", "pythonw"):
        cmd[0] = str(python_exe())
    print("RUN:", *cmd, flush=True)
    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            s = line.rstrip()
            if s:
                print(s, flush=True)
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise
    if code != 0:
        raise subprocess.CalledProcessError(code, cmd)


def _xz(data: bytes) -> bytes:
    return lzma.compress(data, preset=6)


def _uxz(data: bytes) -> bytes:
    return lzma.decompress(data)


def _section(tag: bytes, payload: bytes) -> bytes:
    return tag + struct.pack("<I", len(payload)) + payload


def tier_box(width: int, height: int, tier: str) -> tuple[int, int]:
    if tier not in COMIC_TIERS:
        raise ValueError(f"Tier inconnu : {tier} ({list(COMIC_TIERS)})")
    orient = "portrait" if height > width else "landscape"
    return COMIC_TIERS[tier][orient]


def fit_within_box(img: Image.Image, box: tuple[int, int]) -> Image.Image:
    w, h = img.size
    max_w, max_h = box
    scale = min(max_w / w, max_h / h, 1.0)
    if scale >= 1.0:
        return img.copy()
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)


def prepare_master(
    source: Path,
    work: Path,
    tier: str,
    *,
    patch_zones: list[dict] | None = None,
    patch_size: tuple[int, int] | None = None,
    tipex_mode: str = DEFAULT_TIPEX_MODE,
) -> tuple[Path, tuple[int, int], tuple[int, int]]:
    """Prépare le master tier-clampé pour TRACE-I. Retourne (path, orig_size, master_size)."""
    work.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as _im:
        img = ImageOps.exif_transpose(_im).convert("RGB")   # photos de téléphone remises droites
    orig = img.size
    if patch_zones:
        ref = patch_size if patch_size and patch_size[0] else orig
        if tipex_mode == "block":
            img = apply_tipex(img, patch_zones, ref)
        else:
            img = _tipex_dots().apply_dot_tipex(img, patch_zones, ref, pad=TIPEX_PAD)
        tipex_path = work / "master_tipex.png"
        img.save(tipex_path, "PNG", optimize=True)
    box = tier_box(orig[0], orig[1], tier)
    master = fit_within_box(img, box)
    master_path = work / "master.png"
    master.save(master_path, "PNG", optimize=True)
    return master_path, orig, master.size


def _scale_bbox(
    bbox: list[int],
    from_size: tuple[int, int],
    to_size: tuple[int, int],
    *,
    pad: int = TIPEX_PAD,
) -> tuple[int, int, int, int]:
    ow, oh = from_size
    tw, th = to_size
    sx = tw / max(ow, 1)
    sy = th / max(oh, 1)
    x0 = max(0, int(bbox[0] * sx) - pad)
    y0 = max(0, int(bbox[1] * sy) - pad)
    x1 = min(tw, int(bbox[2] * sx) + pad)
    y1 = min(th, int(bbox[3] * sy) + pad)
    return x0, y0, x1, y1


def _scale_polygon(
    polygon: list,
    from_size: tuple[int, int],
    to_size: tuple[int, int],
) -> list[tuple[int, int]]:
    ow, oh = from_size
    tw, th = to_size
    sx = tw / max(ow, 1)
    sy = th / max(oh, 1)
    return [(int(p[0] * sx), int(p[1] * sy)) for p in polygon]


def apply_tipex(
    img: Image.Image,
    zones: list[dict],
    from_size: tuple[int, int],
    *,
    pad: int = TIPEX_PAD,
) -> Image.Image:
    """Efface les zones texte (blanc) avant compression TRACE-I."""
    out = img.copy()
    draw = ImageDraw.Draw(out)
    w, h = out.size
    for zone in zones:
        poly = zone.get("polygon")
        if poly and len(poly) >= 3:
            points = _scale_polygon(poly, from_size, (w, h))
            draw.polygon(points, fill=(255, 255, 255))
            continue
        bbox = zone.get("bbox")
        if not bbox:
            continue
        x0, y0, x1, y1 = _scale_bbox(bbox, from_size, (w, h), pad=pad)
        if x1 <= x0 or y1 <= y0:
            continue
        draw.rectangle([x0, y0, x1, y1], fill=(255, 255, 255))
    return out


def is_album_cpnak(path: Path) -> bool:
    """True si .cpnak album (ZIP) ; False si planche binaire CPNK ou autre."""
    try:
        with open(path, "rb") as f:
            sig = f.read(4)
    except OSError:
        return False
    if sig == CPNAK_MAGIC:
        return False
    return sig[:2] == b"PK"


def pack_album_cpnak(album_dir: Path, dest: Path) -> Path:
    """Archive manifeste + notices/*.cpnak dans un seul .cpnak (ZIP)."""
    album_dir = Path(album_dir)
    manifest = album_dir / MANIFEST_NAME
    notices_dir = album_dir / ALBUM_NOTICES_DIR
    if not manifest.is_file():
        raise FileNotFoundError(f"Manifeste album introuvable : {manifest}")
    if not notices_dir.is_dir():
        raise FileNotFoundError(f"Dossier notices introuvable : {notices_dir}")
    notices = sorted(notices_dir.glob("*.cpnak"))
    if not notices:
        raise FileNotFoundError(f"Aucune notice .cpnak dans {notices_dir}")

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(manifest, MANIFEST_NAME)
        for notice in notices:
            zf.write(notice, f"{ALBUM_NOTICES_DIR}/{notice.name}")
    return dest


def unpack_album_cpnak(cpnak_path: Path, dest_dir: Path) -> Path:
    """Extrait un .cpnak album ZIP ; retourne le dossier contenant le manifeste."""
    cpnak_path = Path(cpnak_path)
    dest_dir = Path(dest_dir)
    shutil.rmtree(dest_dir, ignore_errors=True)
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(cpnak_path) as zf:
        zf.extractall(dest_dir)
    manifest = dest_dir / MANIFEST_NAME
    if not manifest.is_file():
        raise ValueError(f"Archive invalide (pas de {MANIFEST_NAME}) : {cpnak_path}")
    return dest_dir


def cpnak_write(
    path: Path,
    meta: dict,
    page_pnak: bytes,
    text_payload: bytes | None = None,
    mask_payload: bytes | None = None,
    letter_payload: bytes | None = None,
) -> None:
    with open(path, "wb") as f:
        f.write(CPNAK_MAGIC)
        f.write(struct.pack("<BBH", CPNAK_VERSION, 0, 1))
        f.write(_section(TAG_META, _xz(json.dumps(meta, ensure_ascii=False).encode("utf-8"))))
        f.write(_section(TAG_PAGE, page_pnak))
        if mask_payload:
            f.write(_section(TAG_MASK, mask_payload))
        if text_payload:
            f.write(_section(TAG_TEXT, text_payload))
        if letter_payload:
            f.write(_section(TAG_LETR, letter_payload))


def cpnak_read(path: Path) -> dict[str, Any]:
    with open(path, "rb") as f:
        if f.read(4) != CPNAK_MAGIC:
            raise ValueError(f"Pas un .cpnak : {path}")
        version, _flags, _pages = struct.unpack("<BBH", f.read(4))
        out: dict[str, Any] = {
            "version": version, "meta": {}, "page_pnak": b"", "text": None, "mask_png": None,
            "letter": None,
        }
        while True:
            tag = f.read(4)
            if len(tag) < 4:
                break
            size = struct.unpack("<I", f.read(4))[0]
            data = f.read(size)
            if tag == TAG_META:
                out["meta"] = json.loads(_uxz(data).decode("utf-8"))
            elif tag == TAG_PAGE:
                out["page_pnak"] = data
            elif tag == TAG_TEXT:
                out["text"] = json.loads(_uxz(data).decode("utf-8"))
            elif tag == TAG_MASK:
                out["mask_png"] = _uxz(data)
            elif tag == TAG_LETR:
                out["letter"] = data
    return out


def _tracei_encode(
    img_path: Path,
    work: Path,
    mode: str,
    notice_stem: str,
    *,
    legacy_proxy: bool = True,
) -> bytes:
    # planches : pleine taille (le master est déjà au palier) et sans lissage (il efface le trait)
    ti = _ti()
    out_dir = work / "page_pnak"
    out_dir.mkdir(parents=True, exist_ok=True)
    pnak = ti.encode(Path(img_path), out_dir, mode, notice_stem=notice_stem, lissage=False, pleine_taille=True)
    return Path(pnak).read_bytes()


def _tracei_decode(pnak_bytes: bytes, work: Path, stem: str) -> Path:
    ti = _ti()
    out_dir = work / "decoded"
    out_dir.mkdir(parents=True, exist_ok=True)
    pnak = work / f"{stem}.pnak"
    pnak.write_bytes(pnak_bytes)
    page = out_dir / f"{stem}_restored.png"
    ti.decode_full(ti.load_pnak(pnak)).save(page, "PNG")
    return page


def _restore_ext(source_format: str) -> str:
    ext = source_format.lower()
    if ext in (".jpg", ".jpeg"):
        return ".jpg"
    if ext in INPUT_EXT:
        return ext if ext.startswith(".") else f".{ext}"
    return ".png"


def _finalize_restored(
    page_png: Path,
    out_path: Path,
    target_size: tuple[int, int],
) -> None:
    img = Image.open(page_png).convert("RGB")
    if img.size != target_size:
        img = img.resize(target_size, Image.LANCZOS)
    ext = out_path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        img.save(out_path, "JPEG", quality=RESTORE_JPEG_QUALITY, optimize=True)
    else:
        img.save(out_path, "PNG", optimize=True)


def encode(
    source: Path,
    *,
    out_dir: Path | None = None,
    notice_stem: str | None = None,
    img_mode: str = DEFAULT_MODE,
    tier: str = DEFAULT_TIER,
    legacy_proxy: bool = True,
    text_json: Path | None = None,
    text_dir: Path | None = None,
    tipex: bool = True,
    tipex_mode: str = DEFAULT_TIPEX_MODE,
    lettrage: bool = True,
) -> Path:
    source = Path(source)
    ext = source.suffix.lower()
    if ext not in INPUT_EXT:
        raise ValueError(f"TRACE-C attend une image ({INPUT_EXT}), pas {ext}")

    stem = notice_stem or source.stem
    work = WORK / f"enc_{stem}_{img_mode}_{tier}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    encode_source: Path = source
    patch_zones: list[dict] | None = None
    patch_size: tuple[int, int] | None = None
    text_path: Path | None = None
    text_payload: bytes | None = None
    mask_payload: bytes | None = None
    letter_payload: bytes | None = None
    letter_share = 0.0
    tipex_baked = False

    with ImageOps.exif_transpose(Image.open(source)).convert("RGB") as src_img:
        orig_size = src_img.size
        if tipex:
            text_path = _text().resolve_text_json(source, text_json, text_dir)
            if text_path:
                report = _text().load_text_json(text_path)
                patch_zones = _text().zones_for_patch(report, src_img)
                size = report.get("size") or [0, 0]
                patch_size = (int(size[0]), int(size[1])) or orig_size
                text_payload = _xz(json.dumps({
                    "version": report.get("version", 1),
                    "source_json": text_path.name,
                    "zones_patched": len(patch_zones),
                    "zones": patch_zones,
                }, ensure_ascii=False).encode("utf-8"))
                if tipex_mode == "mit":
                    mit = _mit_inpaint()
                    if not mit.available():
                        raise RuntimeError(
                            "Serveur manga-image-translator indisponible. "
                            "Lancer MIT sur http://127.0.0.1:5003 (voir codecs/trace_c/mit_inpaint.py)."
                        )
                    sam2 = _sam2_tipex()

                    def _lama_residual(page: Image.Image, mask_layer: np.ndarray) -> Image.Image:
                        if not mask_layer.any():
                            return page
                        return mit.inpaint_masked(
                            page, mask_layer, debug_dir=work,
                        )

                    cleaned = sam2.clean_page(
                        src_img,
                        patch_zones,
                        orig_size,
                        lama_callback=_lama_residual,
                        debug_dir=work,
                    )
                    clean_path = work / "source_mit_clean.png"
                    cleaned.save(clean_path, "PNG", optimize=True)
                    encode_source = clean_path
                    tipex_baked = True
                elif tipex_mode != "pierce":
                    mask_raw = _tipex_dots().encode_mask_payload(
                        src_img, patch_zones, orig_size,
                    )
                    mask_payload = _xz(mask_raw)

        if patch_zones is None and lettrage:
            lt = _lettering()
            if lt.available():
                letter_payload, art, letter_share = lt.build(src_img)
                if letter_payload:
                    art_path = work / "art.png"
                    art.save(art_path, "PNG")
                    encode_source = art_path
            else:
                print("  WARN     : détecteur de texte absent (manga-image-translator) — lettrage non protégé")

    # v4 dots : page TRACE-I brute + masque bulle séparé
    # v4 mit  : page MIT inpaintée avant TRACE-I + JSON texte (pas de masque)
    master_path, _, master_size = prepare_master(
        encode_source, work, tier,
        patch_zones=None,
        patch_size=patch_size,
        tipex_mode=tipex_mode,
    )
    orig_size_bytes = source.stat().st_size

    print(
        f"\n[TRACE-C] Encodage {source.name} orig={orig_size[0]}x{orig_size[1]} "
        f"master={master_size[0]}x{master_size[1]} tier={tier} mode={img_mode}"
    )
    if patch_zones is not None:
        if tipex_mode == "mit":
            print(
                f"  Tipex    : SAM2 aplats + LaMa encre résiduelle — "
                f"{text_path.name} — {len(patch_zones)} bulle(s)"
            )
        elif tipex_mode == "pierce":
            print(
                f"  Tipex    : perce au decode — "
                f"{text_path.name} — {len(patch_zones)} bulle(s)"
            )
        else:
            print(f"  Tipex    : masque bulle séparé — {text_path.name} — {len(patch_zones)} bulle(s)")
    elif letter_payload:
        print(f"  Lettrage : {letter_share * 100:.1f} % de la page, gardé sans perte ({len(letter_payload)} B)")
    elif tipex and not lettrage:
        print(
            "  WARN     : pas de JSON texte — notice TRACE-I seule "
            "(pas de SAM2/LaMa/Gemma, pas d'overlay au decode)",
            flush=True,
        )
    page_pnak = _tracei_encode(master_path, work, img_mode, stem, legacy_proxy=legacy_proxy)
    print(f"  -> page .pnak interne : {len(page_pnak)} B")
    if mask_payload:
        print(f"  -> masque tipex      : {len(mask_payload)} B")

    meta = {
        "codec": "TRACE-C-v4",
        "source_name": source.name,
        "source_format": ext,
        "width": orig_size[0],
        "height": orig_size[1],
        "master_width": master_size[0],
        "master_height": master_size[1],
        "tier": tier,
        "img_mode": img_mode,
        "legacy_proxy": legacy_proxy,
        "layers": bool(mask_payload or tipex_baked),
        "tipex": bool(patch_zones),
        "tipex_mode": tipex_mode if patch_zones else None,
        "tipex_baked": tipex_baked,
        "text_zones_patched": len(patch_zones) if patch_zones else 0,
        "text_json": text_path.name if text_path else None,
        "lettering": bool(letter_payload),
    }

    notice = OUTPUT / f"{stem}.cpnak"
    cpnak_write(notice, meta, page_pnak, text_payload=text_payload, mask_payload=mask_payload,
                letter_payload=letter_payload)

    if out_dir:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        dest = out_dir / notice.name
        shutil.copy2(notice, dest)
        notice = dest

    ratio = notice.stat().st_size / orig_size_bytes * 100
    print(f"Notice {notice.name} — {notice.stat().st_size} B ({ratio:.1f}% source)")
    return notice


def decode(
    cpnak_path: Path,
    *,
    out_dir: Path | None = None,
    overlay_text: bool = True,
    layered: bool = False,
) -> Path:
    cpnak_path = Path(cpnak_path)
    data = cpnak_read(cpnak_path)
    meta = data["meta"]
    stem = cpnak_path.stem
    text_data = data.get("text")
    zones = (text_data or {}).get("zones") if isinstance(text_data, dict) else None
    zone_n = len(zones) if zones else int(meta.get("text_zones_patched") or 0)
    print(
        f"  Contenu  : zones={zone_n} tipex={meta.get('tipex')} "
        f"mode={meta.get('tipex_mode')} baked={meta.get('tipex_baked')} "
        f"mask={'oui' if data.get('mask_png') else 'non'}",
        flush=True,
    )
    if not zones and not data.get("letter"):
        print(
            "  WARN     : notice sans texte embarqué — decode = image TRACE-I seulement",
            flush=True,
        )

    work = WORK / f"dec_{stem}"
    work.mkdir(parents=True, exist_ok=True)
    out_parent = Path(out_dir) if out_dir else OUTPUT
    out_parent.mkdir(parents=True, exist_ok=True)

    print(f"\n[TRACE-C] Decode {cpnak_path.name} — TRACE-I", flush=True)
    print("[TRACE-C] Étape 1/3 : décodage TRACE-I (MS-ILLM)…", flush=True)
    page_png = _tracei_decode(data["page_pnak"], work, stem)
    print(f"  -> {page_png.name} ({page_png.stat().st_size} B)", flush=True)

    target = (meta.get("width"), meta.get("height"))
    out_ext = _restore_ext(meta.get("source_format", ".png"))
    page_path = work / f"{stem}_page{out_ext}"
    print("[TRACE-C] Étape 2/3 : calage page master (backend)…", flush=True)
    _finalize_restored(page_png, page_path, target)
    if data.get("letter"):
        print("[TRACE-C] Lettrage : calque sans perte reposé sur le dessin", flush=True)
        with Image.open(page_png) as art:
            page = _lettering().apply(art, data["letter"])
        if page.size != tuple(target):
            page = page.resize(tuple(target), Image.LANCZOS)
        if out_ext in (".jpg", ".jpeg"):
            page.save(page_path, "JPEG", quality=RESTORE_JPEG_QUALITY, optimize=True)
        else:
            page.save(page_path, "PNG", optimize=True)

    orig_size = (meta.get("width"), meta.get("height"))

    if layered:
        layers_dir = out_parent / f"{stem}_layers"
        layers_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(page_path, layers_dir / f"{stem}_page{out_ext}")
        if data.get("mask_png"):
            mask_path = layers_dir / f"{stem}_tipex_mask.png"
            mask_path.write_bytes(data["mask_png"])
            print(f"Calques   : {mask_path.name}")
        if text_data:
            text_path = layers_dir / f"{stem}_text.json"
            text_path.write_text(json.dumps(text_data, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Calques   : {text_path.name}")

    overlay_path = out_parent / f"{stem}_overlay{out_ext}"
    if overlay_text and zones:
        print(
            f"[TRACE-C] Étape 3/3 : overlay ({len(zones)} bulle(s), tipex={meta.get('tipex_mode', DEFAULT_TIPEX_MODE)})…",
            flush=True,
        )
        overlay_mod = _load_text_overlay()
        tipex_mode = meta.get("tipex_mode", DEFAULT_TIPEX_MODE)
        tipex_baked = bool(
            meta.get("tipex_baked") or meta.get("glyphs_baked"),
        )
        stored_mask = None
        if data.get("mask_png"):
            stored_mask = _tipex_dots().mask_from_bytes(data["mask_png"])
        with Image.open(page_path).convert("RGB") as base:
            if tipex_mode == "pierce":
                cleaned = _pierce_compose().compose_page(base, zones, orig_size)
            elif tipex_baked:
                print("  Tipex    : déjà intégré à l'encode (skip)", flush=True)
                cleaned = base
            else:
                print("  Tipex    : vérification / nettoyage bulles…", flush=True)
                cleaned = _tipex_dots().verify_bubbles_clean(
                    base, zones, orig_size, stored_mask=stored_mask,
                )
            if layered:
                tipex_path = (out_parent / f"{stem}_layers" / f"{stem}_tipex{out_ext}")
                if out_ext in (".jpg", ".jpeg"):
                    cleaned.save(tipex_path, "JPEG", quality=RESTORE_JPEG_QUALITY, optimize=True)
                else:
                    cleaned.save(tipex_path, "PNG", optimize=True)
                print(f"Calques   : {tipex_path.name}")
            rendered = overlay_mod.overlay_bubble_text(cleaned, zones)
            if out_ext in (".jpg", ".jpeg"):
                rendered.save(overlay_path, "JPEG", quality=RESTORE_JPEG_QUALITY, optimize=True)
            else:
                rendered.save(overlay_path, "PNG", optimize=True)
        print(f"Fusion    : {overlay_path} ({len(zones)} bulle(s))")
        return overlay_path

    # Pas d'overlay : sortie utilisateur = page restaurée (sinon reste dans work/)
    user_page = out_parent / f"{stem}_restored{out_ext}"
    shutil.copy2(page_path, user_page)
    print(f"Restauré  : {user_page} ({target[0]}x{target[1]})")
    return user_page


# ── Tâches parallèles (picklables) ───────────────────────────

def _encode_page_task(spec: dict) -> dict:
    notice = encode(
        Path(spec["page_path"]),
        out_dir=Path(spec["notices_dir"]),
        notice_stem=spec["stem"],
        img_mode=spec["img_mode"],
        tier=spec["tier"],
        legacy_proxy=spec.get("legacy_proxy", True),
        text_json=Path(spec["text_json"]) if spec.get("text_json") else None,
        text_dir=Path(spec["text_dir"]) if spec.get("text_dir") else None,
        tipex=spec.get("tipex", True),
        tipex_mode=spec.get("tipex_mode", DEFAULT_TIPEX_MODE),
    )
    with Image.open(spec["page_path"]) as img:
        w, h = img.size
    return {
        "index": spec["index"],
        "source_name": Path(spec["page_path"]).name,
        "notice_name": notice.name,
        "width": w,
        "height": h,
        "source_bytes": Path(spec["page_path"]).stat().st_size,
        "notice_bytes": notice.stat().st_size,
    }


def _decode_page_task(spec: dict) -> dict:
    restored = decode(
        Path(spec["notice_path"]),
        out_dir=Path(spec["pages_out"]),
        overlay_text=spec.get("overlay_text", True),
        layered=spec.get("layered", False),
    )
    return {"index": spec["index"], "path": str(restored)}


def batch_encode(
    input_dir: Path,
    *,
    out_dir: Path | None = None,
    img_mode: str = DEFAULT_MODE,
    tier: str = DEFAULT_TIER,
    workers: int = 1,
    text_dir: Path | None = None,
    tipex: bool = True,
    tipex_mode: str = DEFAULT_TIPEX_MODE,
) -> None:
    input_dir = Path(input_dir)
    files = sorted(
        f for f in input_dir.iterdir()
        if f.is_file() and f.suffix.lower() in INPUT_EXT
    )
    print(f"Batch TRACE-C : {len(files)} planche(s), mode={img_mode}, tier={tier}, workers={workers}")
    if workers <= 1:
        for i, fpath in enumerate(files, 1):
            print(f"\n--- [{i}/{len(files)}] {fpath.name} ---")
            encode(
                fpath, out_dir=out_dir, img_mode=img_mode, tier=tier,
                text_dir=text_dir, tipex=tipex, tipex_mode=tipex_mode,
            )
        return

    specs = [
        {
            "index": i,
            "page_path": str(fpath),
            "notices_dir": str(out_dir or OUTPUT),
            "stem": fpath.stem,
            "img_mode": img_mode,
            "tier": tier,
            "text_dir": str(text_dir) if text_dir else None,
            "tipex": tipex,
            "tipex_mode": tipex_mode,
        }
        for i, fpath in enumerate(files, 1)
    ]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_encode_page_task, s): s["index"] for s in specs}
        done = 0
        for fut in as_completed(futures):
            done += 1
            entry = fut.result()
            print(f"  [{done}/{len(files)}] {entry['notice_name']} — {entry['notice_bytes']} B")


def rip_pdf(pdf_path: Path, *, out_dir: Path, dpi: int = DEFAULT_RIP_DPI) -> list[Path]:
    import fitz

    pdf_path = Path(pdf_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(str(pdf_path))
    matrix = fitz.Matrix(dpi / 72, dpi / 72)
    paths: list[Path] = []
    print(f"\n[TRACE-C] Rip {pdf_path.name} — {doc.page_count} page(s) @ {dpi} DPI")
    for i, page in enumerate(doc):
        pix = page.get_pixmap(matrix=matrix, colorspace=fitz.csRGB)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        dest = out_dir / f"page_{i + 1:04d}.jpg"
        img.save(dest, "JPEG", quality=RIP_JPEG_QUALITY, optimize=True)
        paths.append(dest)
        if (i + 1) % 20 == 0 or i + 1 == doc.page_count:
            print(f"  [{i + 1}/{doc.page_count}] {dest.name} {img.size[0]}x{img.size[1]}")
    doc.close()
    total = sum(p.stat().st_size for p in paths)
    print(f"  -> {len(paths)} JPEG, {total / (1024 * 1024):.1f} MB total")
    return paths


def _prepare_album_text(
    page_files: list[Path],
    album_dir: Path,
    *,
    user_text_dir: Path | None,
    tipex: bool,
    use_vlm: bool = True,
    vlm_base_url: str | None = None,
    vlm_model: str | None = None,
    vlm_threshold: float | None = None,
) -> Path | None:
    """OCR/VLM page par page avant encode album (séquentiel — partage llama-server)."""
    if not tipex or not page_files:
        return None

    text_mod = _text()
    threshold = (
        vlm_threshold
        if vlm_threshold is not None
        else getattr(text_mod, "DEFAULT_VLM_THRESHOLD", 0.55)
    )
    album_text = Path(album_dir) / "text_extract"
    album_text.mkdir(parents=True, exist_ok=True)

    to_extract: list[Path] = []
    for page in page_files:
        target = album_text / f"{page.stem}_text.json"
        if user_text_dir:
            user_json = Path(user_text_dir) / f"{page.stem}_text.json"
            if user_json.is_file():
                if not target.is_file() or user_json.stat().st_mtime >= target.stat().st_mtime:
                    shutil.copy2(user_json, target)
                continue
        if not target.is_file():
            to_extract.append(page)

    if not to_extract:
        print(f"[TRACE-C] Texte album : {len(page_files)} page(s) prêtes")
        return album_text

    print(
        f"\n[TRACE-C] Texte album : extraction OCR/VLM sur "
        f"{len(to_extract)}/{len(page_files)} page(s)…"
    )
    page_index = {p: i for i, p in enumerate(page_files, 1)}
    for page in to_extract:
        print(f"\n--- texte page {page_index[page]}/{len(page_files)} : {page.name} ---")
        text_mod.extract_plate(
            page,
            out_dir=album_text,
            save_crops=False,
            save_preview=False,
            use_vlm=use_vlm,
            vlm_base_url=vlm_base_url,
            vlm_model=vlm_model,
            vlm_threshold=threshold,
        )
    return album_text


def encode_album(
    source: Path,
    *,
    out_dir: Path,
    img_mode: str = DEFAULT_MODE,
    tier: str = DEFAULT_TIER,
    rip_dpi: int = DEFAULT_RIP_DPI,
    rip_dir: Path | None = None,
    workers: int = DEFAULT_WORKERS,
    text_dir: Path | None = None,
    tipex: bool = True,
    tipex_mode: str = DEFAULT_TIPEX_MODE,
    pack_to: Path | None = None,
    use_vlm: bool = True,
    vlm_base_url: str | None = None,
    vlm_model: str | None = None,
    vlm_threshold: float | None = None,
) -> Path:
    source = Path(source)
    out_dir = Path(out_dir)
    notices_dir = out_dir / "notices"
    notices_dir.mkdir(parents=True, exist_ok=True)

    source_pdf: str | None = None
    if source.suffix.lower() in PDF_EXT:
        source_pdf = str(source.resolve())
        rip_target = rip_dir or (out_dir / "rip")
        page_files = rip_pdf(source, out_dir=rip_target, dpi=rip_dpi)
    else:
        page_files = sorted(
            p for p in Path(source).iterdir()
            if p.is_file() and p.suffix.lower() in INPUT_EXT
        )
        if not page_files:
            raise ValueError(f"Aucune image dans {source}")

    print(
        f"\n[TRACE-C] Encode album — {len(page_files)} page(s), "
        f"mode={img_mode}, tier={tier}, workers={workers}"
    )

    effective_text_dir = _prepare_album_text(
        page_files,
        out_dir,
        user_text_dir=Path(text_dir) if text_dir else None,
        tipex=tipex,
        use_vlm=use_vlm,
        vlm_base_url=vlm_base_url,
        vlm_model=vlm_model,
        vlm_threshold=vlm_threshold,
    )

    specs = [
        {
            "index": i,
            "page_path": str(p),
            "notices_dir": str(notices_dir),
            "stem": p.stem,
            "img_mode": img_mode,
            "tier": tier,
            "text_dir": str(effective_text_dir) if effective_text_dir else None,
            "tipex": tipex,
            "tipex_mode": tipex_mode,
        }
        for i, p in enumerate(page_files, 1)
    ]

    entries: list[dict] = []
    if workers <= 1:
        for spec in specs:
            print(f"\n--- page {spec['index']}/{len(page_files)} ---")
            entries.append(_encode_page_task(spec))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_encode_page_task, s): s["index"] for s in specs}
            for fut in as_completed(futures):
                entry = fut.result()
                entries.append(entry)
                print(f"  [{len(entries)}/{len(page_files)}] {entry['notice_name']} — {entry['notice_bytes']} B")

    entries.sort(key=lambda e: e["index"])
    total_src = sum(e["source_bytes"] for e in entries)
    total_notice = sum(e["notice_bytes"] for e in entries)

    manifest = {
        "codec": "TRACE-C-album-v2",
        "container": "zip" if pack_to else "dir",
        "source_pdf": source_pdf,
        "img_mode": img_mode,
        "tier": tier,
        "legacy_proxy": True,
        "tipex": tipex,
        "tipex_mode": tipex_mode,
        "text_dir": str(effective_text_dir) if effective_text_dir else None,
        "rip_dpi": rip_dpi if source_pdf else None,
        "page_count": len(entries),
        "total_source_bytes": total_src,
        "total_notice_bytes": total_notice,
        "pages": entries,
    }
    manifest_path = out_dir / MANIFEST_NAME
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    ratio = 100 * total_notice / total_src if total_src else 0
    print(
        f"\nAlbum encode : {len(entries)} page(s) — "
        f"{total_notice / (1024 * 1024):.2f} MB notices "
        f"({ratio:.1f}% des {total_src / (1024 * 1024):.1f} MB rip)"
    )

    if pack_to:
        packed = pack_album_cpnak(out_dir, Path(pack_to))
        size_mb = packed.stat().st_size / (1024 * 1024)
        print(f"Notice album : {packed.name} — {size_mb:.2f} MB (ZIP, {len(entries)} page(s))")
        if out_dir.resolve() != packed.parent.resolve():
            shutil.rmtree(out_dir, ignore_errors=True)
        return packed

    print(f"  Manifeste : {manifest_path}")
    return manifest_path


def decode_album(
    album_input: Path,
    *,
    out_dir: Path | None = None,
    pdf_name: str | None = None,
    workers: int = 1,
) -> Path:
    album_input = Path(album_input)
    extract_work: Path | None = None
    if album_input.is_file():
        if not is_album_cpnak(album_input):
            raise ValueError(
                f"Pas un album .cpnak (ZIP attendu) : {album_input} "
                "(utilisez decode pour une planche unique)"
            )
        extract_work = WORK / f"dec_album_{album_input.stem}"
        album_dir = unpack_album_cpnak(album_input, extract_work)
        if pdf_name is None:
            pdf_name = f"{album_input.stem}_restored.pdf"
    else:
        album_dir = album_input
        if pdf_name is None:
            pdf_name = "album_restored.pdf"
    manifest_path = album_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest introuvable : {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    notices_dir = album_dir / ALBUM_NOTICES_DIR
    out_parent = Path(out_dir) if out_dir else album_dir / "decoded"
    pages_out = out_parent / "pages"
    pages_out.mkdir(parents=True, exist_ok=True)

    specs = [
        {
            "index": entry["index"],
            "notice_path": str(_safe_join(notices_dir, entry["notice_name"])),
            "pages_out": str(pages_out),
        }
        for entry in manifest["pages"]
    ]

    print(f"\n[TRACE-C] Decode album — {manifest['page_count']} page(s), workers={workers}")
    results: list[dict] = []
    if workers <= 1:
        for spec in specs:
            print(f"\n--- page {spec['index']}/{manifest['page_count']} ---")
            results.append(_decode_page_task(spec))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_decode_page_task, s): s["index"] for s in specs}
            for fut in as_completed(futures):
                results.append(fut.result())
                print(f"  [{len(results)}/{manifest['page_count']}] page {results[-1]['index']}")

    results.sort(key=lambda r: r["index"])
    restored_paths = [Path(r["path"]) for r in results]

    pdf_out = out_parent / (pdf_name or "album_restored.pdf")
    import img2pdf

    with open(pdf_out, "wb") as f:
        f.write(img2pdf.convert([str(p) for p in restored_paths]))
    print(f"\nPDF recompose : {pdf_out} ({pdf_out.stat().st_size / (1024 * 1024):.1f} MB)")
    if extract_work is not None:
        shutil.rmtree(extract_work, ignore_errors=True)
    return pdf_out


def info_album(path: Path) -> None:
    path = Path(path)
    with zipfile.ZipFile(path) as zf:
        manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
    print(f"Format   : {manifest.get('codec')}  container={manifest.get('container', 'zip')}")
    if manifest.get("source_pdf"):
        print(f"Source   : {Path(manifest['source_pdf']).name}")
    print(f"Pages    : {manifest.get('page_count', '?')}")
    print(f"Mode     : {manifest.get('img_mode')}  tier={manifest.get('tier')}")
    print(f"Tipex    : {manifest.get('tipex')}  mode={manifest.get('tipex_mode')}")
    total_notice = int(manifest.get("total_notice_bytes") or 0)
    total_src = int(manifest.get("total_source_bytes") or 0)
    if total_src:
        print(f"Taille   : {total_notice / (1024 * 1024):.2f} MB notices "
              f"({100 * total_notice / total_src:.1f}% du rip)")
    print(f"Notice   : {path.stat().st_size} B (ZIP album)")


def info(path: Path) -> None:
    path = Path(path)
    if path.is_file() and is_album_cpnak(path):
        info_album(path)
        return
    data = cpnak_read(path)
    m = data["meta"]
    print(f"Format   : {m.get('codec')}  v{data['version']}")
    print(f"Source   : {m.get('source_name')}  {m.get('width')}x{m.get('height')}")
    print(f"Master   : {m.get('master_width')}x{m.get('master_height')}  tier={m.get('tier')}")
    print(f"Img mode : {m.get('img_mode')}  legacy_proxy={m.get('legacy_proxy')}")
    print(f"Tipex    : {m.get('tipex')}  zones={m.get('text_zones_patched', 0)}")
    if m.get("text_json"):
        print(f"Texte    : {m.get('text_json')}")
    if m.get("tipex_mode"):
        print(f"Tipex md : {m.get('tipex_mode')}")
    if m.get("tipex_baked") or m.get("glyphs_baked"):
        print(f"Bake     : tipex intégré dans la page (pas de masque)")
    if data.get("mask_png"):
        print(f"Masque   : {len(data['mask_png'])} B (PNG)")
    print(f"Page     : {len(data['page_pnak'])} B (TRACE-I)")
    print(f"Notice   : {Path(path).stat().st_size} B")


def warmup() -> None:
    """Précharge TRACE-C (SAM2) — TRACE-I via trace_i.py warmup."""
    print("[TRACE-C] Préchargement backend…", flush=True)
    try:
        from sam2_bubble_mask import sam2_available, _get_predictor

        if sam2_available():
            print("  SAM2     : chargement checkpoint…", flush=True)
            _get_predictor()
            print("  SAM2     : prêt", flush=True)
        else:
            print("  SAM2     : indisponible (decode utilisera masque flood)", flush=True)
    except Exception as exc:
        print(f"  SAM2     : skip ({exc})", flush=True)
    print("TRACE-C warmup terminé.", flush=True)


def status() -> int:
    print("TRACE-C — planches image (TRACE-I)")
    print(f"  TRACE-I    : {'OK' if TRACE_I_PY.is_file() else 'MANQUANT'}")
    mit_ok = _mit_inpaint().available()
    print(f"  MIT inpaint: {'OK' if mit_ok else 'off (http://127.0.0.1:5003)'}")
    try:
        from sam2_bubble_mask import sam2_available, SAM2_CKPT
        sam2_ok = sam2_available()
        print(f"  SAM2 bulles: {'OK' if sam2_ok else 'off'} ({SAM2_CKPT.name if sam2_ok else 'setup_sam2.ps1'})")
    except Exception:
        print("  SAM2 bulles: off (setup_sam2.ps1)")
    print(f"  Paliers    : {', '.join(COMIC_TIERS)}")
    print(f"  Mode défaut: {DEFAULT_MODE} + tier {DEFAULT_TIER} + tipex {DEFAULT_TIPEX_MODE}")
    print(f"  Workers    : défaut album {DEFAULT_WORKERS}")
    return 0


def main() -> None:
    modes = ["high_fidelity", "standard", "balanced", "compact", "aggressive"]
    tiers = list(COMIC_TIERS)

    p = argparse.ArgumentParser(description="TRACE-C — planches BD (TRACE-I)")
    sub = p.add_subparsers(dest="cmd", required=True)

    text_args = argparse.ArgumentParser(add_help=False)
    text_args.add_argument("--text-json", default=None, help="JSON trace_c_text pour tipex")
    text_args.add_argument("--text-dir", default=None, help="Dossier {stem}_text.json")
    text_args.add_argument("--no-tipex", action="store_true", help="Ignorer le JSON texte")
    text_args.add_argument("--no-lettrage", action="store_true",
                           help="Ne pas garder le lettrage à part (planche entière en TRACE-I)")
    text_args.add_argument(
        "--tipex-mode", default=DEFAULT_TIPEX_MODE, choices=["mit", "dots", "block", "pierce"],
        help="mit = LaMa guidé masque SAM2+JSON (défaut), dots = masque + re-nettoyage, pierce = expérimental",
    )
    text_args.add_argument("--no-vlm", action="store_true", help="EasyOCR seul (pas de Gemma)")
    text_args.add_argument("--vlm-base-url", default=None, help="URL llama-server OpenAI")
    text_args.add_argument("--vlm-model", default=None, help="Modèle VLM (GGUF)")
    text_args.add_argument("--vlm-threshold", type=float, default=None, help="Seuil EasyOCR → VLM")

    pe = sub.add_parser("encode", parents=[text_args])
    pe.add_argument("input")
    pe.add_argument("--out", default=None)
    pe.add_argument("--notice-stem", default=None)
    pe.add_argument("--mode", default=DEFAULT_MODE, choices=modes)
    pe.add_argument("--tier", default=DEFAULT_TIER, choices=tiers)

    pd = sub.add_parser("decode")
    pd.add_argument("input")
    pd.add_argument("--out", default=None)
    pd.add_argument("--no-overlay-text", action="store_true", help="Pas de réinjection texte")
    pd.add_argument(
        "--layered", action="store_true",
        help="Exporte page + masque tipex + texte + fusion en calques séparés",
    )

    pb = sub.add_parser("batch", parents=[text_args])
    pb.add_argument("input")
    pb.add_argument("--out", default=None)
    pb.add_argument("--mode", default=DEFAULT_MODE, choices=modes)
    pb.add_argument("--tier", default=DEFAULT_TIER, choices=tiers)
    pb.add_argument("--workers", type=int, default=1)

    pr = sub.add_parser("rip")
    pr.add_argument("input")
    pr.add_argument("--out", required=True)
    pr.add_argument("--dpi", type=int, default=DEFAULT_RIP_DPI)

    pea = sub.add_parser("encode-album", parents=[text_args])
    pea.add_argument("input")
    pea.add_argument("--out", required=True)
    pea.add_argument("--rip-dir", default=None)
    pea.add_argument("--pack", default=None, help="Chemin .cpnak album (ZIP) final")
    pea.add_argument("--dpi", type=int, default=DEFAULT_RIP_DPI)
    pea.add_argument("--mode", default="aggressive", choices=modes)
    pea.add_argument("--tier", default="full", choices=tiers)
    pea.add_argument("--workers", type=int, default=DEFAULT_WORKERS)

    pda = sub.add_parser("decode-album")
    pda.add_argument("input", help="Fichier .cpnak album (ZIP) ou dossier manifeste")
    pda.add_argument("--out", default=None)
    pda.add_argument("--pdf", default=None)
    pda.add_argument("--workers", type=int, default=1)

    pi = sub.add_parser("info")
    pi.add_argument("input")

    sub.add_parser("status")
    sub.add_parser("warmup", help="Précharge SAM2 (1er decode plus rapide)")

    args = p.parse_args()
    tipex_opts = {
        "text_json": Path(args.text_json) if getattr(args, "text_json", None) else None,
        "text_dir": Path(args.text_dir) if getattr(args, "text_dir", None) else None,
        "tipex": not getattr(args, "no_tipex", False),
        "tipex_mode": getattr(args, "tipex_mode", DEFAULT_TIPEX_MODE),
    }
    vlm_opts = {
        "use_vlm": not getattr(args, "no_vlm", False),
        "vlm_base_url": getattr(args, "vlm_base_url", None),
        "vlm_model": getattr(args, "vlm_model", None),
        "vlm_threshold": getattr(args, "vlm_threshold", None),
    }
    if args.cmd == "encode":
        encode(
            Path(args.input), out_dir=Path(args.out) if args.out else None,
            notice_stem=args.notice_stem, img_mode=args.mode, tier=args.tier,
            lettrage=not getattr(args, "no_lettrage", False),
            **tipex_opts,
        )
    elif args.cmd == "decode":
        decode(
            Path(args.input), out_dir=Path(args.out) if args.out else None,
            overlay_text=not args.no_overlay_text,
            layered=getattr(args, "layered", False),
        )
    elif args.cmd == "batch":
        batch_encode(
            Path(args.input), out_dir=Path(args.out) if args.out else None,
            img_mode=args.mode, tier=args.tier, workers=args.workers,
            text_dir=tipex_opts["text_dir"], tipex=tipex_opts["tipex"],
            tipex_mode=tipex_opts["tipex_mode"],
        )
    elif args.cmd == "rip":
        rip_pdf(Path(args.input), out_dir=Path(args.out), dpi=args.dpi)
    elif args.cmd == "encode-album":
        encode_album(
            Path(args.input), out_dir=Path(args.out), img_mode=args.mode,
            tier=args.tier, rip_dpi=args.dpi,
            rip_dir=Path(args.rip_dir) if args.rip_dir else None,
            workers=args.workers,
            text_dir=tipex_opts["text_dir"], tipex=tipex_opts["tipex"],
            tipex_mode=tipex_opts["tipex_mode"],
            pack_to=Path(args.pack) if args.pack else None,
            **vlm_opts,
        )
    elif args.cmd == "decode-album":
        decode_album(
            Path(args.input), out_dir=Path(args.out) if args.out else None,
            pdf_name=args.pdf, workers=args.workers,
        )
    elif args.cmd == "info":
        info(Path(args.input))
    elif args.cmd == "status":
        raise SystemExit(status())
    elif args.cmd == "warmup":
        warmup()


if __name__ == "__main__":
    main()
