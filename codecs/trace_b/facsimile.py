"""TRACE-B — mise en page d'origine : sauvegarde (layout.json.xz) et restauration en PDF fac-similé.

À l'encodage, pdftohtml -xml donne pour chaque page sa taille et, pour chaque ligne, sa position, sa largeur,
sa police et son texte ; pour chaque image, sa place exacte. On garde tout cela (quelques Ko après xz) au lieu
du seul texte recollé : le texte du livre se déduit de ces lignes, il n'est pas stocké deux fois.

Au décodage :
  - PDF : chaque page est recomposée à sa taille, chaque ligne à sa place et à sa largeur (Typst), les images à
    leur place exacte. Pagination, folios, pages blanches et doubles pages en vis-à-vis sont ceux du livre.
  - EPUB : on reconstruit le XML pdftohtml et le chemin habituel (build_text) produit le texte fluide.
"""

from __future__ import annotations

import json
import lzma
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

LAYOUT_NAME = "layout.json.xz"
LAYOUT_VERSION = 1


# ── encodage ────────────────────────────────────────────────────────────────────────────────────────────────
def layout_from_xml(xml_path: Path, pdf_path: Path | None = None) -> dict:
    root = ET.parse(xml_path).getroot()
    fonts = {}
    for fs in root.iter("fontspec"):
        fonts[fs.attrib["id"]] = [int(fs.attrib.get("size", 12)), fs.attrib.get("family", ""),
                                  fs.attrib.get("color", "#000000")]
    pages = []
    for page in root.findall("page"):
        lines, imgs = [], []
        for e in page:
            a = e.attrib
            if e.tag == "text":
                txt = "".join(e.itertext())
                if not txt.strip():
                    continue
                style = ("b" if e.find(".//b") is not None else "") + ("i" if e.find(".//i") is not None else "")
                lines.append([int(a.get("top", 0)), int(a.get("left", 0)), int(a.get("width", 0)),
                              int(a.get("height", 0)), a.get("font", "0"), txt, style])
            elif e.tag == "image":
                imgs.append([Path(a.get("src", "")).name, int(a.get("top", 0)), int(a.get("left", 0)),
                             int(a.get("width", 0)), int(a.get("height", 0)), len(lines)])
        pages.append({"n": int(page.attrib.get("number", len(pages) + 1)),
                      "w": int(page.attrib.get("width", 0)), "h": int(page.attrib.get("height", 0)),
                      "lines": lines, "imgs": imgs})
    # unités pdftohtml → points PDF
    pt = 1.0
    if pdf_path is not None and pages:
        try:
            import fitz

            doc = fitz.open(str(pdf_path))
            r = doc[0].rect
            pt = r.width / pages[0]["w"] if pages[0]["w"] else 1.0
            for k, p in enumerate(pages):
                if k < len(doc):
                    d = _drawings(doc[k])
                    if d:
                        p["draw"] = d
        except Exception:  # noqa: BLE001
            pt = 72 / 108          # pdftohtml : 1,5 unité par point par défaut
    lay = {"v": LAYOUT_VERSION, "pt": pt, "fonts": fonts, "pages": pages}
    view = page_layout(lay, pdf_path)
    if view:
        lay["view"] = view
    return lay


def _full_image(p: dict) -> bool:
    W, H = p.get("w", 0), p.get("h", 0)
    if W <= 0 or H <= 0:
        return False
    return any(i[3] * i[4] >= 0.85 * W * H for i in p["imgs"])


def page_layout(layout: dict, pdf_path=None) -> str | None:
    """Affichage en double page à imposer au lecteur PDF. Une illustration en double page occupe deux pages
    pleines qui se suivent : si la première est paire (cas du livre imprimé, la couverture seule à droite),
    il faut « TwoPageRight », si elle est impaire « TwoPageLeft ». Sans double page détectée, on reprend
    le réglage du PDF d'origine s'il en a un."""
    pages = layout["pages"]
    vote = Counter()
    for k in range(len(pages) - 1):
        if _full_image(pages[k]) and _full_image(pages[k + 1]) \
                and not _full_image(pages[k - 1] if k else {"imgs": []}) \
                and not (k + 2 < len(pages) and _full_image(pages[k + 2])):
            vote["TwoPageRight" if (k + 1) % 2 == 0 else "TwoPageLeft"] += 1
    if vote:
        return vote.most_common(1)[0][0]
    if pdf_path is not None:
        try:
            import fitz

            pl = fitz.open(str(pdf_path)).pagelayout
            if pl and pl != "SinglePage":
                return pl
        except Exception:  # noqa: BLE001
            pass
    return None


