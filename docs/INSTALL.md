# Installation

## Windows

Unzip the release where Pnakotus should live (for example `D:\Pnakotus`), then double-click
**`Installer Pnakotus.bat`**. Same thing from a terminal:

```powershell
.\scripts\install.ps1                      # asks which optional packs to add
.\scripts\install.ps1 -Packs video,comics  # no questions
.\scripts\install.ps1 -All                 # everything
```

What it does, in order (everything is logged to `install.log`):

1. **Python 3.10** — uses `py -3.10` if installed; otherwise downloads [uv](https://github.com/astral-sh/uv)
   (SHA-256 checked) into `tools/uv/`, which installs a private Python 3.10 into `tools/python/`. Nothing is
   installed system-wide.
2. **`scripts/setup.ps1`** — creates `.venv`, installs torch 2.6 (CUDA if an NVIDIA GPU is found, else CPU), then
   `requirements.txt` with the reference versions of `constraints.txt` (the ones the codec results were
   measured with; change them only together with new measurements).
3. **`scripts/install_tools.py`** — downloads the tools and models listed in `tools/install-sources.yaml`:
   fixed versions (release tags, commit refs), SHA-256 checked when known, https only. Git is not needed.
4. **Shortcuts** — `Pnakotus` on the Desktop, in the Start menu and in the install folder.

Run it again at any time: what is already installed is kept, so an interrupted install resumes.

### Packs

| Pack | Content | Size |
|------|---------|------|
| core (always) | Python + PyTorch, MS-ILLM (TRACE-I, B, C, D, E), MOSS audio (TRACE-A), DBNet text detector (TRACE-C lettering), FFmpeg, Typst, Poppler, Zstandard, Node.js (Paper Data) | ~6 GB |
| video | FlashVSR v1.1 (TRACE-V upscaling), RIFE, Real-ESRGAN | ~7 GB |
| comics | llama-server + Gemma vision model, SAM 2.1, full manga-image-translator (advanced TRACE-C) | ~14 GB |
| office | Lists the tools to install by hand (below) | — |

Add a pack later: `.\scripts\install.ps1 -SkipPython -Packs video`

Recommended: an NVIDIA GPU (FlashVSR needs CUDA; the other models run on CPU, slowly).

### Optional tools installed by hand

| Tool | Used for | Destination |
|------|----------|-------------|
| jbig2enc `jbig2.exe` | smaller black and white backgrounds in TRACE-D (PNG otherwise) | `tools/jbig2/jbig2.exe` |
| LibreOffice portable | TRACE-D on Office files (TRACE-T handles them losslessly anyway) | `tools/libreoffice/App/libreoffice/program/soffice.exe` |
| Tesseract | fallback OCR for TRACE-D | `tools/tesseract/tesseract.exe` |
| Calibre `ebook-convert.exe` | MOBI/AZW books, PDF output of TRACE-E | `tools/calibre/ebook-convert.exe` |

## Linux and macOS

```bash
./scripts/install.sh                   # core
./scripts/install.sh --packs video     # + optional packs
./pnakotus.sh
```

`install.sh` (Python 3.10 to 3.12) creates `.venv`, installs `requirements.txt` with `constraints.txt` and runs
`scripts/install_tools.py`, which fetches the models and the Linux / macOS builds it knows. The other tools come
from the system:

| System | Command |
|--------|---------|
| Debian / Ubuntu | `sudo apt install ffmpeg zstd poppler-utils jbig2enc libreoffice tesseract-ocr calibre nodejs` |
| macOS (Homebrew) | `brew install ffmpeg zstd poppler jbig2enc tesseract node typst` and `brew install --cask libreoffice calibre` |

Typst: [releases](https://github.com/typst/typst/releases) or `cargo install typst-cli`.

Tool paths in `tools/manifest.yaml` are written the Windows way (`zstd/zstd.exe`). On Linux and macOS, Pnakotus
looks for the same binary without `.exe` in `tools/`, then in the `PATH` (and in `/Applications` for LibreOffice
and Calibre on macOS). Only the codecs you use need their tools.

## Output folder

Everything Pnakotus produces goes to one folder, `OUTPUTS/` next to the program by default:

- `encoded/` — notices, `decoded/` — restored files, `archived/` — archives
- `paper_prints/` — Paper Data pages (PDF), `paper_scans/` — scans, `paper_restored/` — files read back from scans
- `_internal/` — queues, logs and work files: nothing to look for there

Change it in the app: **ADVANCED → Output folder** (taken into account at the next start; existing files stay
where they are). The `PNAKOTUS_OUTPUTS` environment variable overrides it.

## Paper Data

Printing: open the generated PDF and print it **at 100 % (actual size), without "fit to page"**. Scanning:
600 dpi, grayscale, the whole sheet with its four corner marks; drop the scans (images, multipage TIFF or scanner
PDF) into the RESTORE list.

The page codec ships in `tools/paper-data/` (built from the Paper Data project, see `VERSION.txt`). To update it:

```bash
node /path/to/PAPER-DATA/tools/build-files-cli.mjs tools/paper-data
```

## Licenses

- Pnakotus code: **MIT** (`LICENSE`)
- Tools and models: see `THIRD_PARTY_NOTICES.md` (MS-ILLM weights: non-commercial)
