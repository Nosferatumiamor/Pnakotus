"""Carte des blocs pendant la relecture des scans Paper Data.

Une grille par page, une case par bloc : noir pas encore lu, vert lu, orange lu seulement par les passes
lentes (bloc fragile), rouge illisible. Les octets d'un bloc sont répartis sur toute la feuille : une case
rouge dit qu'un bloc manque, pas où se trouve la tache.
"""

from __future__ import annotations

from pnakotus.i18n import tr

import math

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QSizePolicy, QHBoxLayout, QVBoxLayout, QWidget

COLORS = {
    "0": QColor("#4a4a4a"),   # en attente (pas encore lu)
    "1": QColor("#3fbf6a"),   # lu
    "2": QColor("#f0a030"),   # lu par les passes lentes
    "3": QColor("#e24b4a"),   # illisible
}
_LEGEND = (
    "<span style='color:#3fbf6a'>■</span> lu &nbsp; "
    "<span style='color:#f0a030'>■</span> lu difficilement &nbsp; "
    "<span style='color:#e24b4a'>■</span> illisible &nbsp; "
    "<span style='color:#777'>■</span> en attente"
)


class _Grid(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.pages: dict[int, str] = {}
        self.expected = 0
        self.running = False      # pendant la relecture, un bloc pas encore lu reste « en attente », jamais rouge
        self.setMinimumHeight(60)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#161616"))
        n_pages = max(self.expected, (max(self.pages) + 1) if self.pages else 0)
        if not n_pages:
            p.setPen(QColor("#666"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, tr("La carte des blocs s'affiche pendant la relecture"))
            return
        gap, label_h = 6, 14
        avail_h = (self.height() - gap) / n_pages - gap
        y = gap
        for page in range(n_pages):
            states = self.pages.get(page, "")
            p.setPen(QColor("#aaa"))
            ok = states.count("1") + states.count("2")
            txt = f"Page {page + 1}" + (f" · {ok}/{len(states)}" if states else tr(" · en attente"))
            p.drawText(QRectF(gap, y, self.width() - 2 * gap, label_h), Qt.AlignmentFlag.AlignLeft, txt)
            box = QRectF(gap, y + label_h + 2, self.width() - 2 * gap, max(8.0, avail_h - label_h - 2))
            n = len(states)
            if n:
                # grille la plus carrée possible dans la boîte
                cols = max(1, math.ceil(math.sqrt(n * box.width() / max(1.0, box.height()))))
                rows = math.ceil(n / cols)
                cw, ch = box.width() / cols, box.height() / rows
                pad = 1 if min(cw, ch) > 4 else 0
                for j, s in enumerate(states):
                    r, c = divmod(j, cols)
                    p.fillRect(QRectF(box.x() + c * cw, box.y() + r * ch, cw - pad, ch - pad),
                               COLORS["0"] if self.running and s == "3" else COLORS.get(s, COLORS["0"]))
            else:
                p.fillRect(box, COLORS["0"])
            y += avail_h + gap


class BlockMapView(QWidget):
    """Carte + légende + diagnostic de la dernière relecture."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        title = QLabel(tr("RELECTURE — blocs"))
        title.setObjectName("sectionTitle")
        self.header = QHBoxLayout()          # titre ; le panneau y ajoute ses options (auto-decode)
        self.header.addWidget(title)
        self.header.addStretch(1)
        lay.addLayout(self.header)
        self.grid = _Grid(self)
        lay.addWidget(self.grid, stretch=1)
        legend = QLabel(_LEGEND)
        legend.setObjectName("paperHint")
        legend.setWordWrap(True)
        lay.addWidget(legend)
        self.report = QPlainTextEdit()      # diagnostic : défile s'il est long, jamais tronqué
        self.report.setReadOnly(True)
        self.report.setMinimumHeight(40)
        self.report.setMaximumHeight(130)
        self.report.setFixedHeight(40)
        self.report.textChanged.connect(self._fit_report)     # juste la hauteur du diagnostic : le reste va à la carte
        self.report.setPlaceholderText(tr("Le diagnostic de la relecture s'affiche ici"))
        lay.addWidget(self.report)

    def _fit_report(self) -> None:
        lines = max(1, self.report.document().blockCount())
        h = self.report.fontMetrics().lineSpacing() * min(lines, 7) + 14
        self.report.setFixedHeight(max(40, min(130, h)))

    def start(self, n_scans: int) -> None:
        self.grid.pages = {}
        self.grid.expected = n_scans
        self.grid.running = True
        self.report.setPlainText(tr("Lecture en cours…"))
        self.grid.update()

    def feed(self, line: str) -> bool:
        """Ligne de l'outil : « @blocks PAGE CHIFFRES ». Renvoie True si elle a été prise."""
        if not line.startswith("@blocks "):
            return False
        parts = line.split()
        if len(parts) == 3 and parts[1].isdigit():
            page = int(parts[1])
            self.grid.pages[page] = parts[2]
            self.grid.expected = max(self.grid.expected, page + 1)
            self.grid.update()
        return True

    def finish(self, result: dict) -> None:
        sheets = result.get("sheets", [])
        self.grid.running = False         # verdict final : ce qui n'a pas été lu passe en rouge
        self.grid.expected = len(sheets) or self.grid.expected
        for i, s in enumerate(sheets):     # pages jamais lues : tout en rouge
            if i not in self.grid.pages and s.get("blocks"):
                self.grid.pages[i] = "3" * int(s["blocks"])
        self.grid.update()
        self.report.setPlainText(diagnose(result))


def page_ranges(nums) -> str:
    """[1, 2, 3, 5, 7] → « 1 à 3, 5, 7 »."""
    nums = sorted(set(int(n) for n in nums))
    parts: list[str] = []
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        parts.append(str(nums[i]) if j == i else (f"{nums[i]}, {nums[j]}" if j == i + 1
                                                   else tr('{0} à {1}').format(nums[i], nums[j])))
        i = j + 1
    return ", ".join(parts)


def missing_sheets(result: dict) -> list[dict]:
    """Impressions incomplètes faute de pages : [{set, hex, total, seen, missing}]."""
    out = []
    for s in result.get("sets", []):
        if not s.get("ok") and s.get("sheetsMissing"):
            out.append({"set": int(s["set"]), "hex": f"{int(s['set']):04X}", "total": int(s.get("totalSheets", 0)),
                        "seen": list(s.get("sheetsSeen", [])), "missing": list(s["sheetsMissing"])})
    return out


def diagnose(result: dict) -> str:
    """Ce qui s'est passé, page par page, et quoi faire."""
    lines: list[str] = []
    advice: set[str] = set()
    for i, s in enumerate(result.get("sheets", []), start=1):
        if s.get("profile") == "?":
            if s.get("marks") is False:
                lines.append(tr("Page {0} : les quatre repères d'angle sont introuvables.").format(i))
                advice.add(tr("Scanner la feuille entière, à plat, avec ses quatre repères dans l'image."))
            else:
                lines.append(tr('Page {0} : repères trouvés, mais aucun bloc lisible.').format(i))
                advice.add(tr("Vérifier le scan : 600 dpi, niveaux de gris, pas de flou ni de « netteté » ajoutée."))
            continue
        total, ok, slow = int(s.get("blocks", 0)), int(s.get("ok", 0)), int(s.get("slow", 0))
        txt = tr('Page {0} : {1}/{2} blocs lus').format(s.get("sheetNo") or i, ok, total)
        if slow:
            txt += tr(', dont {0} difficilement').format(slow)
        bad = float(s.get("badRate", 0))
        deform = float(s.get("deform", 0))
        if bad > 0.08:
            txt += tr(' · {0:.0%} des points mal lus').format(bad)
            advice.add(tr("Beaucoup de points mal lus : impression pâle, scan flou ou trop compressé. "
                       "Rescanner en 600 dpi gris sans compression, ou réimprimer plus foncé."))
        if deform > 6:
            txt += tr(' · feuille déformée ({0:.0f} px)').format(deform)
            advice.add(tr("Feuille pliée ou gondolée : la mettre bien à plat sous le capot du scanner."))
        lines.append(txt + ".")
    rebuilt, missing = int(result.get("rebuilt", 0)), int(result.get("missing", 0))
    if rebuilt:
        lines.append(tr('{0} bloc(s) reconstruit(s) grâce à la parité.').format(rebuilt))
    waiting = missing_sheets(result)
    for w in waiting:
        lines.append(tr('Impression {0} : {1} page(s) lue(s) sur {2}, il manque les pages {3}.').format(
            w["hex"], len(w["seen"]), w["total"], page_ranges(w["missing"])))
        advice.add(tr("Scanner les pages manquantes : elles seront relues avec celles déjà scannées."))
    if missing and not waiting:
        lines.append(tr('Il manque {0} bloc(s) que la parité ne peut pas remplacer.').format(missing))
        advice.add(tr("Ajouter les autres pages de l'impression si elles manquent, ou rescanner les pages incomplètes ; "
                   "la lecture « Approfondie » peut aussi récupérer des blocs."))
    bad_files = [f["name"] for f in result.get("files", []) if not f.get("crcOk")]
    if bad_files:
        lines.append(tr("Fichier(s) relu(s) mais abîmé(s) : ") + ", ".join(bad_files) + ".")
    if result.get("ok"):
        lines.insert(0, tr("✓ Relecture complète."))
    elif not lines:
        lines.append(tr("Rien n'a pu être lu."))
    return "\n".join(lines + [f"→ {a}" for a in sorted(advice)])