MAX_PATHS_PER_PAGE = 4000      # au-delà (gravure vectorielle très dense), la page garde ses seules images et texte


def _hex(c) -> str | None:
    if c is None:
        return None
    return "#%02x%02x%02x" % tuple(max(0, min(255, round(v * 255))) for v in (list(c) + [0, 0, 0])[:3])


def _drawings(page) -> list:
    """Dessins vectoriels de la page (filets, cadres, fonds, schémas), en points, arrondis au dixième :
    [remplissage, trait, épaisseur, opacité, fermé, [opérations]] ; opérations : M x y, L x y, C x1 y1 x2 y2 x y."""
    out = []
    try:
        paths = page.get_drawings()
    except Exception:  # noqa: BLE001
        return out
    if len(paths) > MAX_PATHS_PER_PAGE:
        return out
    r1 = lambda v: round(float(v), 1)  # noqa: E731
    for d in paths:
        fill, stroke = _hex(d.get("fill")), _hex(d.get("color"))
        if fill is None and stroke is None:
            continue
        ops, cur = [], None
        for it in d.get("items", []):
            kind = it[0]
            if kind == "l":
                a, b = it[1], it[2]
                if cur is None or abs(cur[0] - a.x) > 0.05 or abs(cur[1] - a.y) > 0.05:
                    ops += ["M", r1(a.x), r1(a.y)]
                ops += ["L", r1(b.x), r1(b.y)]
                cur = (b.x, b.y)
            elif kind == "c":
                a, c1, c2, b = it[1], it[2], it[3], it[4]
                if cur is None or abs(cur[0] - a.x) > 0.05 or abs(cur[1] - a.y) > 0.05:
                    ops += ["M", r1(a.x), r1(a.y)]
                ops += ["C", r1(c1.x), r1(c1.y), r1(c2.x), r1(c2.y), r1(b.x), r1(b.y)]
                cur = (b.x, b.y)
            elif kind == "re":
                q = it[1]
                ops += ["M", r1(q.x0), r1(q.y0), "L", r1(q.x1), r1(q.y0), "L", r1(q.x1), r1(q.y1),
                        "L", r1(q.x0), r1(q.y1), "Z"]
                cur = None
            elif kind == "qu":
                q = it[1]
                ops += ["M", r1(q.ul.x), r1(q.ul.y), "L", r1(q.ur.x), r1(q.ur.y), "L", r1(q.lr.x), r1(q.lr.y),
                        "L", r1(q.ll.x), r1(q.ll.y), "Z"]
                cur = None
        if ops:
            op = d.get("fill_opacity")
            out.append([fill, stroke, r1(d.get("width") or 0), 1 if d.get("closePath") else 0,
                        r1(op if op is not None else 1), ops])
    return out


