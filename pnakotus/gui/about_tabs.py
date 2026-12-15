"""Onglets info : licences, support."""

from __future__ import annotations

from pnakotus.i18n import tr

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QFrame, QLabel, QScrollArea, QTextEdit, QVBoxLayout, QWidget

_LICENSES_HTML = tr("""
<h2 style="color:#e0e0e0; margin-top:0;">About Pnakotus</h2>
<p style="color:#999; line-height:1.45; font-style:italic;">
Made by Grom with ChatGPT, Claude and Cursor.
</p>

<h3 style="color:#c9c9c9;">Reference hardware</h3>
<p style="color:#bbb; line-height:1.45;">
This software has been tested on a workstation equipped with an
<strong>NVIDIA GeForce RTX&nbsp;3060</strong> (12&nbsp;GB dedicated VRAM),
<strong>32&nbsp;GB</strong> system RAM, and a primary <strong>NVMe SSD</strong> system drive.
MS-ILLM (TRACE-I), FlashVSR (TRACE-V), MOSS audio (TRACE-A), the DBNet text detector (TRACE-C)
and the optional vision model (llama-server with GPU layers) were exercised on this configuration.
</p>
<p style="color:#bbb; line-height:1.45;">
<em>We cannot guarantee correct operation, performance, or stability on other hardware
configurations.</em>
</p>

<h3 style="color:#c9c9c9;">Licensing</h3>
<p style="color:#bbb; line-height:1.45;">
The Pnakotus application code is distributed under the <strong>MIT License</strong>.
Pnakotus is intended as an open archival technology: its notice formats are documented and may be
independently implemented by any individual or organization.
</p>
<p style="color:#bbb; line-height:1.45;">
Tools and models are not part of this repository: the installer downloads them from their official
sources, and each one remains subject to its own license (see THIRD_PARTY_NOTICES.md).
</p>
<p style="color:#d9b36c; line-height:1.45;">
<strong>Non-commercial notice.</strong> The MS-ILLM image model weights (used by TRACE-I and the codecs
built on it) are licensed CC&nbsp;BY-NC&nbsp;4.0 by Meta: notices produced and restored with them may not
be used for commercial purposes.
</p>

<h3 style="color:#c9c9c9;">Acknowledgements</h3>
<p style="color:#bbb; line-height:1.45;">
Pnakotus relies on a number of free and open-source projects and openly published models. The author
gratefully acknowledges the individuals, teams and communities whose work made them available.
</p>

<h4 style="color:#b0b0b0;">Models</h4>
<ul style="color:#bbb; line-height:1.5;">
<li><strong>Matthew Muckley</strong> and Meta FAIR (MS-ILLM, NeuralCompression — TRACE-I image compression) — code MIT, weights CC BY-NC 4.0.</li>
<li><strong>Junhao Zhuang</strong> and the FlashVSR authors (FlashVSR v1.1, with the Wan2.1 VAE — TRACE-V upscaling) — Apache 2.0; <strong>lihaoyun6</strong> (FlashVSR Ultra Fast inference code) — GPL-3.0.</li>
<li><strong>OpenMOSS</strong> team (MOSS-Audio-Tokenizer-Nano — TRACE-A audio) — Apache 2.0.</li>
<li><strong>zyddnys</strong> and contributors (manga-image-translator: DBNet text detector for the TRACE-C lettering layer, MIT inpainting) — GPL-3.0.</li>
<li>OpenCV Zoo: <strong>YuNet</strong> face detector (MIT) and <strong>MediaPipe</strong> palm detector (Apache 2.0) — TRACE-I detail protection.</li>
<li><strong>Xintao Wang</strong> and contributors (Real-ESRGAN, fallback upscaler) — BSD 3-Clause; <strong>nihui</strong> (RIFE ncnn Vulkan, frame interpolation) — MIT.</li>
<li>Optional, TRACE-C advanced: <strong>Google</strong> Gemma&nbsp;4 vision model (Gemma terms), <strong>Meta</strong> SAM&nbsp;2.1 (Apache 2.0), <strong>ggml-org</strong> llama.cpp (MIT).</li>
</ul>

<h4 style="color:#b0b0b0;">Tools and libraries</h4>
<ul style="color:#bbb; line-height:1.5;">
<li><strong>Fabrice Bellard</strong> and the FFmpeg community (FFmpeg, FFprobe) — LGPL/GPL.</li>
<li><strong>Laurenz Mädje</strong>, <strong>Martin Haug</strong> and the Typst contributors (Typst — page reconstruction for TRACE-B and TRACE-D) — Apache 2.0.</li>
<li>Poppler contributors (pdftohtml, page layout for TRACE-B) — GPL; Artifex (PyMuPDF / MuPDF) — AGPL-3.0.</li>
<li><strong>Yann Collet</strong>, Meta and contributors (Zstandard, TRACE-X archives) — BSD.</li>
<li><strong>Lasse Collin</strong> and the XZ Utils / liblzma contributors (text compression in TRACE-B, D, E, T) — 0BSD / public domain.</li>
<li>InterDigital AI Lab (CompressAI — reading older TRACE-I notices) — BSD 3-Clause Clear.</li>
<li>The PyTorch, torchvision, torchaudio, Transformers, OpenCV, NumPy and Pillow projects — BSD / Apache 2.0 / MIT-CMU.</li>
<li>The Qt Company and Qt for Python (PySide6, user interface) — LGPL-3.0.</li>
<li>OpenJS Foundation (Node.js, Paper Data) — MIT; <strong>Astral</strong> (uv, Python installation) — MIT / Apache 2.0.</li>
<li>Optional: The Document Foundation (LibreOffice) — MPL 2.0; Tesseract OCR contributors — Apache 2.0; <strong>Kovid Goyal</strong> (Calibre) — GPL-3.0; jbig2enc contributors — Apache 2.0.</li>
</ul>

<h4 style="color:#b0b0b0;">Special recognition</h4>
<ul style="color:#bbb; line-height:1.5;">
<li><strong>Oleh Yuschuk</strong>, creator of PaperBack, whose work inspired the paper side of Pnakotus (PaperBack itself is no longer used).</li>
</ul>

<h3 style="color:#c9c9c9;">Notice</h3>
<p style="color:#bbb; line-height:1.45;">
All third-party software and models remain the intellectual property of their respective authors and are
used under the terms of their original licenses. Full license texts are available from the respective
projects.
</p>
""")


