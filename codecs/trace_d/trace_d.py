"""
trace_d.py — TRACE-D v2 : archivage de documents administratifs et scannés
===========================================================================

Cibles :
    Factures, ordonnances, courriers, contrats, formulaires, docs admin,
    scans de documents papier. PDF natifs ou images rasterisées.

    HORS SCOPE (aiguillage vers autres codecs) :
    - XLSX/tableurs     → TRACE-X directement
    - DOCX sans images  → TRACE-B
    - Gros PDF textuels (livres, mémoires) → TRACE-B
    - Vidéos, audio     → TRACE-V / TRACE-A

Architecture — 3 couches dans la notice .dpnak :
    A — CANVAS     : fond du document N&B (jbig2), cadres/grilles/en-têtes
    B — TEXTE      : blocs texte machine avec coords + style (JSON xz)
    G — GRAPHIQUES : signatures, tampons, logos, zones manuscrites (bitmap N&B)

    La couleur est ignorée par défaut (--color pour la conserver).
    La notice .dpnak est auto-portante — pas besoin de tronc externe.
    Le tronc partagé est géré par TRACE-X en aval, sur les .dpnak eux-mêmes.

Format .dpnak (binaire à sections) :
    [HEADER  16 bytes]  magic b'DPNK' + version(1) + flags(1) + nb_pages(2) + reserved(10)
    [SECTION ...     ]  répétition de : tag(4) + taille(4) + données
    Tags : b'META' b'CANV' b'TEXT' b'GFXS'

Pipeline encode :
    input → détection type → normalisation PDF si besoin
          → segmentation par page (OpenCV)
          → OCR zones texte machine (Tesseract ; PaddleOCR si installé)
          → extraction zones graphiques (heuristiques ; DocTR si installé)
          → canvas = page - texte - graphiques
          → sérialisation .dpnak

Pipeline decode :
    .dpnak → canvas + blocs texte + graphiques
           → reconstruction Typst → PDF
           → ou export DOCX

CLI :
    py trace_d.py encode  <fichier>   [--color] [--out <dossier>]
    py trace_d.py decode  <fichier.dpnak> [--format pdf|docx] [--out <dossier>]
    py trace_d.py batch   <dossier>   [--color] [--out <dossier>]
    py trace_d.py info    <fichier.dpnak>
    py trace_d.py status
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

# ──────────────────────────────────────────────────────────────────────────────
# CONFIGURATION CHEMINS
# ──────────────────────────────────────────────────────────────────────────────

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from pnakotus.paths import WORK as _WORK, codec_script, python_exe, tool as _pnak_tool  # noqa: E402

TRACE_D     = Path(__file__).resolve().parent
LIBREOFFICE = _pnak_tool("libreoffice", "App", "libreoffice", "program", "soffice.exe")
JBIG2       = _pnak_tool("jbig2", "jbig2.exe")
TESSERACT   = _pnak_tool("tesseract")       # fallback si PaddleOCR absent
TYPST       = _pnak_tool("typst", "typst.exe")
TRACE_I_PY  = codec_script("trace_i", "trace_i.py")
TRACE_I_VENV = Path(python_exe())
XZ_EXE      = _pnak_tool("xz", "xz.exe")

OUTPUT = _WORK / "trace_d_out"
WORK   = _WORK / "trace_d"
OUTPUT.mkdir(parents=True, exist_ok=True)
WORK.mkdir(parents=True, exist_ok=True)

# Extensions supportées en entrée
EXT_PDF    = {".pdf"}
EXT_IMAGE  = {".jpg", ".jpeg", ".png", ".tiff", ".tif", ".bmp", ".webp"}
EXT_OFFICE = {".docx", ".doc", ".pptx", ".ppt", ".odt", ".odp", ".rtf"}
EXT_SKIP   = {".xlsx", ".xls", ".ods", ".csv"}   # → TRACE-X directement
EXT_ALL    = EXT_PDF | EXT_IMAGE | EXT_OFFICE

# Résolution de rastérisation pour l'analyse (DPI)
RASTER_DPI  = 200   # analyse segmentation
CANVAS_DPI  = 150   # canvas archivé (jbig2 gère très bien le N&B à 150)

# ──────────────────────────────────────────────────────────────────────────────
# FORMAT .dpnak
# ──────────────────────────────────────────────────────────────────────────────

DPNAK_MAGIC   = b'DPNK'
DPNAK_VERSION = 2

# Flags (1 byte)
FLAG_COLOR    = 0x01   # couleur préservée
FLAG_HAS_GFX  = 0x02   # zones graphiques présentes
FLAG_SCANNED  = 0x04   # source est un scan (pas un PDF natif)
FLAG_ARCHIVE  = 0x08   # mode archive : fond unifié TRACE-I + texte xz

# Tags de sections (4 bytes chacun)
TAG_META = b'META'
TAG_CANV = b'CANV'   # canvas par page : [page_idx(2) + données jbig2]
TAG_TEXT = b'TEXT'   # texte xz : JSON de tous les blocs
TAG_GFXS = b'GFXS'  # graphiques par page : [page_idx(2) + n_zones(2) + zones PNG]


def dpnak_write(path: Path, meta: dict, pages_canvas: list[bytes],
                text_xz: bytes, pages_gfx: list[list[bytes]],
                flags: int = 0, nb_pages: int = 1):
    """Sérialise une notice .dpnak."""
    def section(tag: bytes, data: bytes) -> bytes:
        return tag + struct.pack("<I", len(data)) + data

    with open(path, "wb") as f:
        # Header : magic(4) + version(1) + flags(1) + nb_pages(2) + reserved(8)
        f.write(DPNAK_MAGIC)
        f.write(struct.pack("<BBHQ", DPNAK_VERSION, flags, nb_pages, 0))

        # META — JSON compressé xz
        meta_json = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        f.write(section(TAG_META, _xz_compress(meta_json)))

        # TEXT — blocs texte JSON compressé xz
        f.write(section(TAG_TEXT, text_xz))

        # CANV — une section par page : page_idx(2) + canvas jbig2
        for i, canv in enumerate(pages_canvas):
            payload = struct.pack("<H", i) + canv
            f.write(section(TAG_CANV, payload))

        # GFXS — une section par page si zones présentes
        # pages_gfx = liste par page de : [(bbox, is_hw, codec, bytes), ...]
        for i, zones in enumerate(pages_gfx):
            if not zones:
                continue
            buf = struct.pack("<H", len(zones))
            for zone in zones:
                if isinstance(zone, tuple):
                    bbox, is_hw, codec, img_bytes = zone
                else:
                    # Compat ancienne forme (bytes bruts)
                    bbox, is_hw, codec, img_bytes = [0,0,0,0], False, 0, zone
                x0, y0, x1, y1 = bbox
                buf += struct.pack("<hhhhBBI",
                    x0, y0, x1, y1,
                    1 if is_hw else 0,
                    codec,   # 0=PNG, 1=PNAK
                    len(img_bytes)
                )
                buf += img_bytes
            payload = struct.pack("<H", i) + buf
            f.write(section(TAG_GFXS, payload))


def dpnak_read(path: Path) -> dict:
    """Désérialise une notice .dpnak. Retourne un dict avec toutes les couches."""
    with open(path, "rb") as f:
        magic = f.read(4)
        if magic != DPNAK_MAGIC:
            raise ValueError(f"Pas un fichier .dpnak valide : {path}")
        version, flags, nb_pages, _ = struct.unpack("<BBHQ", f.read(12))

        result = {
            "version":  version,
            "flags":    flags,
            "nb_pages": nb_pages,
            "meta":     {},
            "text":     [],
            "canvas":   {},   # {page_idx: bytes jbig2}
            "gfx":      {},   # {page_idx: [bytes PNG, ...]}
        }

        while True:
            tag_raw = f.read(4)
            if len(tag_raw) < 4:
                break
            size = struct.unpack("<I", f.read(4))[0]
            data = f.read(size)

            if tag_raw == TAG_META:
                result["meta"] = json.loads(_xz_decompress(data).decode("utf-8"))

            elif tag_raw == TAG_TEXT:
                result["text"] = json.loads(_xz_decompress(data).decode("utf-8"))

            elif tag_raw == TAG_CANV:
                page_idx = struct.unpack("<H", data[:2])[0]
                result["canvas"][page_idx] = data[2:]

            elif tag_raw == TAG_GFXS:
                page_idx = struct.unpack("<H", data[:2])[0]
                n_zones  = struct.unpack("<H", data[2:4])[0]
                zones = []
                offset = 4
                # Format : hhhhBBI = x0,y0,x1,y1,is_hw,codec,size
                hdr_size = struct.calcsize("<hhhhBBI")
                for _ in range(n_zones):
                    x0,y0,x1,y1,is_hw,codec,z_size = struct.unpack_from("<hhhhBBI", data, offset)
                    offset += hdr_size
                    img_bytes = data[offset:offset+z_size]
                    offset += z_size
                    zones.append({
                        "bbox":           [x0, y0, x1, y1],
                        "is_handwritten": bool(is_hw),
                        "codec":          codec,   # 0=PNG, 1=PNAK
                        "img_bytes":      img_bytes,
                    })
                result["gfx"][page_idx] = zones

    return result


# ──────────────────────────────────────────────────────────────────────────────
# COMPRESSION XZ / JBIG2
# ──────────────────────────────────────────────────────────────────────────────

def _xz_compress(data: bytes) -> bytes:
    """Compresse en xz via binaire local ou Python lzma."""
    try:
        import lzma
        return lzma.compress(data, preset=6)
    except ImportError:
        pass
    # Fallback binaire xz
    xz = str(XZ_EXE) if XZ_EXE.exists() else "xz"
    r = subprocess.run([xz, "-6", "-c", "-"], input=data, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"xz compress failed: {r.stderr.decode()}")
    return r.stdout


def _xz_decompress(data: bytes) -> bytes:
    try:
        import lzma
        return lzma.decompress(data)
    except ImportError:
        pass
    xz = str(XZ_EXE) if XZ_EXE.exists() else "xz"
    r = subprocess.run([xz, "-d", "-c", "-"], input=data, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"xz decompress failed: {r.stderr.decode()}")
    return r.stdout


def _jbig2_compress(image_path: Path, work: Path) -> bytes:
    """Compresse une image N&B en jbig2. Retourne les bytes bruts."""
    if not JBIG2.exists():
        # Fallback : PNG compressé
        return image_path.read_bytes()

    out = work / (image_path.stem + ".jbig2")
    subprocess.run(
        [str(JBIG2), "-p", str(image_path), "-o", str(out)],
        check=True, capture_output=True
    )
    return out.read_bytes() if out.exists() else image_path.read_bytes()


def _img_to_png_bytes(img: Image.Image) -> bytes:
    """PIL Image → bytes PNG en mémoire."""
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True, compress_level=9)
    return buf.getvalue()


def _make_transparent_png(img: Image.Image, threshold: int = 240) -> bytes:
    """
    Convertit le fond blanc en transparence alpha.
    Pixels > threshold sur tous canaux → alpha=0 (transparent).
    Pixels sombres → alpha=255 (opaque).
    Produit un PNG RGBA.
    """
    import io
    import numpy as np
    rgba = img.convert("RGBA")
    arr  = np.array(rgba)
    # Masque : pixel "blanc" = tous canaux RGB >= threshold
    white_mask = (arr[:,:,0] >= threshold) &                  (arr[:,:,1] >= threshold) &                  (arr[:,:,2] >= threshold)
    arr[white_mask, 3] = 0    # transparent
    arr[~white_mask, 3] = 255  # opaque
    result = Image.fromarray(arr, "RGBA")
    buf = io.BytesIO()
    result.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ──────────────────────────────────────────────────────────────────────────────
# DÉTECTION OUTILS DISPONIBLES
# ──────────────────────────────────────────────────────────────────────────────

def _check_paddle() -> bool:
    try:
        import paddleocr
        return True
    except ImportError:
        return False


def _check_doctr() -> bool:
    try:
        import doctr
        return True
    except ImportError:
        return False


def _check_cv2() -> bool:
    try:
        import cv2
        return True
    except ImportError:
        return False


def _check_fitz() -> bool:
    try:
        import fitz
        return True
    except ImportError:
        return False


def status():
    print("\nTRACE-D v2 — status des outils")
    print(f"  LibreOffice  : {'✓' if LIBREOFFICE.exists() else '✗  (normalisation Office→PDF)'}")
    print(f"  jbig2        : {'✓' if JBIG2.exists() else '✗  (fallback PNG)'}")
    print(f"  Typst        : {'✓' if TYPST.exists() else '✗  (restore PDF)'}")
    print(f"  xz (lzma)    : ✓ (Python lzma natif)")
    print(f"  PyMuPDF/fitz : {'✓' if _check_fitz() else '✗  pip install pymupdf'}")
    print(f"  OpenCV       : {'✓' if _check_cv2() else '✗  pip install opencv-python'}")
    print(f"  PaddleOCR    : {'✓' if _check_paddle() else '✗  pip install paddlepaddle paddleocr'}")
    print(f"  DocTR        : {'✓' if _check_doctr() else '✗  pip install python-doctr[torch]'}")
    print()


# ──────────────────────────────────────────────────────────────────────────────
# NORMALISATION → PDF
# ──────────────────────────────────────────────────────────────────────────────

def _run(cmd: list, env_extra: dict = None):
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    # Injecter tesseract dans PATH si présent (fallback OCR)
    extra_paths = []
    if TESSERACT.exists():
        extra_paths.append(str(TESSERACT))
    gs_bin = TRACE_D / "tools/ghostscript/bin"
    if gs_bin.exists():
        extra_paths.append(str(gs_bin))
    if extra_paths:
        env["PATH"] = os.pathsep.join(extra_paths) + os.pathsep + env["PATH"]
    print("  RUN:", " ".join(str(c) for c in cmd))
    subprocess.run(cmd, check=True, env=env)


def normalize_to_pdf(input_path: Path, work: Path) -> tuple[Path, bool]:
    """
    Normalise en PDF. Retourne (pdf_path, is_scan).
    is_scan=True si la source est une image rasterisée.
    """
    ext = input_path.suffix.lower()

    if ext in EXT_PDF:
        out = work / input_path.name
        shutil.copy(input_path, out)
        return out, False

    if ext in EXT_IMAGE:
        print("  image → PDF via img2pdf")
        import img2pdf
        out = work / (input_path.stem + ".pdf")
        with open(out, "wb") as f:
            f.write(img2pdf.convert(str(input_path)))
        return out, True   # scan présumé

    if ext in EXT_OFFICE:
        if not LIBREOFFICE.exists():
            raise RuntimeError(f"LibreOffice absent : {LIBREOFFICE}")
        print(f"  {ext} → PDF via LibreOffice")
        _run([str(LIBREOFFICE), "--headless", "--convert-to", "pdf",
              "--outdir", str(work), str(input_path)])
        out = work / (input_path.stem + ".pdf")
        if not out.exists():
            raise FileNotFoundError(f"LibreOffice n'a pas produit : {out}")
        return out, False

    raise ValueError(f"Extension non supportée : {ext}")


# ──────────────────────────────────────────────────────────────────────────────
# RASTÉRISATION PDF → images par page
# ──────────────────────────────────────────────────────────────────────────────

def rasterize_pdf(pdf_path: Path, dpi: int = RASTER_DPI) -> list[Image.Image]:
    """Rastérise chaque page du PDF en image PIL RGB."""
    import fitz
    doc    = fitz.open(str(pdf_path))
    pages  = []
    matrix = fitz.Matrix(dpi / 72, dpi / 72)
    for page in doc:
        pix  = page.get_pixmap(matrix=matrix, colorspace=fitz.csRGB)
        img  = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        pages.append(img)
    doc.close()
    return pages


def is_pdf_native(pdf_path: Path) -> bool:
    """True si le PDF contient du texte sélectionnable (pas un scan pur)."""
    try:
        import fitz
        doc  = fitz.open(str(pdf_path))
        chars = sum(len(doc[i].get_text()) for i in range(min(3, doc.page_count)))
        doc.close()
        return chars > 100
    except Exception:
        return False


# ──────────────────────────────────────────────────────────────────────────────
# SEGMENTATION PAGE — couches A / B / G
# ──────────────────────────────────────────────────────────────────────────────

class PageSegment:
    """Résultat de la segmentation d'une page."""
    def __init__(self):
        self.text_blocks: list[dict] = []    # {bbox, text, confidence, style}
        self.gfx_zones:   list[dict] = []    # {bbox, is_handwritten, img_bytes}
        self.canvas_img:  Optional[Image.Image] = None   # fond N&B


