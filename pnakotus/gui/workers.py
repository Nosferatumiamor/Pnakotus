"""Tâches encode/decode en arrière-plan (QThread)."""

from __future__ import annotations

from pnakotus.i18n import tr

import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from pnakotus.backend_readiness import (
    PHASE_TRACE_C,
    PHASE_TRACE_I,
    PHASE_VLM,
    BackendPhase,
    reset_warmup_phases,
    set_backend_phase,
    set_warmup_finished,
)
from pnakotus.deps import missing_python_modules
from pnakotus.paths import codec_script, python_exe
from pnakotus.pnak_proxy_preview import PREVIEW_PROXY_SCALE
from pnakotus.queue import MODE_ARCHIVE, MODE_DECODE, MODE_ENCODE
from pnakotus.runner import CREATE_NO_WINDOW, process_archive, process_files, process_unarchive


def _warmup_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


def _preview_subprocess_env() -> dict[str, str]:
    """Environnement du sous-processus preview (GPU autorisé après warmup)."""
    env = _warmup_env()
    env.setdefault("OMP_NUM_THREADS", "4")
    env.setdefault("MKL_NUM_THREADS", "4")
    env.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
    return env


def _subprocess_exit_message(code: int | None) -> str:
    if code is None:
        return tr("sous-processus interrompu")
    # Windows STATUS_ACCESS_VIOLATION (0xC0000005)
    if code in (3221225477, -1073741819):
        return (
            tr("crash du décodeur (conflit mémoire/GPU — attendez « Backend prêt » puis réessayez)")
        )
    if code < 0:
        return tr('sous-processus terminé (code {0})').format(code)
    return tr('sous-processus terminé (code {0})').format(code)


def _stream_subprocess(cmd: list[str], log, *, timeout: int = 600) -> int:
    proc = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_warmup_env(),
            creationflags=CREATE_NO_WINDOW,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            s = line.rstrip()
            if s:
                log("info", s)
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        if proc:
            proc.kill()
        log("warn", tr('Préchargement expiré ({0}s) : {1}').format(timeout, ' '.join(cmd[-2:])))
        return 1
    except OSError as exc:
        log("warn", tr('Préchargement impossible : {0}').format(exc))
        return 1


class JobWorker(QThread):
    log = Signal(str, str)
    finished_job = Signal(dict)
    tick = Signal()

    def __init__(
        self,
        file_ids: list[int],
        job_mode: str,
        queue_mode: str,
        *,
        batch_kind: str = "lot",
        archive_op: str = "pack",
    ) -> None:
        super().__init__()
        self.file_ids = file_ids
        self.job_mode = job_mode
        self.queue_mode = queue_mode
        self.batch_kind = batch_kind
        self.archive_op = archive_op

    def run(self) -> None:
        def _log(level: str, msg: str) -> None:
            self.log.emit(level, msg)

        try:
            if self.job_mode == MODE_ARCHIVE:
                if self.archive_op == "unzip":
                    result = process_unarchive(
                        self.file_ids,
                        queue_mode=self.queue_mode,
                        log=_log,
                        on_tick=lambda: self.tick.emit(),
                    )
                else:
                    result = process_archive(
                        self.file_ids,
                        queue_mode=self.queue_mode,
                        log=_log,
                        on_tick=lambda: self.tick.emit(),
                    )
            else:
                result = process_files(
                    self.file_ids,
                    job_mode=self.job_mode,
                    queue_mode=self.queue_mode,
                    log=_log,
                    on_tick=lambda: self.tick.emit(),
                    batch_kind=self.batch_kind,
                )
            self.finished_job.emit(result)
        except Exception as exc:
            self.log.emit("warn", tr('Erreur interne : {0}').format(exc))
            self.finished_job.emit({"ok": 0, "fail": 1, "error": str(exc)})


