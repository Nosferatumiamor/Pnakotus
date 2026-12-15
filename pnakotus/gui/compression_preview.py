"""Aperçu de compression avant encodage : on voit (ou on écoute) le rendu, puis on choisit le niveau.

- Image (TRACE-I) : les trois niveaux sont réellement encodés puis décodés ; poids exact de chaque notice.
- Son (TRACE-A)   : un extrait de 12 s passe aux trois débits ; écoute de chacun.
- Vidéo (TRACE-V) : un extrait de 6 s passe par l'aller-retour complet (proxy AV1, FlashVSR, RIFE, son).
                    La vidéo n'a qu'un rendu ; le niveau choisi règle le débit du son.

Les résultats sont gardés en cache (OUTPUTS/work/apercu) : rouvrir l'aperçu du même fichier est immédiat.
"""

from __future__ import annotations

from pnakotus.i18n import tr

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QThread, Qt, QUrl, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from pnakotus.codec_quality import audio_bandwidth
from pnakotus.paths import WORK, codec_script, python_exe, tool_exe

CACHE = WORK / "apercu"
NIVEAUX = [            # son et vidéo
    ("aggressive", "Small"),
    ("standard", "Standard"),
    ("high_fidelity", "HD"),
]
NIVEAUX_IMAGE = [("low", "Low")] + NIVEAUX
EXTRAIT_SON_S = 12
EXTRAIT_VIDEO_S = 6
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_image_cache: dict[str, list[dict]] = {}


def supports_preview(codec: str | None) -> bool:
    return codec in ("TRACE-I", "TRACE-A", "TRACE-V")


def _cle(path: Path, extra: str = "") -> str:
    st = path.stat()
    return hashlib.sha1(f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}|{extra}".encode()).hexdigest()[:16]


def _ko(n: int) -> str:
    return f"{n / 1024:.1f} Ko" if n < 1024 * 1024 else f"{n / 1024 / 1024:.2f} Mo"