def build_licenses_panel() -> QWidget:
    """Panneau droit : texte licences & remerciements (scrollable)."""
    root = QWidget()
    layout = QVBoxLayout(root)
    layout.setContentsMargins(4, 8, 8, 8)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)

    body = QWidget()
    body_layout = QVBoxLayout(body)
    body_layout.setContentsMargins(12, 8, 12, 12)

    text = QTextEdit()
    text.setReadOnly(True)
    text.setFrameShape(QFrame.Shape.NoFrame)
    text.setHtml(_LICENSES_HTML)
    text.setFont(QFont("Segoe UI", 10))
    body_layout.addWidget(text)

    scroll.setWidget(body)
    layout.addWidget(scroll)
    return root


def build_support_tab() -> QWidget:
    root = QWidget()
    layout = QVBoxLayout(root)
    layout.setContentsMargins(24, 24, 24, 24)
    layout.setAlignment(Qt.AlignTop)

    title = QLabel(tr("Support"))
    title.setObjectName("title")
    layout.addWidget(title)

    hint = QLabel(
        tr("Donations and community support links will appear here in a future release.")
    )
    hint.setObjectName("muted")
    hint.setWordWrap(True)
    layout.addWidget(hint)

    donate = QLabel(tr('<a href="#" style="color:#555;">Donate (coming soon)</a>'))
    donate.setObjectName("muted")
    donate.setTextFormat(Qt.RichText)
    donate.setOpenExternalLinks(False)
    donate.setEnabled(False)
    donate.setToolTip(tr("Placeholder — not available yet"))
    layout.addWidget(donate)

    layout.addStretch(1)
    return root
