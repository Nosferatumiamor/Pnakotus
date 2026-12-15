"""
TRACE-I v3 — Compression générative MS-ILLM (Meta NeuralCompression)
====================================================================
Produit des .pnak (notices légères) destinées à l'impression papier (Paper Data).

Trois réglages (MS-ILLM « texturé ») :
    q1  aggressive / compact   ~0,035 bpp   le plus léger, structure gardée
    q2  standard / balanced    ~0,07 bpp    le meilleur compromis (défaut)
    q3  high_fidelity          ~0,14 bpp    quasi exact

Recette hiérarchique :
  1. (q1 et q2) zones plates (ciel, mur, table…) adoucies avant encodage : le codec y dépense moins,
     le décodeur génératif y remet une texture plausible. Les visages ne sont jamais adoucis.
  2. (q1 seulement) visages (YuNet) : découpés, agrandis, encodés à part, recollés au décodage avec un fondu.
     Un petit visage dans le fond n'est plus écrasé par la compression du reste.
     En q2 les visages tiennent déjà : les morceaux coûteraient +50 % pour un gain minime.
En q3 l'image est encodée telle quelle.

USAGE :
    py trace_i.py encode <image> [--out <dossier>] [--mode auto|high_fidelity|standard|balanced|compact|aggressive|low]
    py trace_i.py decode <fichier.pnak> [--out <dossier>] [--png]
    py trace_i.py apercu <image> [--out <dossier>]      # les 3 niveaux, poids réels + images décodées
    py trace_i.py batch  <dossier> [--out <dossier>] [--mode ...]
    py trace_i.py warmup

MODÈLES (tools/msillm) :
    hub/facebookresearch_NeuralCompression_main   code (MIT)
    hub/checkpoints/msillm_target_*.ckpt          poids (CC-BY-NC)
    face_detection_yunet_2023mar.onnx             visages (OpenCV Zoo, MIT)

FICHIER .pnak (version 3) :
    magic 'PNKI', version 0x03, len + nom de modèle ('msillm'), qualité (1..3)
    orig_w, orig_h, img_w, img_h, pad_w, pad_h        6 × uint16
    n_groups (1o) puis groupes de flux (n_items 1o, puis longueur uint32 + octets) :
        groupe 0 : [latent]           image de fond
        groupe 1 : [hyper-latent]
        groupes suivants, un par morceau : [meta, latent, hyper-latent]
            meta = x0, y0, x1, y1 (zone dans l'image), w, h (taille agrandie encodée)  6 × uint16
    len uint16 + nom du fichier source (UTF-8)
    La structure d'en-tête est celle de la v2 : les lecteurs d'en-tête existants restent valides.
"""

import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
import argparse
import io
import struct
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps
import cv2

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from pnakotus.paths import tool as _pnak_tool  # noqa: E402

MSILLM_DIR = _pnak_tool("msillm")
os.environ["TORCH_HOME"] = str(MSILLM_DIR)          # checkpoints : <TORCH_HOME>/hub/checkpoints
HUB_REPO = MSILLM_DIR / "hub" / "facebookresearch_NeuralCompression_main"
if str(HUB_REPO) not in sys.path:
    sys.path.insert(0, str(HUB_REPO))
YUNET_ONNX = MSILLM_DIR / "face_detection_yunet_2023mar.onnx"
PALM_ONNX = MSILLM_DIR / "palm_detection_mediapipe_2023feb.onnx"   # mains (MediaPipe via OpenCV Zoo, Apache-2.0)

import torch  # noqa: E402
import torch.nn.functional as F  # noqa: E402

# ── CONFIG ───────────────────────────────────────────────────
TARGET_LANDSCAPE = (1920, 1080)   # largeur >= hauteur
TARGET_PORTRAIT = (1080, 1920)    # hauteur > largeur
RESTORE_JPEG_QUALITY = 88

MODEL_NAME = "msillm"
MAGIC = b"PNKI"
VERSION = 0x03

