"""Sous-processus : LaMa MIT sur image + masque (évite import torch dans trace_c)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import cv2
import numpy as np


async def _run(inp: str, mask_path: str, outp: str, cfg_path: str) -> None:
    from manga_translator.config import Inpainter, InpainterConfig
    from manga_translator.inpainting import dispatch

    img = cv2.cvtColor(cv2.imread(inp), cv2.COLOR_BGR2RGB)
    mask = cv2.imread(mask_path, cv2.IMREAD_GRAYSCALE)
    if img is None or mask is None:
        raise RuntimeError("image ou masque illisible")
    if mask.shape[:2] != img.shape[:2]:
        mask = cv2.resize(mask, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_NEAREST)

    raw = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    icfg = InpainterConfig(**raw.get("inpainter", {}))
    device = "cpu"
    out = await dispatch(
        Inpainter.lama_large,
        img,
        mask,
        icfg,
        icfg.inpainting_size,
        device,
    )
    cv2.imwrite(outp, cv2.cvtColor(out, cv2.COLOR_RGB2BGR))


def main() -> None:
    if len(sys.argv) != 5:
        print("usage: mit_lama_runner.py <input.png> <mask.png> <output.png> <config.json>")
        sys.exit(2)
    asyncio.run(_run(*sys.argv[1:5]))


if __name__ == "__main__":
    main()