def extract_native_blocks(pdf_path: Path, dpi: int = RASTER_DPI) -> list[list[dict]]:
    """
    Extrait les blocs texte directement depuis un PDF natif via fitz.
    Retourne une liste par page : [{bbox_px, text, style, confidence, page}]
    Les coords sont converties en pixels à la résolution dpi.
    Chaque page inclut aussi page_w_pt et page_h_pt (dimensions en points PDF).
    """
    import fitz
    doc    = fitz.open(str(pdf_path))
    scale  = dpi / 72.0
    result = []

    for page_idx, page in enumerate(doc):
        pw = page.rect.width
        ph = page.rect.height
        blocks = []
        for block in page.get_text("blocks"):
            x0, y0, x1, y1, text, block_no, block_type = block
            if block_type != 0:   # 0 = texte, 1 = image
                continue
            text = text.strip()
            if not text:
                continue
            # Convertir coords PDF (pts) → pixels
            bx0 = int(x0 * scale)
            by0 = int(y0 * scale)
            bx1 = int(x1 * scale)
            by1 = int(y1 * scale)
            blocks.append({
                "bbox":       [bx0, by0, bx1, by1],
                "text":       text,
                "confidence": 1.0,
                "style":      _infer_style_coords(x0, y0, x1, y1, pw, ph),
                "page":       page_idx,
            })
        # Ajouter les dims de page en pt comme premier élément spécial
        result.append([{
            "__page_dims__": True,
            "w_pt": pw,
            "h_pt": ph,
        }] + blocks)

    doc.close()
    return result


def _infer_style_coords(x0: float, y0: float, x1: float, y1: float,
                        pw: float, ph: float) -> str:
    """Infère le style depuis coords PDF (en points)."""
    if y1 < ph * 0.12 and (x1 - x0) < pw * 0.7:
        return "header"
    if y0 < ph * 0.30 and (y1 - y0) > ph * 0.025 and (x1 - x0) > pw * 0.25:
        return "title"
    if y0 > ph * 0.88:
        return "footer"
    return "body"


