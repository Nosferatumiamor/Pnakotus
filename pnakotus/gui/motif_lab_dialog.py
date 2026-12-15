"""Dialogue motifs — DORMANT (V2 expérimentale). Voir pnakotus/archive_experimental.py."""

from __future__ import annotations

from pnakotus.i18n import tr

from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from pnakotus.config import load_config
from pnakotus.dict_corpus import format_motif_tiers, motif_tiers_from_cfg
from pnakotus.motif_lab import analyze_motifs, format_motif_summary


class MotifLabWorker(QThread):
    finished_ok = Signal(object)
    failed = Signal(str)

    def __init__(self, paths: list[Path], cfg: dict) -> None:
        super().__init__()
        self.paths = paths
        self.cfg = cfg

    def run(self) -> None:
        try:
            report = analyze_motifs(self.paths, cfg=self.cfg, optimize=True)
            self.finished_ok.emit(report)
        except Exception as exc:
            self.failed.emit(str(exc))


class MotifLabDialog(QDialog):
    def __init__(self, file_paths: list[str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Motif lab — petits motifs répétés"))
        self.resize(920, 520)

        cfg = load_config()
        tiers_s = format_motif_tiers(motif_tiers_from_cfg(cfg))
        ref_cost = int(cfg.get("archive_motif_ref_cost_bytes", 3))
        stride = int(cfg.get("archive_motif_stream_stride", 2))

        root = QVBoxLayout(self)
        self.summary = QLabel(tr("Analyse en cours… (flux PNXF + paliers motifs)"))
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)

        hint = QLabel(
            tr('Paliers : {0} · ref CAS = {1} o · stride base {2} (adaptatif). Scan ciblé sur motifs qualifiés uniquement — pas de cartographie exhaustive du flux. Sélection ✓ = glouton non chevauchant.').format(tiers_s, ref_cost, stride)
        )
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels([
            "✓",
            tr("Len"),
            tr("Hex"),
            tr("Fich."),
            tr("Stream×"),
            tr("Δ/ref"),
            tr("Cat."),
            tr("Net brut"),
            tr("Net opt."),
        ])
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for col in (0, 1, 3, 4, 5, 6, 7, 8):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSortingEnabled(False)
        self.table.setAlternatingRowColors(True)
        root.addWidget(self.table)

        row = QHBoxLayout()
        row.addStretch(1)
        self.close_btn = QPushButton(tr("Fermer"))
        self.close_btn.clicked.connect(self.accept)
        self.close_btn.setEnabled(False)
        row.addWidget(self.close_btn)
        root.addLayout(row)

        self._paths = [Path(p) for p in file_paths if p]
        self._worker = MotifLabWorker(self._paths, cfg)
        self._worker.finished_ok.connect(self._on_report)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_failed(self, msg: str) -> None:
        self.summary.setText(tr('Erreur Motif lab : {0}').format(msg))
        self.close_btn.setEnabled(True)

    def _on_report(self, report: dict) -> None:
        self._report = report
        self._fill_table()
        self.close_btn.setEnabled(True)

    def _fill_table(self) -> None:
        report = self._report
        self.summary.setText(format_motif_summary(report))

        selected_segs = {c.segment for c in report.get("selected", [])}
        opt_net: dict[bytes, int] = {
            c.segment: c.gross_net for c in report.get("selected", [])
        }

        rows = list(report.get("candidates") or [])
        self.table.setRowCount(len(rows))
        for i, cand in enumerate(rows):
            picked = cand.segment in selected_segs
            opt = opt_net.get(cand.segment, cand.gross_net if picked else 0)

            items = [
                QTableWidgetItem("✓" if picked else ""),
                QTableWidgetItem(str(cand.length)),
                QTableWidgetItem(cand.hex_preview),
                QTableWidgetItem(str(cand.distinct_files)),
                QTableWidgetItem(str(cand.stream_hits)),
                QTableWidgetItem(f"{cand.save_per_ref:+d}"),
                QTableWidgetItem(str(cand.catalog_cost)),
                QTableWidgetItem(f"{cand.gross_net:+d}"),
                QTableWidgetItem(f"{opt:+d}" if picked else "—"),
            ]
            for col, item in enumerate(items):
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if col == 8 and picked and opt > 0:
                    item.setForeground(Qt.GlobalColor.darkGreen)
                elif col == 7 and cand.gross_net <= 0:
                    item.setForeground(Qt.GlobalColor.gray)
                self.table.setItem(i, col, item)

        self.table.setSortingEnabled(True)
