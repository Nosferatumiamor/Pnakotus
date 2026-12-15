"""Miniature ou icône pour l'aperçu latéral."""

from __future__ import annotations

from pnakotus.i18n import tr

from pathlib import Path

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QImageReader, QMouseEvent, QPixmap
from PySide6.QtWidgets import QLabel, QStyle

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif"}
SIDEBAR_PREVIEW_MAX_SIDE = 256
OVERLAY_PREVIEW_MAX_SIDE = 2048
_VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".wmv", ".flv", ".mpeg", ".mpg"}
_AUDIO_EXTS = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".wma"}
_DOC_EXTS = {".pdf", ".doc", ".docx", ".odt", ".txt", ".md", ".rtf", ".epub"}


def resolve_file_path(file_row: dict) -> Path | None:
    full = file_row.get("full_path")
    if full:
        p = Path(str(full))
        if p.is_file():
            return p
    parent = file_row.get("path")
    name = file_row.get("name")
    if parent and name:
        p = Path(str(parent)) / str(name)
        if p.is_file():
            return p
    return None


def load_image_proxy(path: Path | str, *, max_side: int = SIDEBAR_PREVIEW_MAX_SIDE) -> QPixmap | None:
    """Charge une miniature sans décoder l'image source en pleine résolution."""
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    if not reader.canRead():
        return None
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > max_side:
        w, h = size.width(), size.height()
        if w >= h:
            nw = max_side
            nh = max(1, int(h * max_side / w))
        else:
            nh = max_side
            nw = max(1, int(w * max_side / h))
        reader.setScaledSize(QSize(nw, nh))
    image = reader.read()
    if image.isNull():
        return None
    return QPixmap.fromImage(image)


class PreviewThumbLabel(QLabel):
    """Zone fixe : miniature image ou icône selon le type."""

    preview_clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("previewThumb")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(120)
        self.setMaximumHeight(160)
        self._source_pixmap: QPixmap | None = None
        self.clear_preview()

    def source_pixmap(self) -> QPixmap | None:
        return self._source_pixmap

    def clear_preview(self) -> None:
        self._source_pixmap = None
        self.setPixmap(QPixmap())
        self.setText("—")
        self.setToolTip("")
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def show_file(self, file_row: dict | None, *, style: QStyle | None = None) -> None:
        if not file_row:
            self.clear_preview()
            return

        if file_row.get("entry_kind") == "folder":
            self._show_icon(style, QStyle.StandardPixmap.SP_DirIcon, "Dossier")
            return

        path = resolve_file_path(file_row)
        suffix = path.suffix.lower() if path else ""
        type_letter = str(file_row.get("type", "")).upper()

        if path and suffix in _IMAGE_EXTS:
            pix = load_image_proxy(path, max_side=SIDEBAR_PREVIEW_MAX_SIDE)
            if pix is not None and not pix.isNull():
                self._source_pixmap = pix
                self.setText("")
                self.setToolTip(tr('{0}\nCliquer pour agrandir').format(path))
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                self._apply_scaled()
                return

        if path and suffix in _VIDEO_EXTS:
            self._show_icon(style, QStyle.StandardPixmap.SP_MediaPlay, "Vidéo", path)
            return
        if (path and suffix in _AUDIO_EXTS) or type_letter == "A":
            self._show_icon(style, QStyle.StandardPixmap.SP_MediaVolume, "Audio", path)
            return
        if suffix in _DOC_EXTS or type_letter in ("B", "D"):
            self._show_icon(style, QStyle.StandardPixmap.SP_FileDialogDetailedView, "Document", path)
            return
        if type_letter in ("V", "Q"):
            self._show_icon(style, QStyle.StandardPixmap.SP_MediaPlay, "Vidéo", path)
            return
        if type_letter == "I":
            self._show_icon(style, QStyle.StandardPixmap.SP_FileDialogContentsView, "Image", path)
            return

        self._show_icon(style, QStyle.StandardPixmap.SP_FileIcon, "Fichier", path)

    def _show_icon(
        self,
        style: QStyle | None,
        sp: QStyle.StandardPixmap,
        label: str,
        path: Path | None = None,
    ) -> None:
        if style is not None:
            pix = style.standardIcon(sp).pixmap(72, 72)
            if not pix.isNull():
                self._source_pixmap = pix
                self.setText("")
                self._apply_scaled()
            else:
                self._source_pixmap = None
                self.setPixmap(QPixmap())
                self.setText(label)
        else:
            self._source_pixmap = None
            self.setPixmap(QPixmap())
            self.setText(label)
        self.setToolTip(str(path) if path else label)

    def _apply_scaled(self) -> None:
        if self._source_pixmap is None or self._source_pixmap.isNull():
            return
        w = max(40, self.width() - 16)
        h = max(40, self.maximumHeight() - 16)
        scaled = self._source_pixmap.scaled(
            w,
            h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        super().setPixmap(scaled)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._source_pixmap is not None and not self._source_pixmap.isNull():
            self._apply_scaled()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._source_pixmap is not None
            and not self._source_pixmap.isNull()
        ):
            self.preview_clicked.emit()
            return
        super().mousePressEvent(event)
