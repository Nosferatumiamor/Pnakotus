"""État du préchargement backend (TRACE-I / TRACE-C) — gate encode par codec."""

from __future__ import annotations

from pnakotus.i18n import tr

import threading
from enum import Enum

_lock = threading.Lock()

PHASE_TRACE_I = "TRACE-I"
PHASE_TRACE_C = "TRACE-C"
PHASE_VLM = "VLM"


class BackendPhase(str, Enum):
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"
    SKIPPED = "skipped"


_PHASE_LABELS = {
    PHASE_TRACE_I: "MS-ILLM (TRACE-I)",
    PHASE_TRACE_C: "SAM2 (TRACE-C)",
    PHASE_VLM: "VLM llama-server",
}

# Phases requises avant lancement encode/decode par codec.
CODEC_BACKEND_PHASES: dict[str, tuple[str, ...]] = {
    "TRACE-I": (PHASE_TRACE_I,),
    "TRACE-C": (PHASE_TRACE_I, PHASE_TRACE_C),
}

_phases: dict[str, BackendPhase] = {
    PHASE_TRACE_I: BackendPhase.PENDING,
    PHASE_TRACE_C: BackendPhase.PENDING,
    PHASE_VLM: BackendPhase.PENDING,
}
_warmup_finished = False


def reset_warmup_phases() -> None:
    global _warmup_finished
    with _lock:
        _warmup_finished = False
        for key in _phases:
            _phases[key] = BackendPhase.PENDING


def set_warmup_finished(done: bool = True) -> None:
    global _warmup_finished
    with _lock:
        _warmup_finished = done


def is_warmup_finished() -> bool:
    with _lock:
        return _warmup_finished


def warmup_wait_message() -> str:
    with _lock:
        pending = [name for name, phase in _phases.items() if phase == BackendPhase.PENDING]
    if not pending:
        return tr("Préchargement backend en cours…")
    labels = ", ".join(_PHASE_LABELS.get(p, p) for p in pending)
    return tr("Préchargement backend en cours ({0})").format(labels)


def set_backend_phase(name: str, phase: BackendPhase) -> None:
    with _lock:
        _phases[name] = phase


def get_backend_phase(name: str) -> BackendPhase:
    with _lock:
        return _phases.get(name, BackendPhase.SKIPPED)


def backend_pending_phases(codec: str) -> list[str]:
    required = CODEC_BACKEND_PHASES.get(codec, ())
    pending: list[str] = []
    with _lock:
        for phase_name in required:
            if _phases.get(phase_name) == BackendPhase.PENDING:
                pending.append(phase_name)
    return pending


def is_codec_backend_ready(codec: str) -> bool:
    return not backend_pending_phases(codec)


def backend_wait_message(codec: str) -> str | None:
    pending = backend_pending_phases(codec)
    if not pending:
        return None
    labels = ", ".join(_PHASE_LABELS.get(p, p) for p in pending)
    return tr("{0} : préchargement en cours ({1})").format(codec, labels)


def snapshot() -> dict[str, str]:
    with _lock:
        return {k: v.value for k, v in _phases.items()}
