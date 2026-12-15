"""
TRACE-A v3 — Compression audio neuronale MOSS-Audio-Tokenizer-Nano
==================================================================
Remplace EnCodec : à débit égal, la voix est plus nette, sans le grésillement ni le « murmure »
de fond d'EnCodec à bas débit. 48 kHz stéréo natif, 22 M paramètres (88 Mo), Apache 2.0.

Débit au choix par pas de 0,125 kbps (1 dictionnaire de 1024 entrées à 12,5 Hz = 0,125 kbps) :
    1.0 kbps   aggressive / compact     (8 dictionnaires)
    1.5 kbps   standard / balanced      (12 dictionnaires, défaut)
    2.0 kbps   high_fidelity            (16 dictionnaires, maximum du modèle)

USAGE :
    py trace_a.py encode  <audio.wav> <sortie.ecdc> [--bandwidth 1.5]
    py trace_a.py restore <notice.ecdc> <sortie.wav>

FICHIER .ecdc (version 2 ; l'extension est gardée) :
    magic 'PNKA', version 0x02, nq (1o), canaux source (1o)
    sample_rate, n_samples, n_frames, frames_par_bloc   4 × uint32
    codes : (n_frames × nq) valeurs de 10 bits, ordre temps puis dictionnaire, tassées bit à bit
Les codes sont des entiers : le décodage redonne le même son sur toute machine (à l'arrondi près du GPU).
"""
import argparse
import os
import struct
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from pnakotus.paths import tool as _pnak_tool  # noqa: E402

MODEL_DIR = _pnak_tool("moss_audio")
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
import torch  # noqa: E402
import torchaudio  # noqa: E402

MAGIC = b"PNKA"
VERSION = 0x02
KBPS_PAR_DICO = 0.125
NQ_MAX = 16
BITS = 10                      # dictionnaires de 1024 entrées
DEFAULT_BW = 1.5
BLOC_S = 60                    # l'audio est traité par blocs d'une minute (mémoire bornée)

_model = None


def pick_device() -> str:
    return "cuda" if torch.cuda.is_available() else "cpu"


def load_model(device: str | None = None):
    global _model
    if _model is None:
        if not (MODEL_DIR / "config.json").is_file():
            raise FileNotFoundError(f"MOSS-Audio-Tokenizer-Nano introuvable : {MODEL_DIR}")
        from transformers import AutoModel
        _model = AutoModel.from_pretrained(str(MODEL_DIR), trust_remote_code=True).eval()
    return _model.to(device or pick_device())


def nq_for(bandwidth: float) -> int:
    nq = round(bandwidth / KBPS_PAR_DICO)
    if not 1 <= nq <= NQ_MAX:
        raise ValueError(f"Débit {bandwidth} kbps hors plage (0.125 à {NQ_MAX * KBPS_PAR_DICO} kbps)")
    return nq


# ── tassage des codes ────────────────────────────────────────
def pack_codes(codes: np.ndarray) -> bytes:
    """codes (nq, T) entiers < 1024 → octets, 10 bits par code, ordre temps puis dictionnaire."""
    v = codes.T.reshape(-1).astype(np.uint16)
    bits = ((v[:, None] >> np.arange(BITS - 1, -1, -1, dtype=np.uint16)) & 1).astype(np.uint8)
    return np.packbits(bits.reshape(-1)).tobytes()


def unpack_codes(data: bytes, nq: int, n_frames: int) -> np.ndarray:
    n = nq * n_frames
    bits = np.unpackbits(np.frombuffer(data, dtype=np.uint8))[: n * BITS].reshape(n, BITS)
    v = (bits.astype(np.uint16) << np.arange(BITS - 1, -1, -1, dtype=np.uint16)).sum(1)
    return v.reshape(n_frames, nq).T.astype(np.int64)


# ── audio ────────────────────────────────────────────────────
def _read(path) -> tuple[torch.Tensor, int, int]:
    """Lit un fichier audio → (2, T) au taux du modèle, canaux d'origine, taux d'origine."""
    wav, sr = sf.read(str(path), dtype="float32", always_2d=True)      # (T, ch)
    ch = wav.shape[1]
    x = torch.from_numpy(wav.T.copy())
    x = x.repeat(2, 1) if ch == 1 else x[:2]
    return x, ch, sr


