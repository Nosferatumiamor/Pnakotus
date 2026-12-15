"""Vue d'aperçu partagée : la source, le rendu (aperçu encodé puis restauré), ou les deux avec un rideau.

- Commutateur dans le coin : Source / Preview / ⇆ (rideau). Sans rendu, seule la source est disponible.
- Rideau : une ligne verticale à glisser ; à gauche la source, à droite le rendu, à tout niveau de zoom.
- Molette : zoom autour du curseur (jusqu'à ×16) ; glisser : déplacer l'image ; double-clic : ajuster.
- 🔍 : loupe sous le curseur (×3 des pixels affichés), du côté du rideau où elle se trouve.
- ⤢ : ouvre la même vue en grand, dans une fenêtre à part.
"""

from __future__ import annotations

from pnakotus.i18n import tr

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QImageReader, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QStyle, QToolButton, QVBoxLayout, QWidget

SOURCE_MAX_SIDE = 2560      # au-delà, inutile : le rendu TRACE-I est au plus à la taille du master
MODE_SOURCE, MODE_PREVIEW, MODE_COMPARE = "source", "preview", "compare"


def load_image(path: Path | str, max_side: int = SOURCE_MAX_SIDE) -> QImage | None:
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)    # comme TRACE-I, qui remet droites les photos selon l'EXIF
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > max_side:
        k = max_side / max(size.width(), size.height())
        reader.setScaledSize(QSize(max(1, int(size.width() * k)), max(1, int(size.height() * k))))
    img = reader.read()
    return None if img.isNull() else img


