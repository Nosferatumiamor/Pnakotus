"""Blocs de la page ARCHIVE : les archives produites (ARCHIVES), leur contenu en arborescence (UNPACK) et l'aperçu.

Le contenu d'une archive se lit dans son manifeste, rangé en tête du .tar.zst : on le lit en flux, sans décompresser
les notices. L'aperçu montre l'image source quand elle est encore sur le disque (rien à décompresser) ; « Aperçu du
rendu » décode la notice depuis l'archive.
"""

from __future__ import annotations

from pnakotus.i18n import tr

import json
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStyle,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pnakotus.paths import ARCHIVED

ARCHIVE_SUFFIXES = (".tar.zst", ".pnakz")
EXTRACT_ROOT = ARCHIVED / "extracted"
ROLE_PATH = Qt.ItemDataRole.UserRole
ROLE_INDEX = Qt.ItemDataRole.UserRole + 1


def is_archive_file(p: Path) -> bool:
    n = p.name.lower()
    return p.is_file() and any(n.endswith(s) for s in ARCHIVE_SUFFIXES)


def _fmt(n: int) -> str:
    if n < 1024:
        return f"{n} o"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} Ko"
    return f"{n / 1024 / 1024:.1f} Mo"


def _stem(p: Path) -> str:
    n = p.name
    for s in ARCHIVE_SUFFIXES:
        if n.lower().endswith(s):
            return n[: -len(s)]
    return p.stem


def notice_source_image(notice: Path) -> Path | None:
    """L'image d'origine d'une notice encodée ici (index .sources.json du dossier ENCODED)."""
    try:
        idx = notice.parent / ".sources.json"
        info = json.loads(idx.read_text(encoding="utf-8")).get(notice.name, {}) if idx.is_file() else {}
        src = Path(info.get("source_path") or "")
        return src if info.get("source_path") and src.is_file() else None
    except (OSError, ValueError):
        return None


def entry_source_image(entry: dict) -> Path | None:
    for key in ("source_image",):
        p = Path(str(entry.get(key) or ""))
        if entry.get(key) and p.is_file():
            return p
    notice = Path(str(entry.get("source_path") or ""))
    return notice_source_image(notice) if entry.get("source_path") else None


def entry_name(entry: dict) -> str:
    return str(entry.get("staged_name") or entry.get("source_name") or f"#{entry.get('index', '?')}")


class _ManifestReader(QThread):
    """Lit les manifestes en flux (zstd -c | tar, arrêt au manifeste) hors du thread de l'interface."""

    loaded = Signal(str, object)     # chemin, manifeste ou None

    def __init__(self, paths: list[Path], parent=None) -> None:
        super().__init__(parent)
        self.paths = list(paths)

    def run(self) -> None:
        from pnakotus.archive_extract import peek_archive_manifest

        for p in self.paths:
            if self.isInterruptionRequested():
                return
            try:
                mf = peek_archive_manifest(p)
            except Exception:  # noqa: BLE001
                mf = None
            self.loaded.emit(str(p), mf)


class _Unpacker(QThread):
    """Extrait des notices (toutes, ou une partie) d'archives vers ARCHIVED/extracted/<archive>/."""

    done = Signal(str, list, str)      # archive, fichiers écrits, erreur

    def __init__(self, jobs: list[tuple[Path, set[str] | None]], parent=None) -> None:
        super().__init__(parent)
        self.jobs = jobs

    def run(self) -> None:
        from pnakotus.archive_extract import corpus_index, ensure_archive_cache

        for archive, names in self.jobs:
            if self.isInterruptionRequested():
                return
            out = EXTRACT_ROOT / _stem(archive)
            try:
                notices = corpus_index(ensure_archive_cache(archive))
                out.mkdir(parents=True, exist_ok=True)
                written = []
                for name, data in notices.items():
                    if names is not None and name not in names:
                        continue
                    (out / name).write_bytes(data)
                    written.append(str(out / name))
                self.done.emit(str(archive), written, "")
            except Exception as exc:  # noqa: BLE001
                self.done.emit(str(archive), [], str(exc))