def write_layout(layout: dict, path: Path) -> Path:
    raw = json.dumps(layout, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    path.write_bytes(lzma.compress(raw, preset=9 | lzma.PRESET_EXTREME))
    return path


def read_layout(data: bytes) -> dict:
    return json.loads(lzma.decompress(data).decode("utf-8"))


def xml_from_layout(layout: dict, path: Path) -> Path:
    """XML au format pdftohtml, pour réutiliser build_text à l'identique."""
    root = ET.Element("pdf2xml")
    for fid, (size, fam, col) in layout["fonts"].items():
        ET.SubElement(root, "fontspec", id=fid, size=str(size), family=fam, color=col)
    for p in layout["pages"]:
        pe = ET.SubElement(root, "page", number=str(p["n"]), position="absolute", top="0", left="0",
                           height=str(p["h"]), width=str(p["w"]))
        # ordre d'origine : chaque image retient combien de lignes la précédaient dans le flux pdftohtml
        items = []
        pending = list(p["imgs"])
        for k, l in enumerate(p["lines"]):
            while pending and pending[0][5] <= k:
                items.append(("i", pending.pop(0)))
            items.append(("t", l))
        items += [("i", i) for i in pending]
        for kind, it in items:
            if kind == "t":
                top, left, w, h, font, txt, style = it
                te = ET.SubElement(pe, "text", top=str(top), left=str(left), width=str(w), height=str(h), font=font)
                tgt = te
                if "b" in style:
                    tgt = ET.SubElement(tgt, "b")
                if "i" in style:
                    tgt = ET.SubElement(tgt, "i")
                tgt.text = txt
            else:
                src, top, left, w, h = it[:5]
                ET.SubElement(pe, "image", top=str(top), left=str(left), width=str(w), height=str(h), src=src)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return path


# ── PDF fac-similé (Typst) ──────────────────────────────────────────────────────────────────────────────────
_SANS = ("Sans", "Arial", "Helvetica", "Verdana", "Calibri", "Segoe", "Roboto", "Inter", "Tahoma", "Lato",
         "Montserrat", "Ubuntu", "Futura", "Gill", "Franklin", "Myriad", "Frutiger", "Univers", "Avenir")
_MONO = ("Mono", "Courier", "Consolas", "Menlo", "Code")


def font_family(pdf_name: str) -> list[str]:
    """Nom de police du PDF (« ABCDEF+DejaVuSans-Bold ») → familles à essayer : la police d'origine si elle est
    installée, sinon une police de la même famille (empattement, sans empattement, chasse fixe)."""
    import re

    base = pdf_name.split("+")[-1]
    base = re.sub(r"[-,](Bold|Italic|Oblique|Regular|Roman|Book|Medium|Light|Semibold|BoldItalic|It|Bd|BdIt)\b.*$",
                  "", base)
    base = re.sub(r"(PSMT|PS|MT|Std|Pro|LT)$", "", base)
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base).strip()
    names = [n for n in dict.fromkeys([base, spaced]) if n]
    if any(k.lower() in base.lower() for k in _MONO):
        fall = ["DejaVu Sans Mono", "Consolas", "Courier New"]
    elif any(k.lower() in base.lower() for k in _SANS):
        fall = ["DejaVu Sans", "Arial", "Liberation Sans", "Segoe UI"]
    else:
        fall = ["EB Garamond", "Garamond", "Times New Roman", "Libertinus Serif"]
    return names + [f for f in fall if f not in names]


def _style_from_name(name: str) -> str:
    """Graisse et style tirés du nom de la police (beaucoup de PDF ne marquent pas le gras autrement)."""
    n = name.split("+")[-1].lower()
    s = ""
    if any(k in n for k in ("black", "heavy", "extrabold", "ultrabold")):
        s += "B"
    elif any(k in n for k in ("bold", "semibold", "demi", "-bd")):
        s += "b"
    elif "medium" in n:
        s += "m"
    if any(k in n for k in ("italic", "oblique", "-it")):
        s += "i"
    return s


_PREAMBLE = r"""
#set page(margin: 0pt)
#set text(lang: "fr", hyphenate: false, top-edge: "ascender", bottom-edge: "descender", fallback: true)
#set par(spacing: 0pt, leading: 0pt)
// Une ligne du livre : posée à sa place, à sa largeur d'origine.
// Plus étroite que l'original : espaces élargis (justification) ; plus large : resserrée horizontalement.
#let L(x, y, w, s, f, c, st, t) = place(top + left, dx: x, dy: y, context {
  let body = text(font: f, size: s, fill: rgb(c), weight: if "B" in st { "black" } else if "b" in st { "bold" } else if "m" in st { "medium" } else { "regular" },
                  style: if "i" in st { "italic" } else { "normal" }, t)
  let m = measure(body).width
  if m > w {
    box(width: w, scale(x: (w / m) * 100%, origin: left, reflow: true, body))
  } else if t.contains(" ") and m > w * 0.87 {
    box(width: w, par(justify: true, body + linebreak(justify: true)))
  } else {
    box(body)
  }
})
#let I(x, y, w, h, src) = place(top + left, dx: x, dy: y, image(read(src, encoding: none), width: w, height: h, fit: "stretch"))
#let P(fill, stroke, sw, op, closed, ..segs) = place(top + left, dx: 0pt, dy: 0pt, curve(
  fill: if fill == none { none } else { rgb(fill).transparentize(100% - op * 100%) },
  stroke: if stroke == none or sw == 0 { if stroke == none { none } else { 0.3pt + rgb(stroke) } } else { sw * 1pt + rgb(stroke) },
  ..segs.pos()))
"""


