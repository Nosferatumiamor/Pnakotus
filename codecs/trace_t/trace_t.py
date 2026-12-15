"""
trace_t.py — TRACE-T : texte et bureautique, sans perte
======================================================

Pour les fichiers texte (txt, md, csv, json, xml, html…) et bureautiques (docx, xlsx, pptx, odt, ods, odp,
et les anciens doc/xls/ppt). Tout est rendu à l'identique :

  texte brut      : octet pour octet (empreinte SHA-256 vérifiée au décodage)
  docx/xlsx/odt…  : ce sont des zips de XML. On les déballe, tout le XML part dans un seul flux texte compressé
                    d'un bloc (bien plus efficace que le zip, qui compresse chaque fichier séparément), les
                    médias dans un flux binaire. Au décodage, le zip est remballé dans le même ordre avec les mêmes
                    noms, dates et méthodes : chaque fichier interne est identique (CRC vérifiés) ; seul
                    l'emballage zip peut différer de quelques octets.
  doc/xls/ppt     : binaire, xz.

Compresseur : xz -9e (le flux texte d'un seul bloc).

CLI :
    py trace_t.py encode <fichier> [<fichier>…] [--out dir] [--notice-stem s]
    py trace_t.py decode <notice.tpnak> [--out dir]
    py trace_t.py info   <notice.tpnak>
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import lzma
import os
import struct
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
from pnakotus.paths import WORK as _WORK  # noqa: E402

WORK = _WORK / "trace_t"

MAGIC = b"TPNK"
VERSION = 1

TEXT_EXT = {".txt", ".md", ".markdown", ".text", ".rst", ".log", ".csv", ".tsv", ".json", ".xml", ".html",
            ".htm", ".css", ".js", ".ini", ".cfg", ".yaml", ".yml", ".tex", ".srt", ".sub", ".svg"}
ZIP_EXT = {".docx", ".xlsx", ".pptx", ".docm", ".xlsm", ".pptm", ".odt", ".ods", ".odp", ".odg"}
BIN_EXT = {".doc", ".xls", ".ppt", ".rtf"}
ALL_EXT = TEXT_EXT | ZIP_EXT | BIN_EXT
_TEXT_MEMBER = (".xml", ".rels", ".txt", ".json", ".html", ".htm", ".css", ".csv", ".vml", ".svg", ".rdf",
                "mimetype", "manifest.rdf")


# ── compression ─────────────────────────────────────────────────────────────────────────────────────────
def _xz(b: bytes) -> bytes:
    return lzma.compress(b, preset=9 | lzma.PRESET_EXTREME)


def _compress_text(raw: bytes) -> tuple[str, bytes]:
    return "xz", _xz(raw)


def _decompress(codec: str, data: bytes) -> bytes:
    if codec == "raw":
        return data
    if codec == "xz":
        return lzma.decompress(data)
    raise ValueError(f"codec inconnu : {codec}")


# ── notice ──────────────────────────────────────────────────────────────────────────────────────────────
def _write(path: Path, manifest: dict, streams: list[bytes]) -> None:
    m = lzma.compress(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    with open(path, "wb") as f:
        f.write(MAGIC + bytes([VERSION]) + struct.pack("<I", len(m)) + m)
        for s in streams:
            f.write(struct.pack("<Q", len(s)) + s)


def _read(path: Path) -> tuple[dict, list[bytes]]:
    b = Path(path).read_bytes()
    if b[:4] != MAGIC:
        raise ValueError(f"Pas une notice TRACE-T : {path}")
    (n,) = struct.unpack("<I", b[5:9])
    manifest = json.loads(lzma.decompress(b[9:9 + n]))
    pos, streams = 9 + n, []
    while pos < len(b):
        (k,) = struct.unpack("<Q", b[pos:pos + 8])
        streams.append(b[pos + 8:pos + 8 + k])
        pos += 8 + k
    return manifest, streams


def _is_text_member(name: str, data: bytes) -> bool:
    low = name.lower()
    if low.endswith(_TEXT_MEMBER):
        return True
    if not data or b"\x00" in data[:4096]:
        return False
    try:
        data[:65536].decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def encode(src: Path, out_dir: Path, *, notice_stem: str | None = None) -> Path:
    src = Path(src)
    raw = src.read_bytes()
    ext = src.suffix.lower()
    t0 = time.time()
    manifest: dict = {"codec": "TRACE-T", "v": VERSION, "name": src.name, "size": len(raw),
                      "sha256": hashlib.sha256(raw).hexdigest()}
    if ext in ZIP_EXT and zipfile.is_zipfile(src):
        members, text_parts, bin_parts = [], [], []
        with zipfile.ZipFile(src) as z:
            for info in z.infolist():
                data = z.read(info)
                is_t = _is_text_member(info.filename, data)
                (text_parts if is_t else bin_parts).append(data)
                members.append([info.filename, info.compress_type, list(info.date_time), info.external_attr,
                                len(data), 1 if is_t else 0, info.CRC])
        tc, tdata = _compress_text(b"".join(text_parts))
        braw = b"".join(bin_parts)
        bx = _xz(braw)
        bc, bdata = ("xz", bx) if len(bx) < len(braw) else ("raw", braw)
        manifest.update(kind="zip", members=members, streams=[tc, bc])
        streams = [tdata, bdata]
    elif ext in TEXT_EXT or _is_text_member(src.name, raw):
        tc, tdata = _compress_text(raw)
        manifest.update(kind="text", streams=[tc])
        streams = [tdata]
    else:
        bx = _xz(raw)
        bc, bdata = ("xz", bx) if len(bx) < len(raw) else ("raw", raw)
        manifest.update(kind="bin", streams=[bc])
        streams = [bdata]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"{notice_stem or src.name}.tpnak"     # garde l'extension : a.txt et a.docx distincts
    _write(dest, manifest, streams)
    sz = dest.stat().st_size
    print(f"TRACE-T {src.name} : {len(raw)} → {sz} o ({sz / max(1, len(raw)) * 100:.1f} %) "
          f"[{manifest['kind']}, {'/'.join(manifest['streams'])}] en {time.time() - t0:.1f} s")
    print(f"Notice : {dest}")
    return dest


def decode(notice: Path, out_dir: Path) -> Path:
    manifest, streams = _read(notice)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = manifest["name"]
    dest = out_dir / f"{Path(name).stem}_restored{Path(name).suffix}"
    kind = manifest["kind"]
    if kind == "zip":
        tdata = _decompress(manifest["streams"][0], streams[0])
        bdata = _decompress(manifest["streams"][1], streams[1])
        tp = bp = 0
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for fname, ctype, dt, attr, n, is_t, crc in manifest["members"]:
                if is_t:
                    data, tp = tdata[tp:tp + n], tp + n
                else:
                    data, bp = bdata[bp:bp + n], bp + n
                if zipfile.crc32(data) & 0xFFFFFFFF != crc:
                    raise RuntimeError(f"CRC différent pour {fname}")
                zi = zipfile.ZipInfo(fname, tuple(dt))
                zi.compress_type = ctype
                zi.external_attr = attr
                z.writestr(zi, data, compress_type=ctype, compresslevel=9 if ctype == zipfile.ZIP_DEFLATED else None)
        dest.write_bytes(buf.getvalue())
        print(f"Restauré : {dest} ({len(manifest['members'])} fichiers internes identiques, CRC vérifiés)")
    else:
        data = _decompress(manifest["streams"][0], streams[0])
        if hashlib.sha256(data).hexdigest() != manifest["sha256"]:
            raise RuntimeError("empreinte SHA-256 différente : fichier restauré altéré")
        dest.write_bytes(data)
        print(f"Restauré : {dest} (identique à l'octet, SHA-256 vérifié)")
    return dest


def info(notice: Path) -> None:
    manifest, streams = _read(notice)
    print(json.dumps({k: v for k, v in manifest.items() if k != "members"}, ensure_ascii=False, indent=2))
    if manifest.get("members"):
        print(f"{len(manifest['members'])} fichiers internes")


def main() -> None:
    p = argparse.ArgumentParser(description="TRACE-T — texte et bureautique sans perte")
    sub = p.add_subparsers(dest="cmd", required=True)
    pe = sub.add_parser("encode")
    pe.add_argument("inputs", nargs="+")
    pe.add_argument("--out", default=None)
    pe.add_argument("--notice-stem", default=None)
    pd = sub.add_parser("decode")
    pd.add_argument("input")
    pd.add_argument("--out", default=None)
    pi = sub.add_parser("info")
    pi.add_argument("input")
    a = p.parse_args()
    if a.cmd == "encode":
        out = Path(a.out) if a.out else Path(a.inputs[0]).parent
        files = [Path(x) for x in a.inputs]
        if len(files) == 1:
            encode(files[0], out, notice_stem=a.notice_stem)
        else:
            with ThreadPoolExecutor(max_workers=os.cpu_count() or 2) as pool:
                list(pool.map(lambda f: encode(f, out), files))
    elif a.cmd == "decode":
        decode(Path(a.input), Path(a.out) if a.out else Path(a.input).parent)
    else:
        info(Path(a.input))


if __name__ == "__main__":
    main()
