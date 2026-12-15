#!/usr/bin/env bash
# Lance Pnakotus (Linux, macOS). Sous Windows : Pnakotus.bat.
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
export PNAKOTUS_ROOT="$ROOT"
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
if [ ! -x .venv/bin/python ]; then
  echo "Pnakotus : venv introuvable. Lancez d'abord ./scripts/install.sh"
  exit 1
fi
exec .venv/bin/python -m pnakotus "$@"
