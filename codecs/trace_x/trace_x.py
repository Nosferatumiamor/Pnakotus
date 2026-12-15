"""
trace_x.py — TRACE-X v2 : momification via zstd + tronc partagé
================================================================

Principe :
    Un dossier de fichiers est "momifié" : zstd entraîne un dictionnaire
    commun (le tronc) depuis le corpus, puis compresse chaque fichier avec
    ce tronc. Les fichiers momifiés sont légers et dépendent du tronc.
    Le tronc est stocké dans un dossier centralisé Pnakotus.

    Démomification : notice .zst + tronc → fichier original reconstruit.

Structure tronc :
    TRONCS/
      <id8>/
        dict.zstd       dictionnaire zstd entraîné
        index.json      fichiers dépendants + stats d'usage
        meta.json       date, corpus source, paramètres

Structure fichier momifié :
    fichier.zst         archive zstd compressée avec le tronc
    fichier.zst.meta    JSON : tronc_id, hash original, taille originale

Config globale :
    PNAK_CONFIG = ~/.pnakotus/config.json
    {
      "troncs_locations": ["E:\\Archives\\TRONCS", "F:\\Sauvegarde\\TRONCS"],
      "default_troncs":   "E:\\Archives\\TRONCS"
    }

CLI :
    py trace_x.py momify   <dossier> [--out <dossier_sortie>]
    py trace_x.py demomify <dossier_momifie_ou_fichier.zst>
    py trace_x.py troncs                          # lister les troncs
    py trace_x.py troncs info <id>                # détail d'un tronc
    py trace_x.py config                          # afficher/éditer config
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import os
import shutil
import subprocess
import sys
import uuid
import struct
from datetime import datetime
from pathlib import Path
from typing import Callable

LogFn = Callable[[str], None]
StopFn = Callable[[], bool]

# ──────────────────────────────────────────────────────────────────────────────
# CONFIG
# ──────────────────────────────────────────────────────────────────────────────

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from pnakotus.config import get_troncs_dir  # noqa: E402
from pnakotus.paths import tool as _pnak_tool  # noqa: E402

DEFAULT_TRONCS = get_troncs_dir()

_ZSTD_LOCAL = _pnak_tool("zstd", "zstd.exe")
ZSTD_EXE = str(_ZSTD_LOCAL) if _ZSTD_LOCAL.exists() else "zstd"
CONFIG_PATH = Path.home() / ".pnakotus" / "config.json"

# Paramètres zstd
ZSTD_LEVEL      = 19          # niveau de compression (1-22)
DICT_MAX_SIZE   = 112 * 1024  # taille max dictionnaire (112 KB, défaut zstd)
DICT_MIN_SIZE   = 4 * 1024    # plancher zstd --maxdict
DICT_SAMPLES_MB = 10          # taille max du corpus d'entraînement en MB
NOTICE_SUFFIX   = ".xpnak"
LEGACY_SUFFIX   = ".zst"
NOTICE_SUFFIXES = {NOTICE_SUFFIX, LEGACY_SUFFIX}

_SUBPROC_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _run_zstd(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        creationflags=_SUBPROC_FLAGS,
    )


# ──────────────────────────────────────────────────────────────────────────────
# UTILS
# ──────────────────────────────────────────────────────────────────────────────

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def short_id() -> str:
    return uuid.uuid4().hex[:8]


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _tx_log(log: LogFn | None, msg: str) -> None:
    if log:
        log(msg)
    else:
        print(msg)


def _stage_notice_files(file_paths: list[Path], staging: Path) -> tuple[list[Path], dict[str, str]]:
    """Copie des notices dans un dossier plat (noms uniques). Retourne fichiers + map nom→source."""
    staging.mkdir(parents=True, exist_ok=True)
    staged: list[Path] = []
    name_to_src: dict[str, str] = {}
    used: set[str] = set()
    for src in file_paths:
        src = Path(src).resolve()
        if not src.is_file():
            continue
        name = src.name
        if name in used:
            stem, suffix = src.stem, src.suffix
            parent = src.parent.name
            name = f"{parent}__{stem}{suffix}"
            n = 2
            while name in used:
                name = f"{parent}__{stem}_{n}{suffix}"
                n += 1
        used.add(name)
        dst = staging / name
        shutil.copy2(src, dst)
        staged.append(dst)
        name_to_src[name] = str(src)
    return staged, name_to_src


# ──────────────────────────────────────────────────────────────────────────────
# CONFIG PNAKOTUS
# ──────────────────────────────────────────────────────────────────────────────

def load_config() -> dict:
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {
        "troncs_locations": [str(DEFAULT_TRONCS)],
        "default_troncs":   str(DEFAULT_TRONCS),
    }


def save_config(cfg: dict):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


def get_troncs_dir() -> Path:
    cfg = load_config()
    p = Path(cfg.get("default_troncs", str(DEFAULT_TRONCS)))
    p.mkdir(parents=True, exist_ok=True)
    return p


def find_tronc(tronc_id: str) -> Path | None:
    """Cherche un tronc dans toutes les locations configurées."""
    cfg = load_config()
    for loc in cfg.get("troncs_locations", [str(DEFAULT_TRONCS)]):
        candidate = Path(loc) / tronc_id
        if (candidate / "dict.zstd").exists():
            return candidate
    return None


# ──────────────────────────────────────────────────────────────────────────────
# VÉRIFICATION ZSTD
# ──────────────────────────────────────────────────────────────────────────────


# ──────────────────────────────────────────────────────────────────────────────
# HEADER PNAK EMBARQUÉ (skippable zstd frame)
# ──────────────────────────────────────────────────────────────────────────────
# Structure : 4 bytes magic (0x184D2A50) + 4 bytes payload_size (LE)
#           + 8 bytes tronc_id (ASCII, padded) + 32 bytes SHA256 = 48 bytes total
# Le skippable frame est ignoré par zstd standard, lu par Pnakotus.

PNAK_MAGIC   = 0x184D2A50  # magic skippable frame zstd
PNAK_PAYLOAD = 40          # 8 + 32 bytes

def make_pnak_header(tronc_id: str, sha256_hex: str) -> bytes:
    """Produit un skippable frame de 48 bytes avec tronc_id + hash."""
    tid = tronc_id.encode("ascii").ljust(8, b"\x00")[:8]
    h   = bytes.fromhex(sha256_hex)
    payload = tid + h
    return struct.pack("<II", PNAK_MAGIC, PNAK_PAYLOAD) + payload


def read_pnak_header(zst_path: Path) -> tuple[str, str] | None:
    """Lit le header Pnakotus d'une notice (.xpnak / .zst). Retourne (tronc_id, sha256_hex) ou None."""
    try:
        with open(zst_path, "rb") as f:
            data = f.read(8 + PNAK_PAYLOAD)
        if len(data) < 8 + PNAK_PAYLOAD:
            return None
        magic, size = struct.unpack("<II", data[:8])
        if magic != PNAK_MAGIC or size != PNAK_PAYLOAD:
            return None
        tronc_id = data[8:16].rstrip(b"\x00").decode("ascii")
        sha256   = data[16:48].hex()
        return tronc_id, sha256
    except Exception:
        return None


