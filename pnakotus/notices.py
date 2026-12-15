"""Extensions normalisées des notices Pnakotus (une par codec TRACE)."""

from __future__ import annotations

from pnakotus.i18n import tr

# suffixe → (lettre UI, codec, décodable dans l'app)
NOTICE_EXTENSIONS: dict[str, tuple[str, str, bool]] = {
    ".pnak":  ("Q", "TRACE-I", True),   # image
    ".dpnak": ("D", "TRACE-D", True),   # document admin
    ".cpnak": ("C", "TRACE-C", True),   # planche BD ou album (ZIP multipage)
    ".ecdc":  ("A", "TRACE-A", True),   # audio (MOSS-Audio-Tokenizer-Nano)
    ".bpnak": ("B", "TRACE-B", True),   # livre (reconstruction EPUB depuis PDF)
    ".epnak": ("E", "TRACE-E", True),   # ebook EPUB natif
    ".vpnak": ("V", "TRACE-V", True),   # vidéo (zip : proxy + audio)
    ".tpnak": ("T", "TRACE-T", True),   # texte et bureautique, sans perte
    ".xpnak": ("X", "TRACE-X", True),   # momification zstd + tronc
    ".pnakz": ("X", "TRACE-X", True),   # archive lot (tar+zstd)
}

# Anciens noms encore acceptés au décodage
LEGACY_NOTICE_EXTENSIONS: dict[str, tuple[str, str]] = {
    ".trace": ("B", "TRACE-B"),         # TRACE-B v1
    ".zst":   ("X", "TRACE-X"),         # TRACE-X v1 (header Pnakotus embarqué)
}

DECODE_EXTENSIONS: dict[str, tuple[str, str]] = {
    ext: (t, codec)
    for ext, (t, codec, ok) in NOTICE_EXTENSIONS.items()
    if ok
}
DECODE_EXTENSIONS.update(LEGACY_NOTICE_EXTENSIONS)

ENCODE_NOTICE_SUFFIXES: dict[str, str] = {
    "TRACE-I": ".pnak",
    "TRACE-D": ".dpnak",
    "TRACE-C": ".cpnak",
    "TRACE-A": ".ecdc",
    "TRACE-B": ".bpnak",
    "TRACE-E": ".epnak",
    "TRACE-V": ".vpnak",
    "TRACE-X": ".xpnak",
    "TRACE-T": ".tpnak",
}

NOTICE_GLOB = "*{pnak,dpnak,cpnak,ecdc,bpnak,epnak,vpnak,tpnak,xpnak,pnakz,trace,zst}"


def decode_filter_glob() -> str:
    exts = " ".join(f"*{e}" for e in DECODE_EXTENSIONS)
    return tr('Notices ({0});;Tous (*.*)').format(exts)


# Entrées TRACE-X archive (notices encodées, pas encore momifiées)
ARCHIVE_INPUT_EXTENSIONS: dict[str, tuple[str, str]] = {
    ext: (t, codec)
    for ext, (t, codec, ok) in NOTICE_EXTENSIONS.items()
    if ok and ext != ".xpnak"
}
ARCHIVE_INPUT_EXTENSIONS.update(LEGACY_NOTICE_EXTENSIONS)
ARCHIVE_INPUT_EXTENSIONS.pop(".zst", None)


def archive_filter_glob() -> str:
    exts = " ".join(f"*{e}" for e in sorted(ARCHIVE_INPUT_EXTENSIONS))
    return tr('Notices ({0});;Tous (*.*)').format(exts)


def archive_hint() -> str:
    primary = ", ".join(ext for ext in ARCHIVE_INPUT_EXTENSIONS if ext not in (".trace",))
    return (
        tr('Glissez-déposez des notices encodées ({0}) à regrouper en une archive .tar.zst (flux PNXF + manifeste)').format(primary)
    )


def decode_hint() -> str:
    primary = ", ".join(ext for ext in NOTICE_EXTENSIONS if ext != ".ecdc")
    return (
        tr('Glissez-déposez notices ({0}, .ecdc, .pnakz) ou un dossier encodé').format(primary)
    )
