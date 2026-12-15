"""
trace_e.py — TRACE-E v1 : EPUB natif (sans PDF intermédiaire)
================================================================

Pipeline encode :
    EPUB (zip) → décompression structure OCF
              → texte (HTML/CSS/OPF/NCX/XML) : xz, d'un seul bloc
              → PNG/WebP/BMP/GIF lourds     : TRACE-I (.pnak)
              → JPEG                        : stockage ou xz si gain
              → polices / binaire           : xz
              → notice .epnak (zip + manifest.json)

Pipeline decode :
    .epnak → manifest → décompression par entrée → reconstitution EPUB OCF

Outils attendus (portable, tools/) :
    trace_i/trace_i.py (images)
    xz/xz.exe (fallback texte)

CLI :
    py trace_e.py encode  <fichier.epub>  [--img-mode standard]
    py trace_e.py decode  <fichier.epnak> [--out <dir>]
    py trace_e.py info    <fichier.epnak>
    py trace_e.py status
"""

from __future__ import annotations

import argparse
import json
import lzma
import shutil
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from PIL import Image

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from pnakotus.paths import WORK as _WORK, codec_script, python_exe, tool as _pnak_tool, venv_python  # noqa: E402
from pnakotus.safe_paths import safe_join, writable_path  # noqa: E402

TRACE_I_PY = codec_script("trace_i", "trace_i.py")
TRACE_I_VENV = Path(python_exe())
XZ_EXE = _pnak_tool("xz", "xz.exe")

WORK = _WORK / "trace_e"
OUTPUT = _WORK / "trace_e_out"
WORK.mkdir(parents=True, exist_ok=True)
OUTPUT.mkdir(parents=True, exist_ok=True)

EPUB_INPUT_EXT = {".epub"}

# Fichiers traités en compression sémantique (texte / markup)
TEXT_SUFFIXES = {
    ".html", ".xhtml", ".htm", ".css", ".opf", ".ncx", ".xml", ".svg", ".js",
}
# Images raster → TRACE-I si assez grosses
IMAGE_TRACEI = {".png", ".webp", ".bmp", ".gif"}
IMAGE_JPEG = {".jpg", ".jpeg"}
FONT_SUFFIXES = {".ttf", ".otf", ".woff", ".woff2", ".eot"}

# Images min pour TRACE-I (évite le overhead sur icônes)
TRACEI_MIN_BYTES = 12_000

EPNAK_FORMAT = "TRACE-E"
EPNAK_VERSION = 3          # v3 : texte d'un bloc en PPMd quand il gagne (« ppmd-solid ») ; v1 et v2 se relisent
SOLID_PAYLOAD = "payload/text.xz"
SOLID_PPMD_PAYLOAD = "payload/text.ppmd"
# PPMd (variante H, celle de 7-Zip) : fait pour le texte, ~16 % sous xz sur un livre (Lovecraft : 19,6 → 16,3 Ko).
# Réglages écrits dans la notice : une notice reste lisible si on les change plus tard.
PPMD_ORDER = 8
PPMD_MEM = 64 << 20


def _ppmd_compress(data: bytes, order: int = PPMD_ORDER, mem: int = PPMD_MEM) -> bytes | None:
    try:
        import pyppmd
    except ImportError:
        return None                         # pyppmd absent : le texte reste en xz
    enc = pyppmd.Ppmd7Encoder(order, mem)
    return enc.encode(data) + enc.flush()


def _ppmd_decompress(data: bytes, size: int, order: int, mem: int) -> bytes:
    try:
        import pyppmd
    except ImportError as exc:
        raise RuntimeError("Notice TRACE-E en PPMd : installer pyppmd (requirements.txt)") from exc
    return pyppmd.Ppmd7Decoder(order, mem).decode(data, size)


def run(cmd: list, cwd: Path | None = None, timeout: int | None = None) -> subprocess.CompletedProcess:
    cmd = list(cmd)
    if cmd and cmd[0] in ("py", "python", "pythonw"):
        cmd[0] = str(python_exe())
    print("RUN:", *cmd)
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        check=True,
        timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )


