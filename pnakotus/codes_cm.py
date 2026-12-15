"""Codage sans perte de codes entiers (dictionnaires de 2^B entrées) par mélange de contextes et codage arithmétique.

Sert à l'archive pour les notices dont les codes sont rangés bruts (TRACE-A : 10 bits par code, sans codage
entropique). Chaque code est écrit bit par bit, du poids fort au poids faible ; la probabilité de chaque bit vient
de plusieurs modèles adaptatifs (même dictionnaire seul, code précédent du même dictionnaire, code du dictionnaire
d'au-dessus dans la même trame, ...) mélangés par un petit réseau logistique qui apprend en route, comme les
compresseurs de la famille PAQ. Rien n'est entraîné à l'avance : le décodeur refait exactement les mêmes calculs et
retrouve les mêmes codes, à l'identique.
"""

from __future__ import annotations

import math

import numpy as np

_STRETCH = None
_SQUASH = None


def _tables():
    global _STRETCH, _SQUASH
    if _STRETCH is None:
        # squash : domaine [-2047, 2047] → probabilité 12 bits ; stretch = inverse sur [0, 4095]
        _SQUASH = [int(4096 / (1 + math.exp(-x / 256))) for x in range(-2047, 2048)]
        _SQUASH = [min(4095, max(1, v)) for v in _SQUASH]
        st = [0] * 4096
        pi = 0
        for x in range(-2047, 2048):
            v = _SQUASH[x + 2047]
            for j in range(pi, v + 1):
                st[j] = x
            pi = v + 1
        for j in range(pi, 4096):
            st[j] = 2047
        _STRETCH = st
    return _STRETCH, _SQUASH


def _squash(x: int) -> int:
    if x > 2047:
        x = 2047
    if x < -2047:
        x = -2047
    return _SQUASH[x + 2047]


class _Encoder:
    def __init__(self) -> None:
        self.x1, self.x2 = 0, 0xFFFFFFFF
        self.out = bytearray()

    def bit(self, y: int, p: int) -> None:      # p = P(bit = 1) sur 12 bits
        xmid = self.x1 + ((self.x2 - self.x1) >> 12) * p
        if y:
            self.x2 = xmid
        else:
            self.x1 = xmid + 1
        while ((self.x1 ^ self.x2) & 0xFF000000) == 0:
            self.out.append(self.x2 >> 24)
            self.x1 = (self.x1 << 8) & 0xFFFFFFFF
            self.x2 = ((self.x2 << 8) & 0xFFFFFFFF) | 255

    def flush(self) -> bytes:
        self.out.append(self.x1 >> 24)
        self.out += b"\xff\xff\xff"
        return bytes(self.out)


class _Decoder:
    def __init__(self, data: bytes) -> None:
        self.data, self.pos = data, 0
        self.x1, self.x2, self.x = 0, 0xFFFFFFFF, 0
        for _ in range(4):
            self.x = (self.x << 8) | self._byte()

    def _byte(self) -> int:
        b = self.data[self.pos] if self.pos < len(self.data) else 255
        self.pos += 1
        return b

    def bit(self, p: int) -> int:
        xmid = self.x1 + ((self.x2 - self.x1) >> 12) * p
        if self.x <= xmid:
            y = 1
            self.x2 = xmid
        else:
            y = 0
            self.x1 = xmid + 1
        while ((self.x1 ^ self.x2) & 0xFF000000) == 0:
            self.x1 = (self.x1 << 8) & 0xFFFFFFFF
            self.x2 = ((self.x2 << 8) & 0xFFFFFFFF) | 255
            self.x = ((self.x << 8) & 0xFFFFFFFF) | self._byte()
        return y


class _Model:
    """Prédit les bits des codes. Contextes (pour le code en (t, q)) :
       0. dictionnaire q seul (arbre binaire des préfixes)
       1. q + code précédent du même dictionnaire (t-1), 4 bits de poids fort
       2. q + code du dictionnaire d'au-dessus (q-1) dans la même trame, 4 bits de poids fort
       3. q + même code exact deux trames avant (répétitions)
       4. q + codes t-1 (6 bits forts) — plus fin, sert sur les longs fichiers
    Chaque contexte tient une probabilité adaptative par nœud de l'arbre des bits ; un mélangeur logistique par
    (q, position du bit) combine les 5 avis + un biais."""

    N_IN = 6

    def __init__(self, nq: int, bits: int) -> None:
        _tables()
        self.nq, self.bits = nq, bits
        self.tables = [dict() for _ in range(5)]
        self.w = {}
        self.lr = 0.02

    def code_bits(self, coder_bit, t: int, q: int, prev_t, prev_q, prev_t2) -> int:
        B = self.bits
        ctx = (
            (q,),
            (q, 1, (prev_t >> (B - 4)) if prev_t is not None else -1),
            (q, 2, (prev_q >> (B - 4)) if prev_q is not None else -1),
            (q, 3, prev_t2 if prev_t2 is not None else -1),
            (q, 4, (prev_t >> (B - 6)) if prev_t is not None else -1),
        )
        node = 1
        value = 0
        st = _STRETCH
        tabs = self.tables
        for i in range(B):
            keys = [(c, node) for c in ctx]
            ps = [tabs[k].get(key, 2048) for k, key in enumerate(keys)]
            inputs = [st[p] / 256 for p in ps] + [1.0]          # avis en logits (unités ln)
            wkey = (q, i)
            w = self.w.get(wkey)
            if w is None:
                w = [0.3, 0.2, 0.2, 0.1, 0.2, 0.0]
                self.w[wkey] = w
            dot = sum(a * b for a, b in zip(w, inputs))
            p = _squash(int(dot * 256))
            y = coder_bit(p)
            # apprentissage : descente de gradient du mélangeur (perte logarithmique), puis chaque table
            err = (y - p / 4096) * self.lr
            for j in range(self.N_IN):
                w[j] += err * inputs[j]
            for k, key in enumerate(keys):
                pk = ps[k]
                tabs[k][key] = pk + (((y << 12) - pk) >> 4) if y else pk - (pk >> 4)
            node = (node << 1) | y
            value = (value << 1) | y
        return value


