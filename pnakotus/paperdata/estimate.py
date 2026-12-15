"""Combien de feuilles Paper Data fera un fichier, aux réglages d'impression enregistrés.

Sert aux colonnes « Pages » (ENCODED, PRINT) et au garde-fou avant de mettre en page une grosse impression.
Le compte est un majorant : la compression solide d'un lot peut faire gagner un peu.
"""

from __future__ import annotations

import json
from pathlib import Path

from pnakotus.paths import USER_CONFIG

SETTINGS_PATH = USER_CONFIG.parent / "paperdata_settings.json"

# Une impression (un « set ») numérote ses blocs sur 16 bits : au-delà, il faut l'imprimer en plusieurs fois.
MAX_BLOCKS = 65535

# Garde-fou, par support : au-delà de « warn » pages on demande confirmation, au-delà de « strong » on prévient
# clairement que la relecture sera pénible. Un support plus fin (microfilm) aura ses propres seuils.
GUARD = {"A4": {"warn": 20, "strong": 100}}


def saved_settings() -> tuple[str | None, float]:
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    return data.get("profile"), float(data.get("parity_pct", 20.0)) / 100.0


def profile_by_id(pid: str | None):
    """Profil Paper Data (celui demandé, sinon le premier proposé), ou None si l'outil manque."""
    from pnakotus.paperdata import bridge

    if not bridge.available():
        return None
    try:
        profiles, _ = bridge.profiles()
    except (OSError, RuntimeError, ValueError):
        return None
    return next((p for p in profiles if p.id == pid), profiles[0] if profiles else None)


def max_pages(profile) -> int:
    return MAX_BLOCKS // profile.blocks_per_page


def fits(profile, pages: int) -> bool:
    return pages <= max_pages(profile)


def pages_for_files(files: list[tuple[str, int]], profile, parity: float) -> int:
    from pnakotus.paperdata.bridge import bundle_size

    return profile.pages_for(bundle_size(files), parity)


def level(pages: int, medium: str = "A4") -> int:
    """0 : rien à dire · 1 : demander confirmation · 2 : avertir fermement."""
    g = GUARD[medium]
    return 2 if pages > g["strong"] else 1 if pages > g["warn"] else 0


class PageEstimator:
    """Pages d'un fichier seul, aux réglages enregistrés (relus à chaque appel de refresh())."""

    def __init__(self) -> None:
        self.profile = None
        self.parity = 0.2
        self.refresh()

    def refresh(self) -> None:
        pid, self.parity = saved_settings()
        self.profile = profile_by_id(pid)

    def pages(self, path: Path, size: int) -> int | None:
        if self.profile is None:
            return None
        return pages_for_files([(path.name, size)], self.profile, self.parity)

    def describe(self, pages: int | None) -> tuple[str, str, str | None]:
        """(texte, info-bulle, couleur) pour une cellule « Pages »."""
        from pnakotus.i18n import tr

        if pages is None:
            return "—", tr("Paper Data indisponible (Node.js manquant)"), None
        p = self.profile
        tip = tr('{0} page(s) A4 à {1} points/pouce, parité {2:.0%} (réglages de PAPER DATA)').format(
            pages, p.dpi, self.parity)
        if not fits(p, pages):
            return tr("trop gros"), tip + "\n" + tr(
                "Au-delà de {0} pages à ce réglage : impossible en une seule impression.").format(max_pages(p)), "#d9534f"
        lv = level(pages)
        return str(pages), tip, ("#e0784a" if lv == 2 else "#e8c547" if lv == 1 else None)
