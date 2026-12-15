"""Configuration utilisateur (~/.pnakotus) + défauts portables."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pnakotus.paths import ENCODED, ROOT, TRONCS, USER_CONFIG, ensure_runtime_dirs


def default_config() -> dict[str, Any]:
    ensure_runtime_dirs()
    return {
        "root": str(ROOT),
        "troncs_locations": [str(TRONCS)],
        "default_troncs": str(TRONCS),
        "encoded_dir": str(ENCODED),
        "max_file_mb": 500,
        "throttle_pct": 55,
        "port": 8765,
        "aggressive_unlocked": False,
        "high_fidelity_unlocked": False,
        "archive_experimental": False,
        "archive_send_codebook_to_study": False,
        "archive_solid_deep": False,
        "archive_solid_cas": False,
        "archive_cas_mode": "motif",
        "archive_cas_chunk_min_kb": 4.0,
        "archive_cas_chunk_avg_kb": 16.0,
        "archive_cas_chunk_max_kb": 64.0,
        "archive_dict_corpus_pct": 15.0,
        "archive_dict_corpus_pct_max": 50.0,
        "archive_dict_max_mb": 128.0,
        "archive_dict_min_kb": 4.0,
        "archive_dict_unleashed": True,
        "archive_dict_train_cover": True,
        "archive_dict_cover_d": 8,
        "archive_dict_cover_k": 0,
        "archive_dict_cover_steps": 40,
        "archive_dict_cover_split": 80,
        "archive_dict_motif_tiers": [
            [32, 2],
            [30, 2],
            [28, 2],
            [26, 2],
            [24, 2],
            [22, 2],
            [20, 2],
            [18, 2],
            [16, 2],
            [14, 2],
            [12, 2],
            [10, 3],
            [8, 3],
            [6, 4],
            [4, 5],
        ],
        "archive_motif_ref_cost_bytes": 3,
        "archive_motif_stream_stride": 2,
        "archive_motif_stride_adaptive": True,
        "archive_motif_max_candidates_per_tier": 48,
        "archive_motif_max_candidates": 300,
        "archive_motif_max_greedy_pool": 120,
        "archive_cas_motif_optimize": True,
        "archive_motif_lab_stream": "pnxf",
        "archive_dict_motif_prune_subsumed": True,
        "archive_dict_small_corpus_mb": 32.0,
        "archive_dict_small_corpus_pct_max": 10.0,
        "archive_dict_max_payload_ratio": 0.20,
        "archive_dict_min_segment_occurrences": 2,
        "parallel_workers": 0,
        "queue_page_size": 100,
        "encode_output_layout": "tiered",
        "vlm_auto_start": True,
        "vlm_port": 1234,
        "vlm_model": "google/gemma-4-e2b",
        "vlm_n_gpu_layers": 99,
        "vlm_startup_timeout": 180,
        "trace_c_auto_extract": True,
        "trace_c_require_text": False,
        "trace_c_refresh_text_if_vlm": True,
        "decode_book_format": "epub",
        "decode_trace_b_format": "both",
        "decode_trace_e_cover_full": False,
        "decode_admin_format": "pdf",
    }


def load_config() -> dict[str, Any]:
    ensure_runtime_dirs()
    if USER_CONFIG.exists():
        with open(USER_CONFIG, encoding="utf-8") as f:
            data = json.load(f)
        base = default_config()
        base.update(data)
        return base
    return default_config()


def save_config(cfg: dict[str, Any]) -> None:
    USER_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with open(USER_CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


def get_troncs_dir() -> Path:
    cfg = load_config()
    p = Path(cfg.get("default_troncs", str(TRONCS)))
    p.mkdir(parents=True, exist_ok=True)
    return p