# ── ARCHIVES : les archives produites ──────────────────────────────────────
class ArchivesBox(QGroupBox):
    """Les archives du dossier ARCHIVED, les plus récentes en haut. Un clic les ouvre dans UNPACK."""

    open_requested = Signal(list)
    unpack_requested = Signal(list)
    log = Signal(str, str)

    def __init__(self, parent=None) -> None:
        super().__init__(tr("ARCHIVES — archives produites"), parent)
        self.setObjectName("archiveGroup")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(6)
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels([tr("Archive"), tr("Notices"), tr("Taille"), tr("Gain"), tr("Date")])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setAlternatingRowColors(True)
        h = self.tree.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c, w in ((1, 60), (2, 70), (3, 56), (4, 92)):
            h.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(c, w)
        self.tree.itemDoubleClicked.connect(lambda *_: self.open_requested.emit(self.selected()))
        self.tree.itemSelectionChanged.connect(self._on_select)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.tree, stretch=1)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.count = QLabel("")
        self.count.setObjectName("muted")
        row.addWidget(self.count, stretch=1)
        b = QPushButton(tr("Show in folder"))
        b.clicked.connect(self._show_folder)
        row.addWidget(b)
        lay.addLayout(row)
        self._reader: _ManifestReader | None = None
        self._items: dict[str, QTreeWidgetItem] = {}

    def selected(self) -> list[Path]:
        return [Path(i.data(0, ROLE_PATH)) for i in self.tree.selectedItems()]

    def _on_select(self) -> None:
        sel = self.selected()
        if sel:
            self.open_requested.emit(sel)

    def refresh(self, *, select: Path | None = None) -> None:
        ARCHIVED.mkdir(parents=True, exist_ok=True)
        files = sorted((p for p in ARCHIVED.iterdir() if is_archive_file(p)), key=lambda p: p.stat().st_mtime, reverse=True)
        self.tree.blockSignals(True)
        self.tree.clear()
        self._items.clear()
        icon = QApplication.style().standardIcon(QStyle.StandardPixmap.SP_DriveHDIcon)
        for p in files:
            st = p.stat()
            it = QTreeWidgetItem([p.name, "…", _fmt(st.st_size), "", datetime.fromtimestamp(st.st_mtime).strftime("%d/%m/%y %H:%M")])
            it.setIcon(0, icon)
            it.setData(0, ROLE_PATH, str(p))
            it.setToolTip(0, str(p))
            for c in (1, 2, 3):
                it.setTextAlignment(c, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.tree.addTopLevelItem(it)
            self._items[str(p)] = it
            if select is not None and Path(select).resolve() == p.resolve():
                it.setSelected(True)
        self.tree.blockSignals(False)
        total = sum(p.stat().st_size for p in files)
        self.count.setText(tr('{0} archive(s) · {1}').format(len(files), _fmt(total)) if files else tr("Aucune archive pour l'instant"))
        if self._reader is not None and self._reader.isRunning():
            self._reader.requestInterruption()
            self._reader.wait(2000)
        self._reader = _ManifestReader(files, self)
        self._reader.loaded.connect(self._on_manifest)
        self._reader.start()
        if select is not None and self.selected():
            self._on_select()

    def _on_manifest(self, path: str, mf) -> None:
        it = self._items.get(path)
        if it is None:
            return
        if not mf:
            it.setText(1, "?")
            return
        n = int(mf.get("n_files") or len(mf.get("files") or []))
        it.setText(1, str(n))
        orig = int(mf.get("total_original_bytes") or 0)
        size = Path(path).stat().st_size if Path(path).is_file() else 0
        if orig > 0 and size > 0:
            it.setText(3, f"{(1 - size / orig) * 100:+.0f} %".replace("+", "−", 1) if size < orig else f"+{(size / orig - 1) * 100:.0f} %")
            it.setToolTip(3, tr('Notices : {0} → archive : {1}').format(_fmt(orig), _fmt(size)))

    def _menu(self, pos) -> None:
        menu = self.make_menu(pos)
        if menu is not None:
            menu.exec(self.tree.viewport().mapToGlobal(pos))

    def make_menu(self, pos):
        it = self.tree.itemAt(pos)
        if it is None:
            return None
        if not it.isSelected():      # clic droit sur une ligne non sélectionnée : c'est elle qui est visée
            self.tree.clearSelection()
            it.setSelected(True)
        sel = self.selected()
        menu = QMenu(self)
        menu.addAction(tr('Open in UNPACK ({0})').format(len(sel)), lambda: self.open_requested.emit(sel))
        menu.addAction(tr('Unpack ({0})').format(len(sel)), lambda: self.unpack_requested.emit(sel))
        menu.addSeparator()
        menu.addAction(tr("Show in folder"), self._show_folder)
        menu.addAction(tr("Copy path"), lambda: QGuiApplication.clipboard().setText("\n".join(map(str, sel))))
        return menu

    def _show_folder(self) -> None:
        from pnakotus.gui.fs_reveal import reveal_path_in_explorer

        sel = self.selected()
        if sel:
            reveal_path_in_explorer(sel[0])
        else:
            from pnakotus.gui.output_browser import _open as open_path

            ARCHIVED.mkdir(parents=True, exist_ok=True)
            open_path(ARCHIVED)


# ── UNPACK : le contenu des archives, en arborescence ─────────────────────
class UnpackBox(QGroupBox):
    """Chaque archive ouverte est un dossier ; ses notices sont rangées en dessous, avec codec, taille, note."""

    member_selected = Signal(object, object)    # archive (Path), entrée du manifeste (dict) ou None
    send_to_decode = Signal(list)
    log = Signal(str, str)
    unpacked = Signal()
    contents_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(tr("UNPACK — contenu des archives"), parent)
        self.setObjectName("archiveGroup")
        self.setAcceptDrops(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(6)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("Nom"), tr("Codec"), tr("Taille"), "★", tr("État")])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setAlternatingRowColors(True)
        self.tree.setAnimated(True)
        h = self.tree.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c, w in ((1, 70), (2, 70), (3, 34), (4, 70)):
            h.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(c, w)
        self.tree.itemSelectionChanged.connect(self._on_select)
        self.tree.itemDoubleClicked.connect(self._on_double)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.tree, stretch=1)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_import = QPushButton(tr("Open archive…"))
        self.btn_import.setToolTip(tr("Ouvrir une archive .tar.zst / .pnakz (on peut aussi la glisser ici)"))
        self.btn_import.clicked.connect(self._import)
        row.addWidget(self.btn_import)
        self.btn_folder = QPushButton(tr("Open unpacked folder"))
        self.btn_folder.clicked.connect(self._open_unpacked)
        row.addWidget(self.btn_folder)
        row.addStretch(1)
        self.count = QLabel("")
        self.count.setObjectName("muted")
        row.addWidget(self.count)
        lay.addLayout(row)
        self._archives: dict[str, QTreeWidgetItem] = {}
        self._manifests: dict[str, dict] = {}
        self._readers: list[_ManifestReader] = []
        self._unpacker: _Unpacker | None = None

    # ── ouverture ──
    def open_archives(self, paths: list[Path], *, replace: bool = True) -> None:
        paths = [Path(p) for p in paths if is_archive_file(Path(p))]
        if replace:
            keep = {str(p) for p in paths}
            for key in list(self._archives):
                if key not in keep:
                    self._drop(key)
        new = [p for p in paths if str(p) not in self._archives]
        folder = QApplication.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon)
        for p in new:
            it = QTreeWidgetItem([p.name, "ARCHIVE", _fmt(p.stat().st_size), "", tr("lecture…")])
            f = QFont(it.font(0))
            f.setBold(True)
            it.setFont(0, f)
            it.setIcon(0, folder)
            it.setData(0, ROLE_PATH, str(p))
            it.setData(0, ROLE_INDEX, -1)
            it.setToolTip(0, str(p))
            self.tree.addTopLevelItem(it)
            self._archives[str(p)] = it
        if new:
            r = _ManifestReader(new, self)
            r.loaded.connect(self._on_manifest)
            r.finished.connect(lambda r=r: self._readers.remove(r) if r in self._readers else None)
            self._readers.append(r)
            r.start()
        if len(paths) == 1 and str(paths[0]) in self._archives:
            self._shown = str(paths[0])
            self.member_selected.emit(paths[0], None)
        self._sync_count()

    def _drop(self, key: str) -> None:
        it = self._archives.pop(key, None)
        self._manifests.pop(key, None)
        if it is not None:
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it))

    def _on_manifest(self, path: str, mf) -> None:
        top = self._archives.get(path)
        if top is None:
            return
        if not mf:
            top.setText(4, tr("illisible"))
            return
        self._manifests[path] = mf
        entries = list(mf.get("files") or [])
        top.takeChildren()
        out = EXTRACT_ROOT / _stem(Path(path))
        icon = QApplication.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        for i, e in enumerate(entries):
            name = entry_name(e)
            stars = e.get("star_rating")
            child = QTreeWidgetItem([
                name,
                str(e.get("codec") or ""),
                _fmt(int(e.get("original_size") or 0)),
                str(stars) if stars not in (None, "", 0) else "",
                tr("✓ unpacked") if (out / name).is_file() else "",
            ])
            child.setIcon(0, icon)
            child.setData(0, ROLE_PATH, path)
            child.setData(0, ROLE_INDEX, i)
            child.setToolTip(0, str(e.get("source_path") or name))
            for c in (2, 3):
                child.setTextAlignment(c, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            top.addChild(child)
        orig = int(mf.get("total_original_bytes") or 0)
        top.setText(4, tr('{0} notices').format(len(entries)))
        top.setToolTip(4, tr('Notices : {0} → archive : {1}').format(_fmt(orig), _fmt(Path(path).stat().st_size)) if orig else "")
        top.setExpanded(True)
        self._sync_count()
        self.contents_changed.emit()
        if self.tree.currentItem() is top or (getattr(self, "_shown", None) == path and not self.tree.selectedItems()):
            self.member_selected.emit(Path(path), None)

    def _sync_count(self) -> None:
        n = sum(len((m.get("files") or [])) for m in self._manifests.values())
        self.count.setText(tr('{0} archive(s) · {1} notice(s)').format(len(self._archives), n) if self._archives else tr("Cliquez une archive dans ARCHIVES"))

    # ── sélection ──
    def entry_for(self, it: QTreeWidgetItem) -> tuple[Path, dict | None]:
        path = str(it.data(0, ROLE_PATH))
        idx = int(it.data(0, ROLE_INDEX))
        entries = (self._manifests.get(path) or {}).get("files") or []
        return Path(path), (entries[idx] if 0 <= idx < len(entries) else None)

    def _on_select(self) -> None:
        it = self.tree.currentItem()
        if it is None or not self.tree.selectedItems():      # sélection effacée par un clic dans une autre liste
            return
        archive, entry = self.entry_for(it)
        self.member_selected.emit(archive, entry)

    def _on_double(self, it: QTreeWidgetItem, _col: int) -> None:
        archive, entry = self.entry_for(it)
        if entry is None:
            return
        target = EXTRACT_ROOT / _stem(archive) / entry_name(entry)
        if target.is_file():
            from pnakotus.gui.fs_reveal import reveal_path_in_explorer

            reveal_path_in_explorer(target)

    def manifest(self, archive: Path) -> dict | None:
        return self._manifests.get(str(archive))

    def selection_jobs(self) -> list[tuple[Path, set[str] | None]]:
        """Ce que « Unpack » extrait : les archives sélectionnées en entier, ou seulement les notices sélectionnées ;
        rien de sélectionné → toutes les archives ouvertes."""
        whole: list[Path] = []
        parts: dict[str, set[str]] = {}
        for it in self.tree.selectedItems():
            archive, entry = self.entry_for(it)
            if entry is None:
                whole.append(archive)
            else:
                parts.setdefault(str(archive), set()).add(entry_name(entry))
        if not whole and not parts:
            whole = [Path(k) for k in self._archives]
        jobs: list[tuple[Path, set[str] | None]] = [(a, None) for a in whole]
        jobs += [(Path(k), v) for k, v in parts.items() if Path(k) not in whole]
        return jobs

    def describe_selection(self) -> str:
        jobs = self.selection_jobs()
        n = 0
        for a, names in jobs:
            n += len(names) if names is not None else len((self._manifests.get(str(a)) or {}).get("files") or [])
        return f"{n}" if jobs else "0"

    # ── extraction ──
    def unpack(self, jobs: list[tuple[Path, set[str] | None]] | None = None) -> None:
        jobs = jobs if jobs is not None else self.selection_jobs()
        if not jobs or self.busy():
            return
        for a, _ in jobs:
            if str(a) not in self._archives:
                self.open_archives([a], replace=False)
        self.log.emit("info", tr('UNPACK — {0} archive(s) → {1}').format(len(jobs), EXTRACT_ROOT))
        self._unpacker = _Unpacker(jobs, self)
        self._unpacker.done.connect(self._on_unpacked)
        self._unpacker.finished.connect(self.unpacked)
        self._unpacker.start()
        self.unpacked.emit()

    def busy(self) -> bool:
        return self._unpacker is not None and self._unpacker.isRunning()

    def _on_unpacked(self, archive: str, files: list, err: str) -> None:
        if err:
            self.log.emit("warn", f"{Path(archive).name} : {err}")
            return
        self.log.emit("ok", tr('{0} : {1} notice(s) → {2}').format(Path(archive).name, len(files), EXTRACT_ROOT / _stem(Path(archive))))
        top = self._archives.get(archive)
        names = {Path(f).name for f in files}
        if top is not None:
            for i in range(top.childCount()):
                if top.child(i).text(0) in names:
                    top.child(i).setText(4, tr("✓ unpacked"))

    def unpacked_paths(self, items: list[QTreeWidgetItem] | None = None) -> list[str]:
        out: list[str] = []
        for it in items if items is not None else self.tree.selectedItems():
            archive, entry = self.entry_for(it)
            names = [entry_name(entry)] if entry is not None else [entry_name(e) for e in (self.manifest(archive) or {}).get("files") or []]
            for n in names:
                p = EXTRACT_ROOT / _stem(archive) / n
                if p.is_file():
                    out.append(str(p))
        return out

    # ── menu, import, glisser-déposer ──
    def _menu(self, pos) -> None:
        menu = self.make_menu(pos)
        if menu is not None:
            menu.exec(self.tree.viewport().mapToGlobal(pos))

    def make_menu(self, pos):
        it = self.tree.itemAt(pos)
        if it is None:
            return None
        if not it.isSelected():
            self.tree.clearSelection()
            it.setSelected(True)
            self.tree.setCurrentItem(it)
        menu = QMenu(self)
        a = menu.addAction(tr('Unpack ({0})').format(self.describe_selection()), self.unpack)
        a.setEnabled(not self.busy())
        done = self.unpacked_paths()
        b = menu.addAction(tr('Send to decode ({0})').format(len(done)), lambda: self.send_to_decode.emit(done))
        b.setEnabled(bool(done))
        menu.addSeparator()
        menu.addAction(tr("Close"), self._close_selected)
        return menu

    def _close_selected(self) -> None:
        for it in self.tree.selectedItems():
            if it.parent() is None:
                self._drop(str(it.data(0, ROLE_PATH)))
        self._sync_count()

    def _import(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, tr("Ouvrir une archive"), str(ARCHIVED), tr("Archives Pnakotus (*.tar.zst *.pnakz *.zst)"))
        if files:
            self.open_archives([Path(f) for f in files], replace=False)

    def _open_unpacked(self) -> None:
        from pnakotus.gui.output_browser import _open as open_path

        it = self.tree.currentItem()
        target = EXTRACT_ROOT / _stem(self.entry_for(it)[0]) if it is not None else EXTRACT_ROOT
        if not target.is_dir():
            target = EXTRACT_ROOT
        target.mkdir(parents=True, exist_ok=True)
        open_path(target)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        self.open_archives(paths, replace=False)
        event.acceptProposedAction()


# ── APERÇU ─────────────────────────────────────────────────────────────────
class ArchivePreview(QGroupBox):
    """La notice choisie dans UNPACK : son image source si elle est encore sur le disque, et son rendu à la demande."""

    log = Signal(str, str)

    def __init__(self, parent=None) -> None:
        super().__init__(tr("APERÇU"), parent)
        self.setObjectName("archiveGroup")
        from pnakotus.gui.compare_view import CompareView

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(6)
        self.view = CompareView()
        self.view.clear(tr("Choisissez une notice dans UNPACK"))
        lay.addWidget(self.view, stretch=1)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.info = QLabel("")
        self.info.setObjectName("muted")
        # un nom de fichier long ne doit pas élargir la colonne : le libellé se contente de la place qu'il a
        self.info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.info.setMinimumWidth(0)
        row.addWidget(self.info, stretch=1)
        self.btn_render = QPushButton(tr("Aperçu du rendu"))
        self.btn_render.setToolTip(tr("Décode la notice depuis l'archive (proxy à 50 %)"))
        self.btn_render.clicked.connect(self._render)
        self.btn_render.setEnabled(False)
        row.addWidget(self.btn_render)
        lay.addLayout(row)
        self._archive: Path | None = None
        self._entry: dict | None = None
        self._index = -1
        self._entries: list[dict] = []
        self._cache: dict[tuple[str, int], object] = {}
        self._worker = None

    def show_entry(self, archive: Path, entry: dict | None, entries: list[dict]) -> None:
        from pnakotus.gui.compare_view import load_image

        self._archive, self._entry, self._entries = archive, entry, entries
        self._index = entries.index(entry) if entry is not None and entry in entries else -1
        if entry is None:
            self.view.clear(tr('{0} — {1} notice(s). Choisissez-en une.').format(archive.name, len(entries)))
            self.info.setText("")
            self.btn_render.setEnabled(False)
            return
        name = entry_name(entry)
        codec = str(entry.get("codec") or "")
        is_image = codec == "TRACE-I" or name.lower().endswith(".pnak")
        text = f"{name} · {codec} · {_fmt(int(entry.get('original_size') or 0))}"
        self.info.setText(text)
        self.info.setToolTip(text)
        src = entry_source_image(entry)
        img = load_image(src) if src is not None and is_image else None
        rendu = self._cache.get((str(archive), self._index))
        if img is not None:
            self.view.set_source(img, tr('SOURCE · {0}').format(_fmt(src.stat().st_size)))
            self.view.set_preview(rendu, "RENDU") if rendu is not None else self.view.set_preview(None)
        elif rendu is not None:
            self.view.set_source(rendu, "RENDU")
        elif is_image:
            self.view.clear(tr("Source introuvable — « Aperçu du rendu » décode la notice depuis l'archive"))
        else:
            self.view.clear(tr("{0} — pas d'aperçu image").format(codec or 'Fichier'))
        busy = self._worker is not None and self._worker.isRunning()
        self.btn_render.setEnabled(is_image and not busy)
        self.btn_render.setText(tr("Décodage…") if busy else tr("Aperçu du rendu") + (" ✓" if rendu is not None else ""))

    def _render(self) -> None:
        from pnakotus.gui.workers import ArchiveProxyPreviewWorker

        if self._archive is None or self._index < 0 or (self._worker is not None and self._worker.isRunning()):
            return
        archive, index = self._archive, self._index
        w = ArchiveProxyPreviewWorker(archive, self._entries, self, only_rows={index})
        w.thumb_ready.connect(lambda row, payload: self._on_ready(archive, row, payload))
        w.thumb_failed.connect(lambda _row, name: self.log.emit("warn", tr('Aperçu impossible : {0}').format(name)))
        w.failed.connect(lambda msg: self.log.emit("warn", tr('Aperçu : {0}').format(msg)))
        w.log.connect(self.log)
        w.finished.connect(self._on_finished)
        self._worker = w
        self.btn_render.setEnabled(False)
        self.btn_render.setText(tr("Décodage…"))
        w.start()

    def _on_ready(self, archive: Path, row: int, payload) -> None:
        from PySide6.QtGui import QImage

        img = QImage.fromData(bytes(payload))
        if img.isNull():
            return
        self._cache[(str(archive), row)] = img
        if self._archive == archive and self._index == row and self._entry is not None:
            self.show_entry(archive, self._entry, self._entries)

    def _on_finished(self) -> None:
        self._worker = None
        if self._archive is not None:
            self.show_entry(self._archive, self._entry, self._entries)

    def stop(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.requestInterruption()
            try:
                self._worker.kill_subprocess()
            except Exception:  # noqa: BLE001
                pass


class ArchiveCenter(QWidget):
    """Colonne du milieu : UNPACK au-dessus, l'aperçu en dessous."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QSplitter

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.split = QSplitter(Qt.Orientation.Vertical)
        self.unpack = UnpackBox()
        self.preview = ArchivePreview()
        self.split.addWidget(self.unpack)
        self.split.addWidget(self.preview)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([360, 360])
        lay.addWidget(self.split)
        self.unpack.member_selected.connect(self._on_member)

    def _on_member(self, archive: Path, entry: dict | None) -> None:
        mf = self.unpack.manifest(archive) or {}
        self.preview.show_entry(archive, entry, list(mf.get("files") or []))


__all__ = ["ArchiveCenter", "ArchivePreview", "ArchivesBox", "UnpackBox", "is_archive_file"]
