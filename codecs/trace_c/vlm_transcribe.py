"""
vlm_transcribe.py — transcription bulle via VLM local (llama-server / llama.cpp)

Nécessite llama-server avec Gemma 4 E2B vision (tools/vlm/) — voir scripts/setup_vlm.ps1.
API OpenAI-compatible sur le port 1234 par défaut.

Usage:
    py vlm_transcribe.py <crop.png>
    py vlm_transcribe.py <crop.png> --base-url http://127.0.0.1:1234/v1
    py vlm_transcribe.py test/BD/ocr_test_surya/PlancheS_59/crops/zone_006.png
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_BASE = "http://127.0.0.1:1234/v1"
DEFAULT_MODEL = "google/gemma-4-e2b"  # alias ; résolu via /v1/models au runtime

SYSTEM_PROMPT = """You are a strict OCR transcriber for comic book speech bubbles.
Rules:
- Output ONLY the visible text characters, nothing else.
- No greetings, no commentary, no translation, no explanation.
- Transcribe ALL lines in the bubble from top to bottom.
- Copy every word exactly as printed, including profanity, insults, and slang.
- Never omit, censor, sanitize, or replace words.
- Preserve original language, casing, and punctuation.
- If a character is unclear, use ? for that character only.
- If the bubble is empty or unreadable, output exactly: [unreadable]
- Do not wrap the text in quotes unless quotes are visible in the image."""

USER_TEXT = (
    "Transcribe every character visible in this speech bubble, from the top line to the "
    "bottom line. Include all lines — do not stop after the first sentence. Raw text only."
)


def _image_data_url(path: Path) -> str:
    data = path.read_bytes()
    ext = path.suffix.lower()
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(
        ext, "image/png",
    )
    b64 = base64.standard_b64encode(data).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _chat_completions(
    image_path: Path,
    *,
    base_url: str = DEFAULT_BASE,
    model: str = DEFAULT_MODEL,
    temperature: float = 0.0,
    max_tokens: int = 512,
) -> str:
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": USER_TEXT},
                    {"type": "image_url", "image_url": {"url": _image_data_url(image_path)}},
                ],
            },
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"VLM injoignable ({url}). Lancez scripts\\setup_vlm.ps1 ou vérifiez llama-server.\n{exc}"
        ) from exc
    choices = body.get("choices") or []
    if not choices:
        raise RuntimeError(f"Réponse vide : {body}")
    return (choices[0].get("message") or {}).get("content") or ""


def extract_transcription(raw: str) -> str:
    """Retire radotage LM Studio / Gemma autour de la vraie transcription."""
    text = raw.strip()
    if not text:
        return ""
    text = re.sub(r"(\w['\u2019]?)-\s*\n?\s*(\w)", r"\1\2", text)

    # JSON {"text": "..."} si le modèle en produit un
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict) and obj.get("text"):
                return str(obj["text"]).strip()
        except json.JSONDecodeError:
            pass

    # Bloc entre guillemets typique ("ALL I KNOW IS...")
    quoted = re.findall(r'"([^"]{4,})"', text, flags=re.DOTALL)
    if quoted:
        return max(quoted, key=len).strip()

    # Français LM Studio : "Voici ce que j'ai lu :" puis la ligne
    for pat in (
        r"(?:voici ce que j.?ai lu|here.?s what i read|transcription)\s*:?\s*\n?\s*[\"']?(.+)",
        r"(?:transcri(?:ption|bed)|texte)\s*:?\s*\n?\s*[\"']?(.+)",
    ):
        m = re.search(pat, text, flags=re.IGNORECASE | re.DOTALL)
        if m:
            line = m.group(1).strip().strip('"').strip("'")
            if line:
                return _first_block(line)

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if lines:
        chatter = re.compile(
            r"^(oh,|oui,|qu.?est-ce|dis-moi|regarde|voici|here.?s|sure|bien sûr|d.?accord)",
            re.I,
        )
        bubble_lines = [ln for ln in lines if not chatter.match(ln)]
        # Gemma renvoie souvent une bulle sur plusieurs lignes — tout joindre
        if len(bubble_lines) >= 2:
            joined = " ".join(bubble_lines)
            letters = [c for c in joined if c.isalpha()]
            upper_ratio = sum(c.isupper() for c in letters) / max(len(letters), 1)
            if upper_ratio >= 0.2 or len(joined) >= 24:
                return joined.strip()
        candidates = [
            ln for ln in bubble_lines
            if len(ln) >= 12
        ]
        if candidates:
            return max(candidates, key=lambda s: (sum(c.isupper() for c in s), len(s)))

    return _first_block(text)


def _first_block(s: str) -> str:
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    return lines[0] if lines else s.strip()


def transcribe_bubble(
    image_path: Path,
    *,
    base_url: str = DEFAULT_BASE,
    model: str = DEFAULT_MODEL,
    max_tokens: int = 512,
) -> tuple[str, str]:
    """Retourne (texte_nettoyé, réponse_brute)."""
    raw = _chat_completions(image_path, base_url=base_url, model=model, max_tokens=max_tokens)
    clean = extract_transcription(raw)
    return clean, raw


def main() -> None:
    p = argparse.ArgumentParser(description="Transcription bulle via llama-server VLM")
    p.add_argument("image", help="Crop PNG/JPEG de bulle")
    p.add_argument("--base-url", default=DEFAULT_BASE)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--raw", action="store_true", help="Afficher aussi la réponse brute")
    args = p.parse_args()

    path = Path(args.image)
    if not path.is_file():
        print(f"Fichier introuvable : {path}", file=sys.stderr)
        raise SystemExit(1)

    clean, raw = transcribe_bubble(path, base_url=args.base_url, model=args.model)
    print(clean)
    if args.raw:
        print("\n--- RAW ---\n", raw, sep="")


if __name__ == "__main__":
    main()