def _curve_segs(ops: list) -> str:
    out, i = [], 0
    pt = lambda x, y: f"({x}pt, {y}pt)"  # noqa: E731
    while i < len(ops):
        o = ops[i]
        if o == "M":
            out.append(f"curve.move({pt(ops[i + 1], ops[i + 2])})"); i += 3
        elif o == "L":
            out.append(f"curve.line({pt(ops[i + 1], ops[i + 2])})"); i += 3
        elif o == "C":
            out.append(f"curve.cubic({pt(ops[i + 1], ops[i + 2])}, {pt(ops[i + 3], ops[i + 4])}, "
                       f"{pt(ops[i + 5], ops[i + 6])})"); i += 7
        else:                       # Z
            out.append("curve.close()"); i += 1
    return ", ".join(out)


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def typst_source(layout: dict, image_for_src: dict[str, str]) -> str:
    """image_for_src : nom d'origine (layout-12_1.jpg) → chemin de l'image restaurée (relatif au .typ)."""
    k = layout["pt"]
    fonts = layout["fonts"]
    out = [_PREAMBLE]
    for fid, (_size, fam, _col) in fonts.items():
        out.append(f"#let F{fid} = (" + ", ".join(_q(n) for n in font_family(fam)) + ",)")
    for p in layout["pages"]:
        out.append(f"#page(width: {p['w'] * k:.2f}pt, height: {p['h'] * k:.2f}pt)[")
        for fill, stroke, sw, closed, op, ops in p.get("draw", []):
            fz = "none" if fill is None else _q(fill)
            sz = "none" if stroke is None else _q(stroke)
            out.append(f"#P({fz}, {sz}, {sw}, {op}, {closed}, {_curve_segs(ops)})")
        for src, top, left, w, h, *_ in p["imgs"]:
            path = image_for_src.get(src)
            if path:
                out.append(f"#I({left * k:.2f}pt, {top * k:.2f}pt, {w * k:.2f}pt, {h * k:.2f}pt, {_q(path)})")
        for top, left, w, h, font, txt, style in p["lines"]:
            size, fam, col = fonts.get(font, [12, "", "#000000"])
            fvar = f"F{font}" if font in fonts else '"Libertinus Serif"'
            style = style + _style_from_name(fam)
            out.append(f"#L({left * k:.2f}pt, {top * k:.2f}pt, {w * k:.2f}pt, {size * k:.2f}pt, {fvar}, "
                       f"{_q(col)}, {_q(style)}, {_q(txt)})")
        out.append("]")
    return "\n".join(out)


