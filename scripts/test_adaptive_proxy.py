"""Compare encode actuel vs ancien --legacy-proxy (debug, sorties isolées)."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRACE_I = ROOT / "codecs" / "trace_i" / "trace_i.py"
PY = ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
if not PY.exists():
    PY = Path(sys.executable)


def _run(cmd: list[str]) -> None:
    print("\n>>>", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=str(ROOT))


def main() -> None:
    ap = argparse.ArgumentParser(description="Compare TRACE-I actuel vs legacy-proxy")
    ap.add_argument("image", type=Path, help="Image source (ex. portrait 400x800)")
    ap.add_argument("--mode", default="standard", help="Profil TRACE-I (defaut: standard)")
    ap.add_argument("--quality", type=int, default=3)
    args = ap.parse_args()

    src = args.image.resolve()
    if not src.is_file():
        raise SystemExit(f"Fichier introuvable : {src}")

    from PIL import Image

    with Image.open(src) as im:
        w, h = im.size
    print(f"Source : {src.name}  {w}x{h}")

    out_root = ROOT / "data" / "work" / "adaptive_proxy_test" / src.stem
    current_dir = out_root / "current"
    legacy_dir = out_root / "legacy"
    current_dir.mkdir(parents=True, exist_ok=True)
    legacy_dir.mkdir(parents=True, exist_ok=True)

    base = [
        str(PY), str(TRACE_I), "encode", str(src),
        "--mode", args.mode, "--quality", str(args.quality),
    ]

    _run([*base, "--out", str(current_dir)])
    _run([*base, "--out", str(legacy_dir), "--legacy-proxy"])

    pnak_n = current_dir / f"{src.stem}.pnak"
    pnak_l = legacy_dir / f"{src.stem}.pnak"

    _run([str(PY), str(TRACE_I), "decode", str(pnak_n), "--out", str(current_dir / "decoded")])
    _run([str(PY), str(TRACE_I), "decode", str(pnak_l), "--out", str(legacy_dir / "decoded")])

    def kb(p: Path) -> str:
        return f"{p.stat().st_size / 1024:.1f} Ko" if p.is_file() else "-"

    restored_n = current_dir / "decoded" / f"{src.stem}_restored.png"
    restored_l = legacy_dir / "decoded" / f"{src.stem}_restored.png"

    print("\n" + "=" * 60)
    print("RESULTATS")
    print("=" * 60)
    print(f"  Dossier test : {out_root}")
    print(f"  Actuel       : .pnak {kb(pnak_n)}  ->  {restored_n.name} {kb(restored_n)}")
    print(f"  Legacy       : .pnak {kb(pnak_l)}  ->  {restored_l.name} {kb(restored_l)}")


if __name__ == "__main__":
    main()
