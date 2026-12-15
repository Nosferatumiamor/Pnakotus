"""Telecharge Gemma 4 E2B + mmproj pour VLM TRACE-C (reprise HF integree)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VLM_DIR = ROOT / "tools" / "vlm"
REPO = "ggml-org/gemma-4-E2B-it-GGUF"
FILES = (
    ("gemma-4-E2B-it-Q8_0.gguf", 4_967_494_592),
    ("mmproj-gemma-4-E2B-it-Q8_0.gguf", 557_367_776),
)


def main() -> int:
    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        print("huggingface_hub manquant — pip install huggingface_hub", file=sys.stderr)
        return 1

    VLM_DIR.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES:
        dest = VLM_DIR / name
        if dest.is_file() and dest.stat().st_size >= int(expected * 0.99):
            print(f"OK (deja present) : {dest}")
            continue
        if dest.is_file():
            print(f"Partiel supprime : {dest} ({dest.stat().st_size} o)")
            dest.unlink()
        print(f"Download {name} (~{expected // 1_000_000} Mo)...", flush=True)
        path = hf_hub_download(
            repo_id=REPO,
            filename=name,
            local_dir=str(VLM_DIR),
            local_dir_use_symlinks=False,
        )
        got = Path(path)
        size = got.stat().st_size if got.is_file() else 0
        print(f"OK {got} ({size:,} o)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