def _duree(path: Path) -> float:
    out = subprocess.run(
        [str(tool_exe("ffprobe")), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, creationflags=_NO_WINDOW,
    ).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return 0.0


def _run(cmd: list[str]) -> None:
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=_NO_WINDOW, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if p.returncode != 0:
        tail = (p.stderr or p.stdout or "").strip().splitlines()[-3:]
        raise RuntimeError(" / ".join(tail) or f"échec : {Path(cmd[1]).name}")


def _extrait(src: Path, dst: Path, secondes: float, *, video: bool) -> float:
    """Coupe un extrait représentatif (au tiers du fichier). Retourne la durée totale de la source."""
    total = _duree(src)
    debut = max(0.0, min(total / 3, total - secondes)) if total > secondes else 0.0
    cmd = [str(tool_exe("ffmpeg")), "-v", "error", "-y", "-ss", f"{debut:.2f}", "-i", str(src),
           "-t", str(secondes)]
    cmd += ["-c:v", "libx264", "-crf", "12", "-preset", "veryfast", "-c:a", "pcm_s16le"] if video else ["-vn"]
    _run(cmd + [str(dst)])
    return total


# ── travail en arrière-plan ───────────────────────────────────
class ImagePreviewWorker(QThread):
    progress = Signal(str)
    done = Signal(list)
    failed = Signal(str)

    def __init__(self, path: Path, parent=None):
        super().__init__(parent)
        self.path = path

    def run(self) -> None:
        try:
            cle = _cle(self.path)
            if cle not in _image_cache:
                from pnakotus.pnak_proxy_preview import load_trace_i_runtime

                self.progress.emit(tr("Chargement de MS-ILLM…"))
                ti = load_trace_i_runtime()
                self.progress.emit(tr("Encodage et décodage des quatre niveaux…"))
                _image_cache[cle] = ti.apercu(self.path)
            self.done.emit(_image_cache[cle])
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class MediaPreviewWorker(QThread):
    """Son : trois débits sur un extrait. Vidéo : aller-retour complet d'un extrait."""

    progress = Signal(str)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, path: Path, codec: str, profile: str, parent=None):
        super().__init__(parent)
        self.path, self.codec, self.profile = path, codec, profile

    def run(self) -> None:
        try:
            self.done.emit(self._son() if self.codec == "TRACE-A" else self._video())
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}")

    def _son(self) -> dict:
        d = CACHE / _cle(self.path, "son")
        res = d / "resultat.json"
        if res.is_file():
            return json.loads(res.read_text(encoding="utf-8"))
        d.mkdir(parents=True, exist_ok=True)
        self.progress.emit(tr("Découpe de l'extrait…"))
        src = d / "original.wav"
        total = _extrait(self.path, src, EXTRAIT_SON_S, video=False)
        dur = _duree(src) or EXTRAIT_SON_S
        script = str(codec_script("trace_a", "trace_a.py"))
        out = {"original": str(src), "total_s": total, "niveaux": []}
        for prof, nom in NIVEAUX:
            bw = audio_bandwidth(prof)
            self.progress.emit(f"{nom} ({bw:g} kbps)…")
            notice, wav = d / f"{prof}.ecdc", d / f"{prof}.wav"
            _run([python_exe(), script, "encode", str(src), str(notice), "--bandwidth", str(bw)])
            _run([python_exe(), script, "restore", str(notice), str(wav)])
            par_s = notice.stat().st_size / dur
            out["niveaux"].append({"profile": prof, "kbps": bw, "wav": str(wav),
                                   "bytes_total": int(par_s * total)})
        res.write_text(json.dumps(out), encoding="utf-8")
        return out

    def _video(self) -> dict:
        d = CACHE / _cle(self.path, f"video-{audio_bandwidth(self.profile)}")
        res = d / "resultat.json"
        if res.is_file():
            return json.loads(res.read_text(encoding="utf-8"))
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        self.progress.emit(tr("Découpe de l'extrait…"))
        src = d / "extrait.mp4"
        total = _extrait(self.path, src, EXTRAIT_VIDEO_S, video=True)
        script = str(codec_script("trace_v", "trace_v.py"))
        self.progress.emit(tr("Encodage (proxy AV1 + son)…"))
        _run([python_exe(), script, "encode", str(src), "--out", str(d), "--notice-stem", "extrait",
              "--audio-bw", str(audio_bandwidth(self.profile))])
        notice = d / "extrait.vpnak"
        self.progress.emit(tr("Restauration (FlashVSR + RIFE) : environ 2 minutes, plus la première fois…"))
        _run([python_exe(), script, "restore", str(notice), "--out", str(d)])
        rendu = next(d.glob("*_restored.mp4"))
        dur = _duree(src) or EXTRAIT_VIDEO_S
        out = {"original": str(src), "rendu": str(rendu), "total_s": total,
               "bytes_total": int(notice.stat().st_size / dur * total), "profile": self.profile}
        res.write_text(json.dumps(out), encoding="utf-8")
        return out


# ── fenêtre ──────────────────────────────────────────────────
def _qpix(pil_img, largeur: int) -> QPixmap:
    img = pil_img.convert("RGB")
    q = QImage(img.tobytes(), img.width, img.height, img.width * 3, QImage.Format_RGB888).copy()
    return QPixmap.fromImage(q).scaledToWidth(largeur, Qt.SmoothTransformation)


def _qimage(pil_img) -> QImage:
    img = pil_img.convert("RGB")
    return QImage(img.tobytes(), img.width, img.height, img.width * 3, QImage.Format_RGB888).copy()


class _ZoomDialog(QDialog):
    def __init__(self, titre: str, pil_img, parent=None):
        super().__init__(parent)
        self.setWindowTitle(titre)
        area = QScrollArea()
        lab = QLabel()
        img = pil_img.convert("RGB")
        q = QImage(img.tobytes(), img.width, img.height, img.width * 3, QImage.Format_RGB888).copy()
        lab.setPixmap(QPixmap.fromImage(q))
        area.setWidget(lab)
        lay = QVBoxLayout(self)
        lay.addWidget(area)
        self.resize(min(img.width + 40, 1600), min(img.height + 40, 1000))