# Profils Pnakotus → qualité MS-ILLM + recette
PROFILES = {
    # HD : fond q3 réduit ×0,7 ; visages et mains en q3 pleine résolution
    "high_fidelity": {"quality": 3, "lissage": None, "visages": True, "echelle": 0.7,
                      "label": "High Fidelity (q3)",
                      "desc": "Quasi exact", "warning": None},
    # STANDARD : fond q2 réduit ×0,7 ; visages et mains en q3 pleine résolution
    "standard":      {"quality": 2, "lissage": 0.07, "visages": True, "q_morceaux": 3, "echelle": 0.7,
                      "label": "Standard (q2)",
                      "desc": "Meilleur compromis — défaut recommandé", "warning": None},
    "balanced":      {"quality": 2, "lissage": 0.07, "visages": True, "q_morceaux": 3, "echelle": 0.7,
                      "label": "Balanced (q2)",
                      "desc": "Identique à Standard", "warning": None},
    "compact":       {"quality": 1, "lissage": 0.07, "visages": True, "echelle": 0.5, "label": "Compact (q1)",
                      "desc": "Identique à Aggressive", "warning": None},
    # SMALL : fond codé réduit (×0,5) puis agrandi ; visages et mains en pleine résolution, en q2
    "aggressive":    {"quality": 1, "lissage": 0.07, "visages": True, "echelle": 0.5, "label": "Aggressive (q1)",
                      "desc": "Léger — fond adouci, visages et mains gardés",
                      "warning": "⚠️  Texture réinventée par le décodeur. Réservé à l'archivage basse priorité."},
    # LOW : fond ×0,4, visages et mains en q1 (pleine résolution) — environ moitié de SMALL
    "low":           {"quality": 1, "lissage": 0.07, "visages": True, "echelle": 0.4, "q_morceaux": 1,
                      "label": "Low (q1, fond ×0,4)",
                      "desc": "Le plus léger — décor flou, visages reconnaissables (teintes approximatives)",
                      "warning": "⚠️  Décor très adouci, couleur des yeux approximative."},
}
DEFAULT_PROFILE = "standard"
QUALITY_TO_PROFILE = {1: "aggressive", 2: "standard", 3: "high_fidelity"}

LISSAGE_SIGMA = 2.5     # flou appliqué aux zones plates
LISSAGE_BLOC = 16       # côté des blocs de mesure de l'écart-type
MARGE_VISAGE = 0.6      # marge autour d'un visage, en fraction de sa taille
MARGE_GRAND_VISAGE = 0.12  # grand visage (q1 → morceau q2) : cadre serré, chaque pixel coûte
MARGE_MAIN = 0.08       # marge autour d'une main (sa boîte couvre déjà les doigts)
COTE_MAX_FUSION = 320   # deux zones de visage ne fusionnent que si le résultat reste petit


# ── CADRE ────────────────────────────────────────────────────
def master_canvas(img: Image.Image) -> tuple[int, int]:
    w, h = img.size
    return TARGET_PORTRAIT if h > w else TARGET_LANDSCAPE


def fit_within_box(img: Image.Image, box: tuple[int, int]) -> Image.Image:
    """Redimensionne pour tenir dans box, sans agrandir."""
    w, h = img.size
    scale = min(box[0] / w, box[1] / h, 1.0)
    if scale >= 1.0:
        return img.copy()
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)


def clamp_master(img: Image.Image) -> Image.Image:
    return fit_within_box(img, master_canvas(img))


def master_size(w: int, h: int) -> tuple[int, int]:
    """Taille du master pour une image d'origine w×h (même calcul que clamp_master)."""
    box = TARGET_PORTRAIT if h > w else TARGET_LANDSCAPE
    scale = min(box[0] / w, box[1] / h, 1.0)
    return (w, h) if scale >= 1.0 else (max(1, int(w * scale)), max(1, int(h * scale)))


# ── MODÈLES ──────────────────────────────────────────────────
_model_cache: dict[tuple[int, str], object] = {}


def pick_device() -> str:
    return "cuda" if torch.cuda.is_available() else "cpu"


def _load_model(quality: int, device: str):
    key = (int(quality), device)
    m = _model_cache.get(key)
    if m is not None:
        return m
    if not HUB_REPO.is_dir():
        raise FileNotFoundError(f"MS-ILLM introuvable : {HUB_REPO}")
    print(f"  MS-ILLM : chargement q{quality} ({device})…", flush=True)
    m = torch.hub.load(str(HUB_REPO), f"msillm_quality_{int(quality)}", source="local", trust_repo=True)
    m = m.to(device).eval()
    m.update_tensor_devices("compress")       # codage entropique sur CPU : notices relisibles partout
    _model_cache[key] = m
    return m


def warmup(device: str | None = None, qualities=(2,)) -> None:
    dev = device or pick_device()
    print(f"Préchargement TRACE-I (MS-ILLM {', '.join(f'q{q}' for q in qualities)}, {dev})…", flush=True)
    for q in qualities:
        _load_model(q, dev)
    print("TRACE-I prêt.", flush=True)


def _to_tensor(img: Image.Image, device: str) -> torch.Tensor:
    arr = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0
    return torch.from_numpy(arr).permute(2, 0, 1).unsqueeze(0).to(device)


def _to_img(t: torch.Tensor) -> Image.Image:
    arr = t.clamp(0, 1)[0].permute(1, 2, 0).float().cpu().numpy()
    return Image.fromarray((arr * 255.0 + 0.5).astype(np.uint8), mode="RGB")


