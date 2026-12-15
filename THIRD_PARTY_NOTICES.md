# Third-party notices

Pnakotus application code is licensed under the MIT License (see `LICENSE`).

External tools in `tools/` are **not** covered by MIT. Each retains its own license.
Install them with `Installer Pnakotus.bat` (or `scripts/install.sh`) — sources, pinned versions and SHA-256 in `tools/install-sources.yaml`.

`tools/paper-data/` is built from the Paper Data project (same author, no third-party code) and is covered by the Pnakotus license.

| Tool | Used by | Typical license | Install |
|------|---------|-----------------|---------|
| FFmpeg / FFprobe | TRACE-V | LGPL/GPL (build-dependent) | auto |
| Real-ESRGAN ncnn | TRACE-V (fallback), TRACE-C | BSD | auto |
| RIFE ncnn | TRACE-V | MIT | auto |
| Poppler | TRACE-B | GPL | auto |
| liblzma (XZ, through Python's lzma) | TRACE-B, D, E, T | 0BSD / public domain | built into Python |
| pyppmd (PPMd, 7-Zip variant H) | TRACE-E (book text) | LGPL-2.1-or-later | pip |
| Zstandard | TRACE-X | BSD/GPL | auto |
| jbig2enc | TRACE-D (optional, PNG otherwise) | Apache-2.0 | manual |
| Typst | TRACE-B, TRACE-D | Apache-2.0 | auto |
| LibreOffice | TRACE-D on Office files (optional) | MPL/LGPL | manual |
| Tesseract | TRACE-D | Apache-2.0 | manual |
| Calibre | MOBI/AZW books, TRACE-E PDF output (optional) | GPL-3.0 | manual |
| Node.js (portable) | PAPER DATA tab (runs `tools/paper-data/`) | MIT | auto |
| uv (Astral) | installs Python 3.10 when missing | MIT / Apache-2.0 | auto |
| llama.cpp / Gemma VLM | TRACE-C | MIT / model terms | setup_vlm.ps1 |
| SAM 2.1 | TRACE-C | Apache-2.0 | setup_sam2.ps1 |
| manga-image-translator — DBNet text detector + weights | TRACE-C lettering layer | GPL-3.0 | auto |
| manga-image-translator — full dependencies (MIT inpainting) | TRACE-C advanced | GPL-3.0 | comics pack |
| MS-ILLM (Meta NeuralCompression) — code | TRACE-I, B, C, D, E | MIT | auto |
| MS-ILLM — model weights | TRACE-I, B, C, D, E | **CC-BY-NC 4.0 (non-commercial use only)** | auto (downloaded from Meta) |
| YuNet face detector (OpenCV Zoo) | TRACE-I | MIT | auto |
| MediaPipe palm detector (OpenCV Zoo) | TRACE-I | Apache-2.0 | auto |
| FlashVSR v1.1 — weights (incl. Wan2.1 VAE) | TRACE-V | Apache-2.0 | auto |
| ComfyUI-FlashVSR_Ultra_Fast — inference code | TRACE-V | GPL-3.0 | video pack |
| MOSS-Audio-Tokenizer-Nano | TRACE-A, TRACE-V | Apache-2.0 | auto |
| PyTorch, CompressAI, transformers | all neural codecs | BSD / Apache-2.0 | pip |
| PyMuPDF (MuPDF) | TRACE-B, TRACE-D | **AGPL-3.0** | pip |
| PySide6 (Qt for Python) | user interface | LGPL-3.0 | pip |

**Non-commercial notice.** The MS-ILLM weights used by TRACE-I are licensed CC-BY-NC 4.0 by Meta.
Pnakotus itself is MIT, but image notices produced and restored with these weights may not be used
for commercial purposes. The weights are never stored in this repository: the installer downloads them
from Meta's servers.

When distributing a bundle that includes GPL binaries (FFmpeg GPL build, Poppler, etc.),
provide corresponding source offers and license texts as required by those licenses.