@torch.no_grad()
def encode_audio(input_file, output_file, bandwidth: float = DEFAULT_BW):
    nq = nq_for(bandwidth)
    dev = pick_device()
    model = load_model(dev)
    sr_m = model.sampling_rate
    x, ch, sr = _read(input_file)
    if sr != sr_m:
        x = torchaudio.functional.resample(x, sr, sr_m)
    n_samples = x.shape[-1]
    bloc = BLOC_S * sr_m
    morceaux = []
    for a in range(0, n_samples, bloc):
        enc = model.encode(x[None, :, a:a + bloc].to(dev), return_dict=True)
        morceaux.append(enc.audio_codes[:nq, 0].cpu().numpy())
    frames_par_bloc = morceaux[0].shape[1]
    codes = np.concatenate(morceaux, axis=1)
    data = (MAGIC + bytes([VERSION, nq, ch])
            + struct.pack("<IIII", sr_m, n_samples, codes.shape[1], frames_par_bloc)
            + pack_codes(codes))
    Path(output_file).write_bytes(data)
    duree = n_samples / sr_m
    print(f"Encoded  : {output_file}")
    print(f"Débit    : {nq * KBPS_PAR_DICO:g} kbps ({nq} dictionnaires), {duree:.1f} s, {ch} canal(aux) source")
    print(f"Taille   : {len(data) / 1024:.1f} KB ({len(data) * 8 / duree / 1000:.2f} kbps réels)")


def read_notice(data: bytes) -> dict:
    if data[:4] != MAGIC:
        raise ValueError("Notice TRACE-A non reconnue (EnCodec v1 n'est plus pris en charge)")
    version, nq, ch = data[4], data[5], data[6]
    if version != VERSION:
        raise ValueError(f"Notice TRACE-A v{version} non prise en charge")
    sr, n_samples, n_frames, fpb = struct.unpack("<IIII", data[7:23])
    return {"nq": nq, "channels": ch, "sample_rate": sr, "n_samples": n_samples,
            "n_frames": n_frames, "frames_par_bloc": fpb, "codes": unpack_codes(data[23:], nq, n_frames)}


@torch.no_grad()
def decode_audio(input_file, output_file):
    info = read_notice(Path(input_file).read_bytes())
    dev = pick_device()
    model = load_model(dev)
    codes = torch.from_numpy(info["codes"])
    fpb = info["frames_par_bloc"]
    sorties = []
    for a in range(0, info["n_frames"], fpb):
        c = codes[:, a:a + fpb][:, None, :].to(dev)                      # (nq, 1, T)
        sorties.append(model.decode(c, return_dict=True).audio[0].float().cpu())
    y = torch.cat(sorties, dim=-1)[:, : info["n_samples"]]
    y = y.mean(0, keepdim=True) if info["channels"] == 1 else y
    sf.write(str(output_file), y.T.numpy(), info["sample_rate"])
    print(f"Restored : {output_file}")
    print(f"Débit    : {info['nq'] * KBPS_PAR_DICO:g} kbps, {info['channels']} canal(aux)")


def main():
    parser = argparse.ArgumentParser(description="TRACE-A v3 — compression audio MOSS-Audio-Tokenizer-Nano")
    parser.add_argument("mode", choices=["encode", "restore"])
    parser.add_argument("input")
    parser.add_argument("output")
    parser.add_argument("--bandwidth", type=float, default=DEFAULT_BW,
                        help=f"kbps, par pas de {KBPS_PAR_DICO} (défaut {DEFAULT_BW}). "
                             "1.0 = compact, 1.5 = standard, 2.0 = max")
    args = parser.parse_args()
    if args.mode == "encode":
        encode_audio(args.input, args.output, args.bandwidth)
    else:
        decode_audio(args.input, args.output)


if __name__ == "__main__":
    main()
