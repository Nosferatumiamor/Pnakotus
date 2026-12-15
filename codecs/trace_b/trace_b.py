import subprocess
import argparse
import shutil
import zipfile
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from PIL import Image
import numpy as np
import re
import sys

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from pnakotus.safe_paths import writable_path  # noqa: E402
from pnakotus.epub_convert import BOOK_INPUT_EXT, epub_to_pdf, normalize_book_to_pdf  # noqa: E402
from pnakotus.paths import WORK as _WORK, codec_script, python_exe, tool as _pnak_tool  # noqa: E402
from pnakotus.safe_paths import safe_join  # noqa: E402

TRACE_I = codec_script("trace_i", "trace_i.py")
TYPST = _pnak_tool("typst", "typst.exe")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import facsimile  # noqa: E402

PDFTOHTML = _pnak_tool("poppler", "pdftohtml.exe")
PDFIMAGES = _pnak_tool("poppler", "pdfimages.exe")
def _lzma_file(src, dst, *, compress: bool) -> None:
    """Même format que « xz -9e -k » / « xz -d -k », sans binaire externe."""
    import lzma

    data = Path(src).read_bytes()
    Path(dst).write_bytes(lzma.compress(data, preset=9 | lzma.PRESET_EXTREME) if compress
                          else lzma.decompress(data))

WORK = _WORK / "trace_b"
OUTPUT = _WORK / "trace_b_out"
WORK.mkdir(parents=True, exist_ok=True)
OUTPUT.mkdir(parents=True, exist_ok=True)


_TI = None


def _trace_i():
    """TRACE-I chargé une seule fois dans ce processus : le modèle reste en mémoire d'une image à l'autre
    (un processus par image rechargeait MS-ILLM à chaque fois, ~13 s par image)."""
    global _TI
    if _TI is None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("pnak_trace_i", TRACE_I)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _TI = mod
    return _TI


def run(cmd, cwd=None):
    cmd = list(cmd)
    if cmd and cmd[0] in ("py", "python", "pythonw"):
        cmd[0] = str(python_exe())
    print("RUN:", *cmd)
    subprocess.run(cmd, cwd=cwd, check=True)


def normalize_input_to_pdf(input_path: Path, work: Path) -> Path:
    return normalize_book_to_pdf(input_path, work, label="TRACE-B")


def prepare():
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)
    OUTPUT.mkdir(exist_ok=True)


def clean_text(text):
    # Recoller les mots coupés par un tiret en fin de ligne
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = re.sub(r"-\n", "", text)

    # Supprimer les numéros de page (ligne ne contenant qu'un nombre,
    # éventuellement entourée d'espaces) + la ligne vide qui suit/précède
    text = re.sub(r"\n\s*\d+\s*\n", "\n", text)

    # Recoller les lignes qui se suivent dans un même paragraphe
    text = re.sub(
        r"([a-zàâéèêëîïôùûü])\n([a-zàâéèêëîïôùûü])",
        r"\1 \2",
        text
    )

    # Retour à la ligne avant un cadratin UNIQUEMENT s'il suit
    # une ponctuation de fin de phrase ( . ! ? ... >> )
    _PONCT = re.compile('[.!?…»]')
    def _cadratin_repl(m):
        return m.group(1) + '\n— '
    text = re.sub(r'([.!?…»])\s*—', _cadratin_repl, text)

    # Correction encodage pdf
    text = text.replace("\u00e2\u20ac\u201d", "\u2014")
    text = text.replace("\u00e2\u20ac\u201c", "\u2013")
    text = text.replace("\u00c2", "")

    # Normaliser les sauts de ligne multiples
    text = re.sub(r"\n{3,}", "\n\n", text)

    return text


def image_is_monochrome(img):
    """Image vide : entièrement transparente, ou d'une seule couleur."""
    if "A" in img.getbands():
        a = np.asarray(img.getchannel("A"))
        if a.max() < 8:
            return True
        rgb = np.asarray(img.convert("RGB"))[a > 8]
        return rgb.size == 0 or rgb.std() < 2
    return np.array(img).std() < 2


def keep_image(img):
    """Toutes les images sont gardées, sauf les vides ou unies : la mise en page d'origine dit où et à quelle
    taille les afficher (PDF fac-similé), et l'EPUB choisit lui-même lesquelles montrer. Les anciennes
    exclusions (petites images, bandes de gouttière) détruisaient des logos et des morceaux de double page."""
    w, h = img.size
    if w < 16 or h < 16:
        return False
    if image_is_monochrome(img):
        return False
    return True


SMALL_IMAGE_PX = 350 * 350     # en dessous : PNG sans perte (logo, ornement), TRACE-I n'y gagne rien


