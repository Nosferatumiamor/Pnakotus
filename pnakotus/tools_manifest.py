"""Lecture du manifest des outils partagés."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from pnakotus.paths import IMAGEMAGICK, MANIFEST, ROOT, TOOLS


def load_manifest() -> dict[str, Any]:
    if not MANIFEST.exists():
        return {"tools": {}}
    with open(MANIFEST, encoding="utf-8") as f:
        return yaml.safe_load(f) or {"tools": {}}


def resolve_tool(name: str, *extra: str) -> Path:
    data = load_manifest()
    entry = (data.get("tools") or {}).get(name, {})
    rel = entry.get("path", name)
    parts = Path(rel).parts + extra if extra else Path(rel).parts
    if entry.get("root"):
        return ROOT.joinpath(*parts)
    if name == "imagemagick":
        return IMAGEMAGICK / "magick.exe"
    return TOOLS.joinpath(*parts)


def tool_status() -> list[dict[str, Any]]:
    data = load_manifest()
    out: list[dict[str, Any]] = []
    for name, entry in (data.get("tools") or {}).items():
        check = entry.get("check")
        if entry.get("root"):
            p = ROOT / entry.get("path", name)
            if check:
                p = ROOT / check
        elif name == "imagemagick":
            p = IMAGEMAGICK / "magick.exe"
        else:
            p = TOOLS / entry.get("path", name)
            if check:
                p = TOOLS / check
        out.append(
            {
                "id": name,
                "label": entry.get("label", name),
                "description": entry.get("description", ""),
                "required_by": entry.get("required_by", []),
                "installed": p.exists(),
                "path": str(p),
                "optional": entry.get("optional", False),
            }
        )
    return out


def missing_for_codec(codec: str) -> list[str]:
    missing = []
    for t in tool_status():
        if codec in t.get("required_by", []) and not t["installed"] and not t.get("optional"):
            missing.append(t["label"])
    return missing