def _padded(w: int, h: int) -> tuple[int, int]:
    return -(-w // 64) * 64, -(-h // 64) * 64


@torch.no_grad()
def _encode_one(img: Image.Image, quality: int, device: str) -> tuple[bytes, bytes]:
    c = _load_model(quality, device).compress(_to_tensor(img, device), force_cpu=False)
    assert len(c.latent_strings) == 1 and len(c.hyper_latent_strings) == 1
    return c.latent_strings[0], c.hyper_latent_strings[0]


@torch.no_grad()
def _decode_one(latent: bytes, hyper: bytes, w: int, h: int, quality: int, device: str) -> Image.Image:
    from neuralcompression._outputs._hyperprior_output import HyperpriorCompressedOutput
    wp, hp = _padded(w, h)
    c = HyperpriorCompressedOutput(latent_strings=[latent], hyper_latent_strings=[hyper],
                                   image_size=(h, w), padded_size=(hp, wp))
    return _to_img(_load_model(quality, device).decompress(c, force_cpu=False))


# ── ANALYSE (encodeur seulement) ─────────────────────────────
def detect_faces(img: Image.Image) -> list[tuple[int, int, int, int]]:
    """Boîtes (x, y, w, h) des visages, profils et tout petits visages compris."""
    if not YUNET_ONNX.is_file():
        print(f"  ⚠️  YuNet absent ({YUNET_ONNX.name}) — pas de préservation des visages")
        return []
    a = cv2.cvtColor(np.asarray(img.convert("RGB")), cv2.COLOR_RGB2BGR)
    # Le score de YuNet varie beaucoup avec la taille apparente du visage (un trois-quarts dessiné : 0,49 à
    # une échelle, 0,82 à une autre) : on cherche à trois échelles et on garde l'union.
    boxes, scores = [], []
    for sc in (1.0, 0.8, 1.25):
        b = a if sc == 1.0 else cv2.resize(a, None, fx=sc, fy=sc,
                                             interpolation=cv2.INTER_AREA if sc < 1 else cv2.INTER_LINEAR)
        det = cv2.FaceDetectorYN.create(str(YUNET_ONNX), "", (b.shape[1], b.shape[0]), 0.6, 0.3, 5000)
        _, f = det.detect(b)
        for r in ([] if f is None else f):
            boxes.append([int(r[0] / sc), int(r[1] / sc), int(r[2] / sc), int(r[3] / sc)])
            scores.append(float(r[-1]))
    if not boxes:
        return []
    keep = cv2.dnn.NMSBoxes(boxes, scores, 0.6, 0.3)
    return [tuple(boxes[i]) for i in np.asarray(keep).reshape(-1)]


_PALM_ANCHORS: np.ndarray | None = None


def _palm_anchors() -> np.ndarray:
    """Centres d'ancres SSD du détecteur de paumes 192×192 (MediaPipe) : 24×24×2 puis 12×12×6."""
    global _PALM_ANCHORS
    if _PALM_ANCHORS is None:
        out = []
        for fm, per in ((24, 2), (12, 6)):
            for y in range(fm):
                for x in range(fm):
                    out.extend([[(x + 0.5) / fm, (y + 0.5) / fm]] * per)
        _PALM_ANCHORS = np.asarray(out, dtype=np.float32)
    return _PALM_ANCHORS


def detect_hands(img: Image.Image, seuil: float = 0.5) -> list[tuple[int, int, int, int]]:
    """Boîtes (x, y, w, h) des mains : paume détectée, puis cadre élargi vers les doigts."""
    if not PALM_ONNX.is_file():
        return []
    a = np.asarray(img.convert("RGB"))
    H, W = a.shape[:2]
    S = 192
    ratio = min(S / W, S / H)
    nw, nh = max(1, int(W * ratio)), max(1, int(H * ratio))
    left, top = (S - nw) // 2, (S - nh) // 2
    canvas = np.zeros((S, S, 3), np.float32)
    canvas[top:top + nh, left:left + nw] = cv2.resize(a, (nw, nh)).astype(np.float32) / 255.0
    net = cv2.dnn.readNet(str(PALM_ONNX))
    net.setInput(canvas[np.newaxis])
    outs = net.forward(net.getUnconnectedOutLayersNames())
    reg = next(o for o in outs if o.shape[-1] == 18)[0]
    score = 1 / (1 + np.exp(-next(o for o in outs if o.shape[-1] == 1)[0, :, 0].astype(np.float64)))
    anc = _palm_anchors()
    c = reg[:, :2] / S + anc
    wh = reg[:, 2:4] / S
    boxes = np.concatenate([c - wh / 2, c + wh / 2], axis=1)
    lm = reg[:, 4:].reshape(-1, 7, 2) / S + anc[:, None, :]
    keep = cv2.dnn.NMSBoxes([[float(b[0]), float(b[1]), float(b[2] - b[0]), float(b[3] - b[1])] for b in boxes],
                            score.tolist(), seuil, 0.3)
    out = []
    pad = np.array([left, top], np.float32)
    for i in np.asarray(keep).reshape(-1):
        b = (boxes[i].reshape(2, 2) * S - pad) / ratio          # coins dans l'image
        pts = (lm[i] * S - pad) / ratio                          # 0 poignet, 2 base du majeur
        side = float(max(b[1] - b[0]))
        d = pts[2] - pts[0]
        n = float(np.hypot(*d)) or 1.0
        cx, cy = (b[0] + b[1]) / 2 + d / n * side * 0.45          # vers les doigts
        half = side * 1.25
        x0, y0 = max(0, int(cx - half)), max(0, int(cy - half))
        x1, y1 = min(W, int(cx + half)), min(H, int(cy + half))
        if x1 - x0 > 8 and y1 - y0 > 8:
            out.append((x0, y0, x1 - x0, y1 - y0))
    return out


def merge_overlaps(zones):
    """Deux morceaux qui se chevauchent (visage + main devant la bouche) deviennent un seul cadre,
    si ce cadre ne coûte pas plus que les deux séparés (pas de pixels codés deux fois)."""
    zs = [list(z) for z in zones]
    change = True
    while change:
        change = False
        for i in range(len(zs)):
            for j in range(i + 1, len(zs)):
                a, b = zs[i], zs[j]
                if a[4] != b[4] or not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]):
                    continue
                u = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]), a[4]]
                if (u[2] - u[0]) * (u[3] - u[1]) <= (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]):
                    zs[i] = u
                    del zs[j]
                    change = True
                    break
            if change:
                break
    return [tuple(z) for z in zs]