def _small_image_bytes(img_path: Path) -> bytes:
    import io

    im = Image.open(img_path)
    im.load()
    buf = io.BytesIO()
    if "A" in im.getbands() and np.asarray(im.getchannel("A")).min() < 250:
        # détourée : on garde la transparence telle quelle (les pixels transparents sont souvent noirs dessous)
        im.convert("RGBA").save(buf, "PNG", optimize=True)
        return buf.getvalue()
    rgb = np.asarray(im.convert("RGB"), dtype=np.int16)
    gray = rgb.mean(axis=2)
    if np.mean((gray < 70) | (gray > 185)) > 0.9 and np.mean(rgb.max(2) - rgb.min(2) > 60) < 0.03:
        Image.fromarray(((gray > 128) * 255).astype(np.uint8)).convert("1").save(buf, "PNG", optimize=True)
    else:
        im.convert("RGBA" if "A" in im.mode else "RGB").save(buf, "PNG", optimize=True)
    return buf.getvalue()


def extract_pdf(pdf: Path):
    xml = WORK / "layout.xml"
    if not PDFTOHTML.is_file():
        raise RuntimeError(f"pdftohtml introuvable : {PDFTOHTML}")
    # -c extrait les images en correspondance exacte avec le layout XML
    run([str(PDFTOHTML), "-c", "-xml", str(pdf), str(WORK / "layout")])
    if not xml.is_file():
        raise FileNotFoundError(
            f"pdftohtml n'a pas produit layout.xml — source : {pdf.name}"
        )
    return xml


def prepare_images():
    """
    Lit les images depuis le XML pdftohtml (-c).
    Les fichiers gardent leur nom original (layout-N_M.png/jpg).
    Les bannies sont remplacées par un pixel 1x1 avec le meme nom.
    Aucun renommage — correspondance XML garantie.
    """
    import xml.etree.ElementTree as ET
    xml_path = WORK / "layout.xml"
    tree = ET.parse(xml_path)
    root = tree.getroot()

    srcs = []
    for page in root.findall("page"):
        for elem in page:
            if elem.tag == "image":
                src = elem.attrib.get("src", "")
                if src:
                    srcs.append(src)

    paths = []
    flags = []

    for src in srcs:
        img_path = WORK / src

        if not img_path.exists():
            # Fichier manquant — créer pixel 1x1 avec le nom attendu
            pixel = Image.new("RGB", (1, 1), (128, 128, 128))
            pixel.save(img_path)
            paths.append(img_path)
            flags.append(False)
            continue

        im = Image.open(img_path)

        if keep_image(im):
            paths.append(img_path)
            flags.append(True)
        else:
            # Bannie — remplacer par pixel 1x1 avec le meme nom
            pixel = Image.new("RGB", (1, 1), (128, 128, 128))
            pixel.save(img_path)
            paths.append(img_path)
            flags.append(False)

    kept_count = sum(flags)
    print(f"Images total: {len(paths)}, gardées: {kept_count}, bannies: {len(paths)-kept_count}")

    return paths, flags