def prepend_pnak_header(zst_path: Path, tronc_id: str, sha256_hex: str):
    """Prepend le header Pnakotus au fichier .zst existant."""
    header = make_pnak_header(tronc_id, sha256_hex)
    data   = zst_path.read_bytes()
    zst_path.write_bytes(header + data)

def check_zstd():
    """Vérifie que zstd est disponible."""
    if _ZSTD_LOCAL.exists():
        return  # binaire local trouvé
    if shutil.which("zstd") is None:
        print("Erreur : zstd non trouvé.")
        print(f"Placer zstd.exe dans : {_ZSTD_LOCAL}")
        print("Télécharger depuis https://github.com/facebook/zstd/releases")
        sys.exit(1)


# ──────────────────────────────────────────────────────────────────────────────
# ENTRAÎNEMENT DU DICTIONNAIRE
# ──────────────────────────────────────────────────────────────────────────────

def _train_maxdict(files: list[Path]) -> int:
    """Taille max du dico adaptée au corpus (évite un dict 112 Ko sur 160 Ko de .pnak)."""
    corpus = sum(f.stat().st_size for f in files)
    # ~12 % du corpus, plafonné par DICT_MAX_SIZE
    return min(DICT_MAX_SIZE, max(DICT_MIN_SIZE, corpus // 8))


def train_dict(files: list[Path], dict_path: Path) -> bool:
    """
    Entraîne un dictionnaire zstd depuis un corpus de fichiers.
    Retourne True si succès.
    """
    maxdict = _train_maxdict(files)
    cmd = [
        ZSTD_EXE, "--train",
        f"--maxdict={maxdict}",
        "-o", str(dict_path),
    ] + [str(f) for f in files]

    try:
        result = _run_zstd(cmd)
    except OSError as exc:
        print(f"  ⚠️  zstd introuvable ({ZSTD_EXE}) : {exc}")
        return False
    if result.returncode != 0:
        # zstd peut échouer si le corpus est trop petit ou trop homogène
        print(f"  ⚠️  Entraînement dictionnaire : {result.stderr.strip()}")
        return False
    return True


# ──────────────────────────────────────────────────────────────────────────────
# MOMIFICATION
# ──────────────────────────────────────────────────────────────────────────────

def momify(
    source_dir: Path,
    output_dir: Path | None = None,
    force: bool = False,
    *,
    log: LogFn | None = None,
    should_stop: StopFn | None = None,
) -> dict:
    check_zstd()

    source_dir = Path(source_dir)
    if not source_dir.exists():
        msg = f"Erreur : dossier introuvable : {source_dir}"
        _tx_log(log, msg)
        return {"ok": 0, "fail": 0, "error": msg, "files": []}

    # Collecter les fichiers (pas les notices momifiées ni .meta existants)
    files = [
        f for f in source_dir.rglob("*")
        if f.is_file()
        and f.suffix.lower() not in NOTICE_SUFFIXES | {".meta", ".zstd"}
        and ".tracex" not in str(f)
    ]

    if not files:
        _tx_log(log, "Aucun fichier à momifier dans ce dossier.")
        return {"ok": 0, "fail": 0, "files": []}

    _tx_log(log, f"\nTRACE-X MOMIFY")
    _tx_log(log, f"  Source   : {source_dir}")
    _tx_log(log, f"  Fichiers : {len(files)}")
    total_size = sum(f.stat().st_size for f in files)
    _tx_log(log, f"  Taille   : {fmt_size(total_size)}")

    # Dossier de sortie
    if output_dir is None:
        output_dir = source_dir.parent / f"{source_dir.name}.momified"
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _tx_log(log, f"  Sortie   : {output_dir}")

    if not force:
        rep = input("\nLancer la momification ? [O/n] ").strip().lower()
        if rep == "n":
            _tx_log(log, "Annulé.")
            return {"ok": 0, "fail": 0, "cancelled": True, "files": []}

    # ── Entraînement du dictionnaire ──────────────────────────────────────────
    tronc_id  = short_id()
    troncs_dir = get_troncs_dir()
    tronc_dir  = troncs_dir / tronc_id
    tronc_dir.mkdir(parents=True, exist_ok=True)
    dict_path  = tronc_dir / "dict.zstd"

    # Limiter le corpus d'entraînement pour éviter les timeouts
    corpus = files
    corpus_size = sum(f.stat().st_size for f in corpus)
    if corpus_size > DICT_SAMPLES_MB * 1024 * 1024:
        corpus = sorted(files, key=lambda f: f.stat().st_size)[:100]
        _tx_log(log, f"  (corpus limité à {len(corpus)} fichiers pour l'entraînement)")

    # zstd nécessite au moins ~10 fichiers pour entraîner un dictionnaire utile
    if len(corpus) < 5:
        _tx_log(log, f"  ⚠️  Corpus trop petit ({len(corpus)} fichier(s)) — compression sans dictionnaire.")
        _tx_log(log, f"  Un tronc partagé nécessite au moins 5 fichiers similaires.")
        dict_path = None
        tronc_dir.rmdir()  # nettoyer le dossier vide
        tronc_id = "00000000"
    else:
        _tx_log(log, f"\n  Entraînement du tronc {tronc_id} ({len(corpus)} fichiers)...")
        dict_ok = train_dict(corpus, dict_path)
        if not dict_ok:
            _tx_log(log, "  Entraînement échoué — compression sans dictionnaire partagé.")
            dict_path = None
            tronc_id = "00000000"

    # ── Compression des fichiers ──────────────────────────────────────────────
    _tx_log(log, f"\n  Compression des fichiers...")

    results = []
    total_compressed = 0
    n_fail = 0

    for i, src_file in enumerate(files, 1):
        if should_stop and should_stop():
            _tx_log(log, "  Momification interrompue.")
            break

        # Chemin relatif pour préserver la structure
        rel = src_file.relative_to(source_dir)
        dst = output_dir / "notices" / (str(rel) + NOTICE_SUFFIX)
        dst.parent.mkdir(parents=True, exist_ok=True)

        # Hash original
        orig_hash = sha256_file(src_file)
        orig_size = src_file.stat().st_size

        # Commande zstd
        cmd = [ZSTD_EXE, f"-{ZSTD_LEVEL}", "-f", "-k"]
        if dict_path and dict_path.exists():
            cmd += ["-D", str(dict_path)]
        cmd += [str(src_file), "-o", str(dst)]

        proc = _run_zstd(cmd)
        if proc.returncode != 0:
            _tx_log(log, f"  [{i:04d}] ✗ {src_file.name} : {proc.stderr.strip()}")
            n_fail += 1
            results.append({
                "original": str(rel),
                "ok": False,
                "error": proc.stderr.strip(),
            })
            continue

        comp_size = dst.stat().st_size
        ratio     = comp_size / orig_size * 100
        total_compressed += comp_size

        # Header Pnakotus embarqué dans la notice (skippable frame 48 bytes)
        _tid = tronc_id if dict_path else "00000000"
        prepend_pnak_header(dst, _tid, orig_hash)
        comp_size = dst.stat().st_size  # recalculer après prepend

        # Meta pour l'index interne (pas stocké avec le fichier)
        meta = {
            "tronc_id":     _tid,
            "original":     str(rel),
            "original_size": orig_size,
            "original_hash": orig_hash,
            "compressed_size": comp_size,
            "ratio":        comp_size / orig_size * 100,
            "momified_at":  now_iso(),
            "output":       str(dst),
            "ok":           True,
        }

        _tx_log(log, f"  [{i:04d}] {src_file.name} : {fmt_size(orig_size)} → {fmt_size(comp_size)} ({ratio:.1f}%)")
        results.append(meta)

    # ── Mise à jour index du tronc ────────────────────────────────────────────
    if dict_path and dict_path.exists():
        index = {
            "created_at":   now_iso(),
            "source_dir":   str(source_dir),
            "output_dir":   str(output_dir),
            "n_files":      len([r for r in results if r.get("ok")]),
            "files":        [r["original"] for r in results if r.get("ok")],
            "last_used":    now_iso(),
            "demomify_count": 0,
        }
        (tronc_dir / "index.json").write_text(
            json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8"
        )

        tronc_meta = {
            "id":           tronc_id,
            "created_at":   now_iso(),
            "dict_size":    dict_path.stat().st_size,
            "corpus_files": len(corpus),
            "corpus_size":  corpus_size,
            "zstd_level":   ZSTD_LEVEL,
        }
        (tronc_dir / "meta.json").write_text(
            json.dumps(tronc_meta, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    # ── Résumé ────────────────────────────────────────────────────────────────
    n_ok = len([r for r in results if r.get("ok")])
    ratio_global = total_compressed / total_size * 100 if total_size > 0 else 0
    _tx_log(log, f"\n  Original   : {fmt_size(total_size)}")
    _tx_log(log, f"  Compressé  : {fmt_size(total_compressed)} ({ratio_global:.1f}%)")
    _tx_log(log, f"  Gain       : {fmt_size(total_size - total_compressed)} ({100-ratio_global:.1f}% de réduction)")
    if dict_path:
        _tx_log(log, f"  Tronc      : {tronc_id} → {tronc_dir}")
    _tx_log(log, f"\nTRACE-X MOMIFY TERMINÉ ✓")

    return {
        "ok": n_ok,
        "fail": n_fail,
        "output_dir": str(output_dir),
        "tronc_id": tronc_id if dict_path else None,
        "files": results,
        "total_orig": total_size,
        "total_comp": total_compressed,
    }


def _pick_solid_payload(
    solid_raw: Path,
    output_dir: Path,
    dict_path: Path | None,
    log: LogFn | None,
) -> tuple[Path, int, str, str, bool]:
    """
    Choisit la meilleure représentation du flux PNXF.
    Retourne (chemin, taille, arc_name, codec, codebook_used).
    """
    output_dir = Path(output_dir)
    raw_size = solid_raw.stat().st_size
    candidates: list[tuple[int, Path, str, bool]] = []

    def _try(label: str, extra: list[str], use_dict: bool, out_name: str) -> None:
        out = output_dir / out_name
        cmd = [ZSTD_EXE, f"-{ZSTD_LEVEL}", "-f", "-q", *extra, str(solid_raw), "-o", str(out)]
        proc = _run_zstd(cmd)
        if proc.returncode != 0 or not out.is_file():
            out.unlink(missing_ok=True)
            return
        candidates.append((out.stat().st_size, out, out_name, use_dict))

    if dict_path and dict_path.is_file():
        _try("dict", ["-D", str(dict_path)], True, "_payload_dict.zst")
    _try("plain", [], False, "_payload_plain.zst")

    best_size = raw_size
    best_path: Path | None = None
    best_arc = "payload.bin"
    best_codec = "raw"
    codebook_used = False

    for sz, path, arc, used_dict in candidates:
        if sz < best_size:
            best_size = sz
            best_path = path
            best_arc = "payload.zst"
            best_codec = "zstd"
            codebook_used = used_dict

    for sz, path, _, used_dict in candidates:
        if path != best_path:
            path.unlink(missing_ok=True)

    if best_path is None or best_codec == "raw" or best_size >= raw_size:
        dest = output_dir / "payload.bin"
        shutil.copy2(solid_raw, dest)
        for junk in output_dir.glob("_payload_*.zst"):
            junk.unlink(missing_ok=True)
        if (output_dir / "payload.zst").is_file():
            (output_dir / "payload.zst").unlink()
        _tx_log(
            log,
            f"  Flux PNXF stocké tel quel (recompression zstd inutile sur notices compressées)",
        )
        return dest, raw_size, "payload.bin", "raw", False

    final = output_dir / "payload.zst"
    if best_path and best_path != final:
        if final.is_file():
            final.unlink()
        best_path.rename(final)
    gain = (1.0 - best_size / raw_size) * 100.0 if raw_size else 0.0
    mode = "zstd + dictionnaire" if codebook_used else "zstd"
    _tx_log(log, f"  Payload {mode} : {fmt_size(best_size)} (−{gain:.1f} % vs flux PNXF)")
    return final, best_size, "payload.zst", "zstd", codebook_used


def momify_solid(
    source_dir: Path,
    output_dir: Path | None = None,
    force: bool = False,
    *,
    log: LogFn | None = None,
    should_stop: StopFn | None = None,
) -> dict:
    """
    Momification solid : corpus PNXF concaténé → une seule compression zstd + dict.
    Pas de notices .xpnak individuelles.
    """
    from pnakotus.notices import ENCODE_NOTICE_SUFFIXES
    from pnakotus.solid_archive import write_solid_corpus

    precompressed_suffixes = frozenset(
        ext.lower() for ext in ENCODE_NOTICE_SUFFIXES.values()
    ) | frozenset({".pnakz", ".xpnak", ".zst", ".trace"})

    check_zstd()
    source_dir = Path(source_dir)
    if not source_dir.exists():
        msg = f"Erreur : dossier introuvable : {source_dir}"
        _tx_log(log, msg)
        return {"ok": 0, "fail": 0, "error": msg, "files": [], "format": "solid"}

    files = [
        f for f in source_dir.rglob("*")
        if f.is_file()
        and f.suffix.lower() not in NOTICE_SUFFIXES | {".meta", ".zstd", ".bin"}
        and ".tracex" not in str(f)
    ]
    if not files:
        _tx_log(log, "Aucun fichier à momifier dans ce dossier.")
        return {"ok": 0, "fail": 0, "files": [], "format": "solid"}

    all_precompressed = all(f.suffix.lower() in precompressed_suffixes for f in files)

    _tx_log(log, f"\nTRACE-X MOMIFY SOLID")
    _tx_log(log, f"  Source   : {source_dir}")
    _tx_log(log, f"  Fichiers : {len(files)}")
    total_size = sum(f.stat().st_size for f in files)
    _tx_log(log, f"  Taille   : {fmt_size(total_size)}")

    if output_dir is None:
        output_dir = source_dir.parent / f"{source_dir.name}.momified"
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _tx_log(log, f"  Sortie   : {output_dir}")

    if not force:
        rep = input("\nLancer la momification solid ? [O/n] ").strip().lower()
        if rep == "n":
            _tx_log(log, "Annulé.")
            return {"ok": 0, "fail": 0, "cancelled": True, "files": [], "format": "solid"}

    tronc_id = "00000000"
    dict_path: Path | None = None
    tronc_dir: Path | None = None
    corpus = files
    corpus_size = sum(f.stat().st_size for f in corpus)

    if all_precompressed:
        _tx_log(log, "  Notices TRACE déjà compressées — pas de dictionnaire zstd.")
    else:
        tronc_id = short_id()
        troncs_dir = get_troncs_dir()
        tronc_dir = troncs_dir / tronc_id
        tronc_dir.mkdir(parents=True, exist_ok=True)
        dict_path = tronc_dir / "dict.zstd"

        if corpus_size > DICT_SAMPLES_MB * 1024 * 1024:
            corpus = sorted(files, key=lambda f: f.stat().st_size)[:100]
            _tx_log(log, f"  (corpus limité à {len(corpus)} fichiers pour l'entraînement)")

        if len(corpus) < 5:
            _tx_log(log, f"  ⚠️  Corpus trop petit ({len(corpus)} fichier(s)) — compression sans dictionnaire.")
            dict_path = None
            tronc_dir.rmdir()
            tronc_id = "00000000"
            tronc_dir = None
        else:
            _tx_log(log, f"\n  Entraînement du tronc {tronc_id} ({len(corpus)} fichiers)...")
            if not train_dict(corpus, dict_path):
                _tx_log(log, "  Entraînement échoué — compression sans dictionnaire partagé.")
                dict_path = None
                tronc_id = "00000000"
                if tronc_dir:
                    tronc_dir.rmdir()
                    tronc_dir = None

    if should_stop and should_stop():
        _tx_log(log, "  Momification interrompue.")
        return {"ok": 0, "fail": 0, "cancelled": True, "files": [], "format": "solid"}

    entries = [(f.name, f) for f in sorted(files, key=lambda p: p.name.lower())]
    solid_raw = output_dir / "solid_corpus.bin"
    _tx_log(log, f"\n  Construction du flux PNXF ({len(entries)} notices)...")
    try:
        raw_size = write_solid_corpus(entries, solid_raw)
    except (OSError, ValueError) as exc:
        _tx_log(log, f"  ✗ Corpus solid : {exc}")
        return {"ok": 0, "fail": len(files), "error": str(exc), "files": [], "format": "solid"}

    payload_path, comp_size, payload_arc, payload_codec, codebook_used = _pick_solid_payload(
        solid_raw, output_dir, dict_path, log,
    )
    solid_raw.unlink(missing_ok=True)

    if codebook_used and dict_path and dict_path.exists() and tronc_dir:
        codebook_dir = output_dir / "codebook"
        codebook_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dict_path, codebook_dir / "dict.zstd")
        index = {
            "created_at": now_iso(),
            "source_dir": str(source_dir),
            "output_dir": str(output_dir),
            "n_files": len(files),
            "files": [f.name for f in files],
            "last_used": now_iso(),
            "demomify_count": 0,
            "solid": True,
        }
        (tronc_dir / "index.json").write_text(
            json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8",
        )
        tronc_meta = {
            "id": tronc_id,
            "created_at": now_iso(),
            "dict_size": dict_path.stat().st_size,
            "corpus_files": len(corpus),
            "corpus_size": corpus_size,
            "zstd_level": ZSTD_LEVEL,
            "solid": True,
        }
        (tronc_dir / "meta.json").write_text(
            json.dumps(tronc_meta, indent=2, ensure_ascii=False), encoding="utf-8",
        )
    elif dict_path and dict_path.exists() and tronc_dir and tronc_dir.is_dir():
        shutil.rmtree(tronc_dir, ignore_errors=True)
        dict_path = None
        tronc_id = "00000000"

    ratio_global = comp_size / total_size * 100 if total_size > 0 else 0
    results: list[dict] = []
    global_ratio = comp_size / total_size * 100 if total_size > 0 else 100.0
    for i, src_file in enumerate(sorted(files, key=lambda p: p.name.lower()), 1):
        if should_stop and should_stop():
            break
        rel = src_file.name
        orig_hash = sha256_file(src_file)
        orig_size = src_file.stat().st_size
        results.append({
            "original": rel,
            "original_size": orig_size,
            "original_hash": orig_hash,
            "compressed_size": None,
            "ratio": global_ratio,
            "momified_at": now_iso(),
            "ok": True,
        })
        if i <= 3 or i == len(files):
            _tx_log(
                log,
                f"  [{i:04d}] {src_file.name} : {fmt_size(orig_size)} "
                f"(inclus dans flux −{100 - global_ratio:.1f} % global)",
            )
        elif i == 4 and len(files) > 5:
            _tx_log(log, f"  … ({len(files) - 5} autre(s) notice(s) dans le flux)")

    n_ok = len(results)
    _tx_log(log, f"\n  Original   : {fmt_size(total_size)}")
    _tx_log(log, f"  Flux PNXF  : {fmt_size(raw_size)}")
    _tx_log(log, f"  Payload    : {fmt_size(comp_size)} ({ratio_global:.1f}%) [{payload_codec}]")
    _tx_log(log, f"  Gain       : {fmt_size(total_size - comp_size)} ({100 - ratio_global:.1f}% de réduction)")
    if codebook_used and tronc_dir:
        _tx_log(log, f"  Tronc      : {tronc_id} → {tronc_dir}")
    _tx_log(log, f"\nTRACE-X MOMIFY SOLID TERMINÉ ✓")

    return {
        "ok": n_ok,
        "fail": 0,
        "output_dir": str(output_dir),
        "tronc_id": tronc_id if codebook_used else None,
        "files": results,
        "total_orig": total_size,
        "total_comp": comp_size,
        "solid_raw_bytes": raw_size,
        "payload_path": str(payload_path),
        "payload_arc": payload_arc,
        "payload_codec": payload_codec,
        "codebook_used": codebook_used,
        "format": "solid",
    }


def momify_files(
    file_paths: list[Path],
    output_dir: Path | None = None,
    *,
    force: bool = True,
    log: LogFn | None = None,
    should_stop: StopFn | None = None,
) -> dict:
    """Momifie une liste de notices (copie temporaire puis tronc zstd partagé)."""
    from pnakotus.paths import WORK, ensure_runtime_dirs

    ensure_runtime_dirs()
    paths = [Path(p).resolve() for p in file_paths if Path(p).is_file()]
    if not paths:
        return {"ok": 0, "fail": 0, "files": [], "error": "Aucun fichier"}

    staging = WORK / "archive_staging" / short_id()
    try:
        staged, source_map = _stage_notice_files(paths, staging)
        if not staged:
            return {"ok": 0, "fail": 0, "files": [], "error": "Staging vide"}
        result = momify(
            staging,
            output_dir=output_dir,
            force=force,
            log=log,
            should_stop=should_stop,
        )
        result["source_map"] = source_map
        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def momify_files_solid(
    file_paths: list[Path],
    output_dir: Path | None = None,
    *,
    force: bool = True,
    log: LogFn | None = None,
    should_stop: StopFn | None = None,
) -> dict:
    """Momifie une liste de notices en flux solid PNXF (archive .pnakz)."""
    from pnakotus.paths import WORK, ensure_runtime_dirs

    ensure_runtime_dirs()
    paths = [Path(p).resolve() for p in file_paths if Path(p).is_file()]
    if not paths:
        return {"ok": 0, "fail": 0, "files": [], "error": "Aucun fichier", "format": "solid"}

    staging = WORK / "archive_staging" / short_id()
    try:
        staged, source_map = _stage_notice_files(paths, staging)
        if not staged:
            return {"ok": 0, "fail": 0, "files": [], "error": "Staging vide", "format": "solid"}
        result = momify_solid(
            staging,
            output_dir=output_dir,
            force=force,
            log=log,
            should_stop=should_stop,
        )
        result["source_map"] = source_map
        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)


# ──────────────────────────────────────────────────────────────────────────────
# DÉMOMIFICATION
# ──────────────────────────────────────────────────────────────────────────────

def _demomify_solid_from_unpack(unpack_root: Path, output_dir: Path) -> tuple[int, int]:
    """Restaure toutes les notices depuis payload.zst + codebook embarqués."""
    from pnakotus.pnak_soup import denormalize_pnak_soup, soup_meta_from_manifest
    from pnakotus.solid_archive import iter_solid_frames

    unpack_root = Path(unpack_root)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    payload_zst = unpack_root / "payload.zst"
    payload_cas = unpack_root / "payload.cas.zst"
    payload_bin = unpack_root / "payload.bin"
    if payload_cas.is_file():
        dict_path = unpack_root / "codebook" / "dict.zstd"
        raw_path = unpack_root / "_solid_raw.bin"
        cas_path = unpack_root / "_cas_bundle.bin"
        cmd = [ZSTD_EXE, "-d", "-f", "-q"]
        if dict_path.is_file():
            cmd += ["-D", str(dict_path)]
        cmd += [str(payload_cas), "-o", str(cas_path)]
        proc = _run_zstd(cmd)
        if proc.returncode != 0:
            print(f"  ✗ Décompression payload CAS : {(proc.stderr or proc.stdout or '').strip()}")
            return 0, 1
        try:
            from pnakotus.solid_cas import deserialize_cas_bundle, reassemble_blob

            cas_blob = cas_path.read_bytes()
            bundle = deserialize_cas_bundle(cas_blob)
            blob = reassemble_blob(bundle)
            print(
                f"  Payload CAS : {len(cas_blob) // 1024} Ko bundle → "
                f"{len(blob) // 1024} Ko PNXF "
                f"({bundle.stats.unique_chunks}/{bundle.stats.chunk_count} chunks)",
            )
        except (ValueError, OSError) as exc:
            print(f"  ✗ Reconstruction CAS : {exc}")
            return 0, 1
        finally:
            cas_path.unlink(missing_ok=True)
    elif payload_zst.is_file():
        dict_path = unpack_root / "codebook" / "dict.zstd"
        raw_path = unpack_root / "_solid_raw.bin"
        cmd = [ZSTD_EXE, "-d", "-f", "-q"]
        if dict_path.is_file():
            cmd += ["-D", str(dict_path)]
        cmd += [str(payload_zst), "-o", str(raw_path)]
        proc = _run_zstd(cmd)
        if proc.returncode != 0:
            print(f"  ✗ Décompression payload : {(proc.stderr or proc.stdout or '').strip()}")
            return 0, 1
        try:
            blob = raw_path.read_bytes()
        finally:
            raw_path.unlink(missing_ok=True)
    elif payload_bin.is_file():
        blob = payload_bin.read_bytes()
    else:
        print("  ✗ payload introuvable dans l'archive solid (payload.zst / payload.cas.zst / payload.bin)")
        return 0, 1

    ok = err = 0
    tronc_id = None
    manifest: dict = {}
    manifest_path = unpack_root / "manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            tronc_id = manifest.get("tronc_id")
        except json.JSONDecodeError:
            pass

    soup_by_name = soup_meta_from_manifest(manifest)
    orig_hash_by_name: dict[str, str] = {}
    for item in manifest.get("files") or []:
        key = item.get("staged_name") or item.get("source_name")
        oh = item.get("original_hash")
        if key and oh:
            orig_hash_by_name[str(key)] = str(oh)

    print(f"  Flux solid : {fmt_size(len(blob))} décompressé(s)")
    if manifest.get("solid_profile") in ("deep", "deep-cas"):
        label = "deep-cas" if manifest.get("solid_profile") == "deep-cas" else "deep"
        print(f"  Profil {label} — restauration soup PNKI")
    for name, _orig_size, hash_hex, data in iter_solid_frames(blob):
        dst = output_dir / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        soup_meta = soup_by_name.get(name)
        if soup_meta:
            try:
                data = denormalize_pnak_soup(data, soup_meta)
            except ValueError as exc:
                print(f"  ✗ {name} : soup — {exc}")
                err += 1
                continue
        dst.write_bytes(data)
        expected = orig_hash_by_name.get(name) or hash_hex
        restored = sha256_file(dst)
        if expected and restored != expected:
            print(f"  ✗ {name} : HASH MISMATCH")
            err += 1
            continue
        print(f"  ✓ {name} : {fmt_size(dst.stat().st_size)} — hash OK")
        ok += 1

    if tronc_id and tronc_id != "00000000":
        tronc_dir = find_tronc(tronc_id)
        if tronc_dir:
            idx_path = tronc_dir / "index.json"
            if idx_path.is_file():
                try:
                    idx = json.loads(idx_path.read_text(encoding="utf-8"))
                    idx["last_used"] = now_iso()
                    idx["demomify_count"] = idx.get("demomify_count", 0) + 1
                    idx_path.write_text(
                        json.dumps(idx, indent=2, ensure_ascii=False), encoding="utf-8",
                    )
                except json.JSONDecodeError:
                    pass

    return ok, err


def _find_notices(source: Path) -> list[Path]:
    found: list[Path] = []
    for suffix in NOTICE_SUFFIXES:
        found.extend(source.rglob(f"*{suffix}"))
    return sorted({p.resolve() for p in found})


def demomify(source: Path, output_dir: Path | None = None):
    check_zstd()
    source = Path(source)

    from pnakotus.archive_bundle import (
        ARCHIVE_SUFFIX,
        install_codebook_for_archive,
        unpack_pnakz,
    )
    from pnakotus.paths import WORK, ensure_runtime_dirs

    unpack_root: Path | None = None
    archive_file: Path | None = None
    if source.is_file() and source.suffix.lower() == ARCHIVE_SUFFIX:
        archive_file = source
        ensure_runtime_dirs()
        unpack_root = WORK / "demomify_unpack" / short_id()
        unpack_root.mkdir(parents=True, exist_ok=True)
        print(f"\nTRACE-X DEMOMIFY — déballage {source.name}")
        unpack_pnakz(source, unpack_root)
        install_codebook_for_archive(archive_file, unpack_root)
        manifest_path = unpack_root / "manifest.json"
        is_solid = (
            (unpack_root / "payload.zst").is_file()
            or (unpack_root / "payload.cas.zst").is_file()
            or (unpack_root / "payload.bin").is_file()
        )
        if manifest_path.is_file():
            try:
                mf = json.loads(manifest_path.read_text(encoding="utf-8"))
                is_solid = is_solid or mf.get("format") == "pnakotus-archive-solid"
            except json.JSONDecodeError:
                pass
        if is_solid:
            if output_dir is None:
                output_dir = source.parent / f"{source.stem}_demomified"
            output_dir = Path(output_dir)
            print(f"\nTRACE-X DEMOMIFY SOLID")
            print(f"  Archive  : {source.name}")
            print(f"  Sortie   : {output_dir}\n")
            ok, err = _demomify_solid_from_unpack(unpack_root, output_dir)
            print(f"\n  {ok} fichier(s) restauré(s), {err} erreur(s)")
            print(f"\nTRACE-X DEMOMIFY TERMINÉ {'✓' if err == 0 else '⚠'}")
            shutil.rmtree(unpack_root, ignore_errors=True)
            if err > 0:
                sys.exit(1)
            return
        notices = unpack_root / "notices"
        source = notices if notices.is_dir() else unpack_root

    # Mode fichier unique ou dossier
    if source.is_file() and source.suffix.lower() in NOTICE_SUFFIXES:
        zst_files = [source]
    elif source.is_dir():
        zst_files = _find_notices(source)
    else:
        print(f"Erreur : {source} n'est pas une notice {NOTICE_SUFFIX} / {LEGACY_SUFFIX} ni un dossier momifié.")
        sys.exit(1)

    if not zst_files:
        print(f"Aucune notice {NOTICE_SUFFIX} / {LEGACY_SUFFIX} trouvée.")
        return

    if output_dir is None:
        # Dossier de sortie = source sans .momified
        name = source.name.replace(".momified", ".demomified") if source.is_dir() else source.parent.name
        output_dir = source.parent / name
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"\nTRACE-X DEMOMIFY")
    print(f"  Source   : {source}")
    print(f"  Fichiers : {len(zst_files)}")
    print(f"  Sortie   : {output_dir}\n")

    ok = err = 0

    for zst_file in zst_files:
        # Lire le header Pnakotus embarqué
        pnak_hdr = read_pnak_header(zst_file)
        if pnak_hdr is None:
            # Fallback : essayer ancien format .meta
            meta_file = Path(str(zst_file) + ".meta")
            if meta_file.exists():
                with open(meta_file, encoding="utf-8") as f:
                    meta = json.load(f)
                tronc_id = meta.get("tronc_id")
                orig_hash = meta.get("original_hash")
                orig_name = meta.get("original", zst_file.stem)
                orig_size = meta.get("original_size", 0)
            else:
                print(f"  ✗ {zst_file.name} : header et .meta introuvables, skip")
                err += 1
                continue
        else:
            tronc_id, orig_hash = pnak_hdr
            orig_name = zst_file.stem  # nom sans .zst
            orig_size = 0

        # Chemin de sortie
        try:
            from pnakotus.safe_paths import safe_join

            dst = safe_join(output_dir, orig_name)     # .meta piégé : pas d'écriture hors du dossier
        except ValueError as exc:
            print(f"  ✗ {zst_file.name} : {exc}")
            err += 1
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)

        # Trouver le tronc
        dict_path = None
        if tronc_id:
            tronc_dir = find_tronc(tronc_id)
            if tronc_dir is None:
                print(f"  ⚠️  {zst_file.name} : tronc {tronc_id} introuvable — décompression sans dico")
            else:
                dict_path = tronc_dir / "dict.zstd"

        # Décompression — si header Pnakotus présent, créer un .zst temporaire sans header
        if pnak_hdr is not None:
            tmp_zst = zst_file.with_suffix(".tmp_zst")
            with open(zst_file, "rb") as f:
                f.seek(8 + PNAK_PAYLOAD)  # skipper le header
                tmp_zst.write_bytes(f.read())
            decomp_src = tmp_zst
        else:
            tmp_zst = None
            decomp_src = zst_file

        cmd = [ZSTD_EXE, "-d", "-f"]
        if dict_path and dict_path.exists():
            cmd += ["-D", str(dict_path)]
        cmd += [str(decomp_src), "-o", str(dst)]

        proc = _run_zstd(cmd)
        if tmp_zst and tmp_zst.exists():
            tmp_zst.unlink()
        if proc.returncode != 0:
            print(f"  ✗ {zst_file.name} : {proc.stderr.strip()}")
            err += 1
            continue

        # Vérification hash
        restored_hash = sha256_file(dst)
        if orig_hash and restored_hash != orig_hash:
            print(f"  ✗ {zst_file.name} : HASH MISMATCH !")
            err += 1
            continue

        print(f"  ✓ {orig_name} : {fmt_size(dst.stat().st_size)} — hash OK")
        ok += 1

        # Mise à jour index tronc
        if tronc_id:
            tronc_dir = find_tronc(tronc_id)
            if tronc_dir:
                idx_path = tronc_dir / "index.json"
                if idx_path.exists():
                    with open(idx_path, encoding="utf-8") as f:
                        idx = json.load(f)
                    idx["last_used"]       = now_iso()
                    idx["demomify_count"]  = idx.get("demomify_count", 0) + 1
                    idx_path.write_text(
                        json.dumps(idx, indent=2, ensure_ascii=False),
                        encoding="utf-8"
                    )

    print(f"\n  {ok} fichier(s) restauré(s), {err} erreur(s)")
    print(f"\nTRACE-X DEMOMIFY TERMINÉ {'✓' if err == 0 else '⚠'}")
    if unpack_root is not None:
        shutil.rmtree(unpack_root, ignore_errors=True)
    if err > 0:
        sys.exit(1)