def _xz_compress(data: bytes) -> bytes:
    try:
        return lzma.compress(data, preset=6)
    except Exception:
        pass
    if XZ_EXE.is_file():
        r = subprocess.run(
            [str(XZ_EXE), "-6", "-c", "-"],
            input=data,
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if r.returncode == 0 and r.stdout:
            return r.stdout
    return lzma.compress(data, preset=6)


def _xz_decompress(data: bytes) -> bytes:
    try:
        return lzma.decompress(data)
    except Exception:
        pass
    if XZ_EXE.is_file():
        r = subprocess.run(
            [str(XZ_EXE), "-d", "-c", "-"],
            input=data,
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if r.returncode == 0 and r.stdout:
            return r.stdout
    return lzma.decompress(data)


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


# Niveaux de qualité des illustrations : les mêmes que TRACE-B (profil TRACE-I, pleine taille, lissage).
# Le lissage (pensé pour les photos) efface le trait des dessins : jamais pour un livre.
BOOK_LEVELS = {
    "high_fidelity": ("high_fidelity", True,  False),   # archive : au plus près de l'original
    "standard":      ("standard",      True,  False),   # HD : quasi identique, le réglage par défaut
    "balanced":      ("standard",      False, False),   # fond codé à ×0,7
    "compact":       ("compact",       False, False),
    "aggressive":    ("aggressive",    False, False),
    "low":           ("low",           False, False),
}
SMALL_IMAGE_PX = 350 * 350     # en dessous : image gardée telle quelle (logo, ornement), TRACE-I n'y gagne rien
_ALPHA_MAGIC = b"PNKA"          # pnak + masque de transparence sans perte


def _has_alpha(im: Image.Image) -> bool:
    if "A" not in im.getbands() and not (im.mode == "P" and "transparency" in im.info):
        return False
    return im.convert("RGBA").getchannel("A").getextrema()[0] < 250


def _tracei_compress_file(img_path: Path, work: Path, mode: str) -> tuple[bytes, str]:
    """Compresse une image via TRACE-I, dans ce processus (modèle chargé une fois pour tout le livre).
    Retourne (payload, codec_tag) : « pnak », ou « pnak_alpha » pour une image détourée (couleurs sur fond
    blanc par TRACE-I + transparence d'origine en PNG sans perte, recollée au décodage)."""
    import io

    ti_mode, full, liss = BOOK_LEVELS.get(mode, BOOK_LEVELS["standard"])
    out_dir = work / f"ti_{img_path.stem}"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        ti = _load_trace_i_module()
        src = img_path
        alpha_png = b""
        with Image.open(img_path) as im:
            im.load()
            if _has_alpha(im):
                rgba = im.convert("RGBA")
                flat = Image.new("RGB", rgba.size, "white")
                flat.paste(rgba, mask=rgba.getchannel("A"))
                src = out_dir / f"{img_path.stem}_flat.png"
                flat.save(src, "PNG")
                buf = io.BytesIO()
                rgba.getchannel("A").save(buf, "PNG", optimize=True)
                alpha_png = buf.getvalue()
        pnak = ti.encode(src, out_dir, ti_mode, notice_stem=img_path.stem, lissage=liss, pleine_taille=full)
        data = Path(pnak).read_bytes()
        if len(data) > 10:
            if alpha_png:
                return _ALPHA_MAGIC + len(data).to_bytes(4, "big") + data + alpha_png, "pnak_alpha"
            return data, "pnak"
    except Exception as exc:  # noqa: BLE001
        print(f"  ⚠  TRACE-I ({img_path.name}) : {exc}")
    raw = img_path.read_bytes()
    xz = _xz_compress(raw)
    if len(xz) < len(raw):
        return xz, "xz"
    return raw, "store"


def _tracei_decompress_to_path(payload: bytes, work: Path, out_path: Path) -> None:
    import io

    ti = _load_trace_i_module()
    alpha = None
    if payload[:4] == _ALPHA_MAGIC:
        n = int.from_bytes(payload[4:8], "big")
        alpha = Image.open(io.BytesIO(payload[8 + n:]))
        alpha.load()
        payload = payload[8:8 + n]
    tmp_pnak = work / f"_dec_{id(payload)}.pnak"
    tmp_pnak.write_bytes(payload)
    try:
        info = ti.load_pnak(tmp_pnak)
        img = ti.decode_full(info)       # taille d'origine, visages recollés au bon endroit
        if alpha is not None:
            img = img.convert("RGB").resize(alpha.size) if img.size != alpha.size else img.convert("RGB")
            img.putalpha(alpha.convert("L"))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        suf = out_path.suffix.lower()
        if suf in (".jpg", ".jpeg"):
            img.convert("RGB").save(out_path, "JPEG", quality=95)
        elif suf == ".webp":
            img.save(out_path, "WEBP", quality=95)
        elif suf == ".gif":
            img.save(out_path, "GIF")
        elif suf == ".bmp":
            img.convert("RGB").save(out_path, "BMP")
        else:
            img.save(out_path, "PNG")
    finally:
        tmp_pnak.unlink(missing_ok=True)


def _cover_paths(root: Path, paths: list[str]) -> set[str]:
    """Image(s) de couverture déclarées dans l'OPF (EPUB 2 : meta name="cover" ; EPUB 3 : cover-image)."""
    import posixpath
    import re

    found: set[str] = set()
    for opf in [p for p in paths if p.lower().endswith(".opf")]:
        try:
            txt = (root / opf).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        base = posixpath.dirname(opf)
        items = {}
        for tag in re.findall(r"<item\b[^>]*>", txt):
            iid = re.search(r'\bid="([^"]+)"', tag)
            href = re.search(r'\bhref="([^"]+)"', tag)
            if href:
                full = posixpath.normpath(posixpath.join(base, href.group(1)))
                if iid:
                    items[iid.group(1)] = full
                if "cover-image" in tag:
                    found.add(full)
        for m in re.findall(r'<meta\b[^>]*name="cover"[^>]*>', txt):
            c = re.search(r'content="([^"]+)"', m)
            if c and c.group(1) in items:
                found.add(items[c.group(1)])
    return found & set(paths)


def _classify_member(name: str, size: int) -> str:
    low = name.lower()
    if low == "mimetype":
        return "mimetype"
    suf = Path(low).suffix
    if suf in TEXT_SUFFIXES:
        return "text"
    if suf in IMAGE_TRACEI:
        return "image_tracei" if size >= TRACEI_MIN_BYTES else "binary"
    if suf in IMAGE_JPEG:
        # comme les autres images : TRACE-I si l'image est assez grosse (gardé seulement si plus petit)
        return "image_tracei" if size >= TRACEI_MIN_BYTES else "jpeg"
    if suf in FONT_SUFFIXES:
        return "binary"
    return "binary"


def _unpack_epub(epub: Path, dest: Path) -> list[dict]:
    """Extrait l'EPUB et retourne la liste des membres (hors répertoires)."""
    dest.mkdir(parents=True, exist_ok=True)
    members: list[dict] = []
    with zipfile.ZipFile(epub, "r") as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            rel = info.filename.replace("\\", "/")
            out = safe_join(dest, rel)                 # EPUB piégé : pas d'écriture hors du dossier
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(z.read(info.filename))
            members.append({
                "path": rel,
                "size": info.file_size,
                "zip_compress": info.compress_type,
            })
    return members


def _xz_baseline(raw: bytes) -> tuple[bytes, str]:
    xz = _xz_compress(raw)
    if len(xz) < len(raw):
        return xz, "xz"
    return raw, "store"


def _compress_entry(
    src_file: Path,
    category: str,
    work: Path,
    *,
    img_mode: str,
) -> tuple[bytes, str]:
    """Retourne (payload_bytes, codec_tag)."""
    raw = src_file.read_bytes()
    cat = category

    if cat == "mimetype":
        return raw, "store"

    if cat == "text":
        return _xz_baseline(raw)

    if cat == "image_tracei":
        try:
            with Image.open(src_file) as im:
                small = im.size[0] * im.size[1] < SMALL_IMAGE_PX
        except Exception:  # noqa: BLE001
            small = True
        if small:                                   # logo, ornement : gardé tel quel, sans perte
            xz = _xz_compress(raw)
            return (xz, "xz") if len(xz) < len(raw) * 0.98 else (raw, "store")
        payload, tag = _tracei_compress_file(src_file, work, img_mode)
        if tag in ("pnak", "pnak_alpha") and len(payload) < len(raw):
            print(f"  TRACE-I {src_file.name}: {len(raw)} -> {len(payload)} B")
            return payload, tag
        xz = _xz_compress(raw)
        if len(xz) < len(raw):
            return xz, "xz"
        return raw, "store"

    if cat == "jpeg":
        xz = _xz_compress(raw)
        if len(xz) < len(raw) * 0.98:
            return xz, "xz"
        return raw, "store"

    # binary / fonts
    xz = _xz_compress(raw)
    if len(xz) < len(raw):
        return xz, "xz"
    return raw, "store"


def _payload_ext(codec: str) -> str:
    return {
        "xz": "xz",
        "pnak": "pnak",
        "pnak_alpha": "pnak",
        "store": "raw",
    }.get(codec, "bin")


def _decompress_entry(
    payload: bytes,
    codec: str,
    orig_name: str,
    work: Path,
    out_path: Path,
) -> None:
    if codec == "store":
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(payload)
        return
    if codec == "xz":
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(_xz_decompress(payload))
        return
    if codec == "nacrith":
        raise RuntimeError(f"{orig_name} : notice encodée avec Nacrith, retiré de Pnakotus — décoder avec une "
                           "version antérieure")
    if codec in ("pnak", "pnak_alpha"):
        _tracei_decompress_to_path(payload, work, out_path)
        return
    raise ValueError(f"Codec inconnu : {codec}")


def encode(
    source: Path,
    *,
    out_dir: Path | None = None,
    notice_name: str | None = None,
    img_mode: str = "standard",
) -> Path:
    source = Path(source)
    ext = source.suffix.lower()
    if ext not in EPUB_INPUT_EXT:
        raise ValueError(
            f"TRACE-E attend un .epub natif, pas {ext}. "
            "(MOBI/AZW : convertir en EPUB ou utiliser TRACE-B)"
        )

    work = WORK / f"enc_{source.stem}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)

    print(f"\n[TRACE-E] Encodage {source.name}")
    members = _unpack_epub(source, work / "epub")

    compressed: dict[int, tuple[bytes, str]] = {}
    covers = _cover_paths(work / "epub", [m["path"] for m in members])

    for i, meta in enumerate(members):
        rel = meta["path"]
        src_file = work / "epub" / rel
        category = _classify_member(rel, meta["size"])

        # la couverture, première image vue et souvent porteuse de petit texte : toujours au niveau Archive
        mode = "high_fidelity" if rel in covers and img_mode not in ("high_fidelity",) else img_mode
        payload, codec = _compress_entry(
            src_file,
            category,
            work,
            img_mode=mode,
        )
        compressed[i] = (payload, codec)

    # Texte rangé en xz fichier par fichier : on le recompresse d'un seul bloc (les fichiers d'un livre se
    # ressemblent : mêmes balises, mêmes styles, même vocabulaire). Gardé seulement si c'est plus petit.
    solid_ids = [i for i, (_, c) in compressed.items() if c in ("xz", "store")
                 and _classify_member(members[i]["path"], members[i]["size"]) == "text"]
    solid_offsets: dict[int, tuple[int, int]] = {}
    solid_blob = b""
    solid_codec = "xz-solid"
    solid_info: dict = {}
    if len(solid_ids) > 1:
        # ordre : par type puis par nom, pour rapprocher ce qui se ressemble
        solid_ids.sort(key=lambda i: (Path(members[i]["path"]).suffix.lower(), members[i]["path"]))
        parts, pos = [], 0
        for i in solid_ids:
            raw = (work / "epub" / members[i]["path"]).read_bytes()
            solid_offsets[i] = (pos, len(raw))
            parts.append(raw)
            pos += len(raw)
        joined = b"".join(parts)
        blob = _xz_compress(joined)
        ppmd = _ppmd_compress(joined)
        if ppmd is not None and len(ppmd) < len(blob):
            blob, solid_codec = ppmd, "ppmd-solid"
            solid_info = {"codec": "ppmd7", "order": PPMD_ORDER, "mem": PPMD_MEM, "size": len(joined)}
        if len(blob) < sum(len(compressed[i][0]) for i in solid_ids):
            solid_blob = blob
            for i in solid_ids:
                compressed[i] = (b"", solid_codec)
        else:
            solid_offsets = {}

    entries: list[dict] = []
    payload_dir = work / "payload"
    payload_dir.mkdir()
    solid_path = SOLID_PPMD_PAYLOAD if solid_codec == "ppmd-solid" else SOLID_PAYLOAD
    if solid_blob:
        (work / solid_path).write_bytes(solid_blob)

    total_orig = 0
    total_comp = 0

    for i, meta in enumerate(members):
        rel = meta["path"]
        payload, codec = compressed[i]
        category = _classify_member(rel, meta["size"])
        total_orig += meta["size"]
        entry = {
            "id": i,
            "path": rel,
            "category": category,
            "codec": codec,
            "orig_size": meta["size"],
            "zip_stored": rel == "mimetype",
        }
        if codec in ("xz-solid", "ppmd-solid"):
            entry["payload"] = solid_path
            entry["offset"], entry["length"] = solid_offsets[i]
            print(f"  [{i+1}/{len(members)}] {rel}  (bloc texte)  {meta['size']}")
        else:
            payload_name = f"{i:05d}.{_payload_ext(codec)}"
            (payload_dir / payload_name).write_bytes(payload)
            total_comp += len(payload)
            entry["payload"] = f"payload/{payload_name}"
            entry["comp_size"] = len(payload)
            print(f"  [{i+1}/{len(members)}] {rel}  {codec}  {meta['size']} -> {len(payload)}")
        entries.append(entry)
    if solid_blob:
        total_comp += len(solid_blob)
        print(f"  Texte d'un bloc ({solid_codec}) : {len(solid_ids)} fichiers -> {len(solid_blob)} B")

    manifest = {
        "format": EPNAK_FORMAT,
        "version": EPNAK_VERSION,
        "source_name": source.name,
        "img_mode": img_mode,
        **({"solid": solid_info} if solid_info and solid_blob else {}),
        "entries": entries,
        "stats": {
            "files": len(entries),
            "orig_bytes": total_orig,
            "payload_bytes": total_comp,
        },
    }

    notice_stem = notice_name or f"{source.stem}.epnak"
    if not notice_stem.endswith(".epnak"):
        notice_stem += ".epnak"
    notice_path = OUTPUT / notice_stem

    manifest_path = work / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    with zipfile.ZipFile(notice_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.write(manifest_path, "manifest.json")
        for p in sorted(payload_dir.iterdir()):
            # déjà compressé (xz, TRACE-I…) : deflate n'y gagnerait rien
            stored = p.suffix in (".xz", ".pnak", ".nc", ".ppmd")
            z.write(p, f"payload/{p.name}", compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED)

    ratio = 100 * notice_path.stat().st_size / source.stat().st_size if source.stat().st_size else 0
    print(f"\nNotice : {notice_path}")
    print(f"Ratio notice/source : {ratio:.1f}%  ({total_orig} -> {notice_path.stat().st_size} B payload manifest inclus)")

    if out_dir:
        dest_dir = Path(out_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / notice_stem
        shutil.copy2(notice_path, dest)
        print(f"Copie -> {dest}")
        return dest
    return notice_path


def _cover_full_page(root: Path, paths: list[str]) -> str | None:
    """Option de décodage : la page de couverture réécrite pour remplir l'écran (enveloppe SVG, méthode des
    couvertures Calibre), quel que soit le balisage d'origine. Le reste du livre n'est pas touché.
    Retourne la page réécrite, ou None si l'EPUB ne déclare pas de couverture trouvable."""
    import posixpath
    import re

    covers = _cover_paths(root, paths)
    if not covers:
        return None
    cover_img = sorted(covers)[0]
    pages = [p for p in paths if p.lower().endswith((".xhtml", ".html", ".htm"))]
    page = None
    for opf in [p for p in paths if p.lower().endswith(".opf")]:
        txt = (root / opf).read_text(encoding="utf-8", errors="replace")
        ref = re.search(r'<reference\b[^>]*type="cover"[^>]*>', txt)
        href = re.search(r'href="([^"#]+)', ref.group(0)) if ref else None
        if href:
            cand = posixpath.normpath(posixpath.join(posixpath.dirname(opf), href.group(1)))
            if cand in pages:
                page = cand
    if page is None:                    # sinon : la page qui affiche l'image de couverture avec peu de texte
        for cand in pages:
            html = (root / cand).read_text(encoding="utf-8", errors="replace")
            rel = posixpath.relpath(cover_img, posixpath.dirname(cand) or ".")
            text = re.sub(r"<[^>]+>", "", re.sub(r"(?s)<head.*?</head>", "", html)).strip()
            if (rel in html or posixpath.basename(cover_img) in html) and len(text) < 200:
                page = cand
                break
    if page is None:
        return None
    try:
        with Image.open(root / cover_img) as im:
            w, h = im.size
    except Exception:  # noqa: BLE001
        return None
    html = (root / page).read_text(encoding="utf-8", errors="replace")
    href = posixpath.relpath(cover_img, posixpath.dirname(page) or ".")
    body = ('<body style="margin:0;padding:0;text-align:center">\n'
            '<div style="height:100vh;width:100%;margin:0;padding:0;overflow:hidden">'
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" version="1.1" '
            'style="display:block" '
            f'width="100%" height="100%" viewBox="0 0 {w} {h}" preserveAspectRatio="xMidYMid meet">'
            f'<image width="{w}" height="{h}" xlink:href="{href}"/></svg></div>\n</body>')
    new, n = re.subn(r"(?s)<body\b.*?</body>", lambda _m: body, html, count=1)
    if not n:
        return None
    (root / page).write_text(new, encoding="utf-8")
    for opf in [p for p in paths if p.lower().endswith(".opf")]:      # EPUB 3 : la page contient du SVG
        txt = (root / opf).read_text(encoding="utf-8", errors="replace")
        if not re.search(r'<package\b[^>]*version="3', txt):
            continue
        page_href = posixpath.relpath(page, posixpath.dirname(opf) or ".")

        def add_svg(m: re.Match) -> str:
            tag = m.group(0)
            if f'href="{page_href}"' not in tag or "svg" in tag:
                return tag
            if "properties=" in tag:
                return re.sub(r'properties="([^"]*)"', r'properties="\1 svg"', tag)
            return tag.replace("<item ", '<item properties="svg" ', 1)

        (root / opf).write_text(re.sub(r"<item\b[^>]*>", add_svg, txt), encoding="utf-8")
    return page


def decode(epnak: Path, out_dir: Path | None = None, output_format: str = "epub", *,
           cover_full: bool = False) -> Path:
    epnak = Path(epnak)
    work = WORK / f"dec_{epnak.stem}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)

    with zipfile.ZipFile(epnak, "r") as z:
        z.extractall(work)

    manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("format") != EPNAK_FORMAT:
        raise ValueError(f"Notice TRACE-E attendue, reçu : {manifest.get('format')}")

    epub_build = work / "rebuild"
    epub_build.mkdir()

    print(f"\n[TRACE-E] Décodage {epnak.name} ({len(manifest['entries'])} fichiers)")

    restored: list[tuple[str, Path, bool]] = []
    solid: bytes | None = None
    for entry in manifest["entries"]:
        rel = entry["path"]
        out_file = safe_join(epub_build, rel)          # notice piégée : pas d'écriture hors du dossier
        if entry["codec"] in ("xz-solid", "ppmd-solid"):
            if solid is None:
                data = safe_join(work, entry["payload"]).read_bytes()
                if entry["codec"] == "ppmd-solid":
                    si = manifest["solid"]
                    solid = _ppmd_decompress(data, int(si["size"]), int(si["order"]), int(si["mem"]))
                else:
                    solid = _xz_decompress(data)
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_bytes(solid[entry["offset"] : entry["offset"] + entry["length"]])
        else:
            payload = safe_join(work, entry["payload"]).read_bytes()
            _decompress_entry(payload, entry["codec"], rel, work, out_file)
        stored = entry.get("zip_stored") or rel == "mimetype"
        restored.append((rel, out_file, stored))
        print(f"  OK {rel}")

    if cover_full:
        page = _cover_full_page(epub_build, [rel for rel, _, _ in restored])
        print(f"  Couverture en pleine page : {page}" if page else "  Couverture en pleine page : introuvable")

    out_parent = Path(out_dir) if out_dir else OUTPUT
    out_parent.mkdir(parents=True, exist_ok=True)
    stem = Path(manifest.get("source_name", epnak.stem)).stem
    epub_out = writable_path(out_parent / f"{stem}_restored.epub")

    # OCF : mimetype en premier, non compressé
    def sort_key(item: tuple[str, Path, bool]) -> tuple[int, str]:
        path, _, _ = item
        return (0 if path == "mimetype" else 1, path)

    with zipfile.ZipFile(epub_out, "w") as z:
        for path, file_path, force_store in sorted(restored, key=sort_key):
            data = file_path.read_bytes()
            compress = zipfile.ZIP_STORED if (force_store or path == "mimetype") else zipfile.ZIP_DEFLATED
            z.writestr(path, data, compress_type=compress)

    print(f"\nEPUB restauré : {epub_out}")

    if output_format in ("pdf", "both"):
        from pnakotus.epub_convert import epub_to_pdf

        pdf_out = writable_path(out_parent / f"{stem}_restored.pdf")
        epub_to_pdf(epub_out, pdf_out, label="TRACE-E")
        if output_format == "pdf":
            epub_out.unlink()        # « both » : l'EPUB reste à côté du PDF
        print(f"\nPDF : {pdf_out}")
        return pdf_out
    return epub_out


def info(epnak: Path) -> None:
    epnak = Path(epnak)
    with zipfile.ZipFile(epnak, "r") as z:
        manifest = json.loads(z.read("manifest.json"))
    stats = manifest.get("stats", {})
    codecs: dict[str, int] = {}
    for e in manifest.get("entries", []):
        codecs[e["codec"]] = codecs.get(e["codec"], 0) + 1
    print(f"Format   : {manifest.get('format')} v{manifest.get('version')}")
    print(f"Source   : {manifest.get('source_name')}")
    print(f"Img mode : {manifest.get('img_mode')}")
    print(f"Fichiers : {stats.get('files', '?')}")
    print(f"Origine  : {stats.get('orig_bytes', '?')} B")
    print(f"Payload  : {stats.get('payload_bytes', '?')} B")
    print(f"Notice   : {epnak.stat().st_size} B")
    print("Codecs   :", ", ".join(f"{k}×{v}" for k, v in sorted(codecs.items())))


def status() -> int:
    print("TRACE-E — etat des composants\n")
    print(f"  TRACE-I   : {'OK' if TRACE_I_PY.is_file() else 'MANQUANT'}  ({TRACE_I_PY})")
    print(f"  XZ        : {'OK' if XZ_EXE.is_file() else 'lzma Python'}")
    ok = TRACE_I_PY.is_file()
    return 0 if ok else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="TRACE-E — EPUB natif + TRACE-I")
    sub = parser.add_subparsers(dest="command", required=True)

    p_enc = sub.add_parser("encode", help="EPUB → .epnak")
    p_enc.add_argument("input")
    p_enc.add_argument("--out", default=None, help="Dossier de sortie")
    p_enc.add_argument("--notice-name", default=None, help="Nom de la notice .epnak")
    p_enc.add_argument(
        "--img-mode",
        default="standard",
        choices=list(BOOK_LEVELS),
        help="Qualité des illustrations (comme TRACE-B) : high_fidelity, standard (défaut), balanced…",
    )

    p_dec = sub.add_parser("decode", help=".epnak → EPUB ou PDF")
    p_dec.add_argument("input")
    p_dec.add_argument("--out", default=None)
    p_dec.add_argument(
        "--format",
        default="epub",
        choices=["epub", "pdf", "both"],
        help="Format du livre restauré : epub, pdf (nécessite Calibre) ou both (les deux)",
    )
    p_dec.add_argument("--cover-full", action="store_true",
                       help="Couverture en pleine page (le reste du livre reste identique à l'original)")

    p_info = sub.add_parser("info", help="Métadonnées notice")
    p_info.add_argument("input")

    sub.add_parser("status", help="Vérifier TRACE-I / xz")

    args = parser.parse_args()

    if args.command == "encode":
        encode(
            Path(args.input),
            out_dir=Path(args.out) if args.out else None,
            notice_name=args.notice_name,
            img_mode=args.img_mode,
        )
    elif args.command == "decode":
        decode(
            Path(args.input),
            out_dir=Path(args.out) if args.out else None,
            output_format=args.format,
            cover_full=args.cover_full,
        )
    elif args.command == "info":
        info(Path(args.input))
    elif args.command == "status":
        raise SystemExit(status())


if __name__ == "__main__":
    main()