class BackendWarmupWorker(QThread):
    """Précharge TRACE-I + TRACE-C (SAM2) au lancement — logs visibles dans la console."""

    log = Signal(str, str)
    phase_changed = Signal(str, str)  # phase_name, BackendPhase value
    finished_warmup = Signal()

    def _set_phase(self, name: str, phase: BackendPhase) -> None:
        set_backend_phase(name, phase)
        self.phase_changed.emit(name, phase.value)

    def run(self) -> None:
        reset_warmup_phases()
        py = python_exe()

        def _log(level: str, msg: str) -> None:
            self.log.emit(level, msg)

        trace_i_missing = bool(missing_python_modules("TRACE-I"))
        trace_c_missing = bool(missing_python_modules("TRACE-C"))

        if trace_i_missing:
            self._set_phase(PHASE_TRACE_I, BackendPhase.SKIPPED)
        if trace_c_missing:
            self._set_phase(PHASE_TRACE_C, BackendPhase.SKIPPED)

        try:
            import torch

            if torch.cuda.is_available():
                name = torch.cuda.get_device_name(0)
                vram = round(torch.cuda.get_device_properties(0).total_memory / 1e9, 1)
                _log("ok", tr('PyTorch CUDA : {0} ({1} Go VRAM)').format(name, vram))
            else:
                _log(
                    "warn",
                    tr("PyTorch CUDA indisponible — TRACE-I / SAM2 / Surya sur CPU. "
                    "Lancez scripts\\install-torch-gpu.ps1 (NVIDIA requis)"),
                )
        except ImportError:
            pass

        from pnakotus.config import load_config

        if not load_config().get("preload_backends", False):
            # Pas de préchargement au démarrage : chaque job charge son modèle lui-même, et le VLM
            # (TRACE-C, bonus) n'est lancé que si un job TRACE-C en a besoin. Rien ne bloque l'encodage.
            for phase in (PHASE_TRACE_I, PHASE_TRACE_C, PHASE_VLM):
                self._set_phase(phase, BackendPhase.READY)
            _log("info", tr("Moteurs chargés à la demande (1er encodage de chaque type un peu plus lent)"))
            self.finished_warmup.emit()
            set_warmup_finished(True)
            return

        if not trace_i_missing:
            self._set_phase(PHASE_TRACE_I, BackendPhase.PENDING)
            _log("info", tr("Préchargement TRACE-I (MS-ILLM)…"))
            code = _stream_subprocess(
                [py, str(codec_script("trace_i", "trace_i.py")), "warmup"],
                _log,
                timeout=300,
            )
            if code == 0:
                _log("ok", tr("TRACE-I : modèles prêts"))
                self._set_phase(PHASE_TRACE_I, BackendPhase.READY)
            else:
                _log("warn", tr("Préchargement TRACE-I incomplet (1er job sera plus lent)"))
                self._set_phase(PHASE_TRACE_I, BackendPhase.FAILED)

        if not trace_c_missing:
            self._set_phase(PHASE_TRACE_C, BackendPhase.PENDING)
            _log("info", tr("Préchargement TRACE-C (SAM2)…"))
            code = _stream_subprocess(
                [py, str(codec_script("trace_c", "trace_c.py")), "warmup"],
                _log,
                timeout=600,
            )
            if code == 0:
                _log("ok", tr("TRACE-C : SAM2 prêt"))
                self._set_phase(PHASE_TRACE_C, BackendPhase.READY)
            else:
                _log("warn", tr("Préchargement TRACE-C incomplet"))
                self._set_phase(PHASE_TRACE_C, BackendPhase.FAILED)

        self._set_phase(PHASE_VLM, BackendPhase.PENDING)
        _log("info", tr("Préchargement VLM (llama-server + Gemma 4 E2B)…"))
        try:
            from pnakotus.config import load_config
            from pnakotus.vlm_service import ensure_vlm, vlm_installed, vlm_status

            cfg = load_config()
            if vlm_installed() and ensure_vlm(cfg, log=_log):
                st = vlm_status()
                _log("ok", tr('VLM prêt — {0}').format(st.get('base_url', 'http://127.0.0.1:1234/v1')))
                self._set_phase(PHASE_VLM, BackendPhase.READY)
            else:
                _log("warn", tr("VLM indisponible (scripts\\setup_vlm.ps1)"))
                self._set_phase(PHASE_VLM, BackendPhase.SKIPPED)
        except Exception as exc:
            _log("warn", tr('VLM indisponible : {0}').format(exc))
            self._set_phase(PHASE_VLM, BackendPhase.FAILED)

        self.finished_warmup.emit()
        set_warmup_finished(True)


# Compat ancien nom
TraceIWarmupWorker = BackendWarmupWorker


