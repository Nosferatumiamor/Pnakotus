"""Langue de l'interface : français ou anglais.

Les textes de l'interface sont écrits dans le code tels quels (le plus souvent en français) et passent par
tr(). Les catalogues pnakotus/locale/en.json et fr.json donnent la traduction de chaque texte vers la langue
choisie ; un texte absent du catalogue s'affiche tel quel.

La langue est lue une fois au démarrage (réglage « language » de ~/.pnakotus/config.json, sinon langue du
système) : en changer demande de relancer l'application.

Textes avec des valeurs : tr("{0} fichiers restaurés").format(n) — l'ordre des {n} peut changer d'une langue
à l'autre.
"""

from __future__ import annotations

import json
import locale
import os
from pathlib import Path

LANGUAGES = {"fr": "Français", "en": "English"}
_LOCALE_DIR = Path(__file__).resolve().parent / "locale"


def _system_language() -> str:
    for value in (os.environ.get("LANG", ""), (locale.getlocale()[0] or "")):
        if value.lower().startswith(("fr", "french")):
            return "fr"
    try:
        import ctypes

        lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()  # type: ignore[attr-defined]
        if lcid & 0x3FF == 0x0C:            # LANG_FRENCH
            return "fr"
    except (AttributeError, OSError):
        pass
    return "en"


def _configured_language() -> str | None:
    from pnakotus.paths import USER_CONFIG

    try:
        value = json.loads(USER_CONFIG.read_text(encoding="utf-8")).get("language")
    except (OSError, ValueError):
        return None
    return value if value in LANGUAGES else None


def configured_language() -> str | None:
    """Langue choisie dans l'application (None : celle du système)."""
    return _configured_language()


def set_language(lang: str | None) -> None:
    """Enregistre la langue (None : celle du système). Prise en compte au prochain démarrage."""
    from pnakotus.paths import USER_CONFIG

    try:
        cfg = json.loads(USER_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    if lang is None:
        cfg.pop("language", None)
    else:
        cfg["language"] = lang
    USER_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    USER_CONFIG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


LANG = os.environ.get("PNAKOTUS_LANG") or _configured_language() or _system_language()
if LANG not in LANGUAGES:
    LANG = "en"


def _load(lang: str) -> dict[str, str]:
    try:
        data = json.loads((_LOCALE_DIR / f"{lang}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str) and v}


_CATALOG = _load(LANG)


def tr(text: str) -> str:
    """Texte dans la langue de l'interface (le texte lui-même s'il n'a pas de traduction)."""
    return _CATALOG.get(text, text)


def translated(fn):
    """Décorateur : traduit le texte renvoyé par une fonction de libellés."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        out = fn(*args, **kwargs)
        return tr(out) if isinstance(out, str) else out

    return wrapper
