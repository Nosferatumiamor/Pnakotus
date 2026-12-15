"""Appels à l'outil Paper Data (tools/paper-data/paperdata-files.mjs, exécuté par Node)."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pnakotus.paths import PAPERDATA_TOOL, TOOLS

CLI = PAPERDATA_TOOL / "paperdata-files.mjs"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_BUNDLE_MAGIC = 4  # "DPB1"

LineFn = Callable[[str], None]


class PaperDataError(RuntimeError):
    pass


def node_exe() -> str | None:
    """Node : $PNAKOTUS_NODE, puis tools/node/, puis le PATH."""
    env = os.environ.get("PNAKOTUS_NODE")
    if env and Path(env).is_file():
        return env
    local = TOOLS / "node" / ("node.exe" if sys.platform == "win32" else "bin/node")
    if local.is_file():
        return str(local)
    return shutil.which("node")


def available() -> bool:
    return CLI.is_file() and node_exe() is not None


def missing_reason() -> str | None:
    if not CLI.is_file():
        return f"Outil Paper Data absent : {CLI}"
    if node_exe() is None:
        return "Node.js introuvable (https://nodejs.org/, ou PNAKOTUS_NODE=chemin/vers/node)"
    return None


@dataclass(frozen=True)
class Profile:
    id: str
    dpi: int
    note: str
    blocks_per_page: int
    body_bytes: int

    def page_capacity(self, parity: float) -> int:
        """Octets utiles d'une page pleine (en-tête de lot compris)."""
        d = self.blocks_per_page
        while d > 1 and d + max(2, math.ceil(d * parity)) > self.blocks_per_page:
            d -= 1
        return d * self.body_bytes

    def pages_for(self, payload_bytes: int, parity: float) -> int:
        d = max(1, math.ceil(payload_bytes / self.body_bytes))
        total = d + max(2, math.ceil(d * parity))
        return max(1, math.ceil(total / self.blocks_per_page))


_profiles: tuple[list[Profile], float] | None = None


def profiles() -> tuple[list[Profile], float]:
    """(profils proposés, sûr en premier ; parité par défaut). Lu une fois auprès de l'outil."""
    global _profiles
    if _profiles is None:
        out = _run(["profiles"])
        data = json.loads(out)
        _profiles = (
            [
                Profile(
                    id=p["id"],
                    dpi=int(p["dpi"]),
                    note=p.get("note", ""),
                    blocks_per_page=int(p["blocksPerPage"]),
                    body_bytes=int(p["bodyBytes"]),
                )
                for p in data["profiles"]
            ],
            float(data.get("defaultParity", 0.2)),
        )
    return _profiles


def _varint_len(n: int) -> int:
    size = 1
    while n >= 0x80:
        n >>= 7
        size += 1
    return size


def bundle_size(files: list[tuple[str, int]]) -> int:
    """Taille du conteneur DPB1 (noms, tailles, CRC + contenus) tel que Paper Data l'écrit."""
    total = _BUNDLE_MAGIC + _varint_len(len(files))
    for name, size in files:
        n = len(name.encode("utf-8"))
        total += _varint_len(n) + n + _varint_len(size) + 4 + size
    return total


def _run(args: list[str], on_line: LineFn | None = None, ok_codes: tuple[int, ...] = (0,)) -> str:
    """Lance l'outil ; stderr ligne à ligne vers on_line ; renvoie la dernière ligne de stdout."""
    reason = missing_reason()
    if reason:
        raise PaperDataError(reason)
    proc = subprocess.Popen(
        [node_exe(), str(CLI), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_NO_WINDOW,
    )
    err_tail: list[str] = []

    def pump() -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if not line:
                continue
            err_tail.append(line)
            del err_tail[:-20]
            if on_line:
                on_line(line)

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    assert proc.stdout is not None
    out = proc.stdout.read().decode("utf-8", "replace")
    code = proc.wait()
    t.join(timeout=5)
    if code not in ok_codes:
        raise PaperDataError("\n".join(err_tail[-5:]) or f"Paper Data : code {code}")
    lines = [ln for ln in out.splitlines() if ln.strip()]
    if not lines:
        raise PaperDataError("Paper Data : aucune réponse")
    return lines[-1]


def encode(
    files: list[Path],
    out_dir: Path,
    *,
    profile_id: str,
    parity: float,
    label: str = "",
    bmp: bool = False,
    on_line: LineFn | None = None,
) -> dict:
    """Pages PDF (une par feuille) + print.json dans out_dir ; renvoie le résumé."""
    args = ["encode", "--out", str(out_dir), "--profile", profile_id, "--parity", f"{parity:.3f}"]
    if label:
        args += ["--label", label]
    if bmp:
        args.append("--bmp")
    return json.loads(_run([*args, *map(str, files)], on_line))


def decode(scans: list[Path], out_dir: Path, *, effort: str = "full", on_line: LineFn | None = None) -> dict:
    """Scans en gris 8 bits (PGM/BMP) → fichiers dans out_dir. Résultat partiel si ok=False."""
    args = ["decode", "--out", str(out_dir), "--effort", effort, *map(str, scans)]
    return json.loads(_run(args, on_line, ok_codes=(0, 2)))
