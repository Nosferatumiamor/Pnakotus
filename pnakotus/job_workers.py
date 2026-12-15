"""Nombre de workers parallèles pour encode/decode."""

from __future__ import annotations

import os


def cuda_available() -> bool:
    try:
        import torch

        return bool(torch.cuda.is_available())
    except ImportError:
        return False


def default_worker_count() -> int:
    """Auto : 2 workers GPU (CUDA), sinon 2–4 selon CPU."""
    if cuda_available():
        return 2
    cpus = os.cpu_count() or 2
    return max(2, min(4, cpus // 2))


def resolve_worker_count(requested: int | None = None) -> int:
    """0 ou None = auto."""
    if requested is None:
        from pnakotus.config import load_config

        requested = int(load_config().get("parallel_workers", 0))
    if requested <= 0:
        return default_worker_count()
    return max(1, min(8, int(requested)))
