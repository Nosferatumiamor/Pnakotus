"""Décode des proxies TRACE-I hors processus GUI (manifest JSON → PNG + protocole ROW).

Protocole stdout : ``ROW\\t<row_index>`` après chaque PNG écrit.
Protocole stderr : logs + ``PROGRESS\\t<cur>\\t<total>\\t<name>``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

# Threads CPU limités ; pas de masquage CUDA (GPU après warmup).
os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")


def _log(level: str, msg: str) -> None:
    print(f"[{level}] {msg}", file=sys.stderr, flush=True)


def _progress(current: int, total: int, name: str) -> None:
    print(f"PROGRESS\t{current}\t{total}\t{name}", file=sys.stderr, flush=True)


def _wait_while_paused(out_dir: Path) -> None:
    pause_flag = out_dir.parent / ".pause"
    while pause_flag.is_file():
        time.sleep(0.25)


def run_batch(manifest_path: Path) -> int:
    from pnakotus.pnak_proxy_preview import (
        PREVIEW_PROXY_SCALE,
        load_trace_i_runtime,
        preview_device,
        trace_i_proxy_image_from_info,
    )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    scale = float(manifest.get("scale", PREVIEW_PROXY_SCALE))
    jobs = list(manifest.get("jobs") or [])
    cache_dir = manifest.get("cache_dir")
    out_dir = Path(str(manifest["out_dir"]))
    out_dir.mkdir(parents=True, exist_ok=True)

    if not jobs:
        (out_dir / "result.json").write_text(
            json.dumps({"ok": [], "fail": []}),
            encoding="utf-8",
        )
        return 0

    _log("info", f"Preview subprocess — {len(jobs)} proxy(s), scale ×{scale:.0%}")
    ti = load_trace_i_runtime()
    device = preview_device(ti)
    if device == "cuda":
        _log("info", "Preview subprocess — accélération GPU (CUDA)")
    else:
        _log("info", f"Preview subprocess — device {device}")

    cache_path = Path(str(cache_dir)) if cache_dir else None

    def _read_pnak(job: dict) -> bytes | None:
        if cache_path is not None:
            from pnakotus.archive_extract import notice_bytes_from_cache

            return notice_bytes_from_cache(cache_path, str(job.get("name") or ""))
        pnak_path = Path(str(job.get("pnak") or ""))
        if pnak_path.is_file():
            return pnak_path.read_bytes()
        return None

    first_data = _read_pnak(jobs[0])
    if first_data:
        try:
            info0 = ti.load_pnak_bytes(first_data)
            ti._load_model(info0["quality"], device)
            _log("info", "Preview subprocess — modèle CompressAI chargé")
        except Exception as exc:
            _log("warn", f"Preview subprocess — warmup modèle : {exc}")

    ok_rows: list[int] = []
    fail_rows: list[int] = []
    total = len(jobs)

    for n, job in enumerate(jobs, 1):
        _wait_while_paused(out_dir)
        row = int(job["row"])
        staged = str(job.get("name") or "")
        pnak_path = Path(str(job.get("pnak") or ""))
        _progress(n, total, staged)
        try:
            data = _read_pnak(job)
        except OSError as exc:
            _log("warn", f"Preview — lecture {staged or pnak_path.name} : {exc}")
            fail_rows.append(row)
            continue
        if not data:
            _log("warn", f"Preview — notice absente : {staged or pnak_path.name}")
            fail_rows.append(row)
            continue
        try:
            img = trace_i_proxy_image_from_info(
                ti,
                data,
                device,
                scale=scale,
                log=_log,
            )
        except Exception as exc:
            _log("warn", f"Preview échec {staged or pnak_path.name} : {exc}")
            fail_rows.append(row)
            continue
        if img is None:
            fail_rows.append(row)
            continue
        try:
            png_path = out_dir / f"{row}.png"
            img.convert("RGB").save(png_path, format="PNG")
        except OSError as exc:
            _log("warn", f"Preview — PNG {staged} : {exc}")
            fail_rows.append(row)
            continue
        ok_rows.append(row)
        print(f"ROW\t{row}", flush=True)

    (out_dir / "result.json").write_text(
        json.dumps({"ok": ok_rows, "fail": fail_rows}),
        encoding="utf-8",
    )
    _log("ok", f"Preview subprocess terminé — {len(ok_rows)}/{total}")
    return 0 if ok_rows or not jobs else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Décode proxies TRACE-I (process isolé)")
    parser.add_argument("manifest", type=Path, help="Manifest JSON (jobs + out_dir)")
    args = parser.parse_args(argv)
    try:
        return run_batch(args.manifest.resolve())
    except Exception as exc:
        _log("warn", f"Preview subprocess fatal : {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