def hand_zones(hands, W: int, H: int) -> list[tuple[int, int, int, int, float]]:
    zs = []
    for (x, y, w, h) in hands:
        t = max(w, h)
        z = 1.0 if t >= 160 else (1.5 if t >= 60 else 2.0)
        m = int(t * MARGE_MAIN)
        zs.append((max(0, x - m), max(0, y - m), min(W, x + w + m), min(H, y + h + m), z))
    return zs


def smooth_flat_zones(img: Image.Image, seuil: float, faces) -> tuple[Image.Image, float]:
    """Adoucit les zones à faible détail (écart-type de luminance < seuil par bloc de 16 px)."""
    y = np.asarray(img.convert("L"), dtype=np.float32) / 255.0
    H, W = y.shape
    t = torch.from_numpy(y)[None, None]
    m = F.avg_pool2d(t, LISSAGE_BLOC, LISSAGE_BLOC, ceil_mode=True)
    sd = (F.avg_pool2d(t * t, LISSAGE_BLOC, LISSAGE_BLOC, ceil_mode=True) - m * m).clamp(min=0).sqrt()
    plat = F.interpolate((sd < seuil).float(), size=(H, W), mode="nearest")[0, 0].numpy()
    for (fx, fy, fw, fh) in faces:
        mg = fw // 2
        plat[max(0, fy - mg):fy + fh + mg, max(0, fx - mg):fx + fw + mg] = 0
    mask = Image.fromarray((plat * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(8))
    out = img.copy()
    out.paste(img.filter(ImageFilter.GaussianBlur(LISSAGE_SIGMA)), (0, 0), mask)
    return out, float(np.asarray(mask).mean() / 255)


def zoom_factor(taille: int, *, grands: bool = False) -> float:
    """Agrandissement selon la taille du visage (côté en px).

    Au-delà de 260 px : rien (0) si le morceau serait codé au même niveau que le fond ; sinon taille
    réelle (1.0) — le gain vient alors du niveau de qualité plus élevé, pas de l'agrandissement."""
    if taille >= 260:
        return 1.0 if grands else 0.0
    if taille < 28:
        return 2.0
    if taille < 100:
        return 1.5
    return 2.0


def face_zones(faces, W: int, H: int, *, grands: bool = False) -> list[tuple[int, int, int, int, float]]:
    """Zones (x0, y0, x1, y1, facteur) à réencoder ; zones voisines fusionnées si ça ne gonfle pas la surface."""
    zs = []
    for (x, y, w, h) in faces:
        z = zoom_factor(max(w, h), grands=grands)
        if z == 0:
            continue
        # grand visage repris en meilleure qualité : cadre serré (yeux, nez, bouche), le fond fait le reste
        m = int(max(w, h) * (MARGE_GRAND_VISAGE if z == 1.0 else MARGE_VISAGE)) + 4
        zs.append([max(0, x - m), max(0, y - m), min(W, x + w + m), min(H, y + h + m), z])
    change = True
    while change:
        change = False
        for i in range(len(zs)):
            for j in range(i + 1, len(zs)):
                a, b = zs[i], zs[j]
                if not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]):
                    continue
                u = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                su = (u[2] - u[0]) * (u[3] - u[1])
                sa = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1])
                if su <= 1.25 * sa and max(u[2] - u[0], u[3] - u[1]) <= max(
                        COTE_MAX_FUSION, a[2] - a[0], a[3] - a[1], b[2] - b[0], b[3] - b[1]):
                    zs[i] = u + [max(a[4], b[4])]
                    del zs[j]
                    change = True
                    break
            if change:
                break
    return [tuple(z) for z in zs]