# ──────────────────────────────────────────────────────────────────────────────
# GESTION DES TRONCS
# ──────────────────────────────────────────────────────────────────────────────

def list_troncs():
    troncs_dir = get_troncs_dir()
    troncs = [d for d in troncs_dir.iterdir() if d.is_dir() and (d / "dict.zstd").exists()]

    if not troncs:
        print(f"\nAucun tronc dans {troncs_dir}")
        return

    print(f"\nTRONCS — {troncs_dir}")
    print(f"{'ID':<12} {'Créé':<22} {'Fichiers':<10} {'Dict':<10} {'Dernière utilisation'}")
    print("─" * 75)

    for t in sorted(troncs, key=lambda d: d.name):
        meta_f = t / "meta.json"
        idx_f  = t / "index.json"
        meta   = json.loads(meta_f.read_text()) if meta_f.exists() else {}
        idx    = json.loads(idx_f.read_text())  if idx_f.exists()  else {}

        dict_size  = fmt_size((t / "dict.zstd").stat().st_size)
        n_files    = idx.get("n_files", "?")
        created    = meta.get("created_at", "?")[:19]
        last_used  = idx.get("last_used", "jamais")[:19]

        print(f"  {t.name:<10} {created:<22} {str(n_files):<10} {dict_size:<10} {last_used}")