class CompressionPreviewDialog(QDialog):
    """Montre le rendu de chaque niveau ; « Choisir » applique le profil au fichier."""

    def __init__(self, path: str | Path, codec: str, current_profile: str,
                 on_choose: Callable[[str], None], parent=None):
        super().__init__(parent)
        self.path, self.codec, self.on_choose = Path(path), codec, on_choose
        self.current = current_profile
        self.setWindowTitle(tr('Bracketing — {0}').format(self.path.name))
        # fenêtre normale : agrandir / réduire à côté de ✕
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowMinMaxButtonsHint
                            | Qt.WindowType.WindowCloseButtonHint)
        self.setMinimumSize(1100, 640)
        self._lay = QVBoxLayout(self)
        self._status = QLabel(tr("Loading — préparation…"))
        self._status.setObjectName("muted")
        self._lay.addWidget(self._status)
        # barre animée tant que les niveaux se calculent
        self._busy = QProgressBar()
        self._busy.setRange(0, 0)
        self._busy.setTextVisible(False)
        self._busy.setFixedHeight(8)
        self._lay.addWidget(self._busy)
        self._body = QWidget()
        self._lay.addWidget(self._body, 1)
        self._player = None

        if codec == "TRACE-I":
            self._worker = ImagePreviewWorker(self.path, self)
            self._worker.done.connect(self._show_image)
        else:
            self._worker = MediaPreviewWorker(self.path, codec, current_profile, self)
            self._worker.done.connect(self._show_son if codec == "TRACE-A" else self._show_video)
        self._worker.progress.connect(lambda t: self._status.setText(tr('Loading — {0}').format(t)))
        self._worker.failed.connect(self._on_failed)
        self._t0 = time.perf_counter()
        self._worker.start()

    # -- commun
    def _choisir(self, prof: str) -> None:
        self.on_choose(prof)
        self.accept()

    def _bouton_choix(self, prof: str) -> QPushButton:
        b = QPushButton(tr("✓ Choisi") if prof == self.current else tr("Choisir"))
        b.setEnabled(prof != self.current)
        b.clicked.connect(lambda _=False, p=prof: self._choisir(p))
        return b

    def _fini(self, texte: str) -> None:
        self._busy.hide()
        self._status.setText(f"{texte}  ·  {time.perf_counter() - self._t0:.0f} s")

    def _on_failed(self, msg: str) -> None:
        self._busy.hide()
        self._status.setText(tr('Bracketing impossible : {0}').format(msg))

    # -- image
    def _show_image(self, res: list) -> None:
        from PIL import Image, ImageOps

        from pnakotus.gui.compare_view import MODE_COMPARE, MODE_PREVIEW, CompareView, load_image

        grid = QGridLayout(self._body)
        src_ko = _ko(self.path.stat().st_size)
        orig = load_image(self.path)
        if orig is None:
            orig = _qimage(ImageOps.exif_transpose(Image.open(self.path)))
        src_tag = f"SOURCE · {src_ko}"
        noms = dict(NIVEAUX_IMAGE)
        cases = [("Source", None, src_ko, None)]
        for r in res:
            cases.append((noms[r["profile"]], r["image"], _ko(r["bytes"]), r["profile"]))
        self._vues: list[CompareView] = []
        for col, (titre, img, poids, prof) in enumerate(cases):
            vue = CompareView(bar=False)   # mêmes gestes que l'aperçu : glisser, molette, clic = en grand
            vue.setMinimumHeight(380)
            vue.set_source(orig, src_tag)
            if img is not None:
                vue.set_preview(_qimage(img), f"{titre.upper()} · {poids}")
                vue.set_mode(MODE_PREVIEW)
            vue.expand_requested.connect(lambda v=vue: self._agrandir(v))
            vue.view_changed.connect(lambda z, c, v=vue: self._synchro(v, z, c))
            self._vues.append(vue)
            grid.addWidget(vue, 0, col)       # nom et poids sont déjà sur l'image
            if prof:
                # sous l'image : le rideau (contre la source) et « Choisir »
                row = QHBoxLayout()
                row.setSpacing(6)
                slider = QPushButton(tr("⇆  Slider"))
                slider.setCheckable(True)
                slider.setStyleSheet(
                    "QPushButton { background: #534AB7; color: white; border: 1px solid #6f66d6; }"
                    "QPushButton:hover { background: #6259c9; }"
                    "QPushButton:checked { background: #7b72e8; border-color: #b9b2ff; }")
                slider.setToolTip(tr("Rideau : source à gauche, ce niveau à droite — glisser la ligne"))
                slider.toggled.connect(lambda on, v=vue: v.set_mode(MODE_COMPARE if on else MODE_PREVIEW))
                row.addWidget(slider, stretch=1)
                row.addWidget(self._bouton_choix(prof), stretch=1)
                grid.addLayout(row, 1, col)
        grid.setRowStretch(0, 1)
        for c in range(len(cases)):          # colonnes égales : la source ne doit pas être écrasée
            grid.setColumnStretch(c, 1)
        self._busy.hide()
        self._status.hide()

    def _synchro(self, origine, zoom: float, centre) -> None:
        for v in self._vues:
            if v is not origine:
                v.set_view(zoom, centre)

    def _agrandir(self, vue) -> None:
        from pnakotus.gui.compare_view import open_overlay

        self._overlay = open_overlay(vue, self)

    # -- son
    def _jouer(self, wav: str) -> None:
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

        if self._player is None:
            self._player, self._sortie = QMediaPlayer(self), QAudioOutput(self)
            self._player.setAudioOutput(self._sortie)
        self._player.stop()
        self._player.setSource(QUrl.fromLocalFile(wav))
        self._player.play()

    def _show_son(self, res: dict) -> None:
        grid = QGridLayout(self._body)
        lignes = [(tr("Original (extrait)"), res["original"], "", None)]
        noms = dict(NIVEAUX)
        for n in res["niveaux"]:
            lignes.append((f"{noms[n['profile']]} — {n['kbps']:g} kbps", n["wav"],
                           tr('≈ {0} pour le fichier entier').format(_ko(n['bytes_total'])), n["profile"]))
        for i, (titre, wav, poids, prof) in enumerate(lignes):
            grid.addWidget(QLabel(f"<b>{titre}</b>"), i, 0)
            grid.addWidget(QLabel(poids), i, 1)
            b = QPushButton(tr("▶ Écouter"))
            b.clicked.connect(lambda _=False, w=wav: self._jouer(w))
            grid.addWidget(b, i, 2)
            if prof:
                grid.addWidget(self._bouton_choix(prof), i, 3)
        stop = QPushButton(tr("■ Stop"))
        stop.clicked.connect(lambda: self._player and self._player.stop())
        grid.addWidget(stop, len(lignes), 2)
        grid.setRowStretch(len(lignes) + 1, 1)
        self._fini(tr('Extrait de {0} s, pris au tiers du fichier').format(EXTRAIT_SON_S))

    # -- vidéo
    def _show_video(self, res: dict) -> None:
        lay = QVBoxLayout(self._body)
        lay.addWidget(QLabel(
            tr('<b>Extrait de {0} s</b>, restauré comme le sera la vidéo entière.<br>Notice estimée pour toute la vidéo : <b>≈ {1}</b> (son à {2:g} kbps).').format(EXTRAIT_VIDEO_S, _ko(res['bytes_total']), audio_bandwidth(res['profile']))))
        row = QHBoxLayout()
        for titre, chemin in (("▶ Original", res["original"]), (tr("▶ Rendu Pnakotus"), res["rendu"])):
            b = QPushButton(titre)
            b.clicked.connect(lambda _=False, c=chemin: os.startfile(c) if sys.platform == "win32"
                              else subprocess.Popen(["xdg-open", c]))
            row.addWidget(b)
        lay.addLayout(row)
        lay.addWidget(QLabel(tr("La vidéo n'a qu'un rendu. Le niveau choisi règle le débit du son :")))
        row2 = QHBoxLayout()
        for prof, nom in NIVEAUX:
            b = self._bouton_choix(prof)
            b.setText(tr('{0} ({1:g} kbps)').format(nom, audio_bandwidth(prof)) + ("  ✓" if prof == self.current else ""))
            row2.addWidget(b)
        lay.addLayout(row2)
        lay.addStretch(1)
        self._fini(tr("Les extraits s'ouvrent dans votre lecteur vidéo"))

    def closeEvent(self, ev) -> None:  # noqa: N802
        if self._player is not None:
            self._player.stop()
        super().closeEvent(ev)