def segment_page(img: Image.Image, page_idx: int,
                 is_scan: bool, keep_color: bool,
                 native_blocks: list[dict] = None) -> PageSegment:
    """
    Segmente une page en 3 couches : texte / graphiques / canvas.

    Si native_blocks fourni (PDF natif) : texte extrait directement via fitz,
    OpenCV sert uniquement à détecter les zones graphiques (images, QR codes...).
    Sinon (scan) : OCR PaddleOCR + DocTR sur toutes les zones détectées.
    """
    seg = PageSegment()

    import cv2
    img_np  = np.array(img.convert("RGB"))
    img_bgr = cv2.cvtColor(img_np, cv2.COLOR_RGB2BGR)
    h, w    = img_bgr.shape[:2]

    # ── Binarisation commune ──────────────────────────────────────────────
    gray   = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    binary = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV, 21, 8
    )

    # ── Masque texte natif (si PDF propre) ───────────────────────────────
    text_mask = np.zeros((h, w), dtype=np.uint8)
    gfx_mask  = np.zeros((h, w), dtype=np.uint8)

    if native_blocks is not None:
        # Filtrer les marqueurs internes __page_dims__
        real_blocks = [b for b in native_blocks if not b.get("__page_dims__")]
        seg.text_blocks = real_blocks
        for b in real_blocks:
            x0, y0, x1, y1 = b["bbox"]
            x0, y0 = max(0, x0-2), max(0, y0-2)
            x1, y1 = min(w, x1+2), min(h, y1+2)
            text_mask[y0:y1, x0:x1] = 255

        # Détecter les zones graphiques = blobs de contenu hors zones texte
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (20, 20))
        dilated = cv2.dilate(binary, kernel, iterations=2)
        # Effacer les zones texte du raster pour ne garder que les graphiques
        dilated_no_text = cv2.bitwise_and(dilated, cv2.bitwise_not(text_mask))
        contours, _ = cv2.findContours(dilated_no_text, cv2.RETR_EXTERNAL,
                                       cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            x, y, bw, bh = cv2.boundingRect(cnt)
            if bw * bh < 1500 or bw < 20 or bh < 20:
                continue
            # Ignorer si overlap fort avec texte natif
            roi = text_mask[y:y+bh, x:x+bw]
            if roi.mean() > 30:
                continue
            gfx_mask[y:y+bh, x:x+bw] = 255
            crop    = img.crop((x, y, x+bw, y+bh))
            gfx_img = crop if keep_color else crop.convert("L")
            # N&B par défaut : convertir en gris avant transparence
            gfx_src = crop if keep_color else crop.convert("L").convert("RGB")
            seg.gfx_zones.append({
                "bbox":           [x, y, x+bw, y+bh],
                "is_handwritten": False,
                "img_bytes":      _make_transparent_png(gfx_src),
                "codec":          0,
                "page":           page_idx,
            })

    else:
        # Mode scan / OCR : détecter + classifier toutes les zones
        kernel_text = cv2.getStructuringElement(cv2.MORPH_RECT, (30, 8))
        dilated     = cv2.dilate(binary, kernel_text, iterations=2)
        contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL,
                                       cv2.CHAIN_APPROX_SIMPLE)
        content_bboxes = []
        for cnt in contours:
            x, y, bw, bh = cv2.boundingRect(cnt)
            if bw * bh < 400 or bw < 10 or bh < 5:
                continue
            content_bboxes.append((x, y, x + bw, y + bh))

        paddle_ocr  = _get_paddle_ocr()
        doctr_model = _get_doctr_model()
        classified  = []

        for (x0, y0, x1, y1) in content_bboxes:
            crop = img.crop((x0, y0, x1, y1))
            kind, text, confidence = _classify_zone(
                crop, paddle_ocr, doctr_model, is_scan
            )
            if kind == "text":
                text_mask[y0:y1, x0:x1] = 255
                classified.append({
                    "bbox":       [x0, y0, x1, y1],
                    "text":       text,
                    "confidence": confidence,
                    "style":      _infer_style(crop, x0, y0, x1, y1, w, h),
                    "page":       page_idx,
                })
            else:
                gfx_mask[y0:y1, x0:x1] = 255
                seg.gfx_zones.append({
                    "bbox":           [x0, y0, x1, y1],
                    "is_handwritten": (kind == "handwritten"),
                    "img_bytes":      _make_transparent_png(crop),
                    "codec":          0,
                    "page":           page_idx,
                })
        seg.text_blocks = classified

    # ── 3. Canvas = page sans texte ni graphiques ─────────────────────────
    canvas = _build_canvas(img_bgr, text_mask, gfx_mask, keep_color)
    seg.canvas_img = canvas

    return seg


def _classify_zone(
    crop: Image.Image,
    paddle_ocr,
    doctr_model,
    is_scan: bool
) -> tuple[str, str, float]:
    """
    Classifie une zone en : 'text' | 'handwritten' | 'graphic'
    Retourne (kind, text_si_ocr, confidence).
    """
    w, h = crop.size

    # Zones très petites ou très larges → probable graphique
    if w * h < 600:
        return "graphic", "", 0.0
    aspect = w / max(h, 1)
    if aspect > 20 or aspect < 0.05:
        return "graphic", "", 0.0

    # ── Tentative OCR PaddleOCR ────────────────────────────────────────
    if paddle_ocr is not None:
        import numpy as np
        crop_np = np.array(crop.convert("RGB"))
        try:
            result = paddle_ocr.ocr(crop_np, cls=True)
            if result and result[0]:
                lines  = result[0]
                texts  = [l[1][0] for l in lines if l[1][1] > 0.4]
                confs  = [l[1][1] for l in lines if l[1][1] > 0.4]
                if texts:
                    avg_conf = sum(confs) / len(confs)
                    full_text = " ".join(texts)

                    # Confidence élevée → texte machine certain
                    if avg_conf > 0.75:
                        return "text", full_text, avg_conf

                    # Confidence moyenne sur scan → peut être manuscrit
                    if is_scan and avg_conf > 0.35:
                        kind = _doctr_handwritten(crop, doctr_model)
                        return kind, full_text if kind == "text" else "", avg_conf

                    # Confidence basse → graphique / manuscrit illisible
                    return "handwritten", "", avg_conf
        except Exception:
            pass

    # ── Fallback heuristique OpenCV ────────────────────────────────────
    return _heuristic_classify(crop)


def _doctr_handwritten(crop: Image.Image, doctr_model) -> str:
    """
    Utilise DocTR pour discriminer texte machine vs manuscrit.
    Retourne 'text' ou 'handwritten'.
    """
    if doctr_model is None:
        return _heuristic_classify(crop)[0]

    try:
        import numpy as np
        from doctr.io import DocumentFile
        from doctr.models import ocr_predictor
        import io, tempfile

        # DocTR attend un fichier image
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        buf.seek(0)

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp.write(buf.getvalue())
            tmp_path = tmp.name

        doc    = DocumentFile.from_images([tmp_path])
        result = doctr_model(doc)
        Path(tmp_path).unlink(missing_ok=True)

        # DocTR donne la géométrie des mots — variance de taille → manuscrit
        word_sizes = []
        for page in result.pages:
            for block in page.blocks:
                for line in block.lines:
                    for word in line.words:
                        geom = word.geometry
                        size = (geom[1][0] - geom[0][0]) * (geom[1][1] - geom[0][1])
                        word_sizes.append(size)

        if len(word_sizes) < 2:
            return "graphic"

        variance = np.var(word_sizes) / (np.mean(word_sizes) ** 2 + 1e-9)
        # Variance normalisée élevée → tailles irrégulières → manuscrit
        return "handwritten" if variance > 0.4 else "text"

    except Exception:
        return _heuristic_classify(crop)[0]


def _heuristic_classify(crop: Image.Image) -> tuple[str, str, float]:
    """
    Classification heuristique OpenCV sans modèle.
    Analyse la variance des tailles de composantes connexes.
    """
    import cv2
    gray   = np.array(crop.convert("L"))
    _, bw  = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    n_labels, _, stats, _ = cv2.connectedComponentsWithStats(bw, connectivity=8)
    if n_labels < 3:
        return "graphic", "", 0.0

    # Tailles des composantes (hors fond)
    areas_all   = stats[1:, cv2.CC_STAT_AREA]
    heights_all = stats[1:, cv2.CC_STAT_HEIGHT]
    widths_all  = stats[1:, cv2.CC_STAT_WIDTH]
    mask    = (areas_all > 5) & (areas_all < 5000)
    areas   = areas_all[mask]
    heights = heights_all[mask]
    widths  = widths_all[mask]

    if len(areas) < 3:
        return "graphic", "", 0.0

    hw_ratios = heights / (widths + 1e-3)
    ratio_std = np.std(hw_ratios)
    area_cv   = np.std(areas) / (np.mean(areas) + 1e-3)   # coefficient variation

    # Texte machine : composantes de taille et proportion homogènes
    if area_cv < 1.2 and ratio_std < 0.8:
        return "text", "", 0.5
    # Variance élevée → manuscrit ou graphique complexe
    if area_cv > 2.5:
        return "graphic", "", 0.3
    return "handwritten", "", 0.4