def tronc_info(tronc_id: str):
    tronc_dir = find_tronc(tronc_id)
    if tronc_dir is None:
        print(f"Tronc {tronc_id} introuvable.")
        return

    meta_f = tronc_dir / "meta.json"
    idx_f  = tronc_dir / "index.json"
    meta   = json.loads(meta_f.read_text()) if meta_f.exists() else {}
    idx    = json.loads(idx_f.read_text())  if idx_f.exists()  else {}

    print(f"\nTRONC {tronc_id}")
    print(f"  Créé           : {meta.get('created_at', '?')}")
    print(f"  Corpus source  : {idx.get('source_dir', '?')}")
    print(f"  Fichiers       : {idx.get('n_files', '?')}")
    print(f"  Dict size      : {fmt_size((tronc_dir / 'dict.zstd').stat().st_size)}")
    print(f"  Dernière utili : {idx.get('last_used', 'jamais')}")
    print(f"  Nb demomify    : {idx.get('demomify_count', 0)}")
    print(f"\n  Fichiers dépendants :")
    for f in idx.get("files", []):
        print(f"    {f}")


# ──────────────────────────────────────────────────────────────────────────────
# CONFIG
# ──────────────────────────────────────────────────────────────────────────────

def show_config():
    cfg = load_config()
    print(f"\nCONFIG PNAKOTUS — {CONFIG_PATH}")
    print(json.dumps(cfg, indent=2, ensure_ascii=False))


