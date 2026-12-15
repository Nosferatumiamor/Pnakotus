"""Chemins venant d'une notice ou d'une archive : jamais en dehors du dossier prévu.

Une notice ou une archive reçue de quelqu'un d'autre est une donnée non fiable. Les noms de fichiers qu'elle
contient (« ../../Démarrage/x.bat », « C:\\Windows\\… ») ne doivent pas pouvoir écrire ni lire ailleurs que dans
le dossier de travail ou de sortie.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath


class UnsafePath(ValueError):
    pass


def safe_join(base: Path, rel: str) -> Path:
    """base / rel, en refusant les chemins absolus, les lecteurs, les « .. » et tout ce qui sortirait de base."""
    rel = str(rel).replace("\\", "/")
    if not rel or rel.startswith("/") or PureWindowsPath(rel).drive or PureWindowsPath(rel).root:
        raise UnsafePath(f"chemin refusé : {rel!r}")
    if any(part in ("..", "") for part in PurePosixPath(rel).parts if part != "."):
        raise UnsafePath(f"chemin refusé : {rel!r}")
    base_r = Path(base).resolve()
    out = (base_r / rel).resolve()
    if out != base_r and base_r not in out.parents:
        raise UnsafePath(f"chemin refusé : {rel!r}")
    return out


def safe_name(name: str) -> str:
    """Nom de fichier simple (sans dossier) : refuse tout séparateur ou « .. »."""
    name = str(name)
    if not name or name in (".", "..") or "/" in name or "\\" in name or PureWindowsPath(name).drive:
        raise UnsafePath(f"nom refusé : {name!r}")
    return name


def writable_path(path: Path) -> Path:
    """Le chemin tel quel s'il peut être écrit ; sinon (fichier ouvert dans une autre application, qui le verrouille
    sous Windows) le premier « nom (2) », « nom (3) »… libre à côté : un décodage n'échoue pas pour ça."""
    path = Path(path)

    def free(p: Path) -> bool:
        if not p.exists():
            return True
        try:
            with open(p, "r+b"):
                return True
        except OSError:
            return False

    if free(path):
        return path
    for n in range(2, 100):
        cand = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if free(cand):
            print(f"  {path.name} est ouvert dans une autre application : écrit sous {cand.name}")
            return cand
    return path