def _infer_style(
    crop: Image.Image,
    x0: int, y0: int, x1: int, y1: int,
    page_w: int, page_h: int
) -> str:
    """
    Infère le style typographique d'un bloc texte.
    Heuristiques simples sur position et taille relative.
    """
    bw = x1 - x0
    bh = y1 - y0

    # En-tête : dans le tiers supérieur + texte court
    if y1 < page_h * 0.15 and bw < page_w * 0.7:
        return "header"
    # Titre : grand bloc dans moitié sup + centré approximativement
    if y0 < page_h * 0.35 and bh > page_h * 0.03 and bw > page_w * 0.3:
        return "title"
    # Pied de page
    if y0 > page_h * 0.88:
        return "footer"
    # Corps par défaut
    return "body"


def _build_canvas(
    img_bgr: np.ndarray,
    text_mask: np.ndarray,
    gfx_mask:  np.ndarray,
    keep_color: bool
) -> Image.Image:
    """
    Construit le canvas = image originale avec zones texte et graphiques effacées.
    Les zones effacées sont remplacées par le fond interpolé (blanc pour N&B).
    """
    import cv2

    # Masque combiné des zones à effacer
    combined_mask = cv2.bitwise_or(text_mask, gfx_mask)

    # Dilater légèrement pour ne pas laisser de bord de glyphes
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    combined_mask = cv2.dilate(combined_mask, kernel, iterations=1)

    # Inpainting : reconstruit le fond sous les zones effacées
    canvas_bgr = cv2.inpaint(img_bgr, combined_mask, 5, cv2.INPAINT_TELEA)

    if keep_color:
        canvas_rgb = cv2.cvtColor(canvas_bgr, cv2.COLOR_BGR2RGB)
        return Image.fromarray(canvas_rgb)
    else:
        # N&B
        gray = cv2.cvtColor(canvas_bgr, cv2.COLOR_BGR2GRAY)
        return Image.fromarray(gray)


# ──────────────────────────────────────────────────────────────────────────────
# SINGLETONS OCR (init une seule fois par session)
# ──────────────────────────────────────────────────────────────────────────────

_paddle_instance = None
_doctr_instance  = None


def _get_paddle_ocr():
    global _paddle_instance
    if _paddle_instance is not None:
        return _paddle_instance
    if not _check_paddle():
        print("  ⚠  PaddleOCR absent — pip install paddlepaddle paddleocr")
        return None
    try:
        from paddleocr import PaddleOCR
        print("  Chargement PaddleOCR... (premier lancement = téléchargement modèles)")
        _paddle_instance = PaddleOCR(
            use_textline_orientation=True,
            lang="fr",
        )
        return _paddle_instance
    except Exception as e:
        print(f"  ⚠  PaddleOCR init échoué : {e}")
        return None


def _get_doctr_model():
    global _doctr_instance
    if _doctr_instance is not None:
        return _doctr_instance
    if not _check_doctr():
        return None
    try:
        from doctr.models import ocr_predictor
        print("  Chargement DocTR...")
        _doctr_instance = ocr_predictor(pretrained=True)
        return _doctr_instance
    except Exception as e:
        print(f"  ⚠  DocTR init échoué : {e}")
        return None




# ──────────────────────────────────────────────────────────────────────────────
# TRACE-I INTEGRATION — compression zones graphiques
# ──────────────────────────────────────────────────────────────────────────────