# ── COMPOSITION (commune encodeur / décodeur) ────────────────
def _paste_patch(canvas: Image.Image, rec_big: Image.Image, box) -> None:
    x0, y0, x1, y1 = box
    cw, ch = x1 - x0, y1 - y0
    small = rec_big.resize((cw, ch), Image.LANCZOS)
    f = max(2, min(cw, ch) // 6)
    mask = Image.new("L", (cw, ch), 0)
    ImageDraw.Draw(mask).rectangle((f, f, cw - f, ch - f), fill=255)
    canvas.paste(small, (x0, y0), mask.filter(ImageFilter.GaussianBlur(f / 2)))


# ── FORMAT .pnak ─────────────────────────────────────────────
def build_pnak(orig_name: str, orig_w: int, orig_h: int, img_w: int, img_h: int,
               quality: int, base: tuple[bytes, bytes], patches) -> bytes:
    buf = io.BytesIO()
    mn = MODEL_NAME.encode("ascii")
    pw, ph = _padded(img_w, img_h)
    buf.write(MAGIC)
    buf.write(bytes([VERSION, len(mn)]))
    buf.write(mn)
    buf.write(bytes([quality]))
    buf.write(struct.pack("<HHHHHH", orig_w, orig_h, img_w, img_h, pw, ph))
    groups = [[base[0]], [base[1]]]
    for patch in patches:
        box, (bw, bh), lat, hyp = patch[:4]
        pq = patch[4] if len(patch) > 4 else quality
        # 12 octets = même niveau que le fond ; 13 octets = niveau propre au morceau (visage en q2 dans un q1)
        meta = (struct.pack("<HHHHHH", *box, bw, bh) if pq == quality
                else struct.pack("<HHHHHHB", *box, bw, bh, pq))
        groups.append([meta, lat, hyp])
    buf.write(bytes([len(groups)]))
    for g in groups:
        buf.write(bytes([len(g)]))
        for s in g:
            buf.write(struct.pack("<I", len(s)))
            buf.write(s)
    nb = orig_name.encode("utf-8")
    buf.write(struct.pack("<H", len(nb)))
    buf.write(nb)
    return buf.getvalue()


def _parse_pnak_buffer(buf: io.BytesIO) -> dict:
    magic = buf.read(4)
    if magic != MAGIC:
        raise ValueError(f"Mauvais magic : {magic!r}")
    version = buf.read(1)[0]
    if version != VERSION:
        raise ValueError(f"Notice TRACE-I v{version} non prise en charge (v{VERSION} attendue)")
    model_name = buf.read(buf.read(1)[0]).decode("ascii")
    quality = buf.read(1)[0]
    orig_w, orig_h, img_w, img_h, pw, ph = struct.unpack("<HHHHHH", buf.read(12))
    strings = []
    for _ in range(buf.read(1)[0]):
        group = []
        for _ in range(buf.read(1)[0]):
            group.append(buf.read(struct.unpack("<I", buf.read(4))[0]))
        strings.append(group)
    orig_name = buf.read(struct.unpack("<H", buf.read(2))[0]).decode("utf-8")
    return {
        "version": version, "model_name": model_name, "quality": quality,
        "orig_size": (orig_w, orig_h),
        "proxy_size": (img_w, img_h),     # nom gardé : taille de l'image codée
        "shape": (ph, pw),
        "strings": strings,
        "orig_name": orig_name,
    }


def load_pnak(path: Path) -> dict:
    return _parse_pnak_buffer(io.BytesIO(Path(path).read_bytes()))


def load_pnak_bytes(data: bytes) -> dict:
    return _parse_pnak_buffer(io.BytesIO(data))


# ── CODAGE / DÉCODAGE EN MÉMOIRE ─────────────────────────────
def profile_for_mode(mode: str) -> str:
    if mode in (None, "", "auto"):
        return DEFAULT_PROFILE
    if mode not in PROFILES:
        print(f"  ⚠️  Profil inconnu '{mode}' — utilisation de '{DEFAULT_PROFILE}'")
        return DEFAULT_PROFILE
    return mode


def encode_image(master: Image.Image, profile: str, device: str, *, orig_name: str = "",
                 orig_size: tuple[int, int] | None = None, visages: bool | None = None,
                 lissage: float | None | bool = True, want_image: bool = False, verbose: bool = True,
                 pleine_taille: bool = False):
    """Encode une image (déjà au cadre). Retourne (octets .pnak, image décodée ou None, infos).

    pleine_taille : ne pas réduire le fond (petites images de livres, couvertures avec du texte)."""
    prof = PROFILES[profile]
    q = prof["quality"]
    use_faces = prof["visages"] if visages is None else visages
    seuil = prof["lissage"] if lissage is True else (lissage or None)
    W, H = master.size
    faces = detect_faces(master) if (use_faces or seuil) else []
    src, part_lisse = (smooth_flat_zones(master, seuil, faces) if seuil else (master, 0.0))
    echelle = 1.0 if pleine_taille else float(prof.get("echelle", 1.0))
    if echelle < 1.0:
        # fond codé réduit ; le décodeur le ramène à la taille du master avant de recoller les morceaux
        src = src.resize((max(64, round(W * echelle)), max(64, round(H * echelle))), Image.LANCZOS)
    base = _encode_one(src, q, device)
    patches = []
    # En q1 les visages et les mains sont codés un cran au-dessus (q2) : c'est ce qu'on regarde en premier,
    # et à q1 yeux, bouche, nez et doigts se voyaient réinventés. Les grands visages sont donc inclus.
    pq = int(prof.get("q_morceaux", min(q + 1, 3) if q == 1 else q))
    zm = float(prof.get("zoom_morceaux", 1.0))      # < 1 : morceaux eux aussi codés réduits
    protege = use_faces and (pq > q or echelle < 1.0 or zm > 1.0)
    hands = detect_hands(master) if protege else []
    zones = merge_overlaps((face_zones(faces, W, H, grands=protege) if use_faces else [])
                           + hand_zones(hands, W, H))
    for (x0, y0, x1, y1, z) in zones:
        crop = master.crop((x0, y0, x1, y1))
        z *= zm
        bw, bh = max(64, round(crop.width * z)), max(64, round(crop.height * z))
        lat, hyp = _encode_one(crop.resize((bw, bh), Image.LANCZOS), pq, device)
        patches.append(((x0, y0, x1, y1), (bw, bh), lat, hyp, pq))
    ow, oh = orig_size or (W, H)
    data = build_pnak(orig_name, ow, oh, src.width, src.height, q, base, patches)
    info = {"quality": q, "faces": len(faces), "hands": len(hands), "patches": len(patches), "lisse": part_lisse,
            "base_bytes": len(base[0]) + len(base[1]),
            "patch_bytes": sum(len(p[2]) + len(p[3]) for p in patches), "bytes": len(data)}
    if verbose:
        print(f"  Qualité  : MS-ILLM q{q}  ({prof['label']})")
        print(f"  Lissage  : {f'seuil {seuil:g}, {100 * part_lisse:.0f} % de la surface' if seuil else 'non'}")
        if echelle < 1.0:
            print(f"  Fond     : codé à ×{echelle:g} ({src.width}x{src.height})")
        print(f"  Visages  : {len(faces)}, mains : {len(hands)} — {len(patches)} morceau(x) "
              f"({info['patch_bytes']:,} o) ; fond {info['base_bytes']:,} o")
    rec = decode_bytes_image(data, device) if want_image else None
    return data, rec, info


def decode_info_image(info: dict, device: str) -> Image.Image:
    q = info["quality"]
    W, H = info["proxy_size"]
    g = info["strings"]
    img = _decode_one(g[0][0], g[1][0], W, H, q, device)
    if info.get("orig_size"):
        # profil LOW : fond codé réduit, ramené au master ; les morceaux sont en coordonnées du master
        mw, mh = master_size(*info["orig_size"])
        if (mw, mh) != img.size and (mw, mh) != (W, H) and mw >= W and mh >= H:
            img = img.resize((mw, mh), Image.LANCZOS)
    for meta, lat, hyp in g[2:]:
        if len(meta) == 13:
            x0, y0, x1, y1, bw, bh, pq = struct.unpack("<HHHHHHB", meta)
        else:
            x0, y0, x1, y1, bw, bh = struct.unpack("<HHHHHH", meta)
            pq = q
        _paste_patch(img, _decode_one(lat, hyp, bw, bh, pq, device), (x0, y0, x1, y1))
    return img


def decode_bytes_image(data: bytes, device: str | None = None) -> Image.Image:
    return decode_info_image(load_pnak_bytes(data), device or pick_device())


def decode_full(info: dict, device: str | None = None) -> Image.Image:
    """Image restaurée à sa taille d'origine (morceaux recollés au bon endroit), comme la commande decode."""
    img = decode_info_image(info, device or pick_device())
    if info.get("orig_size") and img.size != tuple(info["orig_size"]):
        img = img.resize(tuple(info["orig_size"]), Image.LANCZOS)
    return img


def compressai_decode(strings, shape, model_name, quality, device, proxy_H, proxy_W) -> Image.Image:
    """Interface historique (TRACE-B/C/D/E, aperçus) : renvoie l'image complète, morceaux recollés."""
    return decode_info_image({"quality": quality, "proxy_size": (proxy_W, proxy_H), "strings": strings}, device)


# ── SORTIE ───────────────────────────────────────────────────
def _restore_output_spec(orig_name: str, *, force_png: bool = False) -> tuple[str, str, dict]:
    if force_png:
        return ".png", "PNG", {"optimize": True, "compress_level": 6}
    ext = Path(orig_name).suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return ext, "JPEG", {"quality": RESTORE_JPEG_QUALITY, "optimize": True}
    if ext == ".png":
        return ".png", "PNG", {"optimize": True, "compress_level": 6}
    return ".jpg", "JPEG", {"quality": RESTORE_JPEG_QUALITY, "optimize": True}


def open_upright(path) -> Image.Image:
    """Ouvre une image en RGB, remise droite selon son orientation EXIF (photos de téléphone)."""
    with Image.open(path) as im:
        return ImageOps.exif_transpose(im).convert("RGB")


# ── COMMANDES ────────────────────────────────────────────────
def encode(input_path: Path, out_dir: Path, mode: str = "auto", *, notice_stem: str | None = None,
           visages: bool | None = None, lissage: bool = True, pleine_taille: bool = False) -> Path:
    print(f"\n{'=' * 52}\nENCODE  {input_path.name}\n{'=' * 52}")
    img = open_upright(input_path)
    master = clamp_master(img)
    profile = profile_for_mode(mode)
    if PROFILES[profile]["warning"]:
        print(f"  {PROFILES[profile]['warning']}")
    device = pick_device()
    print(f"  Original : {img.size}   Master : {master.size}   Device : {device}")
    t0 = time.perf_counter()
    data, _, info = encode_image(master, profile, device, orig_name=input_path.name,
                                 visages=visages, lissage=lissage, pleine_taille=pleine_taille)
    pnak_path = out_dir / f"{notice_stem or input_path.stem}.pnak"
    pnak_path.write_bytes(data)
    print(f"\n  → {pnak_path.name}  ({len(data):,} o = {len(data) / 1024:.1f} Ko)  "
          f"en {time.perf_counter() - t0:.1f} s")
    print(f"  Gain vs original : {(1 - len(data) / input_path.stat().st_size) * 100:.1f}%")
    return pnak_path


def decode(pnak_path: Path, out_dir: Path, jpeg_quality: int = RESTORE_JPEG_QUALITY,
           save_png: bool = False, *, restore_stem: str | None = None) -> Path:
    print(f"\n{'=' * 52}\nDECODE  {pnak_path.name}\n{'=' * 52}", flush=True)
    info = load_pnak(pnak_path)
    ow, oh = info["orig_size"]
    print(f"  Modèle   : MS-ILLM q{info['quality']}   Fichier : {info['orig_name']}")
    print(f"  Image    : {info['proxy_size'][0]}x{info['proxy_size'][1]}   morceaux : {len(info['strings']) - 2}")
    device = pick_device()
    img = decode_info_image(info, device)
    if img.size != (ow, oh):
        img = img.resize((ow, oh), Image.LANCZOS)
    ext, fmt, kw = _restore_output_spec(info["orig_name"], force_png=save_png)
    if fmt == "JPEG":
        kw = {**kw, "quality": jpeg_quality}
    stem = restore_stem or pnak_path.stem
    restored = out_dir / f"{stem}_restored{ext}"
    img.save(restored, fmt, **kw)
    print(f"  → {restored.name}  ({restored.stat().st_size / 1024:.0f} Ko, {fmt})")
    if save_png and fmt != "PNG":
        img.save(out_dir / f"{stem}_restored.png", "PNG", optimize=True, compress_level=6)
    print(f"\n  Notice .pnak : {pnak_path.stat().st_size / 1024:.1f} Ko")
    return restored


def apercu(image: Image.Image | Path, device: str | None = None, *, orig_name: str = "") -> list[dict]:
    """Les quatre niveaux d'une image : vraie notice, poids, image décodée. Modèles gardés en mémoire.

    Retourne [{profile, quality, bytes, image, seconds, ...}] pour aggressive, standard, high_fidelity.
    """
    if isinstance(image, (str, Path)):
        orig_name = orig_name or Path(image).name
        image = open_upright(image)
    master = clamp_master(image)
    dev = device or pick_device()
    out = []
    for prof in ("low", "aggressive", "standard", "high_fidelity"):
        t0 = time.perf_counter()
        data, rec, info = encode_image(master, prof, dev, orig_name=orig_name, want_image=True, verbose=False)
        out.append({"profile": prof, "image": rec, "pnak": data, "seconds": time.perf_counter() - t0, **info})
    return out


def batch_encode(input_dir: Path, out_dir: Path, mode: str = "auto"):
    exts = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}
    files = [f for f in sorted(input_dir.iterdir()) if f.suffix.lower() in exts]
    print(f"Batch encode : {len(files)} images → {out_dir}")
    tot_o = tot_p = 0
    for i, f in enumerate(files, 1):
        try:
            p = encode(f, out_dir, mode)
            tot_o += f.stat().st_size
            tot_p += p.stat().st_size
            print(f"  [{i:3d}/{len(files)}] OK  {f.name}")
        except Exception as e:  # noqa: BLE001
            print(f"  [{i:3d}/{len(files)}] ERREUR  {f.name} : {e}")
    if tot_o:
        print(f"\nTotal : {tot_o / 1024:.0f} Ko → {tot_p / 1024:.0f} Ko ({(1 - tot_p / tot_o) * 100:.1f}% gagnés)")