def add_troncs_location(path: str):
    cfg = load_config()
    locs = cfg.get("troncs_locations", [])
    if path not in locs:
        locs.append(path)
        cfg["troncs_locations"] = locs
        save_config(cfg)
        print(f"  Location ajoutée : {path}")
    else:
        print(f"  Déjà présente : {path}")


# ──────────────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="TRACE-X v2 — momification/démomification via zstd + tronc partagé"
    )
    sub = parser.add_subparsers(dest="cmd")

    # momify
    m = sub.add_parser("momify", help="Momifier un dossier de fichiers")
    m.add_argument("input",            help="Dossier source")
    m.add_argument("--out",            default=None, help="Dossier de sortie")
    m.add_argument("--force",          action="store_true", help="Sans confirmation")

    md = sub.add_parser("momify-solid-deep", help="Archive solid deep (dict débridé + soup .pnak)")
    md.add_argument("input", help="Dossier source")
    md.add_argument("--out", default=None, help="Dossier de sortie")
    md.add_argument("--force", action="store_true", help="Sans confirmation")
    md.add_argument(
        "--cas",
        action="store_true",
        help="PNAK-CHUNK : CDC + chunk store (choix auto vs flux direct)",
    )

    # demomify
    d = sub.add_parser("demomify", help="Restaurer des fichiers momifiés")
    d.add_argument("input",            help=f"Dossier momifié ou notice {NOTICE_SUFFIX}")
    d.add_argument("--out",            default=None, help="Dossier de sortie")

    # troncs
    t = sub.add_parser("troncs", help="Gérer les troncs")
    t_sub = t.add_subparsers(dest="tcmd")
    t_sub.add_parser("list", help="Lister les troncs")
    ti = t_sub.add_parser("info", help="Détail d'un tronc")
    ti.add_argument("id", help="ID du tronc")
    ta = t_sub.add_parser("add-location", help="Ajouter une location de troncs")
    ta.add_argument("path", help="Chemin du dossier")

    # config
    sub.add_parser("config", help="Afficher la configuration")

    args = parser.parse_args()

    if args.cmd == "momify":
        momify(
            Path(args.input),
            output_dir=Path(args.out) if args.out else None,
            force=args.force,
        )
    elif args.cmd == "momify-solid-deep":
        import importlib.util

        deep_path = Path(__file__).resolve().parent / "trace_x_deep.py"
        spec = importlib.util.spec_from_file_location("trace_x_deep_cli", deep_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.momify_solid_deep(
            Path(args.input),
            output_dir=Path(args.out) if args.out else None,
            force=args.force,
            use_cas=True if getattr(args, "cas", False) else None,
        )
    elif args.cmd == "demomify":
        demomify(
            Path(args.input),
            output_dir=Path(args.out) if args.out else None,
        )
    elif args.cmd == "troncs":
        if args.tcmd == "list" or args.tcmd is None:
            list_troncs()
        elif args.tcmd == "info":
            tronc_info(args.id)
        elif args.tcmd == "add-location":
            add_troncs_location(args.path)
    elif args.cmd == "config":
        show_config()
    else:
        print("TRACE-X v2 — momification via zstd + tronc partagé")
        print("  momify   <dossier>              Momifier un dossier")
        print("  momify-solid-deep <dossier> [--cas]  Archive solid deep (+ PNAK-CHUNK)")
        print("  demomify <dossier|fichier.xpnak>  Restaurer")
        print("  troncs                          Lister les troncs")
        print("  troncs info <id>                Détail d'un tronc")
        print("  troncs add-location <chemin>    Ajouter une location")
        print("  config                          Afficher la config")


if __name__ == "__main__":
    main()