def build_text(xml, img_paths, img_flags):
    """
    Construit le texte avec les marqueurs [IMG_NNN].
    Enrichit aussi une structure img_meta avec :
      - is_fullpage : True si la page source ne contenait que des images (zéro texte)
      - is_banned   : True si l'image a été bannie
      - anchor_para : index du dernier paragraphe texte AVANT ce marqueur
                      (dans la liste globale des paragraphes)
    """
    tree = ET.parse(xml)
    root = tree.getroot()

    # On construit d'abord la séquence brute (textes + marqueurs img)
    # sous forme de tokens pour pouvoir calculer les ancres facilement.
    # token = ("text", contenu) | ("img", index)

    tokens = []
    img_index = 0

    for page in root.findall("page"):

        elems = []

        for elem in page:
            top = int(elem.attrib.get("top", 0))

            if elem.tag == "text":
                # Récupérer le texte complet incluant les balises enfants <b> <i>
                txt = "".join(elem.itertext()).replace("\n", " ").strip()
                if not txt:
                    continue
                height = int(elem.attrib.get("height", 0))
                has_b  = elem.find("b") is not None
                has_i  = elem.find("i") is not None
                # Détection chapitre : <b> + height >= 30
                if has_b and height >= 30:
                    elems.append(("chapter", top, txt))
                # Détection sous-titre : <i> + height >= 20 (sera qualifié après)
                elif has_i and height >= 20:
                    elems.append(("subtitle", top, txt))
                else:
                    elems.append(("text", top, txt))

            if elem.tag == "image":
                elems.append(("img", top, None))

        elems.sort(key=lambda x: x[1])

        # Déterminer si la page est une page illustration pure
        texts_on_page = [e for e in elems if e[0] == "text"]
        imgs_on_page  = [e for e in elems if e[0] == "img"]
        is_fullpage_page = (len(texts_on_page) == 0 and len(imgs_on_page) > 0)

        last_was_chapter = False
        for kind, _, data in elems:
            if kind == "chapter":
                tokens.append(("chapter", data))
                last_was_chapter = True
            elif kind == "subtitle":
                if last_was_chapter:
                    # Sous-titre validé : suit directement un chapitre
                    tokens.append(("subtitle", data))
                else:
                    tokens.append(("text", data))
                last_was_chapter = False
            elif kind == "text":
                tokens.append(("text", data))
                last_was_chapter = False
            elif kind == "img":
                if img_index < len(img_paths):
                    tokens.append(("img", img_index, is_fullpage_page))
                    img_index += 1
                last_was_chapter = False

        tokens.append(("sep", ""))  # séparateur de page

    # Calculer les ancres : pour chaque token img,
    # trouver l'index du dernier token "text" qui le précède.
    img_meta = {}  # img_index → dict

    last_text_idx = -1  # index dans tokens du dernier texte vu
    para_count = 0       # compte les paragraphes texte rencontrés

    # On fait un premier passage pour numéroter les paragraphes texte
    para_index_by_token = {}  # token_pos → para_number
    p = 0
    for pos, tok in enumerate(tokens):
        if tok[0] in ("text", "chapter", "subtitle"):
            para_index_by_token[pos] = p
            p += 1

    # Deuxième passage : construire img_meta et le texte final
    last_para_before = -1
    out = []

    for pos, tok in enumerate(tokens):

        if tok[0] == "text":
            last_para_before = para_index_by_token.get(pos, last_para_before)
            out.append(tok[1])
        elif tok[0] == "chapter":
            last_para_before = para_index_by_token.get(pos, last_para_before)
            out.append(f"[CHAPTER]{tok[1]}[/CHAPTER]")
        elif tok[0] == "subtitle":
            out.append(f"[SUBTITLE]{tok[1]}[/SUBTITLE]")

        elif tok[0] == "img":
            idx = tok[1]
            is_fp = tok[2]
            img_meta[idx] = {
                "is_fullpage": is_fp,
                "is_banned":   not img_flags[idx],
                "anchor_para": last_para_before,
            }
            out.append(f"[IMG_{idx:03d}]")

        elif tok[0] == "sep":
            out.append("")

    text = "\n".join(out)
    text = clean_text(text)

    txt = WORK / "text.txt"
    txt.write_text(text, encoding="utf8")

    return txt, img_meta


def compress_text(txt):
    _lzma_file(txt, Path(str(txt) + ".xz"), compress=True)
    return txt.with_suffix(".txt.xz")


# Niveaux de qualité des illustrations (--img-mode) : profil TRACE-I, pleine taille, lissage.
# Le lissage (pensé pour les photos) efface le trait des dessins : jamais pour un livre.
BOOK_LEVELS = {
    "high_fidelity": ("high_fidelity", True,  False),   # archive : au plus près de l'original
    "standard":      ("standard",      True,  False),   # HD : quasi identique, le réglage par défaut
    "balanced":      ("standard",      False, False),   # fond codé à ×0,7
    "compact":       ("compact",       False, False),   # q1, ×0,5
    "aggressive":    ("aggressive",    False, False),   # q1, ×0,5
    "low":           ("low",           False, False),   # q1, ×0,4 : trace de lecture
}