MODES = ["auto", "high_fidelity", "standard", "balanced", "compact", "aggressive", "low"]


def main():
    ap = argparse.ArgumentParser(description="TRACE-I v3 — compression générative MS-ILLM",
                                 formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    enc = sub.add_parser("encode", help="Encoder une image → .pnak")
    enc.add_argument("input")
    enc.add_argument("--out", default=".")
    enc.add_argument("--mode", default="auto", choices=MODES,
                     help="aggressive/compact = q1, standard/balanced/auto = q2, high_fidelity = q3")
    enc.add_argument("--notice-stem", default=None)
    enc.add_argument("--sans-visages", action="store_true", help="ne pas réencoder les visages à part")
    enc.add_argument("--avec-visages", action="store_true",
                     help="réencoder les visages à part même en q2/q3 (≈ +4 Ko par image de groupe)")
    enc.add_argument("--sans-lissage", action="store_true", help="ne pas adoucir les zones plates")
    enc.add_argument("--pleine-taille", action="store_true",
                     help="ne pas réduire le fond (petites images, illustrations de livres)")

    dec = sub.add_parser("decode", help="Décoder un .pnak → image")
    dec.add_argument("input")
    dec.add_argument("--out", default=".")
    dec.add_argument("--png", action="store_true")
    dec.add_argument("--jpeg-quality", type=int, default=RESTORE_JPEG_QUALITY)
    dec.add_argument("--stem", default=None)

    apc = sub.add_parser("apercu", help="Les 3 niveaux : poids réels et images décodées")
    apc.add_argument("input")
    apc.add_argument("--out", default=".")

    sub.add_parser("warmup", help="Précharger le modèle q2")

    bat = sub.add_parser("batch", help="Encoder un dossier entier")
    bat.add_argument("input")
    bat.add_argument("--out", default=".")
    bat.add_argument("--mode", default="auto", choices=MODES)

    a = ap.parse_args()
    if a.cmd in ("encode", "decode", "apercu", "batch"):
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
    if a.cmd == "encode":
        encode(Path(a.input), out, a.mode, notice_stem=a.notice_stem,
               visages=False if a.sans_visages else (True if a.avec_visages else None), lissage=not a.sans_lissage,
               pleine_taille=a.pleine_taille)
    elif a.cmd == "decode":
        decode(Path(a.input), out, jpeg_quality=a.jpeg_quality, save_png=a.png, restore_stem=a.stem)
    elif a.cmd == "apercu":
        p = Path(a.input)
        for r in apercu(p):
            dst = out / f"{p.stem}_apercu_q{r['quality']}.png"
            r["image"].save(dst)
            print(f"  q{r['quality']} {r['profile']:<13} {r['bytes']:>7,} o  "
                  f"({r['patches']} morceau(x))  {r['seconds']:.2f} s  → {dst.name}")
    elif a.cmd == "batch":
        batch_encode(Path(a.input), out, a.mode)
    elif a.cmd == "warmup":
        warmup()
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