def _two_tone_png(img: Image.Image) -> bytes | None:
    """Zone noir et blanc (code-barres, QR, Aztec, signature, tampon) → PNG 1 bit sans perte ; sinon None.

    TRACE-I réinvente les motifs fins : un code-barres passé par MS-ILLM n'est plus lisible par un lecteur."""
    import io
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        flat = Image.new("RGBA", img.size, (255, 255, 255, 255))
        flat.alpha_composite(img)
        img = flat
    rgb = np.asarray(img.convert("RGB"), dtype=np.int16)
    if rgb.size == 0:
        return None
    sat = (rgb.max(axis=2) - rgb.min(axis=2))
    gray = rgb.mean(axis=2)
    # bords lissés à la mise en page : jusqu'à ~12 % de gris tolérés
    extremes = np.mean((gray < 70) | (gray > 185))
    if extremes < 0.88 or np.mean(sat > 60) > 0.03 or np.mean(gray < 70) < 0.03:
        return None
    bw = Image.fromarray(((gray > 128) * 255).astype(np.uint8)).convert("1")
    buf = io.BytesIO()
    bw.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _tracei_compress(img: Image.Image, work: Path) -> tuple[bytes, int]:
    """
    Compresse une image via TRACE-I (mode compact) si disponible.
    Retourne (bytes, codec) : codec 1=PNAK, 0=PNG fallback.
    """
    bw = _two_tone_png(img)
    if bw is not None:
        return bw, 0          # noir et blanc : PNG 1 bit, sans perte
    if not TRACE_I_VENV.exists() or not TRACE_I_PY.exists():
        return _img_to_png_bytes(img), 0

    import tempfile, io
    # Sauver image temp
    tmp_in  = work / f"_gfx_tmp_{id(img)}.png"
    tmp_out = work / f"_gfx_tmp_{id(img)}_out"
    tmp_out.mkdir(exist_ok=True)
    img.save(str(tmp_in))

    try:
        # Ne pas utiliser capture_output=True — crash avec certaines DLL CUDA
        # Rediriger stdout/stderr vers fichier temporaire
        result = subprocess.run(
            [str(TRACE_I_VENV), str(TRACE_I_PY),
             "encode", str(tmp_in),
             "--mode", "compact",
             "--out",  str(tmp_out)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=120
        )
        pnak_files = list(tmp_out.glob("*.pnak"))
        # Ignorer returncode — TRACE-I peut retourner 1 à cause du warning GPU
        # On vérifie uniquement que le .pnak existe et est non vide
        if pnak_files and pnak_files[0].stat().st_size > 10:
            pnak_bytes = pnak_files[0].read_bytes()
            tmp_in.unlink(missing_ok=True)
            return pnak_bytes, 1   # codec PNAK
    except Exception as e:
        print(f"    ⚠  TRACE-I échoué ({e}), fallback PNG")
    finally:
        tmp_in.unlink(missing_ok=True)

    return _img_to_png_bytes(img), 0   # fallback PNG


_TRACE_I_MODULE = None


def _load_trace_i_module():
    global _TRACE_I_MODULE
    if _TRACE_I_MODULE is not None:
        return _TRACE_I_MODULE
    if not TRACE_I_PY.is_file():
        raise RuntimeError("TRACE-I non disponible")
    import importlib.util

    spec = importlib.util.spec_from_file_location("pnak_trace_i", TRACE_I_PY)
    if spec is None or spec.loader is None:
        raise RuntimeError("Impossible de charger trace_i.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _TRACE_I_MODULE = mod
    return mod


def _tracei_decompress(img_bytes: bytes, work: Path) -> Image.Image:
    """
    Décompresse un petit .pnak (zone graphique) via TRACE-I.
    Retourne le proxy décodé — suffisant pour Typst (fit: stretch).
    """
    ti = _load_trace_i_module()
    tmp_pnak = work / f"_dec_{id(img_bytes)}.pnak"
    tmp_pnak.write_bytes(img_bytes)
    try:
        info = ti.load_pnak(tmp_pnak)
        img = ti.decode_full(info)       # taille d'origine, visages recollés au bon endroit
        return img.convert("RGBA") if img.mode != "RGBA" else img.copy()
    finally:
        tmp_pnak.unlink(missing_ok=True)


def _save_gfx_png(gfx_img_path: Path, codec: int, img_bytes: bytes, work: Path) -> bool:
    """Écrit un PNG valide pour Typst. Retourne False si la zone est ignorée."""
    import io

    if codec == 1:
        try:
            _tracei_decompress(img_bytes, work).save(str(gfx_img_path), "PNG")
            return gfx_img_path.stat().st_size > 8
        except Exception as exc:
            print(f"    ⚠  TRACE-I decode gfx : {exc}")
            return False
    try:
        Image.open(io.BytesIO(img_bytes)).save(str(gfx_img_path), "PNG")
        return gfx_img_path.stat().st_size > 8
    except Exception as exc:
        print(f"    ⚠  PNG gfx invalide : {exc}")
        return False


# ──────────────────────────────────────────────────────────────────────────────
# MODE ARCHIVE — fond unifié TRACE-I + texte xz
# ──────────────────────────────────────────────────────────────────────────────

# Résolution cible mode archive (portrait, pas de rotation)
ARCHIVE_H = 1080
ARCHIVE_W = 763   # A4 portrait dans 1080p


def _erase_text_from_image(img: Image.Image, text_blocks: list[dict],
                            raster_dpi: int = RASTER_DPI) -> Image.Image:
    """
    Efface les zones texte d'une image via inpainting OpenCV.
    Retourne l'image N&B avec les zones texte remplacées par le fond interpolé.
    """
    import cv2
    img_np  = np.array(img.convert("RGB"))
    img_bgr = cv2.cvtColor(img_np, cv2.COLOR_RGB2BGR)
    h, w    = img_bgr.shape[:2]

    # Masque des zones texte
    mask = np.zeros((h, w), dtype=np.uint8)
    for b in text_blocks:
        x0, y0, x1, y1 = b["bbox"]
        # Dilater légèrement pour capturer les bords de glyphes
        pad = 4
        x0 = max(0, x0 - pad)
        y0 = max(0, y0 - pad)
        x1 = min(w, x1 + pad)
        y1 = min(h, y1 + pad)
        mask[y0:y1, x0:x1] = 255

    # Inpainting TELEA
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    mask   = cv2.dilate(mask, kernel, iterations=1)
    result = cv2.inpaint(img_bgr, mask, 5, cv2.INPAINT_TELEA)

    gray = cv2.cvtColor(result, cv2.COLOR_BGR2GRAY)
    return Image.fromarray(gray)


def _clamp_archive(img: Image.Image) -> Image.Image:
    """
    Clamp pour mode archive : portrait → 763×1080, paysage → 1080×763.
    Pas de rotation — on respecte l'orientation originale.
    """
    w, h = img.size
    if h >= w:
        # Portrait : h → ARCHIVE_H
        scale = ARCHIVE_H / h
    else:
        # Paysage : w → ARCHIVE_H (côté long)
        scale = ARCHIVE_H / w
    nw = max(1, int(w * scale))
    nh = max(1, int(h * scale))
    return img.resize((nw, nh), Image.LANCZOS)


def encode_archive(
    input_path: Path,
    keep_color: bool = False,
    out_dir: Path = None,
    *,
    notice_stem: str | None = None,
) -> Path:
    """
    Mode archive TRACE-D :
    - Texte extrait + coords stockés en JSON xz
    - Fond (image sans texte) compressé en un seul .pnak via TRACE-I
    - Résultat : .dpnak très compact, restitution fidèle
    """
    input_path = Path(input_path)
    ext = input_path.suffix.lower()

    if ext in EXT_SKIP:
        print(f"⚠  {input_path.name} : tableur → TRACE-X directement")
        return None
    if ext not in EXT_ALL:
        print(f"⚠  Format non supporté : {ext}")
        return None

    out_dir = out_dir or OUTPUT
    out_dir.mkdir(parents=True, exist_ok=True)
    work = WORK / f"arc_{input_path.stem}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)

    size_orig = input_path.stat().st_size
    print(f"\n{'─'*55}")
    print(f"TRACE-D v2 — ENCODE ARCHIVE")
    print(f"  Source  : {input_path.name}  ({size_orig/1024:.1f} KB)")
    print(f"{'─'*55}")

    # ── 1. Normalisation PDF ──────────────────────────────────────
    print("\n[1/4] Normalisation → PDF")
    pdf_path, hint_scan = normalize_to_pdf(input_path, work)
    native  = is_pdf_native(pdf_path) and not hint_scan
    is_scan = hint_scan or not native
    print(f"  Source native : {'oui' if native else 'non (scan)'}")

    # ── 2. Extraction texte (coords en pixels RASTER_DPI) ─────────
    print("\n[2/4] Extraction texte")
    if native:
        native_pages = extract_native_blocks(pdf_path, dpi=RASTER_DPI)
        all_blocks = []
        page_dims  = []
        for pg in native_pages:
            dims = next((b for b in pg if b.get("__page_dims__")), None)
            if dims:
                page_dims.append({"w_pt": dims["w_pt"], "h_pt": dims["h_pt"]})
            else:
                page_dims.append({"w_pt": 595.28, "h_pt": 841.89})
            all_blocks.extend(b for b in pg if not b.get("__page_dims__"))
        print(f"  → {len(all_blocks)} blocs texte extraits (fitz)")
    else:
        # Scan : OCR PaddleOCR
        pages_img  = rasterize_pdf(pdf_path, dpi=RASTER_DPI)
        all_blocks = []
        page_dims  = [{"w_pt": 595.28, "h_pt": 841.89}] * len(pages_img)
        paddle_ocr = _get_paddle_ocr()
        for i, page_img in enumerate(pages_img):
            seg = segment_page(page_img, i, True, keep_color, native_blocks=None)
            all_blocks.extend(seg.text_blocks)
        print(f"  → {len(all_blocks)} blocs texte (OCR)")

    # ── 3. Rastériser + effacer texte + clamp archive ─────────────
    print("\n[3/4] Fond unifié → TRACE-I")
    pages_img_full = rasterize_pdf(pdf_path, dpi=RASTER_DPI)

    # Fusionner toutes les pages en une longue image (si multi-pages)
    if len(pages_img_full) == 1:
        full_img = pages_img_full[0]
    else:
        total_h = sum(p.size[1] for p in pages_img_full)
        max_w   = max(p.size[0] for p in pages_img_full)
        full_img = Image.new("RGB", (max_w, total_h), 255)
        y_off = 0
        for p in pages_img_full:
            full_img.paste(p, (0, y_off))
            y_off += p.size[1]

    # Zones noir et blanc (codes-barres, QR, Aztec, signatures) : gardées sans perte par-dessus le fond,
    # sinon le fond réduit à 763×1080 les rend illisibles
    overlays = []
    y_off = 0
    for i, page_img in enumerate(pages_img_full):
        try:
            nb = None
            if native:
                nb = [b for b in native_pages[i] if not b.get("__page_dims__")]
            seg = segment_page(page_img, i, not native, keep_color, native_blocks=nb)
            pw, ph = page_img.size
            for z in seg.gfx_zones:
                x0, y0, x1, y1 = z["bbox"]
                if (x1 - x0) * (y1 - y0) > 0.25 * pw * ph:
                    continue
                png = _two_tone_png(Image.open(io.BytesIO(z["img_bytes"])))
                if png:
                    overlays.append(([x0, y0 + y_off, x1, y1 + y_off], False, 0, png))
        except Exception as exc:  # noqa: BLE001
            print(f"  ⚠  zones noir et blanc page {i + 1} : {exc}")
        y_off += page_img.size[1]
    if overlays:
        print(f"  Zones noir et blanc gardées sans perte : {len(overlays)} "
              f"({sum(len(o[3]) for o in overlays) / 1024:.1f} KB)")

    # Effacer le texte
    print(f"  Effacement texte ({len(all_blocks)} blocs)...")
    fond = _erase_text_from_image(full_img, all_blocks)

    # Clamp archive 763×1080 sans rotation
    fond_clamped = _clamp_archive(fond)
    print(f"  Fond clampé : {fond_clamped.size[0]}×{fond_clamped.size[1]} px")

    # Sauver fond temporaire pour TRACE-I
    fond_path = work / "fond_archive.png"
    fond_clamped.save(str(fond_path))

    # TRACE-I encode
    if not TRACE_I_VENV.exists():
        print("  ⚠  TRACE-I absent — fallback PNG xz")
        import lzma
        pnak_bytes = lzma.compress(fond_path.read_bytes(), preset=6)
        codec = 0
    else:
        print("  TRACE-I encode...")
        proc = subprocess.Popen(
            [str(TRACE_I_VENV), str(TRACE_I_PY),
             "encode", str(fond_path),
             "--mode", "standard",
             "--out",  str(work)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        proc.wait(timeout=180)
        pnak_files = [f for f in work.glob("*.pnak") if f.stat().st_size > 10]
        if pnak_files:
            pnak_bytes = pnak_files[0].read_bytes()
            codec = 1
            print(f"  Fond .pnak : {len(pnak_bytes)/1024:.1f} KB")
        else:
            print("  ⚠  TRACE-I échec — fallback PNG xz")
            import lzma
            pnak_bytes = lzma.compress(fond_path.read_bytes(), preset=6)
            codec = 0

    # ── 4. Sérialisation .dpnak ────────────────────────────────────
    print("\n[4/4] Écriture .dpnak archive")

    text_json = json.dumps(all_blocks, ensure_ascii=False,
                           separators=(",", ":")).encode("utf-8")
    text_xz   = _xz_compress(text_json)
    print(f"  Texte : {len(text_json)/1024:.1f} KB → xz : {len(text_xz)/1024:.1f} KB")

    meta = {
        "source_name":   input_path.name,
        "source_format": ext,
        "pages":         len(pages_img_full) if not native else len(native_pages),
        "is_scan":       is_scan,
        "keep_color":    keep_color,
        "codec":         "TRACE-D-v2-archive",
        "n_text_blocks": len(all_blocks),
        "page_dims":     page_dims,
        "archive_size":  list(fond_clamped.size),   # (w, h) du fond clampé
        "archive_codec": codec,                     # 0=xz, 1=pnak
    }

    # Stocker le fond comme une seule zone graphique avec bbox couvrant tout
    w_arc, h_arc = fond_clamped.size
    gfx_single = [([0, 0, w_arc, h_arc], False, codec, pnak_bytes)] + overlays

    flags = FLAG_ARCHIVE
    if keep_color:
        flags |= FLAG_COLOR
    if is_scan:
        flags |= FLAG_SCANNED

    dpnak_path = out_dir / f"{notice_stem or input_path.stem}.dpnak"
    dpnak_write(
        dpnak_path, meta,
        pages_canvas=[],     # pas de canvas séparé en mode archive
        text_xz=text_xz,
        pages_gfx=[gfx_single],
        flags=flags,
        nb_pages=1,
    )

    shutil.rmtree(work, ignore_errors=True)

    size_out = dpnak_path.stat().st_size
    ratio    = size_out / size_orig * 100
    print(f"\n{'─'*55}")
    print(f"TRACE-D ENCODE ARCHIVE COMPLET")
    print(f"  Original  : {size_orig/1024:.1f} KB")
    print(f"  .dpnak    : {size_out/1024:.1f} KB  ({ratio:.1f}%)")
    print(f"  Notice    : {dpnak_path}")
    print(f"{'─'*55}")
    return dpnak_path

# ──────────────────────────────────────────────────────────────────────────────
# ENCODE
# ──────────────────────────────────────────────────────────────────────────────

def encode(
    input_path: Path,
    keep_color: bool = False,
    out_dir: Path = None,
    *,
    notice_stem: str | None = None,
) -> Path:
    input_path = Path(input_path)
    ext        = input_path.suffix.lower()

    if ext in EXT_SKIP:
        print(f"⚠  {input_path.name} : tableur → utiliser TRACE-X directement, TRACE-D non adapté.")
        return None

    if ext not in EXT_ALL:
        print(f"⚠  Format non supporté : {ext}")
        return None

    out_dir = out_dir or OUTPUT
    out_dir.mkdir(parents=True, exist_ok=True)
    work = WORK / f"enc_{input_path.stem}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)

    size_orig = input_path.stat().st_size
    print(f"\n{'─'*55}")
    print(f"TRACE-D v2 — ENCODE")
    print(f"  Source  : {input_path.name}  ({size_orig/1024:.1f} KB)")
    print(f"  Couleur : {'préservée' if keep_color else 'N&B (défaut)'}")
    print(f"{'─'*55}")

    # ── 1. Normalisation PDF ──────────────────────────────────────────────
    print("\n[1/4] Normalisation → PDF")
    pdf_path, hint_scan = normalize_to_pdf(input_path, work)

    # ── 2. Détection type source ──────────────────────────────────────────
    native = is_pdf_native(pdf_path) and not hint_scan
    is_scan = hint_scan or not native
    print(f"  Source native : {'oui (texte sélectionnable)' if native else 'non (scan / image)'}")

    # ── 3. Rastérisation + segmentation par page ──────────────────────────
    print("\n[2/4] Rastérisation + segmentation")
    pages_img = rasterize_pdf(pdf_path, dpi=RASTER_DPI)
    print(f"  → {len(pages_img)} page(s) à {RASTER_DPI} DPI")

    # Pour PDF natif : extraire texte directement via fitz
    native_pages = None
    if native:
        print("  Extraction texte natif fitz...")
        native_pages = extract_native_blocks(pdf_path, dpi=RASTER_DPI)
        n_total = sum(len(p) for p in native_pages)
        print(f"  → {n_total} blocs texte extraits")

    all_text_blocks  = []
    all_canvas_bytes = []
    all_gfx_zones    = []

    for i, page_img in enumerate(pages_img):
        print(f"  Page {i+1}/{len(pages_img)}...")
        nb = native_pages[i] if native_pages else None
        seg = segment_page(page_img, i, is_scan, keep_color, native_blocks=nb)

        # Canvas → jbig2
        canvas_path = work / f"canvas_p{i:03d}.png"
        # Réduire résolution canvas (150 DPI suffit)
        cw, ch = page_img.size
        scale  = CANVAS_DPI / RASTER_DPI
        canvas_small = seg.canvas_img.resize(
            (max(1, int(cw * scale)), max(1, int(ch * scale))),
            Image.LANCZOS
        )
        canvas_small.save(str(canvas_path))
        canvas_bytes = _jbig2_compress(canvas_path, work)
        all_canvas_bytes.append(canvas_bytes)

        # Texte — filtrer les marqueurs __page_dims__ internes
        all_text_blocks.extend(
            b for b in seg.text_blocks if not b.get("__page_dims__")
        )

        # Graphiques — compresser via TRACE-I si dispo
        gfx_tuples = []
        for z in seg.gfx_zones:
            img_bytes = z["img_bytes"]
            codec     = 0
            if TRACE_I_VENV.exists() and TRACE_I_PY.exists():
                try:
                    import io as _io
                    gfx_pil = Image.open(_io.BytesIO(img_bytes))
                    img_bytes, codec = _tracei_compress(gfx_pil, work)
                    if codec == 1:
                        print(f"    gfx → TRACE-I compact ({len(img_bytes)/1024:.1f} KB)")
                    else:
                        print(f"    gfx → noir et blanc sans perte ({len(img_bytes)/1024:.1f} KB)")
                except Exception as _e:
                    import traceback
                    print(f"    gfx TRACE-I échoué : {_e}")
                    traceback.print_exc()
            gfx_tuples.append((z["bbox"], z["is_handwritten"], codec, img_bytes))
        all_gfx_zones.append(gfx_tuples)

        n_text = len(seg.text_blocks)
        n_gfx  = len(seg.gfx_zones)
        n_chars = sum(len(b["text"]) for b in seg.text_blocks)
        print(f"    blocs texte: {n_text}  chars: {n_chars}  zones graphiques: {n_gfx}")

    # ── 4. Sérialisation .dpnak ───────────────────────────────────────────
    print("\n[3/4] Compression")
    text_json = json.dumps(all_text_blocks, ensure_ascii=False,
                           separators=(",", ":")).encode("utf-8")
    text_xz   = _xz_compress(text_json)
    print(f"  Texte JSON : {len(text_json)/1024:.1f} KB → xz : {len(text_xz)/1024:.1f} KB")

    flags = 0
    if keep_color:
        flags |= FLAG_COLOR
    if any(all_gfx_zones):
        flags |= FLAG_HAS_GFX
    if is_scan:
        flags |= FLAG_SCANNED

    # Récupérer les dims de page depuis native_pages si dispo
    page_dims = []
    if native_pages:
        for pg in native_pages:
            dims = next((b for b in pg if b.get("__page_dims__")), None)
            if dims:
                page_dims.append({"w_pt": dims["w_pt"], "h_pt": dims["h_pt"]})
            else:
                page_dims.append({"w_pt": 595.28, "h_pt": 841.89})
    else:
        page_dims = [{"w_pt": 595.28, "h_pt": 841.89}] * len(pages_img)

    meta = {
        "source_name":   input_path.name,
        "source_format": ext,
        "pages":         len(pages_img),
        "is_scan":       is_scan,
        "keep_color":    keep_color,
        "codec":         "TRACE-D-v2",
        "n_text_blocks": len(all_text_blocks),
        "n_gfx_total":   sum(len(g) for g in all_gfx_zones),
        "page_dims":     page_dims,
    }

    print("\n[4/4] Écriture .dpnak")
    dpnak_path = out_dir / f"{notice_stem or input_path.stem}.dpnak"
    dpnak_write(
        dpnak_path, meta,
        pages_canvas=all_canvas_bytes,
        text_xz=text_xz,
        pages_gfx=all_gfx_zones,
        flags=flags,
        nb_pages=len(pages_img),
    )

    shutil.rmtree(work, ignore_errors=True)

    size_out = dpnak_path.stat().st_size
    ratio    = size_out / size_orig * 100
    print(f"\n{'─'*55}")
    print(f"TRACE-D ENCODE COMPLET")
    print(f"  Original  : {size_orig/1024:.1f} KB")
    print(f"  .dpnak    : {size_out/1024:.1f} KB  ({ratio:.1f}%)")
    print(f"  Notice    : {dpnak_path}")
    if is_scan:
        print(f"  ⚠  Scan détecté — vérifier qualité OCR avec : py trace_d.py info <notice.dpnak>")
    print(f"{'─'*55}")
    return dpnak_path


# ──────────────────────────────────────────────────────────────────────────────
# DECODE — RESTORE
# ──────────────────────────────────────────────────────────────────────────────

def decode(dpnak_path: Path, fmt: str = "pdf", out_dir: Path = None):
    dpnak_path = Path(dpnak_path)
    data       = dpnak_read(dpnak_path)
    meta       = data["meta"]
    blocks     = data["text"]
    out_dir    = out_dir or dpnak_path.parent

    print(f"\n{'─'*55}")
    print(f"TRACE-D v2 — DECODE")
    print(f"  Source  : {meta.get('source_name', '?')}")
    print(f"  Pages   : {meta.get('pages', '?')}")
    print(f"  Format  : {fmt}")
    print(f"{'─'*55}")

    base = dpnak_path.stem

    if fmt == "pdf":
        if not TYPST.exists():
            print(f"✗ Typst absent : {TYPST}")
            print("  Télécharger : https://github.com/typst/typst/releases/latest")
            return
        out_path = out_dir / (base + "_restored.pdf")
        if data["flags"] & FLAG_ARCHIVE:
            print("  Mode archive détecté")
            _restore_typst_archive(data, out_path)
        else:
            _restore_typst(data, out_path)

    elif fmt == "docx":
        out_path = out_dir / (base + "_restored.docx")
        _restore_docx(data, out_path)

    else:
        print(f"Format inconnu : {fmt}")
        return

    size = out_path.stat().st_size if out_path.exists() else 0
    print(f"\n{'─'*55}")
    print(f"TRACE-D DECODE COMPLET")
    print(f"  Restauré : {out_path.name}  ({size/1024:.1f} KB)")
    print(f"{'─'*55}")


def _restore_typst(data: dict, out_path: Path):
    """
    Reconstruit un PDF via Typst avec positionnement absolu (place()).
    Chaque bloc texte et zone graphique est replacé à ses coords d'origine.
    """
    meta     = data["meta"]
    blocks   = data["text"]
    nb_pages = data["nb_pages"]
    work     = WORK / "decode_tmp"
    work.mkdir(parents=True, exist_ok=True)

    px_to_pt = 72.0 / RASTER_DPI   # pixels encode → points Typst

    def esc(s):
        return (s
            .replace("\\", "\\\\").replace("#", "\\#")
            .replace("@", "#\"@\"").replace("<", "\\<")
            .replace(">", "\\>").replace("$", "\\$")
            .replace("*", "\\*").replace("_", "\\_")
            .replace("`", "\\`").replace("\n", " "))

    def px(n):
        return f"{n * px_to_pt:.2f}pt"

    pages_blocks = {}
    for b in blocks:
        pages_blocks.setdefault(b.get("page", 0), []).append(b)

    lines = [
        '#set text(font: "Arial", size: 9pt, lang: "fr")',
        '#set par(justify: false, leading: 0.55em, spacing: 0pt)',
        '',
    ]

    for page_idx in range(nb_pages):
        if page_idx > 0:
            lines.append('')

        canv_bytes = data["canvas"].get(page_idx)
        canv_png   = None

        # Dimensions de page depuis meta (stockées à l'encode depuis fitz)
        page_dims  = meta.get("page_dims", [])
        if page_idx < len(page_dims):
            page_w_pt = page_dims[page_idx]["w_pt"]
            page_h_pt = page_dims[page_idx]["h_pt"]
        else:
            page_w_pt = 595.28
            page_h_pt = 841.89

        if canv_bytes:
            canv_path = work / f"canvas_{page_idx:03d}.bin"
            canv_path.write_bytes(canv_bytes)
            canv_png  = work / f"canvas_{page_idx:03d}.png"
            _jbig2_to_png(canv_path, canv_png)

        lines.append(f'#page(width: {page_w_pt:.2f}pt, height: {page_h_pt:.2f}pt, margin: 0pt)[')

        if canv_png and canv_png.exists():
            lines.append(f'  #place(top + left, dx: 0pt, dy: 0pt)[#image("{canv_png.name}", width: {page_w_pt:.2f}pt, height: {page_h_pt:.2f}pt, fit: "stretch")]')

        for b in pages_blocks.get(page_idx, []):
            text = b.get("text", "").strip()
            if not text:
                continue
            bbox  = b.get("bbox", [0, 0, 100, 20])
            x0, y0, x1, y1 = bbox
            bw = max(1, x1 - x0)
            bh = max(1, y1 - y0)
            style  = b.get("style", "body")
            weight = "bold" if style in ("title", "header") else "regular"

            # Estimer taille fonte depuis hauteur bloc / nb lignes
            n_lines = max(1, text.count("\n") + 1)
            # hauteur par ligne en pixels → pt, avec facteur 0.72 (leading)
            line_h_pt = (bh * px_to_pt) / n_lines * 0.78
            # Borner entre 6pt et 14pt
            fsize_val = max(6.0, min(14.0, line_h_pt))
            fsize = f"{fsize_val:.1f}pt"

            # Remplacer les sauts de ligne par des espaces pour éviter overflow vertical
            e = esc(text.replace("\n", " "))
            # Largeur = jusqu'au bord droit de la page, pas au-delà
            # bw natif fitz + marge, mais jamais au-delà de la page
            page_w_px = int(page_w_pt / px_to_pt)
            bw_ext = min(int(bw * 1.20), max(10, page_w_px - x0))
            # Garder les sauts de ligne du texte original
            e_multiline = esc(text)   # text non modifié avec \n
            lines.append(
                f'  #place(top + left, dx: {px(x0)}, dy: {px(y0)})[' +
                f'#block(width: {px(bw_ext)}, inset: 0pt, clip: true)[' +
                f'#text(size: {fsize}, weight: "{weight}")[{e_multiline}]]]')

        gfx_list = data["gfx"].get(page_idx, [])
        for gi, zone in enumerate(gfx_list):
            if isinstance(zone, dict):
                bbox      = zone.get("bbox", [0, 0, 100, 100])
                codec     = zone.get("codec", 0)
                img_bytes = zone.get("img_bytes", b"")
            else:
                bbox, codec, img_bytes = [0, 0, 200, 200], 0, zone

            x0, y0, x1, y1 = bbox
            bw = max(1, x1 - x0)
            bh = max(1, y1 - y0)
            gfx_img_path = work / f"gfx_{page_idx:03d}_{gi:02d}.png"

            if not _save_gfx_png(gfx_img_path, codec, img_bytes, work):
                continue

            if gfx_img_path.is_file() and gfx_img_path.stat().st_size > 0:
                lines.append(
                    f'  #place(top + left, dx: {px(x0)}, dy: {px(y0)})[' +
                    f'#image("{gfx_img_path.name}", width: {px(bw)}, height: {px(bh)}, fit: "stretch")]')

        lines.append(']')

    typ_content = "\n".join(lines)
    typ_path    = work / (out_path.stem + ".typ")
    typ_path.write_text(typ_content, encoding="utf-8-sig")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    print("  Compilation Typst...")
    result = subprocess.run(
        [str(TYPST), "compile", str(typ_path.resolve()), str(out_path.resolve())],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(work)
    )
    if result.returncode != 0:
        print(f"  Typst erreur :\n{result.stderr[:800]}")
        print(f"  .typ conservé : {typ_path}")
        raise RuntimeError("Typst compilation failed")
    if result.stderr:
        print(f"  Typst warnings : {result.stderr[:200]}")

    shutil.rmtree(work, ignore_errors=True)


def _jbig2_to_png(jbig2_path: Path, out_path: Path):
    """Convertit un fichier jbig2 → PNG. Utilise Pillow ou ghostscript."""
    try:
        # Pillow ne lit pas le jbig2 brut directement — on passe par fitz
        import fitz
        doc = fitz.open(str(jbig2_path))
        if doc.page_count > 0:
            pix = doc[0].get_pixmap()
            pix.save(str(out_path))
            doc.close()
            return
    except Exception:
        pass
    # Si jbig2 pas lisible → copier le canvas comme PNG brut si c'est un PNG
    if jbig2_path.read_bytes()[:4] == b'\x89PNG':
        shutil.copy(jbig2_path, out_path)



def _restore_typst_archive(data: dict, out_path: Path):
    """
    Restitution mode archive :
    - Décode le fond .pnak → image de fond
    - Replacer le texte par-dessus aux coords
    - Upscale coords texte depuis résolution fitz → résolution archive
    """
    meta      = data["meta"]
    blocks    = data["text"]
    work      = WORK / "decode_arc_tmp"
    work.mkdir(parents=True, exist_ok=True)

    page_dims = meta.get("page_dims", [{"w_pt": 595.28, "h_pt": 841.89}])
    page_w_pt = page_dims[0]["w_pt"]
    page_h_pt = page_dims[0]["h_pt"]

    # Coords texte sont en pixels RASTER_DPI → pt PDF natifs
    # x_pt = x_px / RASTER_DPI * 72  (identique au mode searchable)
    px_to_pt = 72.0 / RASTER_DPI

    arc_w = meta.get("archive_size", [763, 1080])[0]
    arc_h = meta.get("archive_size", [763, 1080])[1]

    def esc(s):
        return (s
            .replace("\\", "\\\\").replace("#", "\\#")
            .replace("@", "#\"@\"").replace("<", "\\<")
            .replace(">", "\\>").replace("$", "\\$")
            .replace("*", "\\*").replace("_", "\\_")
            .replace("`", "\\`").replace("\n", " "))

    def px(n):
        return f"{n * px_to_pt:.2f}pt"

    # Décoder le fond
    gfx_list = data["gfx"].get(0, [])
    fond_img  = None
    if gfx_list:
        zone      = gfx_list[0]
        codec     = zone.get("codec", 0)
        img_bytes = zone.get("img_bytes", b"")
        if codec == 1:
            try:
                fond_img = _tracei_decompress(img_bytes, work)
                print(f"  Fond décodé TRACE-I : {fond_img.size}")
            except Exception as e:
                print(f"  ⚠  TRACE-I decode fond : {e}")
        else:
            import lzma, io
            try:
                png_bytes = lzma.decompress(img_bytes)
                fond_img  = Image.open(io.BytesIO(png_bytes)).copy()
            except Exception:
                fond_img = Image.open(io.BytesIO(img_bytes)).copy()

    if fond_img:
        # Upscaler le fond décodé à la taille archive cible (763×1080)
        if fond_img.size != (arc_w, arc_h):
            print(f"  Upscale fond {fond_img.size} → {arc_w}×{arc_h}")
            fond_img = fond_img.resize((arc_w, arc_h), Image.LANCZOS)
        fond_path = work / "fond_decoded.png"
        fond_img.save(str(fond_path))
    
    # Construire le .typ avec positionnement absolu
    lines = [
        '#set text(font: "Arial", size: 9pt, lang: "fr")',
        '#set par(justify: false, leading: 0.55em, spacing: 0pt)',
        '',
        f'#page(width: {page_w_pt:.2f}pt, height: {page_h_pt:.2f}pt, margin: 0pt)[',
    ]

    # Fond en background
    if fond_img and fond_path.exists():
        lines.append(
            f'  #place(top + left, dx: 0pt, dy: 0pt)[' +
            f'#image("{fond_path.name}", width: {page_w_pt:.2f}pt, ' +
            f'height: {page_h_pt:.2f}pt, fit: "stretch")]')

    # Zones noir et blanc sans perte (codes-barres…) par-dessus le fond
    for k, zone in enumerate(gfx_list[1:] if gfx_list else []):
        try:
            zb = zone.get("img_bytes", b"")
            if zb[:8] != b"\x89PNG\r\n\x1a\n":
                continue
            zp = work / f"zone_{k}.png"
            zp.write_bytes(zb)
            x0, y0, x1, y1 = zone["bbox"]
            lines.append(
                f'  #place(top + left, dx: {px(x0)}, dy: {px(y0)})[' +
                f'#image("{zp.name}", width: {px(x1 - x0)}, height: {px(y1 - y0)}, fit: "stretch")]')
        except Exception as e:  # noqa: BLE001
            print(f"  ⚠  zone {k} : {e}")

    # Texte repositionné
    for b in blocks:
        text = b.get("text", "").strip()
        if not text:
            continue
        x0, y0, x1, y1 = b["bbox"]
        bw    = max(1, x1 - x0)
        bh    = max(1, y1 - y0)
        style = b.get("style", "body")
        weight = "bold" if style in ("title", "header") else "regular"
        n_lines   = max(1, text.count("\n") + 1)
        line_h_pt = (bh * px_to_pt) / n_lines * 0.78
        fsize_val = max(6.0, min(14.0, line_h_pt))
        fsize = f"{fsize_val:.1f}pt"
        page_w_px = int(page_w_pt / 72.0 * RASTER_DPI)
        bw_ext = min(int(bw * 1.20), max(10, page_w_px - x0))
        e = esc(text)
        lines.append(
            f'  #place(top + left, dx: {px(x0)}, dy: {px(y0)})[' +
            f'#block(width: {px(bw_ext)}, inset: 0pt, clip: true)[' +
            f'#text(size: {fsize}, weight: "{weight}")[{e}]]]')

    lines.append(']')

    typ_content = "\n".join(lines)
    typ_path    = work / (out_path.stem + ".typ")
    typ_path.write_text(typ_content, encoding="utf-8-sig")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    print("  Compilation Typst...")
    result = subprocess.run(
        [str(TYPST), "compile", str(typ_path.resolve()), str(out_path.resolve())],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(work)
    )
    if result.returncode != 0:
        print(f"  Typst erreur :\n{result.stderr[:800]}")
        raise RuntimeError("Typst compilation failed")
    if result.stderr:
        print(f"  Typst warnings : {result.stderr[:200]}")
    shutil.rmtree(work, ignore_errors=True)


def _restore_docx(data: dict, out_path: Path):
    """Reconstruit un DOCX depuis les blocs texte et zones graphiques."""
    from docx import Document
    from docx.shared import Pt, Cm
    import io

    meta     = data["meta"]
    blocks   = data["text"]
    nb_pages = data["nb_pages"]

    doc = Document()
    for section in doc.sections:
        section.top_margin    = Cm(1.5)
        section.bottom_margin = Cm(1.5)
        section.left_margin   = Cm(2)
        section.right_margin  = Cm(2)

    pages_blocks: dict[int, list] = {}
    for b in blocks:
        pages_blocks.setdefault(b.get("page", 0), []).append(b)

    for page_idx in range(nb_pages):
        if page_idx > 0:
            doc.add_page_break()

        # Zones graphiques en tête de page
        for gfx_bytes in data["gfx"].get(page_idx, []):
            try:
                buf = io.BytesIO(gfx_bytes)
                doc.add_picture(buf, width=Cm(6))
            except Exception:
                pass

        # Blocs texte
        for b in pages_blocks.get(page_idx, []):
            text  = b.get("text", "").strip()
            style = b.get("style", "body")
            if not text:
                continue
            para = doc.add_paragraph(text)
            para.paragraph_format.space_after  = Pt(2)
            para.paragraph_format.space_before = Pt(2)
            for run in para.runs:
                run.font.size = Pt(12) if style in ("title", "header") else Pt(10)
                run.bold      = style in ("title", "header")

    doc.save(str(out_path))


# ──────────────────────────────────────────────────────────────────────────────
# INFO
# ──────────────────────────────────────────────────────────────────────────────

def info(dpnak_path: Path):
    data  = dpnak_read(Path(dpnak_path))
    meta  = data["meta"]
    flags = data["flags"]

    print(f"\n{'─'*55}")
    print(f"TRACE-D .dpnak — INFO")
    print(f"  Fichier    : {dpnak_path}")
    print(f"  Version    : {data['version']}")
    print(f"  Source     : {meta.get('source_name', '?')}  ({meta.get('source_format', '?')})")
    print(f"  Pages      : {data['nb_pages']}")
    print(f"  Codec      : {meta.get('codec', '?')}")
    print(f"  Scan       : {'oui' if flags & FLAG_SCANNED else 'non'}")
    print(f"  Couleur    : {'préservée' if flags & FLAG_COLOR else 'N&B'}")
    print(f"  Blocs texte: {meta.get('n_text_blocks', len(data['text']))}")
    print(f"  Zones gfx  : {meta.get('n_gfx_total', sum(len(v) for v in data['gfx'].values()))}")
    print(f"  Canvas     : {len(data['canvas'])} page(s)")
    print(f"{'─'*55}")

    if data["text"]:
        print("\n  Aperçu texte extrait (50 premiers blocs) :")
        for b in data["text"][:50]:
            conf = b.get("confidence", 0)
            pg   = b.get("page", 0)
            styl = b.get("style", "")
            txt  = b.get("text", "")[:80]
            print(f"    [p{pg+1}][{styl:6}][conf={conf:.2f}] {txt}")


# ──────────────────────────────────────────────────────────────────────────────
# BATCH
# ──────────────────────────────────────────────────────────────────────────────

def batch(folder: Path, keep_color: bool = False, out_dir: Path = None):
    folder = Path(folder)
    files  = [f for f in folder.rglob("*") if f.suffix.lower() in EXT_ALL]
    skip   = [f for f in folder.rglob("*") if f.suffix.lower() in EXT_SKIP]

    print(f"\nBATCH : {len(files)} fichiers à encoder, {len(skip)} ignorés (→ TRACE-X)")
    if skip:
        print("  Ignorés : " + ", ".join(f.name for f in skip[:10]))

    ok = err = 0
    for i, f in enumerate(files, 1):
        print(f"\n[{i}/{len(files)}] {f.name}")
        try:
            encode(f, keep_color=keep_color, out_dir=out_dir)
            ok += 1
        except Exception as e:
            print(f"  ERREUR : {e}")
            err += 1

    print(f"\nBATCH TERMINÉ : {ok} OK, {err} erreurs")


# ──────────────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="TRACE-D v2 — archivage de documents administratifs et scannés"
    )
    sub = parser.add_subparsers(dest="cmd")

    p_enc = sub.add_parser("encode",  help="Encoder un document → .dpnak")
    p_enc.add_argument("input")
    p_enc.add_argument("--color",   action="store_true", help="Conserver la couleur")
    p_enc.add_argument("--archive", action="store_true", help="Mode archive (fond TRACE-I + texte xz)")
    p_enc.add_argument("--out",     default=None)
    p_enc.add_argument(
        "--notice-stem",
        default=None,
        help="Nom de la notice sans extension (défaut : nom du fichier source)",
    )

    p_dec = sub.add_parser("decode",  help="Restaurer depuis .dpnak")
    p_dec.add_argument("input")
    p_dec.add_argument("--format", default="pdf", choices=["pdf", "docx"])
    p_dec.add_argument("--out",    default=None)

    p_bat = sub.add_parser("batch",   help="Encoder un dossier entier")
    p_bat.add_argument("input")
    p_bat.add_argument("--color", action="store_true")
    p_bat.add_argument("--out",   default=None)

    p_inf = sub.add_parser("info",    help="Inspecter une notice .dpnak")
    p_inf.add_argument("input")

    sub.add_parser("status", help="Vérifier les outils disponibles")

    args = parser.parse_args()

    if args.cmd == "encode":
        out = Path(args.out) if args.out else None
        if args.archive:
            encode_archive(
                Path(args.input),
                keep_color=args.color,
                out_dir=out,
                notice_stem=args.notice_stem,
            )
        else:
            encode(
                Path(args.input),
                keep_color=args.color,
                out_dir=out,
                notice_stem=args.notice_stem,
            )

    elif args.cmd == "decode":
        out = Path(args.out) if args.out else None
        decode(Path(args.input), fmt=args.format, out_dir=out)

    elif args.cmd == "batch":
        out = Path(args.out) if args.out else None
        batch(Path(args.input), keep_color=args.color, out_dir=out)

    elif args.cmd == "info":
        info(Path(args.input))

    elif args.cmd == "status":
        status()

    else:
        print("TRACE-D v2 — archivage de documents administratifs et scannés")
        print()
        print("  encode  <fichier>            [--color] [--out <dossier>]")
        print("  decode  <fichier.dpnak>      [--format pdf|docx] [--out <dossier>]")
        print("  batch   <dossier>            [--color] [--out <dossier>]")
        print("  info    <fichier.dpnak>      Inspecter la notice")
        print("  status                       Vérifier les outils")
        print()
        print("  Formats supportés en entrée :")
        print("    PDF, images (jpg/png/tiff/bmp/webp), Office (docx/pptx/odt)")
        print("    XLSX → TRACE-X directement (pas TRACE-D)")


if __name__ == "__main__":
    main()