def encode_codes(codes: np.ndarray, bits: int = 10) -> bytes:
    """codes (nq, T) entiers < 2^bits → flux arithmétique."""
    nq, T = codes.shape
    m = _Model(nq, bits)
    enc = _Encoder()
    c = codes.astype(np.int64)

    for t in range(T):
        for q in range(nq):
            v = int(c[q, t])
            bitsv = [(v >> (bits - 1 - i)) & 1 for i in range(bits)]
            it = iter(bitsv)

            def put(p, it=it):
                y = next(it)
                enc.bit(y, p)
                return y

            m.code_bits(put, t, q,
                        int(c[q, t - 1]) if t else None,
                        int(c[q - 1, t]) if q else None,
                        int(c[q, t - 2]) if t > 1 else None)
    return enc.flush()


def decode_codes(data: bytes, nq: int, T: int, bits: int = 10) -> np.ndarray:
    m = _Model(nq, bits)
    dec = _Decoder(data)
    out = np.zeros((nq, T), dtype=np.int64)
    for t in range(T):
        for q in range(nq):
            out[q, t] = m.code_bits(dec.bit, t, q,
                                    int(out[q, t - 1]) if t else None,
                                    int(out[q - 1, t]) if q else None,
                                    int(out[q, t - 2]) if t > 1 else None)
    return out


# ── notices TRACE-A (.ecdc, PNKA v2) : codes tassés sur 10 bits ↔ flux arithmétique ─────────────────────
PNKA_HEAD = 23      # magic 4 + version 1 + nq 1 + canaux 1 + 4 × uint32


def _unpack10(data: bytes, nq: int, n_frames: int) -> np.ndarray:
    n = nq * n_frames
    bits = np.unpackbits(np.frombuffer(data, dtype=np.uint8))[: n * 10].reshape(n, 10)
    v = (bits.astype(np.uint16) << np.arange(9, -1, -1, dtype=np.uint16)).sum(1)
    return v.reshape(n_frames, nq).T.astype(np.int64)


def _pack10(codes: np.ndarray) -> bytes:
    v = codes.T.reshape(-1).astype(np.uint16)
    bits = ((v[:, None] >> np.arange(9, -1, -1, dtype=np.uint16)) & 1).astype(np.uint8)
    return np.packbits(bits.reshape(-1)).tobytes()


def _pnka_dims(data: bytes) -> tuple[int, int] | None:
    import struct

    if len(data) < PNKA_HEAD or data[:4] != b"PNKA" or data[4] != 0x02:
        return None
    nq = data[5]
    n_frames = struct.unpack("<IIII", data[7:23])[2]
    if not (1 <= nq <= 32) or n_frames <= 0 or len(data) != PNKA_HEAD + (nq * n_frames * 10 + 7) // 8:
        return None
    return nq, n_frames


def pnka_shrink(data: bytes) -> bytes | None:
    """Notice TRACE-A → en-tête + codes codés par mélange de contextes ; None si ce n'est pas plus petit ou si la
    relecture ne redonne pas exactement les mêmes octets."""
    dims = _pnka_dims(data)
    if dims is None:
        return None
    nq, n_frames = dims
    codes = _unpack10(data[PNKA_HEAD:], nq, n_frames)
    if PNKA_HEAD + len(_pack10(codes)) != len(data) or _pack10(codes) != data[PNKA_HEAD:]:
        return None      # bits de bourrage non nuls : on ne sait pas les refaire, on garde la notice telle quelle
    small = data[:PNKA_HEAD] + encode_codes(codes)
    if len(small) >= len(data) or pnka_expand(small) != data:
        return None
    return small


def pnka_expand(small: bytes) -> bytes:
    import struct

    nq = small[5]
    n_frames = struct.unpack("<IIII", small[7:23])[2]
    codes = decode_codes(small[PNKA_HEAD:], nq, n_frames)
    return small[:PNKA_HEAD] + _pack10(codes)
