#!/usr/bin/env python3
"""Télécharge les outils listés dans tools/install-sources.yaml, par paquets.

Paquets : core (toujours), video (TRACE-V), comics (outils avancés TRACE-C), office (outils manuels).
Chaque entrée peut porter un sha256 : le fichier téléchargé est refusé s'il ne correspond pas.
Git n'est pas nécessaire : le code des dépôts est récupéré en archive zip, à un commit figé (ref).
Relancer l'installeur reprend là où il s'était arrêté (ce qui est déjà en place est gardé).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "tools" / "install-sources.yaml"
MANIFEST = ROOT / "tools" / "manifest.yaml"


def _load_sources() -> dict:
    if not SOURCES.is_file():
        raise SystemExit(f"Missing {SOURCES}")
    data = yaml.safe_load(SOURCES.read_text(encoding="utf-8")) or {}
    return data.get("tools") or {}


def _github_release_asset(repo: str, contains: str, tag: str | None = None) -> tuple[str, str]:
    import urllib.error

    which = f"tags/{tag}" if tag else "latest"
    api = f"https://api.github.com/repos/{repo}/releases/{which}"
    req = urllib.request.Request(api, headers={"Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            release = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"GitHub API {repo}: {e}") from e
    tag = release.get("tag_name", "latest")
    for asset in release.get("assets") or []:
        name = asset.get("name") or ""
        if contains.lower() in name.lower():
            return asset["browser_download_url"], tag
    raise RuntimeError(f"No asset matching {contains!r} in {repo} release {tag}")


PACKS = ("core", "video", "comics", "office")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(url: str, dest: Path, sha256: str | None = None) -> None:
    """Téléchargement https avec progression ; vérifie l'empreinte si elle est connue."""
    if not url.startswith("https://"):
        raise RuntimeError(f"URL refusée (https seulement) : {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"  téléchargement {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "pnakotus-installer"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as out:  # noqa: S310
        total = int(resp.headers.get("Content-Length") or 0)
        done, last = 0, -1
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            pct = int(done * 100 / total) if total else -1
            if pct != last and (pct % 5 == 0 or not total):
                size = f"{done / 1e6:.0f} / {total / 1e6:.0f} Mo" if total else f"{done / 1e6:.0f} Mo"
                print(f"\r    {size}" + (f"  {pct} %" if total else ""), end="", flush=True)
                last = pct
    print()
    if sha256:
        got = _sha256(dest)
        if got.lower() != sha256.lower():
            dest.unlink(missing_ok=True)
            raise RuntimeError(f"empreinte SHA-256 incorrecte pour {url} (fichier supprimé)")
        print("    SHA-256 vérifié")


def _extract_zip(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    base = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        for name in zf.namelist():                    # pas de chemin qui sorte du dossier
            target = (base / name).resolve()
            if target != base and base not in target.parents:
                raise RuntimeError(f"archive refusée (chemin {name!r})")
        zf.extractall(dest)


def _pick_file(root: Path, name: str, target_dir: Path) -> None:
    hits = list(root.rglob(name))
    if not hits:
        raise RuntimeError(f"{name} not found under {root}")
    src = hits[0]
    target_dir.mkdir(parents=True, exist_ok=True)
    dst = target_dir / name
    if dst.resolve() != src.resolve():
        shutil.copy2(src, dst)
    print(f"  -> {dst}")


def _pick_dir(root: Path, rel: str, target_dir: Path) -> None:
    src = root / rel
    if not src.is_dir():
        hits = list(root.rglob(Path(rel).name))
        src = hits[0] if hits else src
    if not src.is_dir():
        raise RuntimeError(f"Directory {rel} not found under {root}")
    target_dir.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        dst = target_dir / item.name
        if item.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(item, dst)
        else:
            shutil.copy2(item, dst)
    print(f"  -> {target_dir} (from {src})")


def _install_zip(entry: dict) -> None:
    dest = ROOT / entry["dest"]
    if entry.get("pick") and (dest / entry["pick"]).is_file():
        print(f"skip {dest} ({entry['pick']} exists)")
        return
    if entry.get("pick_dir") and dest.is_dir() and any(dest.iterdir()):
        print(f"skip {dest} (already populated)")
        return
    if not entry.get("pick") and not entry.get("pick_dir") and dest.is_dir() and any(dest.iterdir()):
        print(f"skip {dest}")
        return
    url = entry.get("url")
    if not url:
        raise RuntimeError("zip entry needs url")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        archive = tmp_path / "dl.zip"
        _download(url, archive, entry.get("sha256"))
        extract_root = tmp_path / "extract"
        _extract_zip(archive, extract_root)
        if entry.get("pick"):
            _pick_file(extract_root, entry["pick"], dest)
        elif entry.get("pick_dir"):
            _pick_dir(extract_root, entry["pick_dir"], dest)
        else:
            # ffmpeg-style: merge single top-level folder into dest
            children = [p for p in extract_root.iterdir() if p.name != "__MACOSX"]
            if len(children) == 1 and children[0].is_dir():
                src = children[0]
                dest.mkdir(parents=True, exist_ok=True)
                for item in src.iterdir():
                    t = dest / item.name
                    if item.is_dir():
                        if t.exists():
                            shutil.rmtree(t)
                        shutil.copytree(item, t)
                    else:
                        shutil.copy2(item, t)
            else:
                _pick_dir(extract_root, ".", dest)
    print(f"ok {dest}")


def _platform_key() -> str:
    if sys.platform == "win32":
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


def _merge_tree(extract_root: Path, dest: Path) -> None:
    """Copie toute l'archive dans dest (un dossier racine unique est aplati)."""
    children = [p for p in extract_root.iterdir() if p.name != "__MACOSX"]
    src = children[0] if len(children) == 1 and children[0].is_dir() else extract_root
    dest.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        t = dest / item.name
        if item.is_dir():
            if t.exists():
                shutil.rmtree(t)
            shutil.copytree(item, t)
        else:
            shutil.copy2(item, t)


def _install_github_release(entry: dict) -> None:
    dest = ROOT / entry["dest"]
    plat = _platform_key()
    contains = entry.get(f"asset_{plat}") or (entry["asset_contains"] if plat == "windows" else None)
    if not contains:
        print(f"SYSTEM {dest.name}: pas de build {plat} listé — installez-le avec le gestionnaire de paquets")
        return
    check = entry.get("check") or entry.get("pick")
    if check and plat != "windows" and check.endswith(".exe"):
        check = check[:-4]
    if check and (dest / check).is_file():
        print(f"skip {dest}")
        return
    url, tag = _github_release_asset(entry["repo"], contains, entry.get("tag"))
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        archive = tmp_path / "release.zip"
        _download(url, archive)
        extract_root = tmp_path / "extract"
        _extract_zip(archive, extract_root)
        if entry.get("pick"):
            _pick_file(extract_root, entry["pick"], dest)
        elif entry.get("pick_dir"):
            _pick_dir(extract_root, entry["pick_dir"], dest)
        else:
            _merge_tree(extract_root, dest)
    if check and plat != "windows" and (dest / check).is_file():
        (dest / check).chmod(0o755)  # zipfile ne garde pas le bit exécutable
    print(f"ok {dest} ({tag})")


def _download_files(entry: dict) -> None:
    """Fichiers isolés (poids de modèles) : files: [{url, to}] ; `to` est relatif à la racine du dépôt.
    Un fichier déjà présent et non vide est gardé (reprise après coupure : relancer l'installeur)."""
    for f in entry.get("files") or []:
        target = ROOT / f["to"]
        if target.is_file() and target.stat().st_size > 0:
            print(f"  skip {target.name} (présent)")
            continue
        tmp = target.with_name(target.name + ".part")
        _download(f["url"], tmp, f.get("sha256"))
        tmp.replace(target)
        print(f"  ok {target.name} ({target.stat().st_size / 1e6:.0f} Mo)")


def _install_files(entry: dict) -> None:
    _download_files(entry)


def _install_git(entry: dict) -> None:
    """Code d'un dépôt GitHub au commit `ref`, en archive zip (git pas nécessaire)."""
    dest = ROOT / entry["dest"]
    marker = entry.get("check")
    present = (dest / marker).exists() if marker else (dest.is_dir() and any(dest.iterdir()))
    if present:
        print(f"skip {dest} (présent)")
    else:
        repo = entry["repo"].removesuffix(".git").split("github.com/")[-1]
        ref = entry.get("ref") or "HEAD"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            archive = tmp_path / "src.zip"
            _download(f"https://codeload.github.com/{repo}/zip/{ref}", archive, entry.get("sha256"))
            _extract_zip(archive, tmp_path / "x")
            _merge_tree(tmp_path / "x", dest)
        print(f"ok {dest} ({repo}@{ref[:10]})")
    _download_files(entry)
    post = entry.get("post_script")
    if post:
        script = ROOT / post
        if script.is_file():
            print(f"  post-install {script}")
            if script.suffix == ".ps1":
                _run_ps1(script)
            else:
                subprocess.run([sys.executable, str(script)], check=True, cwd=str(ROOT))


def _install_npm(entry: dict) -> None:
    dest = ROOT / entry["path"]
    if not (dest / "package.json").is_file():
        print(f"skip npm {dest} (no package.json — sources missing?)")
        return
    npm = shutil.which("npm")
    if not npm:
        print(f"WARN node/npm absent — {dest.name} non installé")
        return
    print(f"npm install in {dest}")
    subprocess.run([npm, "install"], check=True, cwd=str(dest))


def _powershell() -> str | None:
    """powershell (Windows) ou pwsh (PowerShell 7, aussi sous Linux et macOS)."""
    return shutil.which("powershell") or shutil.which("pwsh")


def _run_ps1(script: Path) -> None:
    ps = _powershell()
    if not ps:
        print(f"skip {script.name} : PowerShell absent (pwsh) — étape à faire à la main")
        return
    subprocess.run([ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)], check=True, cwd=str(ROOT))


def _install_script(entry: dict) -> None:
    script = ROOT / entry["script"]
    if not script.is_file():
        print(f"WARN script missing: {script}")
        return
    print(f"run {script}")
    _run_ps1(script)


def install_tool(name: str, entry: dict, *, packs: set[str]) -> None:
    kind = entry.get("type", "manual")
    if kind == "skip":
        return
    pack = entry.get("pack", "core")
    if pack not in packs:
        return
    if kind == "manual":
        print(f"À INSTALLER À LA MAIN (optionnel) — {name} : {entry.get('note', entry.get('url', ''))}")
        return
    if kind == "zip" and sys.platform != "win32":
        # les archives listées sont des builds Windows x64
        print(f"SYSTEM {name}: installez-le avec le gestionnaire de paquets (voir docs/INSTALL.md)")
        return
    print(f">>> {name} ({kind})")
    if kind == "zip":
        _install_zip(entry)
    elif kind == "github_release":
        _install_github_release(entry)
    elif kind == "git":
        _install_git(entry)
    elif kind == "files":
        _install_files(entry)
    elif kind == "npm":
        _install_npm(entry)
    elif kind == "script":
        _install_script(entry)
    else:
        print(f"unknown type {kind} for {name}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Outils externes de Pnakotus")
    parser.add_argument("--packs", default="core",
                        help=f"Paquets à installer, séparés par des virgules ({', '.join(PACKS)}) ; core est toujours inclus")
    parser.add_argument("--optional", action="store_true", help="Tous les paquets")
    parser.add_argument("--tool", action="append", help="Seulement ces outils")
    args = parser.parse_args()

    packs = set(PACKS) if args.optional else {"core", *(p.strip() for p in args.packs.split(",") if p.strip())}
    tools = _load_sources()
    names = args.tool or list(tools.keys())
    errors = []
    for name in names:
        entry = tools.get(name)
        if not entry:
            print(f"outil inconnu : {name}")
            continue
        try:
            install_tool(name, entry, packs=packs if not args.tool else set(PACKS))
        except Exception as e:  # noqa: BLE001
            print(f"ERREUR {name} : {e}")
            errors.append(name)
    if errors:
        print(f"\n{len(errors)} outil(s) en échec : {', '.join(errors)} — relancez l'installeur pour reprendre.")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
