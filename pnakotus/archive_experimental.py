"""
ARCHIVE V2 — branche TRACE-X expérimentale (DORMANT par défaut).

Contenu mis en veille pour réactivation ultérieure (dict débridé, CAS motif,
Motif lab, codebooks study, .pnakz avec dict embarqué).

Pour réactiver les tests V2 :
  1. Config : ``archive_experimental: true`` dans ~/.pnakotus/config.json
  2. UI ARCHIVE : checkboxes « deep », « CAS », « send codebook », bouton « Motif lab »
  3. Runner : ``process_archive`` bascule sur ``trace_x_deep`` / ``momify_files_solid_deep``
  4. Sortie : ``.pnakz`` + sidecar ``.codebook.zstd`` (voir ``archive_bundle.py``)

Modules concernés (ne pas supprimer) :
  - codecs/trace_x/trace_x_deep.py
  - pnakotus/solid_cas.py, pnakotus/motif_lab.py, pnakotus/dict_corpus.py
  - pnakotus/gui/motif_lab_dialog.py
  - pnakotus/pnak_soup.py (soup PNKI)

Mode production (défaut) : ``archive_simple.py`` → ``.tar.zst`` sans dict dédié.
"""

from __future__ import annotations

from pnakotus.i18n import tr

from pnakotus.config import load_config


def is_archive_experimental(cfg: dict | None = None) -> bool:
    cfg = cfg or load_config()
    return bool(cfg.get("archive_experimental"))


EXPERIMENTAL_UI_TOOLTIP = (
    tr("TRACE-X V2 (expérimental) — dict cover, CAS motifs, codebooks study. "
    "Désactivé par défaut ; activer archive_experimental dans la config.")
)
