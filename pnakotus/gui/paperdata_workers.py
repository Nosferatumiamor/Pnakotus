"""Workers Paper Data : générer les pages d'une impression, relire des scans."""

from __future__ import annotations

from pnakotus.i18n import tr

import lzma
import shutil
import tarfile
import tempfile
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from pnakotus.paperdata import bridge, lot, scans
from pnakotus.paths import WORK


class PaperPrintWorker(QThread):
    progress = Signal(str)
    done = Signal(object, object)  # résumé de l'outil, PreparedLot
    failed = Signal(str)

    def __init__(
        self,
        files: list[Path],
        out_dir: Path,
        *,
        profile_id: str,
        parity: float,
        solid: bool,
        bmp: bool,
        label: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._files = files
        self._out = out_dir
        self._profile = profile_id
        self._parity = parity
        self._solid = solid
        self._bmp = bmp
        self._label = label

    def run(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="paper-print-", dir=_work()))
        try:
            if self._solid:
                self.progress.emit(tr("Compression solide LZMA du lot…"))
            prepared = lot.prepare(self._files, tmp, solid=self._solid)
            self.progress.emit(f"Lot : {prepared.describe()}")
            summary = bridge.encode(
                prepared.paths,
                self._out,
                profile_id=self._profile,
                parity=self._parity,
                label=self._label,
                bmp=self._bmp,
                on_line=self.progress.emit,
            )
            self.done.emit(summary, prepared)
        except (OSError, bridge.PaperDataError, ValueError) as e:
            self.failed.emit(str(e))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class PaperRestoreWorker(QThread):
    progress = Signal(str)
    done = Signal(object, object)  # résultat de l'outil, fichiers sortis d'un lot solide (ou None)
    failed = Signal(str)

    def __init__(self, scan_files: list[Path], out_dir: Path, *, effort: str, parent=None) -> None:
        super().__init__(parent)
        self._scans = scan_files
        self._out = out_dir
        self._effort = effort

    def run(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="paper-scan-", dir=_work()))
        try:
            gray: list[Path] = []
            page_src: list[str] = []          # scan d'origine de chaque page lue (un PDF peut en contenir plusieurs)
            for src in self._scans:
                self.progress.emit(tr('Lecture de {0}…').format(src.name))
                pages = scans.to_gray_pages(src, tmp)
                gray += pages
                page_src += [str(src)] * len(pages)
            self.progress.emit(tr('{0} page(s) à lire ({1})').format(len(gray), self._effort))
            result = bridge.decode(gray, self._out, effort=self._effort, on_line=self.progress.emit)
            result["page_src"] = page_src
            # une impression : les fichiers dans le dossier ; plusieurs (PDF mélangé) : un sous-dossier print-XXXX chacune
            unpacked: list[Path] = []
            if self._out.is_dir():
                for folder in [self._out, *sorted(p for p in self._out.glob("print-*") if p.is_dir())]:
                    got = lot.unpack_restored(folder)
                    unpacked += got if got is not None else sorted(p for p in folder.iterdir() if p.is_file())
            self.done.emit(result, unpacked)
        except (OSError, RuntimeError, ValueError, tarfile.TarError, lzma.LZMAError) as e:
            self.failed.emit(str(e))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def _work() -> Path:
    d = WORK / "paperdata"
    d.mkdir(parents=True, exist_ok=True)
    return d
