#!/usr/bin/env python3
"""Liste les textes tr("…") du code qui n'ont pas de traduction (pnakotus/locale/en.json, fr.json).

    python scripts/i18n_check.py          textes sans traduction anglaise, puis française
    python scripts/i18n_check.py --add    ajoute les textes manquants aux catalogues, à traduire ("")

Un texte déjà dans la bonne langue n'a pas besoin d'entrée : tr() l'affiche tel quel.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALE = ROOT / "pnakotus" / "locale"
_FRENCH = re.compile(r"[éèêàùçôîâœÉÈÀ]|\b(le|la|les|des|du|une|aucun|aucune|pour|avec|sans|dans|est|pas|fichier|dossier)\b",
                     re.I)


_ENGLISH = re.compile(r"\b(the|to|of|and|or|in|on|for|with|no|all|files?|folders?|select|open|remove|add|send|"
                      r"show|done|queue|refreshed|loading|close|click|tick|clear|copy|path|unlock|move|import)\b", re.I)


def keys() -> dict[str, str]:
    out: dict[str, str] = {}
    for p in (ROOT / "pnakotus").rglob("*.py"):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "tr" and n.args
                    and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
                out.setdefault(n.args[0].value, str(p.relative_to(ROOT)))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--add", action="store_true")
    a = ap.parse_args()
    found = keys()
    for lang in ("en", "fr"):
        path = LOCALE / f"{lang}.json"
        cat = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        wants_translation = (lambda k: bool(_FRENCH.search(k))) if lang == "en" else (
            lambda k: not _FRENCH.search(k) and bool(_ENGLISH.search(k)))
        missing = [k for k in found if k not in cat and wants_translation(k) and re.search(r"[A-Za-z]{3}", k)]
        print(f"\n{lang}: {len(missing)} texte(s) probablement sans traduction")
        for k in sorted(missing):
            print(f"  {found[k]}: {k!r}")
        if a.add and missing:
            cat.update({k: "" for k in missing})
            path.write_text(json.dumps(dict(sorted(cat.items())), ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