def process_images(img_paths, img_flags, mode="standard"):
    """
    Encode toutes les images (gardées ET bannies) via TRACE-I v2.
    Produit des .pnak (latents CompressAI) au lieu de JXL.
    Les bannies ont déjà été remplacées par un pixel 1x1,
    on les encode quand même pour maintenir l'index cohérent.
    """
    proxies = []
    meta = []

    for i, img_path in enumerate(img_paths):

        banned = not img_flags[i]
        # Le pnak garde le nom du fichier source — layout-3_1.pnak etc.
        dest = WORK / (img_path.stem + ".pnak")

        if banned:
            # Image bannie — placeholder sans appel TRACE-I
            dest.write_bytes(b"PNKI_BANNED")
        else:
            try:
                with Image.open(img_path) as _im:
                    small = _im.size[0] * _im.size[1] < SMALL_IMAGE_PX
                if small:
                    dest.write_bytes(_small_image_bytes(Path(img_path)))
                else:
                    # illustrations de livre : pleine taille et sans lissage (pensé pour les photos, il efface
                    # le trait des dessins) — standard : ~+60 % de poids, nettement plus de détail
                    src = Path(img_path)
                    with Image.open(src) as _im:
                        if "A" in _im.getbands() and np.asarray(_im.getchannel("A")).min() < 250:
                            # détourée : TRACE-I n'a pas de transparence — posée sur fond blanc (comme les
                            # petites images au décodage), sinon les zones transparentes ressortent en noir
                            flat = Image.new("RGB", _im.size, "white")
                            flat.paste(_im.convert("RGBA"), mask=_im.convert("RGBA").getchannel("A"))
                            src = WORK / "_flat" / src.name
                            src.parent.mkdir(exist_ok=True)
                            flat.save(src, "PNG")
                    ti_mode, full, liss = BOOK_LEVELS.get(mode, BOOK_LEVELS["standard"])
                    _trace_i().encode(src, WORK, ti_mode, lissage=liss, pleine_taille=full)
            except Exception as exc:  # noqa: BLE001
                print(f"  ⚠️  TRACE-I {img_path.name} : {exc}")
            if not dest.exists():
                dest.write_bytes(b"PNKI_ERROR")
                banned = True

        # TOUJOURS dans le meta avec l'index i pour la correspondance XML
        proxies.append(dest)
        meta.append({
            "id":      i,
            "proxy":   dest.name,
            "banned":  banned,
        })

    print("Proxies:", len(proxies))
    return proxies, meta