def render_pdf(layout: dict, image_for_src: dict[str, str], work: Path, pdf_out: Path, typst_exe: Path) -> Path:
    src = work / "facsimile.typ"
    src.write_text(typst_source(layout, image_for_src), encoding="utf-8")
    cmd = [str(typst_exe), "compile", "--root", str(work), str(src), str(pdf_out)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode == 0 and pdf_out.is_file() and layout.get("view"):
        try:                                       # doubles pages en vis-à-vis à l'ouverture
            import fitz

            d = fitz.open(str(pdf_out))
            d.set_pagelayout(layout["view"])
            if layout["view"] in ("TwoPageRight", "TwoPageLeft"):
                d.xref_set_key(d.pdf_catalog(), "ViewerPreferences/Direction", "/L2R")
            tmp = pdf_out.with_suffix(".tmp.pdf")
            d.save(str(tmp), garbage=1, deflate=True)
            d.close()
            tmp.replace(pdf_out)
        except Exception as exc:  # noqa: BLE001
            print(f"  ⚠️  Réglage double page : {exc}")
    if proc.returncode != 0 or not pdf_out.is_file():
        raise RuntimeError(f"Typst : {proc.stderr.strip()[:800]}")
    return pdf_out


# ── EPUB fluide depuis la mise en page ──────────────────────────────────────────────────────────────────────
# Les règles d'affichage se décident ici, à la reconstruction, d'après la taille réelle de chaque image sur sa
# page : rien n'est détruit dans la notice.
#   - illustration pleine page (≥ 55 % de la page, ou seule sur une page sans texte) : sa propre page, à sa place
#     dans le fil du livre, côté gauche ou droit comme dans le livre (vis-à-vis des doubles pages) ;
#   - fine bande (gouttière, raccord de double page) : laissée au PDF fac-similé ;
#   - autre image (logo, vignette) : dans le texte, à sa largeur relative d'origine.
import html as _html
from collections import Counter


def _esc(s: str) -> str:
    return _html.escape(s, quote=True)


def _merge_fragments(lines: list) -> list:
    """Morceaux d'une même ligne (pdftohtml sépare parfois le trait d'union de fin de ligne, ou un mot en
    italique) réunis en une ligne : même hauteur, de gauche à droite."""
    out = []
    for l in sorted(lines, key=lambda l: (l[0], l[1])):
        if out and abs(out[-1][0] - l[0]) <= 3 and l[1] >= out[-1][1]:
            a = out[-1]
            gap = l[1] - (a[1] + a[2])
            sep = "" if l[5].strip() == "-" or a[5].rstrip().endswith("-") else " "
            right = max(a[1] + a[2], l[1] + l[2])
            out[-1] = [a[0], a[1], right - a[1], a[3], a[4], a[5].rstrip() + sep + l[5].strip(), a[6]]
        else:
            out.append(list(l))
    return out


def _columns(lines: list, W: int) -> float | None:
    """Abscisse de séparation si la page est en deux colonnes (assez de lignes de chaque côté du milieu, presque
    aucune ligne qui l'enjambe), sinon None."""
    if len(lines) < 12 or W <= 0:
        return None
    mid = W / 2
    left = sum(1 for l in lines if l[1] + l[2] < mid + 0.02 * W)
    right = sum(1 for l in lines if l[1] > mid - 0.02 * W)
    span = len(lines) - left - right
    if left >= 0.25 * len(lines) and right >= 0.25 * len(lines) and span <= 0.1 * len(lines):
        return mid
    return None


def _page_items(p: dict) -> list[tuple]:
    lines = _merge_fragments(p["lines"])
    split = _columns(lines, p.get("w", 0))

    def col(x, w):
        # colonnes : celle de gauche d'abord ; une ligne qui enjambe le milieu (titre) reste avec la gauche
        return 1 if split is not None and x > split - 0.02 * p["w"] else 0

    items = ([(col(l[1], l[2]), l[0], 0, "t", l) for l in lines]
             + [(col(i[2], i[3]), i[1], 1, "i", i) for i in p["imgs"]])
    return [(kind, it) for *_, kind, it in sorted(items, key=lambda x: (x[0], x[1], x[2]))]


def _body_metrics(layout: dict) -> tuple[str, int, int, int]:
    """Police du corps de texte, marge gauche, bord droit et pas de ligne les plus fréquents."""
    fonts = Counter(l[4] for p in layout["pages"] for l in p["lines"])
    body_font = fonts.most_common(1)[0][0] if fonts else "0"
    lefts = Counter(l[1] for p in layout["pages"] for l in p["lines"] if l[4] == body_font)
    rights = Counter(l[1] + l[2] for p in layout["pages"] for l in p["lines"] if l[4] == body_font)
    steps = Counter()
    for p in layout["pages"]:
        body = [l for l in p["lines"] if l[4] == body_font]
        for a, b in zip(body, body[1:]):
            if 0 < b[0] - a[0] < 80:
                steps[b[0] - a[0]] += 1
    left = lefts.most_common(1)[0][0] if lefts else 0
    right = rights.most_common(1)[0][0] if rights else 0
    step = steps.most_common(1)[0][0] if steps else 20
    return body_font, left, right, step


def build_epub(layout: dict, image_for_src: dict[str, str], oebps: Path, title: str) -> None:
    """Écrit les XHTML et content.opf dans oebps. image_for_src : nom d'origine → chemin relatif à oebps."""
    fonts = layout["fonts"]
    body_font, L0, R0, step = _body_metrics(layout)
    body_size = fonts.get(body_font, [12])[0]
    files: list[dict] = []          # {"name", "kind": "text"|"illus", "html": [...], "spread": str|None}
    cur = {"name": None, "kind": "text", "html": []}
    para: list[str] = []
    para_cls = ""
    prev = None                     # (ligne précédente, page)
    cover = None
    manifest_imgs: dict[str, str] = {}
    pending: list[tuple[str, str]] = []     # illustrations pleine page en attente de la fin du paragraphe

    def full_page(path: str) -> str:
        """Illustration pleine page : enveloppe SVG à la taille de l'écran (méthode des couvertures Calibre),
        l'image remplit la page en gardant ses proportions, sur liseuse comme sur ordinateur, même petite."""
        try:
            from PIL import Image

            with Image.open(oebps / path) as im:
                w, h = im.size
        except Exception:  # noqa: BLE001
            return f'<div class="full"><img src="{_esc(path)}" alt=""/></div>'
        return ('<div class="full"><svg xmlns="http://www.w3.org/2000/svg" '
                'xmlns:xlink="http://www.w3.org/1999/xlink" version="1.1" width="100%" height="100%" '
                f'viewBox="0 0 {w} {h}" preserveAspectRatio="xMidYMid meet">'
                f'<image width="{w}" height="{h}" xlink:href="{_esc(path)}"/></svg></div>')

    def emit_pending():
        nonlocal pending
        for path, spread in pending:
            new_file("illus", spread)
            cur["html"].append(full_page(path))
            new_file("text")
        pending = []

    def flush_para():
        nonlocal para, para_cls
        if para:
            txt = ""
            for piece in para:
                if txt.endswith("-") and piece[:1].islower():
                    txt = txt[:-1] + piece
                elif txt:
                    txt += " " + piece
                else:
                    txt = piece
            txt = " ".join(txt.split())
            cls = f' class="{para_cls}"' if para_cls else ""
            cur["html"].append(f"<p{cls}>{_esc(txt)}</p>")
        para, para_cls = [], ""

    def new_file(kind, spread=None):
        nonlocal cur
        flush_para()
        if cur["html"]:
            files.append(cur)
        cur = {"name": None, "kind": kind, "html": [], "spread": spread}

    for p in layout["pages"]:
        W, H = p["w"], p["h"]
        page_has_text = any(l[5].strip() and not (l[5].strip().isdigit() and (l[0] > 0.88 * H or l[0] < 0.08 * H))
                            for l in p["lines"])
        for kind, it in _page_items(p):
            if kind == "i":
                src, top, left, w, h = it[:5]
                path = image_for_src.get(src)
                if not path or w <= 0 or h <= 0:
                    continue
                area = (w * h) / float(W * H)
                if min(w, h) < 0.06 * min(W, H) or not (0.2 <= w / h <= 5):
                    continue                                   # bande de gouttière : PDF seulement
                manifest_imgs[path] = src
                if area >= 0.55 or (not page_has_text and area >= 0.25):
                    spread = "page-spread-left" if p["n"] % 2 == 0 else "page-spread-right"
                    if cover is None and p["n"] == 1:
                        cover = path
                    # au milieu d'un paragraphe, l'illustration attend qu'il se termine (pas de phrase coupée)
                    pending.append((path, spread))
                    if not para:
                        emit_pending()
                else:
                    flush_para()
                    pct = max(8, min(100, round(100 * w / max(1, R0 - L0))))
                    cur["html"].append(f'<div class="fig"><img src="{_esc(path)}" style="width:{pct}%" alt=""/></div>')
                    prev = None
                continue
            top, left, w, h, font, txt, style = it
            t = txt.strip()
            if not t:
                continue
            if t.isdigit() and (top > 0.88 * H or top < 0.08 * H):
                continue                                       # folio
            size = fonts.get(font, [body_size])[0]
            right = left + w
            centered = left > L0 + 2 * size and abs((left - L0) - (R0 - right)) < 1.5 * size
            if size >= 1.3 * body_size:
                flush_para()
                emit_pending()
                if cur["html"] and cur["html"][-1].startswith("<h2"):
                    cur["html"].append(f'<p class="c it sub">{_esc(t)}</p>')      # sous-titre
                else:
                    cur["html"].append(f"<h2>{_esc(t)}</h2>")
                prev = None
                continue
            pl = prev[0] if prev else None
            start = (pl is None or centered
                     or t[:1] in "—–"                                   # réplique de dialogue
                     or left > pl[1] + 0.5 * size                       # plus en retrait que la ligne d'avant
                     or pl[1] + pl[2] < R0 - 2 * size                   # la ligne d'avant finissait court
                     or (left < pl[1] - 0.5 * size and pl[5].rstrip()[-1:] in ".!?…»")
                     or (prev[1] == p["n"] and top - pl[0] > 1.8 * step))
            if start:
                flush_para()
                emit_pending()
                para_cls = "c" if centered else ("i" if left > L0 + 0.5 * size else "")
            if "i" in style and "b" not in style and start and centered:
                para_cls = "c it"
            para.append(t)
            prev = (it, p["n"])
    flush_para()
    emit_pending()
    new_file("text")

    css = ("body{font-family:serif;line-height:1.5;margin:1em}"
           "p{margin:0;text-indent:0;text-align:justify}p.i{text-indent:1.5em}"
           "p.c{text-align:center;margin:.4em 0}p.it{font-style:italic}p.sub{margin-bottom:1.5em}"
           "h2{text-align:center;margin:2em 0 .6em;page-break-before:always}"
           ".fig{text-align:center;margin:.8em 0}.fig img{max-width:100%}"
           "body.illus{margin:0;padding:0}"
           ".full{text-align:center;margin:0;padding:0;height:100vh;width:100%;page-break-before:always}"
           ".full svg{display:block;width:100%;height:100%}"
           ".full img{max-width:100%;max-height:100vh;display:block;margin:0 auto}")
    (oebps / "style.css").write_text(css, encoding="utf-8")

    spine, manifest = [], []
    for k, f in enumerate(files):
        f["name"] = f"part_{k:03d}.xhtml"
        body = "\n".join(f["html"])
        doc = ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
               '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">\n'
               f'<head><title>{_esc(title)}</title><link rel="stylesheet" href="style.css"/></head>\n'
               + ('<body class="illus">' if f["kind"] == "illus" else "<body>")
               + f"\n{body}\n</body>\n</html>\n")
        (oebps / f["name"]).write_text(doc, encoding="utf-8")
        svg = ' properties="svg"' if f["kind"] == "illus" and "<svg" in body else ""
        manifest.append(f'<item id="p{k}" href="{f["name"]}" media-type="application/xhtml+xml"{svg}/>')
        props = f' properties="{f["spread"]}"' if f["kind"] == "illus" and f.get("spread") else ""
        spine.append(f'<itemref idref="p{k}"{props}/>')
    for n, path in enumerate(sorted(manifest_imgs)):
        prop = ' properties="cover-image"' if path == cover else ""
        manifest.append(f'<item id="im{n}" href="{_esc(path)}" media-type="image/jpeg"{prop}/>')
    manifest.append('<item id="css" href="style.css" media-type="text/css"/>')
    manifest.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')
    first = files[0]["name"] if files else "part_000.xhtml"
    (oebps / "nav.xhtml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>'
        f'{_esc(title)}</title></head><body><nav epub:type="toc"><ol><li><a href="{first}">{_esc(title)}</a></li>'
        "</ol></nav></body></html>\n", encoding="utf-8")
    cover_meta = ""
    if cover:
        cover_meta = f'<meta name="cover" content="im{sorted(manifest_imgs).index(cover)}"/>'
    opf = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="BookId" version="3.0">\n'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
           f'<dc:title>{_esc(title)}</dc:title><dc:identifier id="BookId">trace-book</dc:identifier>'
           '<dc:language>fr</dc:language><meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>'
           f"{cover_meta}\n</metadata>\n<manifest>\n" + "\n".join(manifest) + "\n</manifest>\n"
           '<spine page-progression-direction="ltr">\n' + "\n".join(spine) + "\n</spine>\n</package>\n")
    (oebps / "content.opf").write_text(opf, encoding="utf-8")