def _entry_is_trace_i(entry: dict) -> bool:
    codec = str(entry.get("codec") or "")
    staged = str(entry.get("staged_name") or entry.get("source_name") or "")
    return codec == "TRACE-I" or staged.lower().endswith(".pnak")


class ArchiveManifestWorker(QThread):
    """Lit le manifeste d'une archive (rapide, sans corpus) hors thread UI."""

    loaded = Signal(list)
    failed = Signal(str)
    log = Signal(str, str)

    def __init__(self, archive_path: Path, parent=None) -> None:
        super().__init__(parent)
        self.archive_path = Path(archive_path)

    def run(self) -> None:
        def _log(level: str, msg: str) -> None:
            self.log.emit(level, msg)

        try:
            from pnakotus.archive_extract import list_archive_entries

            entries = list_archive_entries(self.archive_path, log=_log)
            self.loaded.emit(entries)
        except (OSError, RuntimeError) as exc:
            self.failed.emit(str(exc))


class ArchiveProxyPreviewWorker(QThread):
    """Décode les proxies TRACE-I d'une archive (sans upscale)."""

    thumb_ready = Signal(int, object)
    thumb_failed = Signal(int, str)
    progress = Signal(int, int, str)
    started = Signal(int)
    log = Signal(str, str)
    finished_all = Signal()
    failed = Signal(str)

    def __init__(
        self,
        archive_path: Path,
        entries: list[dict],
        parent=None,
        *,
        only_rows: set[int] | None = None,
        is_paused: Callable[[], bool] | None = None,
        preview_scale: float = PREVIEW_PROXY_SCALE,
    ) -> None:
        super().__init__(parent)
        self.archive_path = Path(archive_path)
        self.entries = list(entries)
        self.only_rows = only_rows
        self._is_paused = is_paused or (lambda: False)
        self.preview_scale = preview_scale
        self._subprocess_proc: subprocess.Popen | None = None

    def kill_subprocess(self) -> None:
        proc = self._subprocess_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def _interrupted(self) -> bool:
        return self.isInterruptionRequested()

    def _wait_while_paused(self) -> bool:
        """True si interruption demandée."""
        while self._is_paused():
            if self.isInterruptionRequested():
                return True
            time.sleep(0.15)
        return self.isInterruptionRequested()

    def run(self) -> None:
        import json
        import queue as queue_mod
        import shutil
        import threading

        from pnakotus.archive_extract import corpus_index, ensure_archive_cache
        from pnakotus.backend_readiness import is_warmup_finished, warmup_wait_message
        from pnakotus.paths import WORK, python_exe

        def _log(level: str, msg: str) -> None:
            self.log.emit(level, msg)

        def _emit_ready_row(row: int, staged: str, out_dir: Path, done: int, total: int) -> int:
            png_path = out_dir / f"{row}.png"
            if not png_path.is_file():
                self.thumb_failed.emit(row, staged)
                return done
            payload = png_path.read_bytes()
            if not payload:
                self.thumb_failed.emit(row, staged)
                return done
            self.thumb_ready.emit(row, payload)
            done += 1
            short = staged if len(staged) <= 48 else f"…{staged[-44:]}"
            _log("ok", tr('Proxy {0}/{1} — miniature prête ({2})').format(done, total, short))
            self.progress.emit(done, total, staged)
            return done

        _log("info", tr("Preview — préparation (sans PyTorch dans le GUI)…"))
        if self._interrupted():
            return
        try:
            cache = ensure_archive_cache(self.archive_path, log=_log)
            if self._interrupted():
                return
            _log("info", tr("Preview — indexation corpus PNXF…"))
            notices = corpus_index(cache, log=_log)
            _log("info", tr('Preview — {0} notice(s) dans le corpus').format(len(notices)))
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            if not self._interrupted():
                self.failed.emit(str(exc))
            return
        except Exception as exc:
            if not self._interrupted():
                self.failed.emit(f"Preview interrompu : {exc}")
            return

        if self._interrupted():
            return

        targets: list[tuple[int, dict, str]] = []
        for i, entry in enumerate(self.entries):
            if self.only_rows is not None and i not in self.only_rows:
                continue
            if not _entry_is_trace_i(entry):
                continue
            staged = str(entry.get("staged_name") or entry.get("source_name") or "")
            if staged and staged in notices:
                targets.append((i, entry, staged))

        total = len(targets)
        self.started.emit(total)
        if total <= 0:
            _log("warn", tr("Preview — aucune notice TRACE-I trouvée dans le corpus PNXF"))
            self.finished_all.emit()
            return

        work = WORK / "preview_jobs" / f"batch_{int(time.time() * 1000)}"
        out_dir = work / "out"
        out_dir.mkdir(parents=True, exist_ok=True)

        manifest_jobs: list[dict] = []
        staged_by_row: dict[int, str] = {}
        for row_i, _entry, staged in targets:
            if staged not in notices:
                continue
            manifest_jobs.append({"row": row_i, "name": staged})
            staged_by_row[row_i] = staged

        if not manifest_jobs:
            self.finished_all.emit()
            shutil.rmtree(work, ignore_errors=True)
            return

        while not is_warmup_finished():
            if self._interrupted():
                shutil.rmtree(work, ignore_errors=True)
                return
            _log("info", warmup_wait_message())
            time.sleep(0.35)

        total = len(manifest_jobs)
        manifest = {
            "scale": self.preview_scale,
            "cache_dir": str(cache),
            "jobs": manifest_jobs,
            "out_dir": str(out_dir),
        }
        manifest_path = work / "manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        pause_flag = work / ".pause"
        pause_flag.unlink(missing_ok=True)

        def _sync_pause_flag() -> None:
            if self._is_paused():
                pause_flag.touch()
            elif pause_flag.exists():
                pause_flag.unlink(missing_ok=True)

        _log(
            "info",
            tr('Preview — {0} proxy(s) via sous-processus (×{1:.0%})').format(total, self.preview_scale),
        )
        self.progress.emit(0, total, "(sous-processus)")

        py = python_exe()
        cmd = [py, "-m", "pnakotus.pnak_proxy_preview_cli", str(manifest_path)]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_preview_subprocess_env(),
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            if not self._interrupted():
                self.failed.emit(str(exc))
            shutil.rmtree(work, ignore_errors=True)
            return

        self._subprocess_proc = proc
        ready_q: queue_mod.Queue[int] = queue_mod.Queue()
        done = 0
        emitted_rows: set[int] = set()

        def _stderr_reader() -> None:
            assert proc.stderr is not None
            for raw in proc.stderr:
                if self._interrupted():
                    break
                line = raw.decode("utf-8", errors="replace").rstrip()
                if not line:
                    continue
                if line.startswith("PROGRESS\t"):
                    parts = line.split("\t", 3)
                    if len(parts) >= 4:
                        try:
                            cur, tot, name = int(parts[1]), int(parts[2]), parts[3]
                            self.progress.emit(cur, tot, name)
                        except ValueError:
                            pass
                    continue
                if line.startswith("[") and "] " in line:
                    bracket, msg = line.split("] ", 1)
                    level = bracket.lstrip("[").lower()
                    if level not in ("info", "warn", "ok", "err"):
                        level = "info"
                    _log(level, msg)
                else:
                    _log("info", line)

        def _stdout_reader() -> None:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace").strip()
                if line.startswith("ROW\t"):
                    try:
                        ready_q.put(int(line.split("\t", 1)[1]))
                    except (ValueError, IndexError):
                        pass

        t_err = threading.Thread(target=_stderr_reader, daemon=True)
        t_out = threading.Thread(target=_stdout_reader, daemon=True)
        t_err.start()
        t_out.start()

        try:
            while proc.poll() is None:
                if self._interrupted():
                    proc.kill()
                    break
                _sync_pause_flag()
                try:
                    row = ready_q.get(timeout=0.15)
                except queue_mod.Empty:
                    continue
                if row in emitted_rows:
                    continue
                emitted_rows.add(row)
                done = _emit_ready_row(
                    row, staged_by_row.get(row, ""), out_dir, done, total,
                )

            while True:
                try:
                    row = ready_q.get_nowait()
                except queue_mod.Empty:
                    break
                if row in emitted_rows:
                    continue
                emitted_rows.add(row)
                done = _emit_ready_row(
                    row, staged_by_row.get(row, ""), out_dir, done, total,
                )

            proc.wait(timeout=30)
        finally:
            self._subprocess_proc = None
            pause_flag.unlink(missing_ok=True)
            t_err.join(timeout=2)
            t_out.join(timeout=2)

        if self._interrupted():
            shutil.rmtree(work, ignore_errors=True)
            return

        result_path = out_dir / "result.json"
        if result_path.is_file():
            try:
                results = json.loads(result_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                results = {}
            for row in results.get("fail", []):
                row_i = int(row)
                if row_i not in emitted_rows:
                    self.thumb_failed.emit(row_i, staged_by_row.get(row_i, ""))
            for row in results.get("ok", []):
                row_i = int(row)
                if row_i in emitted_rows:
                    continue
                emitted_rows.add(row_i)
                done = _emit_ready_row(
                    row_i, staged_by_row.get(row_i, ""), out_dir, done, total,
                )
        elif proc.returncode not in (0, None) and done == 0:
            self.failed.emit(_subprocess_exit_message(proc.returncode))
            shutil.rmtree(work, ignore_errors=True)
            return

        shutil.rmtree(work, ignore_errors=True)
        if not self._interrupted():
            _log("ok", tr('Preview terminé — {0}/{1} miniature(s)').format(done, total))
            self.finished_all.emit()


class QueuePnakPreviewWorker(QThread):
    """Décode les proxies TRACE-I de notices .pnak en file decode (hors GUI)."""

    thumb_ready = Signal(int, object)
    thumb_failed = Signal(int, str)
    progress = Signal(int, int, str)
    started = Signal(int)
    log = Signal(str, str)
    finished_all = Signal()
    failed = Signal(str)

    def __init__(
        self,
        targets: list[tuple[int, Path]],
        parent=None,
        *,
        only_ids: set[int] | None = None,
        is_paused: Callable[[], bool] | None = None,
        preview_scale: float = PREVIEW_PROXY_SCALE,
    ) -> None:
        super().__init__(parent)
        self.targets = list(targets)
        self.only_ids = only_ids
        self._is_paused = is_paused or (lambda: False)
        self.preview_scale = preview_scale
        self._subprocess_proc: subprocess.Popen | None = None

    def kill_subprocess(self) -> None:
        proc = self._subprocess_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def _interrupted(self) -> bool:
        return self.isInterruptionRequested()

    def run(self) -> None:
        import json
        import queue as queue_mod
        import shutil
        import threading

        from pnakotus.backend_readiness import is_warmup_finished, warmup_wait_message
        from pnakotus.paths import WORK, python_exe

        def _log(level: str, msg: str) -> None:
            self.log.emit(level, msg)

        def _emit_ready_row(fid: int, label: str, out_dir: Path, done: int, total: int) -> int:
            png_path = out_dir / f"{fid}.png"
            if not png_path.is_file():
                self.thumb_failed.emit(fid, label)
                return done
            payload = png_path.read_bytes()
            if not payload:
                self.thumb_failed.emit(fid, label)
                return done
            self.thumb_ready.emit(fid, payload)
            done += 1
            short = label if len(label) <= 48 else f"…{label[-44:]}"
            _log("ok", tr('Preview {0}/{1} — miniature prête ({2})').format(done, total, short))
            self.progress.emit(done, total, label)
            return done

        jobs: list[dict] = []
        label_by_id: dict[int, str] = {}
        for fid, path in self.targets:
            if self.only_ids is not None and fid not in self.only_ids:
                continue
            if not path.is_file():
                continue
            jobs.append({"row": fid, "pnak": str(path.resolve())})
            label_by_id[fid] = path.name

        total = len(jobs)
        self.started.emit(total)
        if total <= 0:
            _log("warn", tr("Preview — aucune notice TRACE-I à décoder"))
            self.finished_all.emit()
            return

        while not is_warmup_finished():
            if self._interrupted():
                return
            _log("info", warmup_wait_message())
            time.sleep(0.35)

        work = WORK / "preview_jobs" / f"decode_{int(time.time() * 1000)}"
        out_dir = work / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "scale": self.preview_scale,
            "jobs": jobs,
            "out_dir": str(out_dir),
        }
        manifest_path = work / "manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        pause_flag = work / ".pause"
        pause_flag.unlink(missing_ok=True)

        def _sync_pause_flag() -> None:
            if self._is_paused():
                pause_flag.touch()
            elif pause_flag.exists():
                pause_flag.unlink(missing_ok=True)

        _log("info", tr('Preview — {0} notice(s) via sous-processus (×{1:.0%})').format(total, self.preview_scale))
        self.progress.emit(0, total, "(sous-processus)")

        py = python_exe()
        cmd = [py, "-m", "pnakotus.pnak_proxy_preview_cli", str(manifest_path)]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_preview_subprocess_env(),
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            if not self._interrupted():
                self.failed.emit(str(exc))
            shutil.rmtree(work, ignore_errors=True)
            return

        self._subprocess_proc = proc
        ready_q: queue_mod.Queue[int] = queue_mod.Queue()
        done = 0
        emitted: set[int] = set()

        def _stderr_reader() -> None:
            assert proc.stderr is not None
            for raw in proc.stderr:
                if self._interrupted():
                    break
                line = raw.decode("utf-8", errors="replace").rstrip()
                if not line:
                    continue
                if line.startswith("PROGRESS\t"):
                    parts = line.split("\t", 3)
                    if len(parts) >= 4:
                        try:
                            cur, tot, name = int(parts[1]), int(parts[2]), parts[3]
                            self.progress.emit(cur, tot, name)
                        except ValueError:
                            pass
                    continue
                if line.startswith("[") and "] " in line:
                    bracket, msg = line.split("] ", 1)
                    level = bracket.lstrip("[").lower()
                    if level not in ("info", "warn", "ok", "err"):
                        level = "info"
                    _log(level, msg)
                else:
                    _log("info", line)

        def _stdout_reader() -> None:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace").strip()
                if line.startswith("ROW\t"):
                    try:
                        ready_q.put(int(line.split("\t", 1)[1]))
                    except (ValueError, IndexError):
                        pass

        t_err = threading.Thread(target=_stderr_reader, daemon=True)
        t_out = threading.Thread(target=_stdout_reader, daemon=True)
        t_err.start()
        t_out.start()

        try:
            while proc.poll() is None:
                if self._interrupted():
                    proc.kill()
                    break
                _sync_pause_flag()
                try:
                    fid = ready_q.get(timeout=0.15)
                except queue_mod.Empty:
                    continue
                if fid in emitted:
                    continue
                emitted.add(fid)
                done = _emit_ready_row(fid, label_by_id.get(fid, "?"), out_dir, done, total)

            while True:
                try:
                    fid = ready_q.get_nowait()
                except queue_mod.Empty:
                    break
                if fid in emitted:
                    continue
                emitted.add(fid)
                done = _emit_ready_row(fid, label_by_id.get(fid, "?"), out_dir, done, total)

            proc.wait(timeout=30)
        finally:
            self._subprocess_proc = None
            pause_flag.unlink(missing_ok=True)
            t_err.join(timeout=2)
            t_out.join(timeout=2)

        if self._interrupted():
            shutil.rmtree(work, ignore_errors=True)
            return

        result_path = out_dir / "result.json"
        if result_path.is_file():
            try:
                results = json.loads(result_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                results = {}
            for fid in results.get("fail", []):
                fid_i = int(fid)
                if fid_i not in emitted:
                    self.thumb_failed.emit(fid_i, label_by_id.get(fid_i, ""))
            for fid in results.get("ok", []):
                fid_i = int(fid)
                if fid_i in emitted:
                    continue
                emitted.add(fid_i)
                done = _emit_ready_row(fid_i, label_by_id.get(fid_i, "?"), out_dir, done, total)
        elif proc.returncode not in (0, None) and done == 0:
            self.failed.emit(_subprocess_exit_message(proc.returncode))
            shutil.rmtree(work, ignore_errors=True)
            return

        shutil.rmtree(work, ignore_errors=True)
        if not self._interrupted():
            self.finished_all.emit()
            _log("ok", tr('Preview terminé — {0}/{1} miniature(s)').format(done, total))


class QueueStartupWorker(QThread):
    """Prépare les files et réconcilie les notices encodées — hors thread UI."""

    finished_reconcile = Signal(int)

    def run(self) -> None:
        from pnakotus.queue import (
            MODE_ARCHIVE,
            MODE_DECODE,
            MODE_ENCODE,
            prepare_job_start,
            reconcile_encode_outputs,
        )

        n = 0
        try:
            prepare_job_start(MODE_ENCODE)
            prepare_job_start(MODE_DECODE)
            prepare_job_start(MODE_ARCHIVE)
            n = reconcile_encode_outputs(MODE_ENCODE)
        except Exception:
            n = 0
        self.finished_reconcile.emit(n)
