#!/usr/bin/env bash
# Installation Pnakotus — Linux et macOS (équivalent de scripts/install.ps1).
#   ./scripts/install.sh            venv Python + dépendances + outils téléchargeables
#   ./scripts/install.sh --packs video,comics   ajoute des paquets (video : TRACE-V, comics : TRACE-C avancé)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PACKS="core"
[ "${1:-}" = "--packs" ] && PACKS="core,${2:-}"
[ "${1:-}" = "--optional" ] && PACKS="core,video,comics,office"

PYTHON="${PYTHON:-python3}"
command -v "$PYTHON" >/dev/null || { echo "python3 introuvable (3.10 à 3.12 : torch 2.6 et constraints.txt)"; exit 1; }

echo "=== Pnakotus install ($ROOT) ==="
if [ ! -x .venv/bin/python ]; then
  "$PYTHON" -m venv .venv
fi
.venv/bin/python -m pip install --upgrade pip
# torch : la roue PyPI par défaut (CUDA sous Linux si disponible, Metal/CPU sous macOS)
.venv/bin/python -m pip install -r requirements.txt -c constraints.txt

echo ">>> Outils externes"
.venv/bin/python scripts/install_tools.py --packs "$PACKS" || true

echo
command -v node >/dev/null && echo "Node.js : $(node --version) (onglet PAPER DATA)" \
  || echo "ATTENTION : Node.js absent — requis pour l'onglet PAPER DATA (https://nodejs.org/)"

cat <<'EOF'

Outils à installer avec le gestionnaire de paquets (selon les codecs utilisés) :
  Debian/Ubuntu : sudo apt install ffmpeg zstd xz-utils poppler-utils jbig2enc libreoffice tesseract-ocr calibre nodejs
  macOS (Homebrew) : brew install ffmpeg zstd xz poppler jbig2enc tesseract node typst
                     brew install --cask libreoffice calibre
  Typst (TRACE-D) : https://github.com/typst/typst/releases ou « cargo install typst-cli »
Pnakotus les trouve dans tools/ (même nom sans .exe) ou dans le PATH.

Lancer : ./pnakotus.sh
EOF