# ── images : contenu exact (avec transparence) ──────────────────────────────────────────────────────────────
def fix_images(pdf_path: Path, xml_path: Path, img_dir: Path) -> int:
    """pdftohtml extrait les images sans leur masque de transparence (SMask) : un carré blanc 1×1 transparent
    devient un pavé blanc opaque, un logo détouré un rectangle plein. On garde ses positions, mais on réécrit
    chaque fichier avec l'image lue par PyMuPDF, masque appliqué (PNG RGBA, même nom de fichier).
    Les images d'une page sont appariées dans l'ordre d'affichage (ou par position si les listes diffèrent)."""
    import fitz

    doc = fitz.open(str(pdf_path))
    root = ET.parse(xml_path).getroot()
    fixed = 0
    for k, page in enumerate(root.findall("page")):
        if k >= len(doc):
            break
        els = [e for e in page if e.tag == "image" and e.attrib.get("src")]
        if not els:
            continue
        infos = doc[k].get_image_info(xrefs=True)      # xref 0 : image incrustée dans le flux de la page
        sx = doc[k].rect.width / float(page.attrib.get("width", 1) or 1)
        rotated = doc[k].rotation != 0
        for e in els:
            # page tournée (scans) : pdftohtml donne des largeurs/hauteurs négatives — boîte remise à l'endroit
            l, t, w, h = (int(float(e.attrib[a])) for a in ("left", "top", "width", "height"))
            if w < 0:
                l, w = l + w, -w
            if h < 0:
                t, h = t + h, -h
            e.attrib.update(left=str(l), top=str(t), width=str(w), height=str(h))
        full = None
        for j, e in enumerate(els):
            box = [float(e.attrib[a]) * sx for a in ("left", "top", "width", "height")]
            if rotated:
                # page tournée : l'image telle qu'elle s'affiche, découpée dans le rendu de la page
                try:
                    if full is None:
                        n_px = max((i.get("width", 0) for i in infos), default=0)
                        dpi = int(min(300, max(96, 72 * n_px / max(1.0, doc[k].rect.width))))
                        full = (doc[k].get_pixmap(dpi=dpi), dpi / 72.0)
                    pm, z = full
                    from PIL import Image as _I
                    im = _I.frombytes("RGB", (pm.width, pm.height), pm.samples) if pm.n == 3 else None
                    if im is not None and box[2] > 1 and box[3] > 1:
                        crop = im.crop((round(box[0] * z), round(box[1] * z),
                                        round((box[0] + box[2]) * z), round((box[1] + box[3]) * z)))
                        crop.save(img_dir / Path(e.attrib["src"]).name, "PNG")
                        fixed += 1
                except Exception:  # noqa: BLE001
                    pass
                continue
            if len(infos) == len(els):
                info = infos[j]
            else:
                def dist(i):
                    b = i["bbox"]
                    return abs(b[0] - box[0]) + abs(b[1] - box[1]) + abs(b[2] - b[0] - box[2]) + abs(b[3] - b[1] - box[3])
                info = min(infos, key=dist) if infos else None
                if info is None or dist(info) > 6:
                    # pas d'équivalent : la zone telle qu'elle s'affiche, d'après la position pdftohtml (pt)
                    info = {"bbox": (box[0], box[1], box[0] + box[2], box[1] + box[3]), "xref": 0}
            try:
                target = img_dir / Path(e.attrib["src"]).name
                if info.get("width", 0) * info.get("height", 0) < 350 * 350 or not info.get("xref"):
                    # petite image (logo, pictogramme, image 1×1 peinte à travers un masque) : la zone telle
                    # qu'elle s'affiche, fond transparent — vaut pour tous les mécanismes de masque du PDF
                    clip = fitz.Rect(info["bbox"])
                    if clip.width < 0.5 or clip.height < 0.5:
                        continue
                    pix = doc[k].get_pixmap(clip=clip, dpi=288, alpha=True)
                    target.write_bytes(pix.tobytes("png"))
                    fixed += 1
                    continue
                xref = info["xref"]
                pix = fitz.Pixmap(doc, xref)
                if pix.colorspace and pix.colorspace.n not in (1, 3):
                    pix = fitz.Pixmap(fitz.csRGB, pix)
                smask = doc.extract_image(xref).get("smask") or 0
                if smask:
                    pix = fitz.Pixmap(pix, fitz.Pixmap(doc, smask))
                target.write_bytes(pix.tobytes("png"))
                fixed += 1
            except Exception:  # noqa: BLE001 — on garde l'extraction pdftohtml
                continue
    ET.ElementTree(root).write(xml_path, encoding="utf-8", xml_declaration=True)    # boîtes remises à l'endroit
    return fixed
