"""Agrandissement x4 des images d'un proxy TRACE-V par FlashVSR v1.1 (diffusion, une étape, temporel).

Remplace ESRGAN : plus fidèle (cheveux, tissus, visages) et ~0,3 s/image sur une RTX 3060.
Version « Ultra Fast » (Sparse SageAttention) : aucun noyau à compiler. Tourne hors ComfyUI.

Usage : python flashvsr_up.py <dossier_png> <dossier_sortie> [--taille LxH] [--bloc 120]
    --taille : taille finale des images (défaut : x4 exact).
    --bloc   : nombre d'images traitées d'un coup (mémoire bornée pour les longues vidéos).
Les images de sortie gardent les noms d'entrée.
"""
import argparse
import sys
import time
import types
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from pnakotus.paths import tool as _pnak_tool  # noqa: E402

FLASHVSR_DIR = _pnak_tool("flashvsr")
MODEL = "FlashVSR-v1.1"
RECOUVREMENT = 8   # images reprises au début de chaque bloc pour amorcer le modèle, puis jetées


def available() -> bool:
    return (FLASHVSR_DIR / "flashvsr_uf" / "nodes.py").is_file() and \
        (FLASHVSR_DIR / "models" / MODEL / "diffusion_pytorch_model_streaming_dmd.safetensors").is_file()


def _stub_comfy():
    """Le code vient d'un node ComfyUI : on simule les deux modules qu'il importe."""
    fp = types.ModuleType("folder_paths")
    fp.models_dir = str(FLASHVSR_DIR / "models")
    fp.get_filename_list = lambda kind: []
    fp.get_full_path_or_raise = lambda kind, name: str(FLASHVSR_DIR / "models" / name)
    sys.modules["folder_paths"] = fp
    comfy = types.ModuleType("comfy")
    cu = types.ModuleType("comfy.utils")

    class _PB:
        def __init__(self, total): pass
        def update(self, n=1): pass
        def update_absolute(self, *a, **k): pass

    cu.ProgressBar = _PB
    comfy.utils = cu
    sys.modules["comfy"] = comfy
    sys.modules["comfy.utils"] = cu


def upscale_dir(src: Path, dst: Path, taille=None, bloc: int = 120) -> int:
    _stub_comfy()
    sys.path.insert(0, str(FLASHVSR_DIR))
    import numpy as np
    import torch
    from PIL import Image
    from flashvsr_uf import nodes as N

    fr = sorted(src.glob("*.png"))
    if not fr:
        raise FileNotFoundError(f"Aucune image dans {src}")
    dst.mkdir(parents=True, exist_ok=True)
    N.wan_video_dit.USE_BLOCK_ATTN = False
    t0 = time.perf_counter()
    pipe = N.init_pipeline(MODEL, "tiny", "cuda:0", torch.bfloat16)
    print(f"  FlashVSR prêt ({time.perf_counter() - t0:.0f} s)", flush=True)

    t0 = time.perf_counter()
    debut = 0
    while debut < len(fr):
        a = max(0, debut - RECOUVREMENT)
        b = min(len(fr), debut + bloc)
        frames = torch.from_numpy(np.stack(
            [np.asarray(Image.open(f).convert("RGB"), dtype=np.float32) / 255 for f in fr[a:b]]))
        out = N.flashvsr(pipe, frames, 4, True, True, False, 256, 24, False, 2.0, 3.0, 11, 0, False)
        for f, im in zip(fr[debut:b], out[debut - a:]):
            img = Image.fromarray((im.clamp(0, 1).float().numpy() * 255 + 0.5).astype(np.uint8))
            if taille and img.size != taille:
                img = img.resize(taille, Image.LANCZOS)
            img.save(dst / f.name)
        print(f"  FlashVSR : {b}/{len(fr)} images", flush=True)
        debut = b
        del frames, out
        N.clean_vram()
    print(f"  FlashVSR : {len(fr)} images en {time.perf_counter() - t0:.0f} s", flush=True)
    return len(fr)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--taille", default=None, help="LxH final, ex. 480x864")
    ap.add_argument("--bloc", type=int, default=120)
    a = ap.parse_args()
    taille = tuple(map(int, a.taille.split("x"))) if a.taille else None
    upscale_dir(Path(a.src), Path(a.dst), taille, a.bloc)


if __name__ == "__main__":
    main()