class CompareView(QWidget):
    expand_requested = Signal()
    mode_changed = Signal(str)
    view_changed = Signal(float, object)     # zoom, centre (coordonnées image) — pour synchroniser

    def __init__(self, parent=None, *, compact: bool = True, bar: bool = True) -> None:
        super().__init__(parent)
        self._show_bar = bar      # False : le bouton ⇆ est posé hors de la vue (bracketing)
        self.setObjectName("previewThumb")
        self.setMouseTracking(True)
        self.setMinimumHeight(170 if compact else 300)
        self._compact = compact
        self._src: QImage | None = None
        self._prev: QImage | None = None
        self._placeholder: QPixmap | None = None
        self._text = "—"
        self._src_label = "SOURCE"
        self._prev_label = "PREVIEW"
        self.mode = MODE_SOURCE
        self.split = 0.5
        self.zoom = 1.0
        self.center: QPointF | None = None     # point de l'image au centre de la vue
        self.loupe = False
        self._mouse: QPointF | None = None
        self._drag: str | None = None
        self._drag_from = QPointF()
        self._center_from = QPointF()
        self._build_buttons()

    # ── contenu ─────────────────────────────────────────────
    def set_source(self, img: QImage | None, label: str = "SOURCE") -> None:
        self._src, self._src_label, self._placeholder = img, label, None
        self.reset_view()

    def set_preview(self, img: QImage | None, label: str = "PREVIEW") -> None:
        self._prev, self._prev_label = img, label
        if img is None and self.mode != MODE_SOURCE:
            self.mode = MODE_SOURCE
        elif img is not None and self.mode == MODE_SOURCE:
            self.mode = MODE_COMPARE
        self._sync_buttons()
        self.update()

    def set_placeholder(self, pix: QPixmap | None, text: str = "") -> None:
        """Fichier non image (son, vidéo, document) : une icône et un texte."""
        self._src = self._prev = None
        self._placeholder, self._text = pix, text or "—"
        self.mode = MODE_SOURCE
        self.reset_view()

    def clear(self, text: str = "—") -> None:
        self.set_placeholder(None, text)

    def has_preview(self) -> bool:
        return self._prev is not None

    def source_image(self) -> QImage | None:
        return self._src

    def preview_image(self) -> QImage | None:
        return self._prev

    def copy_state_from(self, other: "CompareView") -> None:
        self._src, self._prev, self._placeholder, self._text = other._src, other._prev, other._placeholder, other._text
        self._src_label, self._prev_label = other._src_label, other._prev_label
        self.mode, self.split, self.loupe = other.mode, other.split, other.loupe
        self.reset_view()

    def set_mode(self, mode: str) -> None:
        if mode != MODE_SOURCE and self._prev is None:
            mode = MODE_SOURCE
        self.mode = mode
        self._sync_buttons()
        self.mode_changed.emit(mode)
        self.update()

    def reset_view(self) -> None:
        self.zoom = 1.0
        self.center = None
        self._sync_buttons()
        self.update()

    def set_view(self, zoom: float, center) -> None:
        """Appliquer le zoom et la position d'une autre vue (sans renvoyer de signal)."""
        self.zoom = zoom
        self.center = QPointF(center) if center is not None else None
        self.update()

    # ── boutons du coin ─────────────────────────────────────
    def _build_buttons(self) -> None:
        self._bar = QWidget(self)
        self._bar.setStyleSheet(
            "QWidget { background: rgba(16,16,20,190); border-radius: 5px; }"
            "QToolButton { color: #ddd; border: none; padding: 1px 6px; font-size: 11px; }"
            "QToolButton:checked { background: #6b5cff; color: white; border-radius: 4px; }"
            "QToolButton:disabled { color: #555; }"
        )
        row = QHBoxLayout(self._bar)
        row.setContentsMargins(3, 2, 3, 2)
        row.setSpacing(1)

        def btn(text: str, tip: str, slot, checkable: bool = True) -> QToolButton:
            b = QToolButton()
            b.setText(text)
            b.setToolTip(tip)
            b.setCheckable(checkable)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(slot)
            row.addWidget(b)
            return b

        # un seul commutateur : rideau (source | rendu) ou rendu seul. Zoom : molette ; en grand : clic.
        self._b_cmp = btn("⇆", tr("Rideau : source à gauche, rendu à droite — glisser la ligne"),
                          lambda: self.set_mode(MODE_COMPARE if self._b_cmp.isChecked() else MODE_PREVIEW))
        self._sync_buttons()

    def _toggle_loupe(self) -> None:
        self.loupe = not self.loupe
        self._sync_buttons()
        self.update()

    def _sync_buttons(self) -> None:
        if not hasattr(self, "_b_cmp"):
            return
        self._bar.setVisible(self._show_bar and self._src is not None and self._prev is not None)
        self._b_cmp.setChecked(self.mode == MODE_COMPARE)
        self._bar.adjustSize()
        self._place_bar()

    def _place_bar(self) -> None:
        self._bar.move(self.width() - self._bar.width() - 4, self.height() - self._bar.height() - 4)
        self._bar.raise_()

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._place_bar()

    # ── géométrie ───────────────────────────────────────────
    def _base(self) -> QImage | None:
        return self._src if self._src is not None else self._prev

    def _scale(self) -> float:
        img = self._base()
        if img is None:
            return 1.0
        fit = min(self.width() / img.width(), self.height() / img.height())
        return fit * self.zoom

    def _image_rect(self) -> QRectF:
        """Rectangle (coordonnées de la vue) où l'image source est dessinée."""
        img = self._base()
        s = self._scale()
        w, h = img.width() * s, img.height() * s
        if self.center is None or self.zoom <= 1.0:
            return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
        x = self.width() / 2 - self.center.x() * s
        y = self.height() / 2 - self.center.y() * s
        # pas de vide inutile sur les bords
        x = min(0, max(self.width() - w, x)) if w > self.width() else (self.width() - w) / 2
        y = min(0, max(self.height() - h, y)) if h > self.height() else (self.height() - h) / 2
        return QRectF(x, y, w, h)

    def _view_to_image(self, p: QPointF) -> QPointF:
        r = self._image_rect()
        s = self._scale()
        return QPointF((p.x() - r.x()) / s, (p.y() - r.y()) / s)

    def _image_for_side(self, x: float) -> QImage | None:
        if self.mode == MODE_SOURCE or self._prev is None:
            return self._src
        if self.mode == MODE_PREVIEW:
            return self._prev
        return self._src if x < self.split * self.width() else self._prev

    # ── dessin ──────────────────────────────────────────────
    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#1b1b1f"))
        img = self._base()
        if img is None:
            if self._placeholder is not None and not self._placeholder.isNull():
                pm = self._placeholder
                p.drawPixmap(int((self.width() - pm.width()) / 2), int((self.height() - pm.height()) / 2) - 8, pm)
            p.setPen(QColor("#8a8a8a"))
            p.drawText(self.rect().adjusted(6, 0, -6, -10), Qt.AlignHCenter | Qt.AlignBottom | Qt.TextWordWrap,
                       self._text)
            return
        r = self._image_rect()
        smooth = self._scale() < 2.0
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, smooth)
        if self.mode == MODE_COMPARE and self._prev is not None:
            sx = self.split * self.width()
            p.save()
            p.setClipRect(QRectF(0, 0, sx, self.height()))
            p.drawImage(r, self._src)
            p.restore()
            p.save()
            p.setClipRect(QRectF(sx, 0, self.width() - sx, self.height()))
            p.drawImage(r, self._prev)
            p.restore()
            p.setPen(QPen(QColor(255, 255, 255, 230), 2))
            p.drawLine(QPointF(sx, 0), QPointF(sx, self.height()))
            p.setBrush(QColor(107, 92, 255, 235))
            p.setPen(QPen(QColor("white"), 1.5))
            p.drawEllipse(QPointF(sx, self.height() / 2), 11, 11)
            p.setFont(QFont(p.font().family(), 8, QFont.Weight.Bold))
            p.drawText(QRectF(sx - 11, self.height() / 2 - 11, 22, 22), Qt.AlignCenter, "◀▶")
            self._tag(p, self._src_label, left=True)
            self._tag(p, self._prev_label, left=False)
        else:
            shown = self._prev if (self.mode == MODE_PREVIEW and self._prev is not None) else self._src
            p.drawImage(r, shown)
            self._tag(p, self._prev_label if shown is self._prev and shown is not self._src else self._src_label,
                      left=True)
        if self.zoom > 1.0:
            p.setPen(QColor("#ddd"))
            p.setFont(QFont(p.font().family(), 8))
            p.drawText(QRectF(6, self.height() - 20, 60, 16), Qt.AlignLeft | Qt.AlignVCenter, f"×{self.zoom:.1f}")
        if self.loupe and self._mouse is not None and self.rect().contains(self._mouse.toPoint()):
            self._draw_loupe(p, r)

    def _tag(self, p: QPainter, text: str, *, left: bool) -> None:
        p.setFont(QFont(p.font().family(), 8, QFont.Weight.Bold))
        w = p.fontMetrics().horizontalAdvance(text) + 10
        x = 6 if left else self.width() - w - 6
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(16, 16, 20, 190))
        p.drawRoundedRect(QRectF(x, 6, w, 17), 4, 4)
        p.setPen(QColor("#eee"))
        p.drawText(QRectF(x, 6, w, 17), Qt.AlignCenter, text)

    def _draw_loupe(self, p: QPainter, r: QRectF) -> None:
        m = self._mouse
        img = self._image_for_side(m.x())
        if img is None:
            return
        radius = 60 if self._compact else 110
        f = 3.0
        # le rectangle de l'image, agrandi ×3 autour du curseur
        target = QRectF(m.x() + (r.x() - m.x()) * f, m.y() + (r.y() - m.y()) * f, r.width() * f, r.height() * f)
        s = target.width() / img.width()
        clip = QPainterPath()
        clip.addEllipse(m, radius, radius)
        p.save()
        p.setClipPath(clip)
        p.fillRect(QRectF(m.x() - radius, m.y() - radius, 2 * radius, 2 * radius), QColor("#111"))
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, s < 2.0)
        p.drawImage(target, img)
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 220), 2))
        p.drawEllipse(m, radius, radius)

    # ── souris ──────────────────────────────────────────────
    def _near_split(self, x: float) -> bool:
        return self.mode == MODE_COMPARE and self._prev is not None and abs(x - self.split * self.width()) <= 9

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if self._base() is None:
            return
        pos = ev.position()
        if ev.button() == Qt.MouseButton.LeftButton:
            if self._near_split(pos.x()):
                self._drag = "split"
            else:
                self._drag = "pan"
                self._drag_from = pos
                r = self._image_rect()
                s = self._scale()
                self._center_from = QPointF((self.width() / 2 - r.x()) / s, (self.height() / 2 - r.y()) / s)

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        pos = ev.position()
        self._mouse = pos
        if self._drag == "split":
            self.split = min(1.0, max(0.0, pos.x() / max(1, self.width())))
        elif self._drag == "pan" and self.zoom > 1.0:
            s = self._scale()
            d = pos - self._drag_from
            self.center = QPointF(self._center_from.x() - d.x() / s, self._center_from.y() - d.y() / s)
            self.view_changed.emit(self.zoom, self.center)
        cursor = Qt.CursorShape.SplitHCursor if self._near_split(pos.x()) or self._drag == "split" else (
            Qt.CursorShape.ClosedHandCursor if self._drag == "pan" and self.zoom > 1.0 else
            Qt.CursorShape.CrossCursor if self.loupe else Qt.CursorShape.ArrowCursor)
        self.setCursor(cursor)
        self.update()

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802
        was = self._drag
        self._drag = None
        moved = (ev.position() - self._drag_from).manhattanLength() if was == "pan" else 99
        if self._compact and was == "pan" and moved < 5 and ev.button() == Qt.MouseButton.LeftButton:
            self.expand_requested.emit()      # un simple clic sur l'image l'ouvre en grand

    def leaveEvent(self, _ev) -> None:  # noqa: N802
        self._mouse = None
        self.update()

    def mouseDoubleClickEvent(self, ev) -> None:  # noqa: N802
        if not self._compact:
            self.reset_view()

    def wheelEvent(self, ev) -> None:  # noqa: N802
        if self._base() is None:
            return
        pos = ev.position()
        before = self._view_to_image(pos)
        step = 1.25 if ev.angleDelta().y() > 0 else 1 / 1.25
        self.zoom = min(16.0, max(1.0, self.zoom * step))
        if self.zoom == 1.0:
            self.center = None
        else:
            s = self._scale()
            # garder sous le curseur le même point de l'image
            self.center = QPointF(before.x() - (pos.x() - self.width() / 2) / s,
                                  before.y() - (pos.y() - self.height() / 2) / s)
        self.update()
        self.view_changed.emit(self.zoom, self.center)
        ev.accept()