def build_trace(proxies, meta, text_xz, img_meta, title="TRACE Book", out_name: str = "book.bpnak"):
    """
    Assemble le fichier .bpnak (zip) avec :
      - text.txt.xz
      - meta.json       (infos proxies : id, proxy, banned)
      - img_meta.json   (infos sémantiques : is_fullpage, is_banned, anchor_para)
      - images/         (les proxies .pnak — latents CompressAI)
    """
    meta_path     = WORK / "meta.json"
    img_meta_path = WORK / "img_meta.json"

    meta_path.write_text(json.dumps(meta, indent=2))
    img_meta_path.write_text(json.dumps(
        {str(k): v for k, v in img_meta.items()}, indent=2
    ))

    trace_file = OUTPUT / out_name

    title_path = WORK / "title.txt"
    title_path.write_text(title, encoding="utf-8")

    with zipfile.ZipFile(trace_file, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.write(text_xz,       Path(text_xz).name if Path(text_xz).name == facsimile.LAYOUT_NAME else "text.txt.xz")
        z.write(title_path,    "title.txt")
        z.write(meta_path,     "meta.json")
        z.write(img_meta_path, "img_meta.json")
        for p in proxies:
            z.write(p, f"images/{p.name}")

    return trace_file


# ─────────────────────────────────────────────────────────────────────────────
# DECODE
# ─────────────────────────────────────────────────────────────────────────────

def decode(trace, out_dir=None, output_format: str = "epub"):

    trace = Path(trace)
    out_dir = Path(out_dir) if out_dir else OUTPUT
    out_dir.mkdir(parents=True, exist_ok=True)

    tmp = WORK / "decode"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)

    with zipfile.ZipFile(trace) as z:
        z.extractall(tmp)

    # Titre (backward compatible)
    title_file = tmp / "title.txt"
    book_title = title_file.read_text(encoding="utf-8").strip() if title_file.exists() else "TRACE Book"

    # Charger les métadonnées
    meta_list = json.loads((tmp / "meta.json").read_text())
    meta_by_id = {m["id"]: m for m in meta_list}

    layout = None
    if (tmp / facsimile.LAYOUT_NAME).is_file():
        # notice avec mise en page : le texte se reconstruit depuis les lignes, comme à l'encodage
        layout = facsimile.read_layout((tmp / facsimile.LAYOUT_NAME).read_bytes())
        xml = facsimile.xml_from_layout(layout, tmp / "layout.xml")
        flags = [not meta_by_id[i].get("banned") for i in sorted(meta_by_id)]
        txt_path, _ = build_text(xml, [None] * len(flags), flags)
        text = Path(txt_path).read_text(encoding="utf8")
    else:
        _lzma_file(tmp / "text.txt.xz", tmp / "text.txt", compress=False)
        text = (tmp / "text.txt").read_text(encoding="utf8")

    img_meta_raw = json.loads((tmp / "img_meta.json").read_text())
    img_meta = {int(k): v for k, v in img_meta_raw.items()}

    images_dir = tmp / "images"
    oebps      = tmp / "OEBPS"
    images_out = oebps / "images"
    images_out.mkdir(parents=True, exist_ok=True)

    # ── 1. Décoder et upscaler tous les proxies ───────────────────────────────

    restored_paths = {}  # img_idx → Path (png dans images_out) ou None si erreur

    for m in meta_list:
        idx   = m["id"]
        proxy = safe_join(images_dir, m["proxy"])

        if m.get("banned"):
            # Image écartée à l'encodage (gouttière, dos du livre…) : absente du livre reconstruit
            restored_paths[idx] = None
        else:
            name = f"img_{idx:03d}.jpg"
            restored = proxy
            try:
                if proxy.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n":
                    _im = Image.open(proxy).convert("RGBA")              # petite image rangée sans perte
                    img_restored = Image.new("RGB", _im.size, "white")
                    img_restored.paste(_im, mask=_im.getchannel("A"))
                else:
                    ti = _trace_i()
                    img_restored = ti.decode_full(ti.load_pnak(proxy))
            except Exception as exc:  # noqa: BLE001
                print(f"  ⚠️  TRACE-I {proxy.name} : {exc}")
                img_restored = None
            if img_restored is not None:
                try:
                    # Limiter à 1080 de large max (taille master)
                    w, h = img_restored.size
                    if w > 1080:
                        ratio = 1080 / w
                        img_restored = img_restored.resize(
                            (1080, int(h * ratio)), Image.LANCZOS
                        )
                    img_restored.save(images_out / name, "JPEG", quality=85)
                    restored_paths[idx] = images_out / name
                except Exception as e:
                    print(f"  ⚠️  Erreur sauvegarde img_{idx:03d} : {e}")
                    restored_paths[idx] = None
            else:
                print(f"  ⚠️  Image restaurée manquante : {restored}")
                restored_paths[idx] = None

    # ── 2. Tokeniser le texte en segments ────────────────────────────────────
    # Chaque segment est soit un bloc de texte, soit un marqueur IMG.
    # On préserve l'ordre exact pour l'ancrage.

    IMG_RE      = re.compile(r"\[IMG_(\d+)\]")
    CHAPTER_RE  = re.compile(r"\[CHAPTER\](.*?)\[/CHAPTER\]", re.DOTALL)
    SUBTITLE_RE = re.compile(r"\[SUBTITLE\](.*?)\[/SUBTITLE\]", re.DOTALL)

    segments = []  # list of ("text", str) | ("img", int)

    current_text = []

    for line in text.splitlines():
        m = IMG_RE.fullmatch(line.strip())
        mc = CHAPTER_RE.fullmatch(line.strip())
        ms = SUBTITLE_RE.fullmatch(line.strip())
        if m:
            if meta_by_id.get(int(m.group(1)), {}).get("banned"):
                continue          # image écartée : on n'insère rien (et on ne coupe pas le paragraphe)
            if current_text:
                segments.append(("text", "\n".join(current_text).strip()))
                current_text = []
            segments.append(("img", int(m.group(1))))
        elif mc:
            if current_text:
                segments.append(("text", "\n".join(current_text).strip()))
                current_text = []
            segments.append(("chapter", mc.group(1).strip()))
        elif ms:
            if current_text:
                segments.append(("text", "\n".join(current_text).strip()))
                current_text = []
            segments.append(("subtitle", ms.group(1).strip()))
        else:
            current_text.append(line)

    if current_text:
        segments.append(("text", "\n".join(current_text).strip()))

    # ── 3. Détecter les chaînes d'images ─────────────────────────────────────
    # Une chaîne = séquence de segments IMG consécutifs
    # (les segments texte vides intercalés sont ignorés).
    # On marque chaque segment IMG avec son index dans sa chaîne
    # et l'index du premier élément de la chaîne.

    # D'abord, construire la vue "plate" des segments sans les textes vides
    # pour détecter la contiguïté :

    def is_empty_text(seg):
        return seg[0] == "text" and seg[1].strip() == ""

    # Calculer pour chaque IMG son "voisin IMG précédent direct"
    # (en ignorant les textes vides intercalés)

    # chain_id_by_imgidx : img_idx → chain_id (= img_idx du premier IMG de la chaîne)
    # On itère sur les segments pour détecter les IMG consécutifs.
    chain_id_by_imgidx = {}  # img_idx → chain_id (img_idx du premier de la chaîne)
    last_img_idx = None  # img_idx du dernier IMG rencontré

    for pos, seg in enumerate(segments):
        if seg[0] == "img":
            img_idx = seg[1]
            # Chercher si le segment précédent non-vide est aussi un IMG
            prev_nonblank = None
            for pp in range(pos - 1, -1, -1):
                if not is_empty_text(segments[pp]):
                    prev_nonblank = pp
                    break
            if prev_nonblank is not None and segments[prev_nonblank][0] == "img":
                prev_img_idx = segments[prev_nonblank][1]
                cid = chain_id_by_imgidx[prev_img_idx]
                chain_id_by_imgidx[img_idx] = cid
            else:
                chain_id_by_imgidx[img_idx] = img_idx

    # ── 4. Construire les fichiers XHTML ──────────────────────────────────────
    # Stratégie :
    #   - Les paragraphes texte sont accumulés dans content.xhtml
    #   - Quand on rencontre le PREMIER IMG d'une chaîne :
    #       * on ferme le bloc texte en cours dans content.xhtml
    #       * pour chaque IMG de la chaîne :
    #           - si banned → display:none dans le xhtml courant (pas de page dédiée)
    #           - si fullpage → page XHTML dédiée (illus_NNN.xhtml) ajoutée à la spine
    #           - sinon (image inline) → div centré dans content.xhtml
    #   - Après la chaîne, le texte reprend dans content.xhtml

    manifest_items = []  # liste de strings XML
    spine_items    = []  # liste de ids pour la spine

    # On va écrire plusieurs fichiers XHTML :
    #   content.xhtml        : le flux principal (texte + images inline + bannies)
    #   illus_NNN.xhtml      : une par image pleine page

    content_parts = []  # fragments HTML pour content.xhtml

    def escape_html(s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def img_tag(idx, fullpage=False, banned=False):
        name = f"img_{idx:03d}.jpg"
        if banned:
            return f'<img id="img{idx}" src="images/{name}" style="display:none;width:0;height:0;" alt=""/>'
        if fullpage:
            return (
                f'<div style="width:100%;height:100%;display:flex;'
                f'align-items:center;justify-content:center;">'
                f'<img src="images/{name}" style="max-width:100%;max-height:100%;display:block;" alt=""/>'
                f'</div>'
            )
        return (
            f'<div style="text-align:center;margin:2em 0;">'
            f'<img src="images/{name}" style="max-width:100%;height:auto;display:block;margin:auto;" alt=""/>'
            f'</div>'
        )

    def make_illus_xhtml(idx):
        """Crée un fichier XHTML dédié pour une image pleine page."""
        name    = f"illus_{idx:03d}.xhtml"
        img_nm  = f"img_{idx:03d}.jpg"
        content = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
<title>Illustration</title>
<style>
  html, body {{
    margin: 0; padding: 0;
    width: 100%; height: 100%;
    background: #000;
  }}
  .fullpage {{
    width: 100%; height: 100%;
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .fullpage img {{
    max-width: 100%;
    max-height: 100%;
    display: block;
  }}
</style>
</head>
<body>
<div class="fullpage">
  <img src="images/{img_nm}" alt=""/>
</div>
</body>
</html>
"""
        path = oebps / name
        path.write_text(content, encoding="utf8")
        return name

    # Ensembles pour ne traiter chaque chaîne qu'une fois
    processed_chains = set()

    # Parcours des segments
    i = 0
    while i < len(segments):
        seg = segments[i]

        if seg[0] == "chapter":
            content_parts.append(
                f'<h2 style="text-align:center;margin-top:0;margin-bottom:0.2em;page-break-before:always;">'
                f'{escape_html(seg[1])}</h2>'
            )
            i += 1
            continue

        if seg[0] == "subtitle":
            content_parts.append(
                f'<p style="text-align:center;font-style:italic;margin-top:0;margin-bottom:1.5em;">'
                f'{escape_html(seg[1])}</p>'
            )
            i += 1
            continue

        if seg[0] == "text":
            txt = seg[1].strip()
            if txt:
                # Convertir en HTML : chaque ligne → <p>
                paras = [p.strip() for p in txt.split("\n") if p.strip()]
                for para in paras:
                    content_parts.append(f"<p>{escape_html(para)}</p>")
            i += 1
            continue

        if seg[0] == "img":
            idx = seg[1]
            cid = chain_id_by_imgidx[idx]

            if cid in processed_chains:
                i += 1
                continue

            processed_chains.add(cid)

            # Collecter toute la chaîne à partir de cid
            # La chaîne = tous les IMG (à partir de i) dont chain_id == cid
            chain_imgs = [
                (pos, segments[pos][1])
                for pos in range(i, len(segments))
                if segments[pos][0] == "img" and chain_id_by_imgidx.get(segments[pos][1]) == cid
            ]

            for chain_pos, chain_idx in chain_imgs:

                meta_info = img_meta.get(chain_idx, {})
                is_fp     = meta_info.get("is_fullpage", False)
                is_banned = meta_info.get("is_banned",   False)

                img_name = f"img_{chain_idx:03d}.jpg"

                # Manifester l'image
                manifest_items.append(
                    f'<item id="img{chain_idx}" href="images/{img_name}" media-type="image/jpeg"/>'
                )

                if is_banned:
                    # Invisible dans le flux, pas de page dédiée
                    content_parts.append(img_tag(chain_idx, banned=True))

                elif is_fp:
                    # Page XHTML dédiée
                    illus_name = make_illus_xhtml(chain_idx)
                    illus_id   = f"illus{chain_idx}"
                    manifest_items.append(
                        f'<item id="{illus_id}" href="{illus_name}" media-type="application/xhtml+xml"/>'
                    )
                    spine_items.append((illus_id, chain_idx, "fullpage"))

                else:
                    # Image inline dans content.xhtml
                    content_parts.append(img_tag(chain_idx, fullpage=False))

            i += 1
            continue

        i += 1

    # ── 5. Écrire content.xhtml ───────────────────────────────────────────────

    body_html = "\n".join(content_parts)

    content_xhtml = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
<title>{book_title}</title>
<style>
  body {{ font-family: serif; line-height: 1.6; margin: 2em; }}
  p {{ margin: 0.5em 0; text-indent: 1.5em; }}
</style>
</head>
<body>
{body_html}
</body>
</html>
"""

    (oebps / "content.xhtml").write_text(content_xhtml, encoding="utf8")

    # ── 6. Construire content.opf ─────────────────────────────────────────────

    # La spine : content.xhtml en premier, puis les pages illustration
    # insérées à leur position logique.
    # Pour une insertion correcte dans la spine on aurait besoin d'un
    # interleaving texte/illus, mais comme le texte est un seul xhtml,
    # on place les illustrations APRÈS (comportement standard EPUB3
    # avec page-spread properties si souhaité).
    # Si tu veux un interleaving fin, le texte devrait être splitté par chapitre.

    spine_xml = '<itemref idref="content"/>\n'
    for illus_id, _, kind in spine_items:
        spine_xml += f'    <itemref idref="{illus_id}" properties="rendition:layout-pre-paginated rendition:spread-none"/>\n'

    manifest_xml = (
        '<item id="content" href="content.xhtml" media-type="application/xhtml+xml"/>\n    '
        + "\n    ".join(manifest_items)
    )

    content_opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf"
         xmlns:rendition="http://www.idpf.org/vocab/rendition/#"
         unique-identifier="BookId" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>{book_title}</dc:title>
    <dc:identifier id="BookId">trace-book</dc:identifier>
    <meta property="rendition:layout">reflowable</meta>
    <meta name="cover" content="img0"/>
  </metadata>

  <manifest>
    {manifest_xml}
  </manifest>

  <spine>
    {spine_xml}
  </spine>
</package>
"""

    (oebps / "content.opf").write_text(content_opf, encoding="utf8")

    if layout is not None:
        # EPUB reconstruit depuis la mise en page : ordre du livre, vrais paragraphes, images à leur taille
        for old in list(oebps.glob("*.xhtml")) + [oebps / "content.opf"]:
            old.unlink(missing_ok=True)
        by_stem_e = {Path(src).stem: src for pg in layout["pages"] for src, *_ in pg["imgs"]}
        img_rel = {}
        for idx, m in meta_by_id.items():
            src = by_stem_e.get(Path(m["proxy"]).stem)
            f = images_out / f"img_{idx:03d}.jpg"
            if src and not m.get("banned") and f.is_file():
                img_rel[src] = f.relative_to(oebps).as_posix()
        facsimile.build_epub(layout, img_rel, oebps, book_title)

    # ── 7. META-INF + mimetype ─────────────────────────────────────────────────

    meta_inf = tmp / "META-INF"
    meta_inf.mkdir(exist_ok=True)

    (meta_inf / "container.xml").write_text("""<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0"
xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
   <rootfiles>
      <rootfile full-path="OEBPS/content.opf"
      media-type="application/oebps-package+xml"/>
   </rootfiles>
</container>
""")

    (tmp / "mimetype").write_text("application/epub+zip")

    # ── 8. Zipper l'EPUB ──────────────────────────────────────────────────────

    epub = writable_path(out_dir / f"{trace.stem}_restored.epub")

    with zipfile.ZipFile(epub, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.write(tmp / "mimetype", "mimetype", compress_type=zipfile.ZIP_STORED)
        # seulement le livre : les fichiers de la notice (texte brut, .pnak, métadonnées) restent dehors
        for root in ("META-INF", "OEBPS"):
            for p in sorted((tmp / root).rglob("*")):
                if p.is_file():
                    z.write(p, p.relative_to(tmp).as_posix())

    print("\nEPUB rebuilt:", epub)

    keep_epub = output_format == "both"     # PDF + EPUB : l'EPUB reste à côté du PDF
    if output_format in ("pdf", "both") and layout is not None:
        # fac-similé : chaque page à sa taille, chaque ligne et chaque image à sa place d'origine
        pdf = writable_path(out_dir / f"{trace.stem}_restored.pdf")
        by_stem = {Path(src).stem: src for pg in layout["pages"] for src, *_ in pg["imgs"]}
        image_for_src = {}
        for idx, m in meta_by_id.items():
            src = by_stem.get(Path(m["proxy"]).stem)
            f = images_out / f"img_{idx:03d}.jpg"
            if src and not m.get("banned") and f.is_file():
                image_for_src[src] = f.relative_to(tmp).as_posix()
        facsimile.render_pdf(layout, image_for_src, tmp, pdf, TYPST)
        if not keep_epub:
            epub.unlink()
        print(f"\nPDF (mise en page d'origine) : {pdf}")
        return pdf
    if output_format in ("pdf", "both"):
        pdf = writable_path(out_dir / f"{trace.stem}_restored.pdf")
        epub_to_pdf(epub, pdf, label="TRACE-B")       # ancienne notice sans mise en page : via Calibre
        if not keep_epub:
            epub.unlink()
        print(f"\nPDF : {pdf}")
        return pdf
    return epub


# ─────────────────────────────────────────────────────────────────────────────
# ENCODE
# ─────────────────────────────────────────────────────────────────────────────

def encode(pdf, img_mode="standard", title="TRACE Book", out_dir=None, *, notice_name=None):

    prepare()

    source = Path(pdf)
    pdf_path = normalize_input_to_pdf(source, WORK / "source_pdf")
    xml = extract_pdf(pdf_path)
    try:
        n_fixed = facsimile.fix_images(pdf_path, xml, WORK)
        print(f"Images relues avec leur transparence : {n_fixed}")
    except Exception as exc:  # noqa: BLE001
        print(f"  ⚠️  Relecture des images : {exc}")

    img_paths, img_flags = prepare_images()

    txt, img_meta = build_text(xml, img_paths, img_flags)

    # Mise en page d'origine (lignes, positions, images) : le texte s'en déduit, il n'est pas stocké à part
    layout = facsimile.layout_from_xml(xml, pdf_path)
    original_text = Path(txt).read_text(encoding="utf8")
    check_xml = facsimile.xml_from_layout(layout, WORK / "layout_check.xml")
    rebuilt, _ = build_text(check_xml, img_paths, img_flags)
    if Path(rebuilt).read_text(encoding="utf8") == original_text:
        text_xz = facsimile.write_layout(layout, WORK / facsimile.LAYOUT_NAME)
        print(f"Mise en page gardée : {text_xz.stat().st_size / 1024:.0f} Ko (texte compris)")
    else:
        # par prudence : le texte reconstruit diffère, on garde le texte tel quel (sans mise en page)
        print("  ⚠️  Mise en page : texte reconstruit différent, notice sans mise en page")
        Path(txt).write_text(original_text, encoding="utf8")
        text_xz = compress_text(txt)

    proxies, meta = process_images(img_paths, img_flags, mode=img_mode)

    bpnak_name = notice_name or f"{source.stem}.bpnak"
    trace = build_trace(proxies, meta, text_xz, img_meta, title=title, out_name=bpnak_name)

    if out_dir:
        dest_dir = Path(out_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / bpnak_name
        shutil.copy2(trace, dest)
        print(f"\nNotice : {dest}")
    else:
        print(f"\nNotice : {trace}")


def main():

    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["encode", "decode"])
    parser.add_argument("input")
    parser.add_argument("--img-mode", default="standard",
                        choices=list(BOOK_LEVELS),
                        help="Qualité des illustrations : high_fidelity (archive), standard (HD, défaut), "
                             "balanced, compact, aggressive, low")
    parser.add_argument("--title", default=None,
                        help="Titre du livre (défaut: nom du fichier PDF)")
    parser.add_argument("--out", default=None,
                        help="Dossier de sortie (encode : .bpnak, decode : EPUB restauré)")
    parser.add_argument(
        "--notice-name",
        default=None,
        help="Nom de la notice .bpnak (défaut : <source>.bpnak)",
    )
    parser.add_argument(
        "--format",
        default="epub",
        choices=["epub", "pdf", "both"],
        help="Decode : livre restauré en epub, pdf (fac-similé de la mise en page d'origine) ou both (les deux)",
    )
    args = parser.parse_args()

    if args.mode == "encode":
        title = args.title if args.title else Path(args.input).stem.replace("-", " ").replace("_", " ").title()
        out = Path(args.out) if args.out else None
        encode(
            Path(args.input),
            img_mode=args.img_mode,
            title=title,
            out_dir=out,
            notice_name=args.notice_name,
        )

    if args.mode == "decode":
        out = Path(args.out) if args.out else None
        decode(Path(args.input), out_dir=out, output_format=args.format)


if __name__ == "__main__":
    main()
