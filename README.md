# Pnakotus

<p align="center"><img src="docs/img/banner.jpg" alt="Pnakotus — Generative Compression" width="480"></p>

Experimental AI-powered generative compression for long-term cold storage.

Pnakotus is an experimental research project exploring generative compression. It uses AI models to encode digital media into compact semantic representations that can later be reconstructed into faithful approximations of the original content.

Pnakotus is a proposal in the lineage of [PaperBack](https://www.ollydbg.de/Paperbak/), the paper backup tool by Oleh Yuschuk, author of OllyDbg, from which it draws much of its inspiration. Its aim is to make it possible to back up computer data on paper with ordinary printers, as cold, offline archives that need no power, no drive and no network to survive, and soon on **microfilm** too: Kodak has announced that it is restarting microfilm production from 2027, precisely for long-term archiving. Since V2, the paper side runs on Paper Data, Pnakotus's own page codec.

## Works with an ordinary printer and scanner

> **Print at 360 dpi · scan at 600 dpi in grayscale · plain A4 paper.** No special hardware.

> [!WARNING]
> # ⚠️ Print in HIGH quality
>
> **In the print dialog, open the printer's own settings (*More settings* / *Autres paramètres*, *Properties*…) and set the print quality to *High*.** At the default *Standard* quality the dots come out too pale and blurred, and the scan cannot read the page back. Pnakotus already asks the printer for its highest resolution and black ink only, but many drivers keep their own quality setting. Use plain, opaque paper: very thin, almost see-through paper reads much worse.

| | What Paper Data needs | Tested with |
|---|---|---|
| **Printer** | Any inkjet or laser printing at **360 dpi or more**, black ink, printed **at 100 % (actual size)** | An entry-level mono inkjet (Epson ET-M1120) |
| **Scanner** | Any flatbed scanning at **600 dpi, 8-bit grayscale**, the whole sheet with its four corner marks | An entry-level USB flatbed (Canon CanoScan LiDE 400) |
| **Paper** | Plain A4 office paper | Ordinary office paper |

| Density setting | Dots per inch on paper | Per A4 page | Max per print |
|---|---|---|---|
| **Safe (default)** — read flat, folded and crumpled | 180 | ≈ 184 KB | 51 pages ≈ 9 MB |
| Maximum — read flat, little margin | 180 | ≈ 197 KB | 51 pages |
| Wide margin, for worn or pale printers | 120 / 90 | ≈ 82 / 45 KB | 117 / 212 pages |

Each dot is drawn as 2 × 2 printer pixels at 360 dpi, and read back at 600 dpi: an ordinary office scanner has plenty of margin. Pages can be scanned in any order, upside down, or one at a time: Pnakotus tells you which pages of a print are still missing. Before laying out a large print, it says how many sheets it will take and asks for confirmation beyond 20 pages.

## Why?

Digital preservation is becoming increasingly important.

Every photo, email, PDF, audio file and video stored on a drive or in the cloud consumes storage space and energy. Most people accumulate thousands of files that are rarely accessed but remain permanently stored.

Pnakotus explores whether AI compression can dramatically reduce the footprint of these archives. The goal is not to replace SSDs, cloud storage or LTO tapes, but to investigate a lightweight archival format that is inexpensive, durable and easy to duplicate.

Paper is one possible destination. Under proper archival conditions it requires no electricity, lasts for decades or centuries and relies on mature, widely available printing technologies.

## The idea

Instead of preserving every bit of the original file, Pnakotus stores only the information needed to reconstruct it.

Each media is analyzed by AI models that generate a compact representation called a Notice. Reconstruction tools then use generative models, upscalers and restoration algorithms to rebuild a version that remains as faithful as possible to the original.

The objective is not lossless compression but to push beyond the limits of conventional codecs.

## Why AI compression?

Conventional codecs such as JPEG XL, AVIF and modern video formats are extremely efficient.

Pnakotus follows a different approach. Instead of compressing pixels or samples, it compresses information that an AI can later reconstruct.

Like every lossy codec, this process may introduce artifacts or alter fine details. The objective is to preserve perceived quality while achieving compression ratios that traditional codecs cannot realistically reach.

## Digital archives

Although originally designed for paper storage, Pnakotus is not tied to any storage medium.

A Notice can be stored on a hard drive, in the cloud, on optical media or on paper. Smaller archives are easier to duplicate, synchronize and preserve over time while reducing storage costs and energy consumption.

Paper is simply the most ambitious application of the project, not its only purpose.

## Cold storage on paper

Pnakotus prints its Notices with **Paper Data**: dense A4 pages of black and white dots, printed on an ordinary inkjet and read back with a 600 dpi flatbed scanner. A page carries about 180 KB at the safe setting (read flat, folded and crumpled in real tests), several files share the same sheets with their names and checksums, and parity blocks spread across the sheets make up for folds, stains or a missing part of a page. The files of a print are compressed together (solid LZMA) when it saves space.

Notices are designed to become small enough to be printed on ordinary paper and recovered years later with inexpensive scanners.

Microfilm is the next target: Kodak has announced it is restarting microfilm manufacturing in 2027 (distributed by Genus) for long-term records preservation, with a stated lifetime of 500 years under archival conditions. A dense notice is a natural fit for it. The long-term vision also includes archival printers, archival paper and inks, dedicated scanners and high-density printed media.

The name Pnakotus is a tribute to the Great Library imagined by H. P. Lovecraft and reflects the project's ambition to preserve knowledge for the long term.

## Current status

This is the first public release (v1.0). Behind it are two private prototypes: V1 proved the concept, V2 replaced PaperBack with Paper Data and added Linux and macOS support. This release changes the neural engines of the three core codecs.

Some codecs and the user interface are still at an experimental stage, and several features and improvements are planned.

I am not a professional software developer. This idea remained in my notebooks for nearly fifteen years before AI-assisted development finally made it possible to build a working prototype.

The project is experimental and still contains many rough edges. The objective is to explore new ideas rather than provide a production-ready solution. It will be improved along the way.

### Core codecs

| Codec | Media | Engine | Typical result |
|---|---|---|---|
| **TRACE-I** | Images | MS-ILLM (Meta), 3 levels; faces re-encoded apart at the compact level | 8 to 50 KB per photo, up to 1080p |
| **TRACE-V** | Video | AV1 proxy at 1/3 size and half frame rate → FlashVSR v1.1 upscaling + RIFE interpolation | 22 s of 480×864 video → 310 KB notice |
| **TRACE-A** | Audio | MOSS-Audio-Tokenizer-Nano, 48 kHz stereo | 1 / 1.5 / 2 kbps (≈ 11 KB per minute at 1.5 kbps) |
| **Paper Data** | Paper | Own page codec | ≈ 180 KB per A4 page on a basic printer |

Before encoding, the **"Aperçu du rendu…"** button shows the result of each level on the selected file (images: all three levels; audio: a 12 s excerpt; video: a 6 s excerpt), so you can pick per file.

### Bonus codecs (work, less polished)

TRACE-B (books, PDF), TRACE-C (comics, manga), TRACE-D (administrative documents), TRACE-E (EPUB), TRACE-T (text and office files: txt, csv, docx, xlsx, pptx, odt…, lossless). TRACE-X (shared dictionary across notices) is experimental and off by default. TRACE-C's optional tools are installed only on request (comics pack).

### Not everything is AI

Some formats rely on classic compression, simply because it gave the best trade-off between compression and everyday comfort. **TRACE-T** (text and office files) uses no AI at all: it is plain `xz -9e`, lossless and fast, with no model to download and no GPU. The text inside TRACE-B and TRACE-D is compressed with xz as well; TRACE-E uses PPMd (the 7-Zip text compressor) when it beats xz, about 16 % smaller on a book.

That is also why neural text compressors such as Nacrith were left aside: whatever they gain in size, the extra time and hardware they ask for did not feel worth it for everyday use.

### Requirements

An NVIDIA GPU is strongly recommended (FlashVSR needs CUDA). Disk: about 6 GB for the core install, about 7 GB more for the video pack and 14 GB for the advanced comics pack. Windows is the tested platform; the Linux and macOS scripts exist but were not re-tested with the new engines.

### Licensing note

Pnakotus is MIT. The MS-ILLM weights used for images are **CC-BY-NC 4.0 (non-commercial)**; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

See [docs/ROADMAP.md](docs/ROADMAP.md) for what comes next: double-sided printing, microfilm, high-definition professional printers.

## Goals

- Explore AI-assisted generative compression.
- Reduce media to roughly 1 to 10% of their original size whenever possible.
- Experiment with paper as a long-term archival medium.
- Develop practical tools for sustainable digital preservation.
- Encourage research into new archival formats.

## Application

Desktop app built with **PySide6** — tabs **Encode**, **Decode**, **Paper Data**, and **Archive**. Runs on Windows, Linux and macOS. Interface in English or French (**ADVANCED → Language**; the system language by default).

## Installation

**Windows** — download the release, unzip it where you want Pnakotus to live, then double-click
**`Installer Pnakotus.bat`**. The installer is light: it downloads Python 3.10 if needed, PyTorch, the tools
and the models from their official sources, at fixed versions (SHA-256 checked when published). Expect a long
download session (about 6 GB for the core, more for the optional packs: video ~7 GB, advanced comics ~14 GB).
If it stops, run it again: it resumes where it was.

Then launch **Pnakotus** from the Desktop or Start menu shortcut (or `Pnakotus.bat`).

**Linux and macOS:**

```bash
./scripts/install.sh            # add --packs video,comics for the optional packs
./pnakotus.sh
```

Output files (notices, restored files, Paper Data prints, archives) go to `OUTPUTS/` next to the program; choose
another folder in the app (**ADVANCED → Output folder**).

Details: [docs/INSTALL.md](docs/INSTALL.md) · third-party tools and models: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)

## Structure

| Path | Role |
|------|------|
| `Installer Pnakotus.bat` | Install or update (Windows) |
| `Pnakotus.bat` / `pnakotus.sh` | Launch the app |
| `OUTPUTS/` | Everything Pnakotus produces: `encoded/`, `decoded/`, `paper_prints/`, `paper_scans/`, `paper_restored/`, `archived/`; queues, logs and work files in `_internal/` — gitignored, folder configurable |
| `pnakotus/` | Application (GUI, queue, codec routing) |
| `codecs/` | TRACE-A, B, C, D, E, I, T, V, X |
| `tools/` | Downloaded tools and models (gitignored) + `install-sources.yaml` + `paper-data/` (page codec) |
| `scripts/` | Installers (`install.ps1`, `install.sh`, `install_tools.py`) and setup helpers |
| `docs/` | Install guide |

## License

MIT — see [LICENSE](LICENSE). Tools and models under `tools/` have their own licenses; the MS-ILLM image weights are **non-commercial** (CC BY-NC 4.0), see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