class CompareOverlay(QWidget):
    """La vue en grand, par-dessus la fenêtre : un clic à côté de l'image ou Échap la referme."""

    def __init__(self, source: CompareView, host: QWidget) -> None:
        super().__init__(host)
        self._host = host
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("background: rgba(0, 0, 0, 205);")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.view = CompareView(self, compact=False)
        self.view.setStyleSheet("")
        self.view.copy_state_from(source)
        host.installEventFilter(self)
        self._fit()
        self.show()
        self.raise_()
        self.setFocus()

    def _fit(self) -> None:
        self.setGeometry(self._host.rect())
        m = 36
        r = self.rect().adjusted(m, m, -m, -m)
        img = self.view._base()
        if img is not None:   # la vue épouse l'image : tout le reste est « à côté »
            k = min(r.width() / img.width(), r.height() / img.height())
            w, h = int(img.width() * k), int(img.height() * k)
            r.setRect(r.x() + (r.width() - w) // 2, r.y() + (r.height() - h) // 2, w, h)
        self.view.setGeometry(r)

    def eventFilter(self, obj, ev) -> bool:  # noqa: N802
        if obj is self._host and ev.type() == ev.Type.Resize:
            self._fit()
        return False

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if not self.view.geometry().contains(ev.position().toPoint()):
            self.close()

    def keyPressEvent(self, ev) -> None:  # noqa: N802
        if ev.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(ev)

    def closeEvent(self, ev) -> None:  # noqa: N802
        self._host.removeEventFilter(self)
        super().closeEvent(ev)
        self.deleteLater()


def open_overlay(source: CompareView, anchor: QWidget) -> CompareOverlay | None:
    if source.source_image() is None:
        return None
    host = anchor.window()
    return CompareOverlay(source, host)


class CompareWindow(QDialog):
    """La même vue, en grand."""

    def __init__(self, source: CompareView, title: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        self.view = CompareView(self, compact=False)
        self.view.copy_state_from(source)
        lay.addWidget(self.view)
        scr = self.screen().availableGeometry() if self.screen() else None
        if scr is not None:
            self.resize(int(scr.width() * 0.8), int(scr.height() * 0.85))


def placeholder_icon(style: QStyle | None, sp: QStyle.StandardPixmap) -> QPixmap | None:
    if style is None:
        return None
    pm = style.standardIcon(sp).pixmap(64, 64)
    return None if pm.isNull() else pm


# ── rendu d'une image au niveau choisi (TRACE-I), hors du fil de l'interface ──
from PySide6.QtCore import QThread  # noqa: E402

_TI = None
_DEVICE = None


class RenderPreviewWorker(QThread):
    """Encode puis décode l'image comme le vrai encodeur, sans rien écrire sur le disque."""

    done = Signal(object, int, str, float)     # QImage, octets de la notice, clé, secondes
    failed = Signal(str, str)                  # message, clé

    def __init__(self, path: str, profile: str, key: str, parent=None) -> None:
        super().__init__(parent)
        self.path, self.profile, self.key = path, profile, key

    def run(self) -> None:
        import time

        global _TI, _DEVICE
        try:
            t0 = time.perf_counter()
            if _TI is None:
                from pnakotus.pnak_proxy_preview import load_trace_i_runtime

                _TI = load_trace_i_runtime()
                _DEVICE = _TI.pick_device()
            from PIL import Image

            img = _TI.open_upright(self.path)
            master = _TI.clamp_master(img)
            data, _, _info = _TI.encode_image(master, _TI.profile_for_mode(self.profile), _DEVICE,
                                              orig_name=Path(self.path).name, verbose=False)
            rec = _TI.decode_bytes_image(data, _DEVICE).convert("RGB")
            q = QImage(rec.tobytes(), rec.width, rec.height, rec.width * 3, QImage.Format.Format_RGB888).copy()
            self.done.emit(q, len(data), self.key, time.perf_counter() - t0)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}", self.key)


class DecodePreviewWorker(QThread):
    """Décode une notice TRACE-I en mémoire (rien n'est écrit) pour l'afficher dans la vue."""

    done = Signal(object, str, float)          # QImage, clé, secondes
    failed = Signal(str, str)

    def __init__(self, notice: str, key: str, parent=None) -> None:
        super().__init__(parent)
        self.notice, self.key = notice, key

    def run(self) -> None:
        import time

        global _TI, _DEVICE
        try:
            t0 = time.perf_counter()
            if _TI is None:
                from pnakotus.pnak_proxy_preview import load_trace_i_runtime

                _TI = load_trace_i_runtime()
                _DEVICE = _TI.pick_device()
            rec = _TI.decode_bytes_image(Path(self.notice).read_bytes(), _DEVICE).convert("RGB")
            q = QImage(rec.tobytes(), rec.width, rec.height, rec.width * 3, QImage.Format.Format_RGB888).copy()
            self.done.emit(q, self.key, time.perf_counter() - t0)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}", self.key)
