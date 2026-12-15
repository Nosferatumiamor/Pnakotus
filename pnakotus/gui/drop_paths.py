"""Chemins extraits d'un glisser-déposer (Explorateur Windows, etc.)."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDropEvent


def paths_from_drop(event: QDropEvent) -> list[str]:
    """Retourne les chemins locaux déposés (URLs, uri-list, texte)."""
    md = event.mimeData()
    paths: list[str] = []

    if md.hasUrls():
        for url in md.urls():
            if isinstance(url, QUrl) and url.isLocalFile():
                local = url.toLocalFile()
                if local:
                    paths.append(local)

    if not paths and md.hasText():
        for raw in md.text().replace("\r\n", "\n").split("\n"):
            chunk = raw.strip().strip('"')
            if chunk and Path(chunk).exists():
                paths.append(chunk)

    # uri-list brut (certains drag Windows)
    if not paths and md.hasFormat("text/uri-list"):
        raw = bytes(md.data("text/uri-list")).decode("utf-8", errors="replace")
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            url = QUrl(line)
            if url.isLocalFile():
                paths.append(url.toLocalFile())

    return paths
