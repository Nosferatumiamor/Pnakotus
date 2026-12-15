// tools/paperdata-files.ts
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { availableParallelism } from "node:os";
import { basename, dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { Worker } from "node:worker_threads";

// src/crc.ts
function crc16(data, from = 0, to = data.length) {
  let c = 65535;
  for (let i = from; i < to; i++) {
    c ^= data[i] << 8;
    for (let k = 0; k < 8; k++) c = c & 32768 ? (c << 1 ^ 4129) & 65535 : c << 1 & 65535;
  }
  return c;
}
var T32 = new Uint32Array(256);
for (let i = 0; i < 256; i++) {
  let c = i;
  for (let k = 0; k < 8; k++) c = c & 1 ? c >>> 1 ^ 3988292384 : c >>> 1;
  T32[i] = c >>> 0;
}
function crc32(data) {
  let c = 4294967295;
  for (let i = 0; i < data.length; i++) c = T32[(c ^ data[i]) & 255] ^ c >>> 8;
  return (c ^ 4294967295) >>> 0;
}

// src/ldpc.ts
var LDPC_N = 2040;
var ITER = 60;
var GIVE_UP = 0.12;
var CORR = new Float32Array(112).map((_, i) => Math.log(1 + Math.exp(-i / 8)));
var corr = (x) => CORR[x * 8 | 0] ?? 0;
var clampMsg = (v) => v > 25 ? 25 : v < -25 ? -25 : v;
function boxplus(a, b) {
  const aa = a < 0 ? -a : a;
  const ab = b < 0 ? -b : b;
  const m = aa < ab ? aa : ab;
  const sum = a + b;
  const dif = a - b;
  const fix = corr(dif < 0 ? -dif : dif) - corr(sum < 0 ? -sum : sum);
  return a < 0 !== b < 0 ? m + fix : -m + fix;
}
var DESIGN = { degrees: [[3, 0.7], [4, 0.1], [12, 0.2]], seed: 625341585, avoid4: true };
function rng(seed) {
  let s = seed >>> 0 || 1;
  return () => {
    s ^= s << 13;
    s >>>= 0;
    s ^= s >>> 17;
    s ^= s << 5;
    s >>>= 0;
    return s;
  };
}
var Ldpc = class {
  /** k information bits in an n-bit codeword (n = 2040 for the 255-byte blocks of the pages) */
  constructor(k, design = DESIGN, n = LDPC_N) {
    this.k = k;
    this.n = n;
    if (k < 8 || k >= n - 8) throw new Error("ldpc: bad rate");
    const m = n - k;
    this.m = m;
    const rand = rng(design.seed + k + (n === LDPC_N ? 0 : n * 65536));
    const deg = [];
    for (const [d, share] of design.degrees) for (let i = 0; i < Math.round(share * k); i++) deg.push(d);
    while (deg.length < k) deg.push(design.degrees[0][0]);
    deg.length = k;
    deg.sort((x, y) => y - x);
    let edges0 = 0;
    for (const d of deg) edges0 += d;
    const slots = new Int32Array(edges0);
    for (let i = 0; i < slots.length; i++) slots[i] = i % m;
    for (let i = slots.length - 1; i > 0; i--) {
      const j = rand() % (i + 1);
      const t = slots[i];
      slots[i] = slots[j];
      slots[j] = t;
    }
    const pairs = /* @__PURE__ */ new Set();
    const mine = [];
    let at = 0;
    for (let c = 0; c < k; c++) {
      const list = [];
      for (let a = 0; a < deg[c]; a++, at++) {
        for (let tries = 0; tries < 200; tries++) {
          const z = slots[at];
          let bad = list.includes(z);
          if (!bad && design.avoid4) {
            for (const y of list) if (pairs.has(Math.min(y, z) * m + Math.max(y, z))) bad = true;
          }
          if (!bad) break;
          const j = at + rand() % (slots.length - at);
          const t = slots[at];
          slots[at] = slots[j];
          slots[j] = t;
        }
        list.push(slots[at]);
      }
      for (let x = 0; x < list.length; x++) for (let y = x + 1; y < list.length; y++) pairs.add(Math.min(list[x], list[y]) * m + Math.max(list[x], list[y]));
      mine.push(list);
    }
    this.infoOfCheck = Array.from({ length: m }, () => []);
    for (let c = 0; c < k; c++) for (const z of mine[c]) this.infoOfCheck[z].push(c);
    const checkVars = this.infoOfCheck.map((v, i) => {
      const r = v.slice();
      r.push(k + i);
      if (i > 0) r.push(k + i - 1);
      return r;
    });
    let edges = 0;
    for (const r of checkVars) edges += r.length;
    this.checkStart = new Int32Array(m + 1);
    this.checkVar = new Int32Array(edges);
    const perVar = Array.from({ length: this.n }, () => []);
    let e = 0;
    checkVars.forEach((r, i) => {
      this.checkStart[i] = e;
      for (const v of r) {
        this.checkVar[e] = v;
        perVar[v].push(e);
        e++;
      }
    });
    this.checkStart[m] = e;
    this.varStart = new Int32Array(this.n + 1);
    this.varEdge = new Int32Array(edges);
    let p = 0;
    perVar.forEach((list, v) => {
      this.varStart[v] = p;
      for (const x of list) this.varEdge[p++] = x;
    });
    this.varStart[this.n] = p;
  }
  /** k information bits (0/1) → the 2040-bit codeword (information first, then parity). */
  encode(info) {
    const out = new Uint8Array(this.n);
    out.set(info.subarray(0, this.k));
    let prev = 0;
    for (let i = 0; i < this.m; i++) {
      let s = prev;
      for (const c of this.infoOfCheck[i]) s ^= info[c];
      out[this.k + i] = s;
      prev = s;
    }
    return out;
  }
  /** Belief propagation. Returns the k information bits once every check is satisfied, or null. */
  decode(llr, maxIter = ITER, patient = false) {
    const { m, k, n, checkStart, checkVar, varStart, varEdge } = this;
    const c2v = new Float32Array(checkVar.length);
    const total = new Float32Array(n);
    const hard = new Uint8Array(n);
    const x = new Float32Array(64), pre = new Float32Array(64), suf = new Float32Array(64);
    for (let it = 0; it <= maxIter; it++) {
      for (let v = 0; v < n; v++) {
        let s = llr[v];
        for (let q = varStart[v]; q < varStart[v + 1]; q++) s += c2v[varEdge[q]];
        total[v] = s;
        hard[v] = s > 0 ? 1 : 0;
      }
      let unsat = 0;
      for (let i = 0; i < m; i++) {
        let par = 0;
        for (let q = checkStart[i]; q < checkStart[i + 1]; q++) par ^= hard[checkVar[q]];
        unsat += par;
      }
      if (!unsat) return hard.slice(0, k);
      if (it === maxIter || !patient && it >= 15 && unsat > m * GIVE_UP) break;
      for (let i = 0; i < m; i++) {
        const a = checkStart[i], b = checkStart[i + 1];
        const d = b - a;
        for (let t = 0; t < d; t++) x[t] = total[checkVar[a + t]] - c2v[a + t];
        pre[0] = x[0];
        for (let t = 1; t < d; t++) pre[t] = boxplus(pre[t - 1], x[t]);
        suf[d - 1] = x[d - 1];
        for (let t = d - 2; t >= 0; t--) suf[t] = boxplus(suf[t + 1], x[t]);
        c2v[a] = clampMsg(suf[1]);
        c2v[b - 1] = clampMsg(pre[d - 2]);
        for (let t = 1; t < d - 1; t++) c2v[a + t] = clampMsg(boxplus(pre[t - 1], suf[t + 1]));
      }
    }
    return null;
  }
};
var cache = /* @__PURE__ */ new Map();
function ldpc(k) {
  let c = cache.get(k);
  if (!c) {
    c = new Ldpc(k);
    cache.set(k, c);
  }
  return c;
}

// src/rs.ts
var EXP = new Uint8Array(512);
var LOG = new Uint8Array(256);
{
  let x = 1;
  for (let i = 0; i < 255; i++) {
    EXP[i] = x;
    LOG[x] = i;
    x <<= 1;
    if (x & 256) x ^= 285;
  }
  for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
}
var mul = (a, b) => a && b ? EXP[LOG[a] + LOG[b]] : 0;
var div = (a, b) => a ? EXP[LOG[a] + 255 - LOG[b]] : 0;
function mulAsc(a, b) {
  const r = new Array(a.length + b.length - 1).fill(0);
  for (let i = 0; i < a.length; i++) for (let j = 0; j < b.length; j++) r[i + j] ^= mul(a[i], b[j]);
  return r;
}
function evalAsc(p, x) {
  let r = 0;
  for (let i = p.length - 1; i >= 0; i--) r = mul(r, x) ^ p[i];
  return r;
}
function trim(p) {
  let n = p.length;
  while (n > 1 && p[n - 1] === 0) n--;
  return p.slice(0, n);
}
var generators = /* @__PURE__ */ new Map();
function generator(nsym) {
  let g = generators.get(nsym);
  if (g) return g;
  let cur = new Uint8Array([1]);
  for (let i = 0; i < nsym; i++) {
    const next = new Uint8Array(cur.length + 1);
    for (let k = 0; k < cur.length; k++) {
      next[k] ^= cur[k];
      next[k + 1] ^= mul(cur[k], EXP[i]);
    }
    cur = next;
  }
  g = cur;
  generators.set(nsym, g);
  return g;
}
function rsEncode(data, nsym) {
  if (data.length + nsym > 255) throw new Error("rs: codeword longer than 255 bytes");
  const gen = generator(nsym);
  const par = new Uint8Array(nsym);
  for (let i = 0; i < data.length; i++) {
    const coef = data[i] ^ par[0];
    par.copyWithin(0, 1);
    par[nsym - 1] = 0;
    if (coef) for (let j = 0; j < nsym; j++) par[j] ^= mul(gen[j + 1], coef);
  }
  return par;
}
function syndromes(r, nsym) {
  const s = [];
  let clean = true;
  for (let i = 0; i < nsym; i++) {
    const a = EXP[i];
    let v = 0;
    for (let p = 0; p < r.length; p++) v = mul(v, a) ^ r[p];
    s.push(v);
    if (v) clean = false;
  }
  return { s, clean };
}
function berlekampMassey(seq) {
  let c = [1];
  let b = [1];
  let l = 0;
  let m = 1;
  let bd = 1;
  for (let n = 0; n < seq.length; n++) {
    let d = seq[n];
    for (let i = 1; i <= l; i++) d ^= mul(c[i] ?? 0, seq[n - i]);
    if (d === 0) {
      m++;
      continue;
    }
    const coef = div(d, bd);
    const next = c.slice();
    while (next.length < b.length + m) next.push(0);
    for (let i = 0; i < b.length; i++) next[i + m] ^= mul(coef, b[i]);
    if (2 * l <= n) {
      b = c;
      c = next;
      l = n + 1 - l;
      bd = d;
      m = 1;
    } else {
      c = next;
      m++;
    }
  }
  return trim(c);
}
function rsDecode(r, nsym, erasures = []) {
  const n = r.length;
  if (n > 255 || n <= nsym) return false;
  const era = [...new Set(erasures)].filter((p) => p >= 0 && p < n);
  if (era.length > nsym) return false;
  const { s, clean } = syndromes(r, nsym);
  if (clean) return true;
  const xs = era.map((p) => EXP[n - 1 - p]);
  let gamma = [1];
  for (const x of xs) gamma = mulAsc(gamma, [1, x]);
  const t = s.slice();
  for (const x of xs) {
    for (let j = 0; j < t.length - 1; j++) t[j] = mul(t[j], x) ^ t[j + 1];
    t.pop();
  }
  const lambda = berlekampMassey(t);
  const errs = lambda.length - 1;
  if (2 * errs + era.length > nsym) return false;
  const psi = trim(mulAsc(gamma, lambda));
  const where = [];
  for (let p = 0; p < n; p++) {
    const xinv = EXP[(255 - (n - 1 - p) % 255) % 255];
    if (evalAsc(psi, xinv) === 0) where.push(p);
  }
  if (where.length !== psi.length - 1) return false;
  const omega = mulAsc(s, psi).slice(0, nsym);
  const dpsi = [];
  for (let i = 1; i < psi.length; i += 2) {
    while (dpsi.length < i - 1) dpsi.push(0);
    dpsi[i - 1] = psi[i];
  }
  if (!dpsi.length) return false;
  for (const p of where) {
    const x = EXP[n - 1 - p];
    const xinv = EXP[(255 - (n - 1 - p) % 255) % 255];
    const den = evalAsc(dpsi, xinv);
    if (den === 0) return false;
    r[p] ^= div(mul(x, evalAsc(omega, xinv)), den);
  }
  return syndromes(r, nsym).clean;
}

// src/blocks.ts
var BLOCK_N = 255;
var HEADER_BYTES = 8;
var CRC_BYTES = 2;
var bodyBytes = (nsym) => BLOCK_N - nsym - HEADER_BYTES - CRC_BYTES;
function stripeLayout(d, q) {
  const stripes = Math.max(1, Math.ceil((d + q) / 250));
  const data = (s) => d > s ? Math.ceil((d - s) / stripes) : 0;
  const parity = (s) => q > s ? Math.ceil((q - s) / stripes) : 0;
  return {
    stripes,
    place: (idx) => {
      if (idx < d) return { stripe: idx % stripes, pos: Math.floor(idx / stripes) };
      const m = idx - d;
      const stripe = m % stripes;
      return { stripe, pos: data(stripe) + Math.floor(m / stripes) };
    },
    size: (s) => ({ data: data(s), parity: parity(s) })
  };
}
function dataBlockCount(payloadLength, nsym) {
  return Math.max(1, Math.ceil(payloadLength / bodyBytes(nsym)));
}
function makeBlocks(payload, nsym, q, set) {
  const bb = bodyBytes(nsym);
  const d = dataBlockCount(payload.length, nsym);
  const bodies = [];
  for (let j = 0; j < d; j++) {
    const b = new Uint8Array(bb);
    b.set(payload.subarray(j * bb, (j + 1) * bb));
    bodies.push(b);
  }
  const lay = stripeLayout(d, q);
  const parityBodies = Array.from({ length: q }, () => new Uint8Array(bb));
  for (let s = 0; s < lay.stripes; s++) {
    const { data, parity } = lay.size(s);
    if (!parity) continue;
    const members = [];
    for (let j = s; j < d; j += lay.stripes) members.push(bodies[j]);
    const outs = [];
    for (let m = s; m < q; m += lay.stripes) outs.push(parityBodies[m]);
    const col = new Uint8Array(data);
    for (let t = 0; t < bb; t++) {
      for (let k = 0; k < data; k++) col[k] = members[k][t];
      const par = rsEncode(col, parity);
      for (let k = 0; k < parity; k++) outs[k][t] = par[k];
    }
  }
  const all = [...bodies, ...parityBodies];
  return all.map((body, idx) => ({ set, idx, d, q, body }));
}
function sealBlock(b, nsym) {
  const k = BLOCK_N - nsym;
  const plain = new Uint8Array(k);
  const dv = new DataView(plain.buffer);
  dv.setUint16(0, b.set, true);
  dv.setUint16(2, b.idx, true);
  dv.setUint16(4, b.d, true);
  dv.setUint16(6, b.q, true);
  plain.set(b.body, HEADER_BYTES);
  dv.setUint16(k - CRC_BYTES, crc16(plain, 0, k - CRC_BYTES), true);
  const info = new Uint8Array(k * 8);
  for (let i = 0; i < info.length; i++) info[i] = plain[i >> 3] >> 7 - (i & 7) & 1;
  const word = ldpc(k * 8).encode(info);
  const out = new Uint8Array(BLOCK_N);
  for (let i = 0; i < word.length; i++) out[i >> 3] |= word[i] << 7 - (i & 7);
  return out;
}
function openBlock(llr, nsym, patient = false) {
  const k = BLOCK_N - nsym;
  const info = ldpc(k * 8).decode(llr, patient ? 300 : void 0, patient);
  if (!info) return { block: null };
  const w = new Uint8Array(k);
  for (let i = 0; i < info.length; i++) w[i >> 3] |= info[i] << 7 - (i & 7);
  const dv = new DataView(w.buffer);
  if (dv.getUint16(k - CRC_BYTES, true) !== crc16(w, 0, k - CRC_BYTES)) return { block: null };
  return { block: { set: dv.getUint16(0, true), idx: dv.getUint16(2, true), d: dv.getUint16(4, true), q: dv.getUint16(6, true), body: w.slice(HEADER_BYTES, k - CRC_BYTES) } };
}
function assembleSet(blocks, nsym) {
  const votes = /* @__PURE__ */ new Map();
  for (const b of blocks) votes.set(b.set, (votes.get(b.set) ?? 0) + 1);
  let set = -1;
  let best = 0;
  for (const [s, n] of votes) if (n > best) set = s, best = n;
  const mine = blocks.filter((b) => b.set === set);
  if (!mine.length) return { payload: null, direct: 0, rebuilt: 0, missing: 0, d: 0, q: 0 };
  const sizes = /* @__PURE__ */ new Map();
  for (const b of mine) sizes.set(`${b.d}/${b.q}`, (sizes.get(`${b.d}/${b.q}`) ?? 0) + 1);
  const [dq] = [...sizes.entries()].sort((a, b) => b[1] - a[1])[0];
  const [d, q] = dq.split("/").map(Number);
  const bb = bodyBytes(nsym);
  const got = /* @__PURE__ */ new Map();
  for (const b of mine) if (b.d === d && b.q === q && b.idx < d + q && b.body.length === bb) got.set(b.idx, b.body);
  const lay = stripeLayout(d, q);
  const bodies = Array.from({ length: d }, (_, j) => got.get(j) ?? null);
  let direct = bodies.filter(Boolean).length;
  let rebuilt = 0;
  for (let s = 0; s < lay.stripes; s++) {
    const { data, parity } = lay.size(s);
    const dataIdx = [];
    for (let j = s; j < d; j += lay.stripes) dataIdx.push(j);
    const lost = dataIdx.filter((j) => !bodies[j]);
    if (!lost.length || !parity) continue;
    const parIdx = [];
    for (let m = s; m < q; m += lay.stripes) parIdx.push(d + m);
    const members = [...dataIdx, ...parIdx];
    const era = [];
    members.forEach((idx, pos) => {
      if (!got.has(idx)) era.push(pos);
    });
    if (era.length > parity) continue;
    const rebuiltBodies = lost.map(() => new Uint8Array(bb));
    const word = new Uint8Array(data + parity);
    let ok = true;
    for (let t = 0; t < bb && ok; t++) {
      members.forEach((idx, pos) => {
        word[pos] = got.get(idx)?.[t] ?? 0;
      });
      if (!rsDecode(word, parity, era)) {
        ok = false;
        break;
      }
      lost.forEach((j, k) => {
        rebuiltBodies[k][t] = word[dataIdx.indexOf(j)];
      });
    }
    if (!ok) continue;
    lost.forEach((j, k) => {
      bodies[j] = rebuiltBodies[k];
      rebuilt++;
    });
  }
  const missing = bodies.filter((x) => !x).length;
  if (missing) return { payload: null, direct, rebuilt, missing, d, q };
  const payload = new Uint8Array(d * bb);
  bodies.forEach((b, j) => payload.set(b, j * bb));
  return { payload, direct, rebuilt, missing: 0, d, q };
}

// src/pool.ts
var localDecoder = async (jobs) => jobs.map((j) => openBlock(j.llr, j.nsym, j.patient).block);
function poolDecoder(ports) {
  let next = 1;
  const waiting = /* @__PURE__ */ new Map();
  for (const p of ports) p.listen((m) => {
    const done = waiting.get(m.id);
    waiting.delete(m.id);
    done?.(m.blocks);
  });
  const decode2 = async (jobs) => {
    if (!ports.length || jobs.length < 4) return localDecoder(jobs);
    const out = new Array(jobs.length).fill(null);
    const parts = Math.min(jobs.length, ports.length * 4);
    await Promise.all(
      Array.from({ length: parts }, (_, k) => {
        const idx = [];
        for (let i = k; i < jobs.length; i += parts) idx.push(i);
        const mine = idx.map((i) => jobs[i]);
        const id = next++;
        return new Promise((resolve) => {
          waiting.set(id, (blocks) => {
            blocks.forEach((b, t) => out[idx[t]] = b);
            resolve();
          });
          ports[k % ports.length].send({ id, jobs: mine }, []);
        });
      })
    );
    return out;
  };
  return Object.assign(decode2, { close: () => ports.forEach((p) => p.close()) });
}

// src/detector.ts
var CLIP_Z = 3;
var CLIP_LLR = 14;
var DEFAULT_COEF = [-0.9, 7.2, -0.7, -1];
var clipZ = (x) => x > CLIP_Z ? CLIP_Z : x < -CLIP_Z ? -CLIP_Z : x;
function features(zc, w, h, x, y, out) {
  const i = y * w + x;
  const c = zc[i];
  out[0] = 1;
  out[1] = c;
  out[2] = (x > 0 ? zc[i - 1] : c) + (x < w - 1 ? zc[i + 1] : c);
  out[3] = (y > 0 ? zc[i - w] : c) + (y < h - 1 ? zc[i + w] : c);
}
function clippedZ(z) {
  const zc = new Float32Array(z.length);
  for (let i = 0; i < z.length; i++) zc[i] = clipZ(z[i]);
  return zc;
}
function detect(zc, w, h, coef) {
  const llr = new Float32Array(w * h);
  const [c0, c1, c2, c3] = coef;
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = y * w + x;
      const c = zc[i];
      const ew = (x > 0 ? zc[i - 1] : c) + (x < w - 1 ? zc[i + 1] : c);
      const ns = (y > 0 ? zc[i - w] : c) + (y < h - 1 ? zc[i + w] : c);
      const l = c0 + c1 * c + c2 * ew + c3 * ns;
      llr[i] = l > CLIP_LLR ? CLIP_LLR : l < -CLIP_LLR ? -CLIP_LLR : l;
    }
  }
  return llr;
}
function fitDetector(zc, w, h, cells, black, start = DEFAULT_COEF) {
  const n = cells.length;
  if (n < 2e3) return null;
  const F = 4;
  const f = new Array(F).fill(0);
  const X = new Float32Array(n * F);
  for (let k = 0; k < n; k++) {
    const i = cells[k];
    features(zc, w, h, i % w, Math.floor(i / w), f);
    for (let a = 0; a < F; a++) X[k * F + a] = f[a];
  }
  const wv = start.slice();
  for (let it = 0; it < 10; it++) {
    const g = new Array(F).fill(0);
    const H = Array.from({ length: F }, () => new Array(F).fill(0));
    for (let k = 0; k < n; k++) {
      let s = 0;
      for (let a = 0; a < F; a++) s += wv[a] * X[k * F + a];
      const p = 1 / (1 + Math.exp(-s));
      const e = black[k] - p;
      const q = p * (1 - p) + 1e-9;
      for (let a = 0; a < F; a++) {
        const xa = X[k * F + a];
        g[a] += e * xa;
        for (let b = 0; b < F; b++) H[a][b] += q * xa * X[k * F + b];
      }
    }
    for (let a = 0; a < F; a++) H[a][a] += 1e-3;
    const A = H.map((row, a) => [...row, g[a]]);
    for (let c = 0; c < F; c++) {
      let piv = c;
      for (let r = c + 1; r < F; r++) if (Math.abs(A[r][c]) > Math.abs(A[piv][c])) piv = r;
      [A[c], A[piv]] = [A[piv], A[c]];
      if (Math.abs(A[c][c]) < 1e-12) return null;
      for (let r = 0; r < F; r++) {
        if (r === c) continue;
        const m = A[r][c] / A[c][c];
        for (let b = c; b <= F; b++) A[r][b] -= m * A[c][b];
      }
    }
    let step = 0;
    for (let a = 0; a < F; a++) {
      const d = A[a][F] / A[a][a];
      wv[a] += d;
      step = Math.max(step, Math.abs(d));
    }
    if (!Number.isFinite(step)) return null;
    if (step < 1e-3) break;
  }
  return wv[1] > 0 ? wv : null;
}
function fitRegional(zc, w, h, cells, black, rx, ry, page) {
  const buckets = Array.from({ length: rx * ry }, () => []);
  for (let k = 0; k < cells.length; k++) {
    const i = cells[k];
    const gx = Math.min(rx - 1, Math.floor(i % w * rx / w));
    const gy = Math.min(ry - 1, Math.floor(Math.floor(i / w) * ry / h));
    buckets[gy * rx + gx].push(k);
  }
  const coef = buckets.map((ks) => {
    if (ks.length < 3e3) return page.slice();
    return fitDetector(zc, w, h, Int32Array.from(ks, (k) => cells[k]), Uint8Array.from(ks, (k) => black[k]), page) ?? page.slice();
  });
  return { rx, ry, coef };
}
function detectRegional(zc, w, h, reg) {
  const { rx, ry, coef } = reg;
  const llr = new Float32Array(w * h);
  for (let y = 0; y < h; y++) {
    const fy = Math.max(0, Math.min(ry - 1, (y + 0.5) * ry / h - 0.5));
    const y0 = Math.min(ry - 1, Math.floor(fy)), y1 = Math.min(ry - 1, y0 + 1), ay = fy - y0;
    for (let x = 0; x < w; x++) {
      const fx = Math.max(0, Math.min(rx - 1, (x + 0.5) * rx / w - 0.5));
      const x0 = Math.min(rx - 1, Math.floor(fx)), x1 = Math.min(rx - 1, x0 + 1), ax = fx - x0;
      const i = y * w + x;
      const c = zc[i];
      const ew = (x > 0 ? zc[i - 1] : c) + (x < w - 1 ? zc[i + 1] : c);
      const ns = (y > 0 ? zc[i - w] : c) + (y < h - 1 ? zc[i + w] : c);
      const f = [1, c, ew, ns];
      let l = 0;
      for (let a = 0; a < 4; a++) {
        const wa = (coef[y0 * rx + x0][a] * (1 - ax) + coef[y0 * rx + x1][a] * ax) * (1 - ay) + (coef[y1 * rx + x0][a] * (1 - ax) + coef[y1 * rx + x1][a] * ax) * ay;
        l += wa * f[a];
      }
      llr[i] = l > CLIP_LLR ? CLIP_LLR : l < -CLIP_LLR ? -CLIP_LLR : l;
    }
  }
  return llr;
}
var PATCH = 5;
var PATCH_F = 1 + PATCH * PATCH;
var SEEN_PATCH = [
  -1.338,
  0.161,
  -0.711,
  -1.205,
  -0.333,
  0.191,
  -0.572,
  1.399,
  2.603,
  -0.122,
  -0.279,
  -0.833,
  2.269,
  3.088,
  0.056,
  -0.466,
  -0.07,
  -0.368,
  0.488,
  -0.067,
  0.063,
  0.165,
  -0.612,
  -0.798,
  0.03,
  -0.06
];
var mirror = (c, fx, fy) => [
  c[0],
  ...Array.from({ length: PATCH * PATCH }, (_, q) => {
    const x = q % PATCH, y = Math.floor(q / PATCH);
    return c[1 + (fy ? PATCH - 1 - y : y) * PATCH + (fx ? PATCH - 1 - x : x)];
  })
];
var DEFAULT_PATCHES = [mirror(SEEN_PATCH, false, false), mirror(SEEN_PATCH, true, true), mirror(SEEN_PATCH, true, false), mirror(SEEN_PATCH, false, true)];
function patchFeatures(lat, w, h) {
  const lw = 2 * w + 1, lh = 2 * h + 1;
  const r = PATCH >> 1;
  return {
    n: PATCH_F,
    fill: (cell, out) => {
      const cx = 2 * (cell % w) + 1, cy = 2 * Math.floor(cell / w) + 1;
      out[0] = 1;
      let q = 1;
      for (let dy = -r; dy <= r; dy++) {
        const y = Math.max(0, Math.min(lh - 1, cy + dy));
        for (let dx = -r; dx <= r; dx++) out[q++] = lat[y * lw + Math.max(0, Math.min(lw - 1, cx + dx))];
      }
    }
  };
}
function fitLinear(feat, cells, black, start) {
  const F = feat.n, n = cells.length;
  if (n < 150 * F) return null;
  const X = new Float32Array(n * F);
  const f = new Float32Array(F);
  for (let k = 0; k < n; k++) {
    feat.fill(cells[k], f);
    X.set(f, k * F);
  }
  const wv = start ? start.slice() : new Array(F).fill(0);
  const g = new Float64Array(F), H = new Float64Array(F * F);
  for (let it = 0; it < 12; it++) {
    g.fill(0);
    H.fill(0);
    for (let k = 0; k < n; k++) {
      const o = k * F;
      let s = 0;
      for (let a = 0; a < F; a++) s += wv[a] * X[o + a];
      const p = 1 / (1 + Math.exp(-s));
      const e = black[k] - p, q = p * (1 - p) + 1e-9;
      for (let a = 0; a < F; a++) {
        const xa = X[o + a];
        g[a] += e * xa;
        const qa = q * xa;
        for (let b = 0; b <= a; b++) H[a * F + b] += qa * X[o + b];
      }
    }
    for (let a = 0; a < F; a++) {
      for (let b = 0; b < a; b++) H[b * F + a] = H[a * F + b];
      H[a * F + a] += 0.01;
      g[a] -= 0.01 * wv[a];
    }
    const d = solve(H, g, F);
    if (!d) return null;
    let step = 0;
    for (let a = 0; a < F; a++) {
      wv[a] += d[a];
      step = Math.max(step, Math.abs(d[a]));
    }
    if (!Number.isFinite(step)) return null;
    if (step < 1e-3) break;
  }
  return wv;
}
function solve(A, b, n) {
  const M = new Float64Array(n * (n + 1));
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < n; j++) M[i * (n + 1) + j] = A[i * n + j];
    M[i * (n + 1) + n] = b[i];
  }
  const W = n + 1;
  for (let c = 0; c < n; c++) {
    let piv = c;
    for (let r = c + 1; r < n; r++) if (Math.abs(M[r * W + c]) > Math.abs(M[piv * W + c])) piv = r;
    if (Math.abs(M[piv * W + c]) < 1e-12) return null;
    if (piv !== c) for (let j = 0; j < W; j++) {
      const t = M[c * W + j];
      M[c * W + j] = M[piv * W + j];
      M[piv * W + j] = t;
    }
    for (let r = 0; r < n; r++) {
      if (r === c) continue;
      const m = M[r * W + c] / M[c * W + c];
      if (m) for (let j = c; j < W; j++) M[r * W + j] -= m * M[c * W + j];
    }
  }
  const x = new Float64Array(n);
  for (let i = 0; i < n; i++) x[i] = M[i * W + n] / M[i * W + i];
  return x;
}
function detectLinear(feat, w, h, coef, rx = 1, ry = 1) {
  const F = feat.n;
  const llr = new Float32Array(w * h);
  const f = new Float32Array(F);
  const wv = new Float64Array(F);
  for (let y = 0; y < h; y++) {
    const fy = Math.max(0, Math.min(ry - 1, (y + 0.5) * ry / h - 0.5));
    const y0 = Math.min(ry - 1, Math.floor(fy)), y1 = Math.min(ry - 1, y0 + 1), ay = fy - y0;
    for (let x = 0; x < w; x++) {
      const fx = Math.max(0, Math.min(rx - 1, (x + 0.5) * rx / w - 0.5));
      const x0 = Math.min(rx - 1, Math.floor(fx)), x1 = Math.min(rx - 1, x0 + 1), ax = fx - x0;
      const c00 = coef[y0 * rx + x0], c01 = coef[y0 * rx + x1], c10 = coef[y1 * rx + x0], c11 = coef[y1 * rx + x1];
      for (let a = 0; a < F; a++) wv[a] = (c00[a] * (1 - ax) + c01[a] * ax) * (1 - ay) + (c10[a] * (1 - ax) + c11[a] * ax) * ay;
      const i = y * w + x;
      feat.fill(i, f);
      let l = 0;
      for (let a = 0; a < F; a++) l += wv[a] * f[a];
      llr[i] = l > CLIP_LLR ? CLIP_LLR : l < -CLIP_LLR ? -CLIP_LLR : l;
    }
  }
  return llr;
}
function fitLinearRegions(feat, w, h, cells, black, rx, ry, page) {
  const buckets = Array.from({ length: rx * ry }, () => []);
  for (let k = 0; k < cells.length; k++) {
    const i = cells[k];
    const gx = Math.min(rx - 1, Math.floor(i % w * rx / w));
    const gy = Math.min(ry - 1, Math.floor(Math.floor(i / w) * ry / h));
    buckets[gy * rx + gx].push(k);
  }
  return buckets.map((ks) => fitLinear(feat, Int32Array.from(ks, (k) => cells[k]), Uint8Array.from(ks, (k) => black[k]), page) ?? page.slice());
}

// src/bundle.ts
var MAGIC = [68, 80, 66, 49];
function putVarint(out, n) {
  while (n >= 128) {
    out.push(n & 127 | 128);
    n = Math.floor(n / 128);
  }
  out.push(n);
}
function packBundle(files) {
  const head = [...MAGIC];
  putVarint(head, files.length);
  const enc = new TextEncoder();
  for (const f of files) {
    const name = enc.encode(f.name);
    putVarint(head, name.length);
    head.push(...name);
    putVarint(head, f.data.length);
    const c = crc32(f.data);
    head.push(c & 255, c >>> 8 & 255, c >>> 16 & 255, c >>> 24 & 255);
  }
  const total = head.length + files.reduce((a, f) => a + f.data.length, 0);
  const out = new Uint8Array(total);
  out.set(head);
  let at = head.length;
  for (const f of files) {
    out.set(f.data, at);
    at += f.data.length;
  }
  return out;
}
function unpackBundle(b) {
  let i = 0;
  const varint = () => {
    let n = 0;
    let mul2 = 1;
    for (; ; ) {
      if (i >= b.length) throw new Error("bundle: truncated header");
      const v = b[i++];
      n += (v & 127) * mul2;
      if (!(v & 128)) return n;
      mul2 *= 128;
      if (mul2 > 2 ** 42) throw new Error("bundle: number too large");
    }
  };
  if (b.length < 5 || MAGIC.some((m, k) => b[k] !== m)) throw new Error("bundle: not a page bundle");
  i = 4;
  const count = varint();
  if (count > 1e5) throw new Error("bundle: implausible file count");
  const dec = new TextDecoder();
  const meta = [];
  for (let k = 0; k < count; k++) {
    const nl = varint();
    if (i + nl > b.length) throw new Error("bundle: truncated header");
    const name = dec.decode(b.subarray(i, i + nl));
    i += nl;
    const size = varint();
    if (i + 4 > b.length) throw new Error("bundle: truncated header");
    const crc = (b[i] | b[i + 1] << 8 | b[i + 2] << 16 | b[i + 3] << 24) >>> 0;
    i += 4;
    meta.push({ name, size, crc });
  }
  const files = [];
  const bad = [];
  for (const m of meta) {
    if (i + m.size > b.length) throw new Error("bundle: truncated contents");
    const data = b.slice(i, i + m.size);
    i += m.size;
    if (crc32(data) !== m.crc) bad.push(m.name);
    files.push({ name: m.name, data });
  }
  return { files, bad };
}

// src/sheet.ts
var MARK = 8;
var QUIET = 2;
var MARGIN = MARK + QUIET;
var PILOT_STEP = 32;
var PILOT_FIRST = 16;
var PILOT_SIZE = 5;
var PROFILES = [
  { id: "A4-150", w: 1120, hMax: 1640, nsym: 100 },
  { id: "A4-100", w: 740, hMax: 1090, nsym: 100 },
  { id: "A4s-200", w: 1550, hMax: 2140, nsym: 100 },
  { id: "A4s-180", w: 1390, hMax: 1930, nsym: 100 },
  { id: "A4s-180m", w: 1390, hMax: 1930, nsym: 80 },
  // read with the patch detector (November 2026): about 200 kB (page J) and 214 kB (page K) on a real inkjet and scanner
  { id: "A4s-180j", w: 1390, hMax: 1930, nsym: 69 },
  { id: "A4s-180k", w: 1390, hMax: 1930, nsym: 56 },
  { id: "A4s-150", w: 1160, hMax: 1600, nsym: 100 },
  { id: "A4s-120", w: 920, hMax: 1270, nsym: 64 },
  { id: "A4s-100", w: 760, hMax: 1060, nsym: 100 },
  { id: "A4s-90", w: 680, hMax: 950, nsym: 64 }
];
function pilotGrid(w, h) {
  const xs = [];
  const ys = [];
  const r = (PILOT_SIZE - 1) / 2;
  for (let x = PILOT_FIRST; x + r < w; x += PILOT_STEP) xs.push(x);
  for (let y = PILOT_FIRST; y + r < h; y += PILOT_STEP) ys.push(y);
  return { xs, ys };
}
var cellCache = /* @__PURE__ */ new Map();
function dataCells(w, h) {
  const key = `${w}x${h}`;
  let c = cellCache.get(key);
  if (c) return c;
  const { xs, ys } = pilotGrid(w, h);
  const r = (PILOT_SIZE - 1) / 2;
  const xset = /* @__PURE__ */ new Set();
  const yset = /* @__PURE__ */ new Set();
  for (const x of xs) for (let d = -r; d <= r; d++) xset.add(x + d);
  for (const y of ys) for (let d = -r; d <= r; d++) yset.add(y + d);
  c = new Int32Array(w * h - xs.length * ys.length * PILOT_SIZE * PILOT_SIZE);
  let k = 0;
  for (let y = 0; y < h; y++) {
    const inY = yset.has(y);
    for (let x = 0; x < w; x++) if (!(inY && xset.has(x))) c[k++] = y * w + x;
  }
  if (cellCache.size > 16) cellCache.clear();
  cellCache.set(key, c);
  return c;
}
var blocksFor = (p, h) => Math.floor(dataCells(p.w, h).length / 8 / BLOCK_N);
function rowsFor(p, blocks) {
  let h = Math.max(1, Math.floor(blocks * BLOCK_N * 8 / p.w));
  while (blocksFor(p, h) < blocks) h++;
  while (h > 1 && blocksFor(p, h - 1) >= blocks) h--;
  return h;
}
function whiten(n) {
  const out = new Uint8Array(n);
  let s = 2654435769;
  for (let i = 0; i < n; i++) {
    s ^= s << 13;
    s >>>= 0;
    s ^= s >>> 17;
    s ^= s << 5;
    s >>>= 0;
    out[i] = s >>> 11 & 255;
  }
  return out;
}
function blocksToDots(p, h, blocks) {
  const B = blocks.length;
  if (B !== blocksFor(p, h)) throw new Error("sheet: block count does not fit the page");
  const cells = dataCells(p.w, h);
  const nbytes = Math.ceil(cells.length / 8);
  const stream = new Uint8Array(nbytes);
  for (let j = 0; j < B; j++) for (let i = 0; i < BLOCK_N; i++) stream[i * B + j] = blocks[j][i];
  const key = whiten(nbytes);
  const dots = new Uint8Array(p.w * h);
  for (let k = 0; k < cells.length; k++) dots[cells[k]] = (stream[k >> 3] ^ key[k >> 3]) >> 7 - (k & 7) & 1;
  return dots;
}
function blockMap(p, h) {
  const B = blocksFor(p, h);
  const cells = dataCells(p.w, h);
  const nbytes = Math.ceil(cells.length / 8);
  const key = whiten(nbytes);
  const cell = Array.from({ length: B }, () => new Int32Array(BLOCK_N * 8).fill(-1));
  const flip = Array.from({ length: B }, () => new Uint8Array(BLOCK_N * 8));
  for (let k = 0; k < cells.length; k++) {
    const b = k >> 3;
    const bit = 7 - (k & 7);
    const pos = Math.floor(b / B);
    if (pos >= BLOCK_N) continue;
    const j = b % B;
    cell[j][pos * 8 + (7 - bit)] = cells[k];
    flip[j][pos * 8 + (7 - bit)] = key[b] >> bit & 1;
  }
  return { cell, flip };
}
function blockLlr(map, llr, j) {
  const cell = map.cell[j];
  const flip = map.flip[j];
  const out = new Float32Array(cell.length);
  for (let i = 0; i < cell.length; i++) out[i] = cell[i] < 0 ? 0 : flip[i] ? -llr[cell[i]] : llr[cell[i]];
  return out;
}
function markCentres(sw, sh) {
  const c = MARK / 2;
  return { tl: [c, c], tr: [sw - c, c], bl: [c, sh - c], br: [sw - c, sh - c] };
}
function sheetDots(p, h, data) {
  const sw = p.w + 2 * MARGIN;
  const sh = h + 2 * MARGIN;
  const dots = new Uint8Array(sw * sh);
  const solid = new Uint8Array(sw * sh);
  for (let y = 0; y < h; y++) dots.set(data.subarray(y * p.w, (y + 1) * p.w), (y + MARGIN) * sw + MARGIN);
  const mark = (x0, y0, ring) => {
    for (let y = 0; y < MARK; y++)
      for (let x = 0; x < MARK; x++) {
        const hole = ring && x >= 2 && x < MARK - 2 && y >= 2 && y < MARK - 2;
        dots[(y0 + y) * sw + x0 + x] = hole ? 0 : 1;
        solid[(y0 + y) * sw + x0 + x] = hole ? 0 : 1;
      }
  };
  mark(0, 0, true);
  mark(sw - MARK, 0, true);
  mark(0, sh - MARK, true);
  mark(sw - MARK, sh - MARK, false);
  const { xs, ys } = pilotGrid(p.w, h);
  for (const cy of ys)
    for (const cx of xs)
      for (let dy = -1; dy <= 1; dy++)
        for (let dx = -1; dx <= 1; dx++) {
          const i = (MARGIN + cy + dy) * sw + MARGIN + cx + dx;
          dots[i] = 1;
          solid[i] = 1;
        }
  return { sw, sh, dots, solid };
}

// src/decode.ts
function otsu(hist, total) {
  let sum = 0;
  for (let i = 0; i < 256; i++) sum += i * hist[i];
  let wb = 0;
  let sb = 0;
  let best = 0;
  let thr = 128;
  for (let t = 0; t < 256; t++) {
    wb += hist[t];
    if (!wb) continue;
    const wf = total - wb;
    if (!wf) break;
    sb += t * hist[t];
    const mb = sb / wb;
    const mf = (sum - sb) / wf;
    const v = wb * wf * (mb - mf) * (mb - mf);
    if (v > best) {
      best = v;
      thr = t;
    }
  }
  return thr;
}
function marksIn(img, x0, y0, ww, wh, win) {
  const { width, data } = img;
  const hist = new Uint32Array(256);
  for (let y = 0; y < wh; y++) for (let x = 0; x < ww; x++) hist[data[(y0 + y) * width + x0 + x]]++;
  const thr = otsu(hist, ww * wh);
  const label2 = new Int32Array(ww * wh);
  const stack = new Int32Array(ww * wh);
  const out = [];
  let next = 0;
  for (let s = 0; s < ww * wh; s++) {
    if (label2[s] || data[(y0 + Math.floor(s / ww)) * width + x0 + s % ww] > thr) continue;
    next++;
    let sp = 0;
    stack[sp++] = s;
    label2[s] = next;
    let minx = ww, maxx = 0, miny = wh, maxy = 0, area = 0, sx = 0, sy = 0;
    while (sp) {
      const c = stack[--sp];
      const cx = c % ww;
      const cy = (c - cx) / ww;
      area++;
      sx += cx;
      sy += cy;
      if (cx < minx) minx = cx;
      if (cx > maxx) maxx = cx;
      if (cy < miny) miny = cy;
      if (cy > maxy) maxy = cy;
      for (let k = 0; k < 4; k++) {
        const nx = cx + (k === 0 ? 1 : k === 1 ? -1 : 0);
        const ny = cy + (k === 2 ? 1 : k === 3 ? -1 : 0);
        if (nx < 0 || ny < 0 || nx >= ww || ny >= wh) continue;
        const n = ny * ww + nx;
        if (label2[n] || data[(y0 + ny) * width + x0 + nx] > thr) continue;
        label2[n] = next;
        stack[sp++] = n;
      }
    }
    const bw = maxx - minx + 1;
    const bh = maxy - miny + 1;
    if (bw < 6 || bh < 6 || bw > ww * 0.5 || bh > wh * 0.5) continue;
    if (minx === 0 || miny === 0 || maxx === ww - 1 || maxy === wh - 1) continue;
    const aspect = bw / bh;
    if (aspect < 0.8 || aspect > 1.25) continue;
    const fill = area / (bw * bh);
    const cxm = Math.round(sx / area);
    const cym = Math.round(sy / area);
    const centreInk = label2[cym * ww + cxm] === next;
    const solid = fill > 0.8 && centreInk;
    const ring = !centreInk && fill > 0.5 && fill < 0.87;
    if (!solid && !ring) continue;
    const side = (bw + bh) / 2;
    const ink = (dx, dy) => {
      const px = Math.round(sx / area + dx * side);
      const py = Math.round(sy / area + dy * side);
      return px >= 0 && py >= 0 && px < ww && py < wh && label2[py * ww + px] === next;
    };
    const wall = [[0.375, 0], [-0.375, 0], [0, 0.375], [0, -0.375], [0.375, 0.375], [-0.375, 0.375], [0.375, -0.375], [-0.375, -0.375]];
    if (wall.filter(([dx, dy]) => ink(dx, dy)).length < 7) continue;
    if (ring && [[0.1, 0], [-0.1, 0], [0, 0.1], [0, -0.1]].some(([dx, dy]) => ink(dx, dy))) continue;
    let wsum = 0, wx = 0, wy = 0;
    for (let y = Math.max(0, miny - 2); y <= Math.min(wh - 1, maxy + 2); y++)
      for (let x = Math.max(0, minx - 2); x <= Math.min(ww - 1, maxx + 2); x++) {
        const wgt = Math.max(0, thr + 1 - data[(y0 + y) * width + x0 + x]) + 0;
        wsum += wgt;
        wx += wgt * (x + 0.5);
        wy += wgt * (y + 0.5);
      }
    if (!wsum) continue;
    out.push({ x: x0 + wx / wsum, y: y0 + wy / wsum, area, solid, win, side: (bw + bh) / 2 });
  }
  return out.sort((a, b) => b.area - a.area).slice(0, 5);
}
function findMarks(img) {
  const m = marksAt(img, 0.3) ?? marksAt(img, 0.5);
  if (m) return m;
  for (const box of inkBoxes(img)) {
    const found = marksAt(img, 0.3, box) ?? marksAt(img, 0.5, box);
    if (found) return found;
  }
  return null;
}
function inkBoxes(img) {
  const { width: W, height: H, data } = img;
  const step = 4;
  const hist = new Uint32Array(256);
  let n = 0;
  for (let y = 0; y < H; y += step) for (let x = 0; x < W; x += step) hist[data[y * W + x]]++, n++;
  const thr = otsu(hist, n);
  const rows = new Uint32Array(Math.ceil(H / step)), cols = new Uint32Array(Math.ceil(W / step));
  for (let y = 0; y < H; y += step)
    for (let x = 0; x < W; x += step)
      if (data[y * W + x] <= thr) {
        rows[y / step]++;
        cols[x / step]++;
      }
  const span = (a, need) => {
    let lo = 0, hi = a.length - 1;
    while (lo < a.length && a[lo] < need) lo++;
    while (hi > lo && a[hi] < need) hi--;
    return lo < hi ? [lo, hi] : null;
  };
  const bands = (a, need) => {
    const out = [];
    let lo = -1, last = -1;
    for (let i = 0; i < a.length; i++) {
      if (a[i] < need) continue;
      if (lo >= 0 && i - last > 3) out.push([lo, last]), lo = -1;
      if (lo < 0) lo = i;
      last = i;
    }
    if (lo >= 0) out.push([lo, last]);
    return out.filter(([x, y]) => x < y).sort((p, q) => q[1] - q[0] - (p[1] - p[0]));
  };
  const needRow = Math.max(3, cols.length * 0.25);
  const all = span(rows, needRow);
  const rowSpans = all ? [all, ...bands(rows, needRow).filter(([a, b]) => a !== all[0] || b !== all[1])] : [];
  const pad = Math.round(Math.max(W, H) * 0.02);
  const boxes = [];
  for (const r of rowSpans) {
    const c = span(cols, Math.max(3, (r[1] - r[0]) * 0.05));
    if (!c) continue;
    const x = Math.max(0, c[0] * step - pad), y = Math.max(0, r[0] * step - pad);
    boxes.push({ x, y, w: Math.min(W, c[1] * step + pad) - x, h: Math.min(H, r[1] * step + pad) - y });
  }
  return boxes;
}
function marksAt(img, share, box = { x: 0, y: 0, w: img.width, h: img.height }) {
  const wx = Math.round(box.w * share);
  const wy = Math.round(box.h * share);
  const wins = [[box.x, box.y], [box.x + box.w - wx, box.y], [box.x, box.y + box.h - wy], [box.x + box.w - wx, box.y + box.h - wy]];
  const per = wins.map(([x, y], i) => marksIn(img, x, y, wx, wy, i));
  let best = null;
  const pick = (w, solid) => per[w].filter((m) => m.solid === solid);
  for (let sw = 0; sw < 4; sw++) {
    for (const s of pick(sw, true)) {
      const others = [0, 1, 2, 3].filter((i) => i !== sw);
      for (const a of pick(others[0], false))
        for (const b of pick(others[1], false))
          for (const c of pick(others[2], false)) {
            const rings = [a, b, c];
            const sizes = [s.side, a.side, b.side, c.side];
            if (Math.max(...sizes) / Math.min(...sizes) > 1.3) continue;
            const far = rings.map((r) => Math.hypot(r.x - s.x, r.y - s.y));
            const iTl = far.indexOf(Math.max(...far));
            const tl = rings[iTl];
            const [u, v] = rings.filter((_, i) => i !== iTl);
            const cross = (u.x - tl.x) * (v.y - tl.y) - (u.y - tl.y) * (v.x - tl.x);
            const [tr, bl] = cross > 0 ? [u, v] : [v, u];
            const diag = Math.hypot(s.x - tl.x, s.y - tl.y);
            const par = Math.hypot(tl.x + s.x - tr.x - bl.x, tl.y + s.y - tr.y - bl.y) / diag;
            if (par > 0.03) continue;
            const score = par + Math.abs(Math.hypot(tr.x - tl.x, tr.y - tl.y) - Math.hypot(bl.x - tl.x, bl.y - tl.y)) / diag;
            if (!best || score < best.score) best = { score, m: { tl: [tl.x, tl.y], tr: [tr.x, tr.y], bl: [bl.x, bl.y], br: [s.x, s.y] } };
          }
    }
  }
  return best ? best.m : threeMarks(per);
}
function threeMarks(per) {
  const sizeOk = (ms) => Math.max(...ms.map((m) => m.side)) / Math.min(...ms.map((m) => m.side)) <= 1.3;
  let best = null;
  const consider = (tl, tr, bl, br) => {
    const ux = tr.x - tl.x, uy = tr.y - tl.y, vx = bl.x - tl.x, vy = bl.y - tl.y;
    const cos = Math.abs(ux * vx + uy * vy) / (Math.hypot(ux, uy) * Math.hypot(vx, vy));
    if (cos > 0.05) return;
    const score = cos + Math.abs(Math.hypot(ux, uy) - Math.hypot(vx, vy)) / (Math.hypot(ux, uy) + Math.hypot(vx, vy));
    if (!best || score < best.score) best = { score, m: { tl: [tl.x, tl.y], tr: [tr.x, tr.y], bl: [bl.x, bl.y], br } };
  };
  const orient = (tl, a, b) => (a.x - tl.x) * (b.y - tl.y) - (a.y - tl.y) * (b.x - tl.x) > 0 ? [a, b] : [b, a];
  for (let sw = 0; sw < 4; sw++) {
    const others = [0, 1, 2, 3].filter((i) => i !== sw);
    for (const s of per[sw].filter((m) => m.solid))
      for (let i = 0; i < 3; i++)
        for (let j = i + 1; j < 3; j++)
          for (const a of per[others[i]].filter((m) => !m.solid))
            for (const b of per[others[j]].filter((m) => !m.solid)) {
              if (!sizeOk([s, a, b])) continue;
              const da = Math.hypot(a.x - s.x, a.y - s.y), db = Math.hypot(b.x - s.x, b.y - s.y), dab = Math.hypot(a.x - b.x, a.y - b.y);
              if (dab > da && dab > db) {
                const [tr, bl] = orient({ x: a.x + b.x - s.x, y: a.y + b.y - s.y }, a, b);
                consider({ ...a, x: a.x + b.x - s.x, y: a.y + b.y - s.y }, tr, bl, [s.x, s.y]);
              } else {
                const [tl, x] = da > db ? [a, b] : [b, a];
                const cross = (x.x - tl.x) * (s.y - tl.y) - (x.y - tl.y) * (s.x - tl.x);
                const fourth = { ...x, x: tl.x + s.x - x.x, y: tl.y + s.y - x.y };
                if (cross > 0) consider(tl, x, fourth, [s.x, s.y]);
                else consider(tl, fourth, x, [s.x, s.y]);
              }
            }
    const w3 = [0, 1, 2, 3].filter((i) => i !== sw);
    for (const a of per[w3[0]].filter((m) => !m.solid))
      for (const b of per[w3[1]].filter((m) => !m.solid))
        for (const c of per[w3[2]].filter((m) => !m.solid)) {
          if (!sizeOk([a, b, c])) continue;
          const d = [Math.hypot(b.x - c.x, b.y - c.y), Math.hypot(a.x - c.x, a.y - c.y), Math.hypot(a.x - b.x, a.y - b.y)];
          const iTl = d.indexOf(Math.max(...d));
          const tl = [a, b, c][iTl];
          const [u, v] = [a, b, c].filter((_, i) => i !== iTl);
          const [tr, bl] = orient(tl, u, v);
          consider(tl, tr, bl, [tr.x + bl.x - tl.x, tr.y + bl.y - tl.y]);
        }
  }
  return best ? best.m : null;
}
function homography(src, dst) {
  const A = [];
  for (let i = 0; i < 4; i++) {
    const [x, y] = src[i];
    const [u, v] = dst[i];
    A.push([x, y, 1, 0, 0, 0, -u * x, -u * y, u]);
    A.push([0, 0, 0, x, y, 1, -v * x, -v * y, v]);
  }
  for (let c = 0; c < 8; c++) {
    let piv = c;
    for (let r = c + 1; r < 8; r++) if (Math.abs(A[r][c]) > Math.abs(A[piv][c])) piv = r;
    [A[c], A[piv]] = [A[piv], A[c]];
    const d = A[c][c];
    if (Math.abs(d) < 1e-12) throw new Error("degenerate marks");
    for (let k = c; k < 9; k++) A[c][k] /= d;
    for (let r = 0; r < 8; r++) {
      if (r === c) continue;
      const f = A[r][c];
      if (f) for (let k = c; k < 9; k++) A[r][k] -= f * A[c][k];
    }
  }
  return [...A.map((r) => r[8]), 1];
}
var apply = (H, x, y) => {
  const w = H[6] * x + H[7] * y + H[8];
  return [(H[0] * x + H[1] * y + H[2]) / w, (H[3] * x + H[4] * y + H[5]) / w];
};
function locatePilots(img, H, w, h, pitch) {
  const { xs, ys } = pilotGrid(w, h);
  if (xs.length < 2 || ys.length < 2) return null;
  const { width, height, data } = img;
  const reach = Math.round(2.5 * pitch);
  const inner = [];
  for (let a = -2; a <= 2; a++) for (let b = -2; b <= 2; b++) inner.push([a * 0.5 * pitch, b * 0.5 * pitch]);
  const ring = [];
  for (let k = -4; k <= 4; k++) {
    const t = k * 0.5 * pitch;
    ring.push([t, -2 * pitch], [t, 2 * pitch], [-2 * pitch, t], [2 * pitch, t]);
  }
  const px = (x, y) => {
    const ix = Math.round(x), iy = Math.round(y);
    return ix < 0 || iy < 0 || ix >= width || iy >= height ? 255 : data[iy * width + ix];
  };
  const score = (cx, cy) => {
    let a = 0, b = 0;
    for (const [dx2, dy2] of inner) a += px(cx + dx2, cy + dy2);
    for (const [dx2, dy2] of ring) b += px(cx + dx2, cy + dy2);
    return b / ring.length - a / inner.length;
  };
  const med = (a) => a.length ? a.slice().sort((p, q) => p - q)[a.length >> 1] : 0;
  const nx = xs.length, ny = ys.length;
  const dx = new Float32Array(nx * ny), dy = new Float32Array(nx * ny);
  const ok = new Uint8Array(nx * ny);
  let found = 0;
  for (let j = 0; j < ny; j++)
    for (let i = 0; i < nx; i++) {
      const [px0, py0] = apply(H, MARGIN + xs[i] + 0.5, MARGIN + ys[j] + 0.5);
      const near = [];
      for (const [a, b] of [[-1, 0], [0, -1], [-1, -1], [1, -1]]) {
        const ii = i + a, jj = j + b;
        if (ii >= 0 && jj >= 0 && ii < nx && ok[jj * nx + ii]) near.push(jj * nx + ii);
      }
      const pdx = near.length ? med(near.map((q) => dx[q])) : 0;
      const pdy = near.length ? med(near.map((q) => dy[q])) : 0;
      const cx = Math.round(px0 + pdx), cy = Math.round(py0 + pdy);
      let best = -1e9, bx = 0, by = 0;
      const grid = /* @__PURE__ */ new Map();
      for (let sy2 = -reach; sy2 <= reach; sy2++)
        for (let sx = -reach; sx <= reach; sx++) {
          const v = score(cx + sx, cy + sy2);
          grid.set((sy2 + reach) * (2 * reach + 1) + sx + reach, v);
          if (v > best) best = v, bx = sx, by = sy2;
        }
      let sum = 0;
      for (const v of grid.values()) sum += v;
      const floor = best - 0.08 * (best - sum / grid.size);
      let wsum = 0, wx = 0, wy = 0;
      for (const [key, v] of grid) {
        if (v < floor) continue;
        const sy2 = Math.floor(key / (2 * reach + 1)) - reach;
        const sx = key % (2 * reach + 1) - reach;
        if (Math.abs(sx - bx) > pitch || Math.abs(sy2 - by) > pitch) continue;
        wsum += v - floor + 1e-3;
        wx += (v - floor + 1e-3) * sx;
        wy += (v - floor + 1e-3) * sy2;
      }
      const fx = wsum ? wx / wsum - bx : 0;
      const fy = wsum ? wy / wsum - by : 0;
      const k = j * nx + i;
      dx[k] = cx + bx + fx - px0;
      dy[k] = cy + by + fy - py0;
      if (best > 25 && Math.abs(bx) < reach && Math.abs(by) < reach) {
        ok[k] = 1;
        found++;
      }
    }
  const gx = med([...dx].filter((_, k) => ok[k])), gy = med([...dy].filter((_, k) => ok[k]));
  const fdx = new Float32Array(nx * ny), fdy = new Float32Array(nx * ny);
  for (let j = 0; j < ny; j++)
    for (let i = 0; i < nx; i++) {
      const ax = [], ay = [];
      for (let b = -1; b <= 1; b++)
        for (let a = -1; a <= 1; a++) {
          const ii = i + a, jj = j + b;
          if ((a || b) && ii >= 0 && jj >= 0 && ii < nx && jj < ny && ok[jj * nx + ii]) {
            ax.push(dx[jj * nx + ii]);
            ay.push(dy[jj * nx + ii]);
          }
        }
      const k = j * nx + i;
      const mx = ax.length ? med(ax) : gx, my = ay.length ? med(ay) : gy;
      if (ok[k] && Math.hypot(dx[k] - mx, dy[k] - my) < 0.75 * pitch) {
        fdx[k] = dx[k];
        fdy[k] = dy[k];
      } else {
        fdx[k] = mx;
        fdy[k] = my;
      }
    }
  let max = 0;
  for (let k = 0; k < nx * ny; k++) max = Math.max(max, Math.hypot(fdx[k], fdy[k]));
  const at = (x, y) => {
    const u = Math.max(0, Math.min(nx - 1, (x - PILOT_FIRST) / PILOT_STEP));
    const v = Math.max(0, Math.min(ny - 1, (y - PILOT_FIRST) / PILOT_STEP));
    const i0 = Math.min(nx - 2, Math.floor(u)), j0 = Math.min(ny - 2, Math.floor(v));
    const a = u - i0, b = v - j0;
    const m = (f) => (f[j0 * nx + i0] * (1 - a) + f[j0 * nx + i0 + 1] * a) * (1 - b) + (f[(j0 + 1) * nx + i0] * (1 - a) + f[(j0 + 1) * nx + i0 + 1] * a) * b;
    return [m(fdx), m(fdy)];
  };
  let sy = 0, syy = 0, sd = 0, sdy = 0, cnt = 0;
  for (let j = 0; j < ny; j++)
    for (let i = 0; i < nx; i++) {
      const y = ys[j];
      sy += y;
      syy += y * y;
      sd += fdy[j * nx + i];
      sdy += y * fdy[j * nx + i];
      cnt++;
    }
  const den = cnt * syy - sy * sy;
  const slopeY = den ? (cnt * sdy - sy * sd) / den : 0;
  return { at, found, total: nx * ny, max, slopeY };
}
function sampleDots(img, H, w, h, warp) {
  const values = new Float32Array(w * h);
  const [ox, oy] = apply(H, MARGIN, MARGIN);
  const [ex, ey] = apply(H, MARGIN + 1, MARGIN);
  const [fx, fy] = apply(H, MARGIN, MARGIN + 1);
  const dxx = ex - ox, dxy = ey - oy, dyx = fx - ox, dyy = fy - oy;
  const { width, height, data } = img;
  const taps = [[0, 0], [-0.2, -0.2], [0.2, -0.2], [-0.2, 0.2], [0.2, 0.2]];
  for (let j = 0; j < h; j++) {
    for (let i = 0; i < w; i++) {
      let [cx, cy] = apply(H, MARGIN + i + 0.5, MARGIN + j + 0.5);
      if (warp) {
        const [wx, wy] = warp.at(i, j);
        cx += wx;
        cy += wy;
      }
      let acc = 0;
      for (const [a, b] of taps) {
        const x = cx + a * dxx + b * dyx - 0.5;
        const y = cy + a * dxy + b * dyy - 0.5;
        const x0 = Math.max(0, Math.min(width - 2, Math.floor(x)));
        const y0 = Math.max(0, Math.min(height - 2, Math.floor(y)));
        const fxr = Math.max(0, Math.min(1, x - x0));
        const fyr = Math.max(0, Math.min(1, y - y0));
        const p = y0 * width + x0;
        acc += (data[p] * (1 - fxr) + data[p + 1] * fxr) * (1 - fyr) + (data[p + width] * (1 - fxr) + data[p + width + 1] * fxr) * fyr;
      }
      values[j * w + i] = acc / taps.length;
    }
  }
  return { w, h, values };
}
function sampleLattice(img, H, w, h, warp, thr, scale) {
  const lw = 2 * w + 1, lh = 2 * h + 1;
  const out = new Float32Array(lw * lh);
  const { width, height, data } = img;
  for (let v = 0; v < lh; v++) {
    const y = v / 2;
    const cj = Math.min(h - 1, Math.floor(y));
    for (let u = 0; u < lw; u++) {
      const x = u / 2;
      let [px, py] = apply(H, MARGIN + x, MARGIN + y);
      if (warp) {
        const [wx, wy] = warp.at(x - 0.5, y - 0.5);
        px += wx;
        py += wy;
      }
      px -= 0.5;
      py -= 0.5;
      const x0 = Math.max(0, Math.min(width - 2, Math.floor(px))), y0 = Math.max(0, Math.min(height - 2, Math.floor(py)));
      const fx = Math.max(0, Math.min(1, px - x0)), fy = Math.max(0, Math.min(1, py - y0));
      const p = y0 * width + x0;
      const val = (data[p] * (1 - fx) + data[p + 1] * fx) * (1 - fy) + (data[p + width] * (1 - fx) + data[p + width + 1] * fx) * fy;
      const c = cj * w + Math.min(w - 1, Math.floor(x));
      const z = (thr[c] - val) / scale[c];
      out[v * lw + u] = z > 3 ? 3 : z < -3 ? -3 : z;
    }
  }
  return out;
}
var TILE = 32;
function thresholdDots(s) {
  const { w, h, values } = s;
  const tx = Math.max(1, Math.ceil(w / TILE));
  const ty = Math.max(1, Math.ceil(h / TILE));
  const thr = new Float32Array(tx * ty);
  const half = new Float32Array(tx * ty);
  const hist = new Uint32Array(256);
  let gT = 128, gH = 40;
  const tiles = [];
  for (let j = 0; j < ty; j++)
    for (let i = 0; i < tx; i++) {
      hist.fill(0);
      let n = 0;
      for (let y = j * TILE; y < Math.min(h, (j + 1) * TILE); y++)
        for (let x = i * TILE; x < Math.min(w, (i + 1) * TILE); x++) {
          hist[Math.max(0, Math.min(255, Math.round(values[y * w + x])))]++;
          n++;
        }
      let t = otsu(hist, n);
      let lo = 0, nl = 0, hi = 0, nh = 0, sl = 1, sh = 1;
      for (let pass = 0; pass < 3; pass++) {
        lo = 0;
        nl = 0;
        hi = 0;
        nh = 0;
        let lo2 = 0, hi2 = 0;
        for (let v = 0; v < 256; v++) {
          if (v <= t) lo += v * hist[v], lo2 += v * v * hist[v], nl += hist[v];
          else hi += v * hist[v], hi2 += v * v * hist[v], nh += hist[v];
        }
        if (!nl || !nh) break;
        const ml = lo / nl, mh = hi / nh;
        sl = Math.max(3, Math.sqrt(Math.max(0, lo2 / nl - ml * ml)));
        sh = Math.max(3, Math.sqrt(Math.max(0, hi2 / nh - mh * mh)));
        t = Math.round(ml + (mh - ml) * sl / (sl + sh));
      }
      const k = j * tx + i;
      if (nl && nh && hi / nh - lo / nl > 30) {
        thr[k] = t + 0.5;
        half[k] = (hi / nh - lo / nl) / 2;
        gT = thr[k];
        gH = half[k];
        tiles.push(k);
      } else {
        thr[k] = NaN;
      }
    }
  for (let k = 0; k < thr.length; k++) if (Number.isNaN(thr[k])) thr[k] = gT, half[k] = gH;
  const bits = new Uint8Array(w * h);
  const z = new Float32Array(w * h);
  const thrAt = new Float32Array(w * h), scaleAt = new Float32Array(w * h);
  for (let y = 0; y < h; y++) {
    const fy = Math.max(0, Math.min(ty - 1, (y + 0.5) / TILE - 0.5));
    const j0 = Math.min(ty - 1, Math.floor(fy));
    const j1 = Math.min(ty - 1, j0 + 1);
    const ay = fy - j0;
    for (let x = 0; x < w; x++) {
      const fx = Math.max(0, Math.min(tx - 1, (x + 0.5) / TILE - 0.5));
      const i0 = Math.min(tx - 1, Math.floor(fx));
      const i1 = Math.min(tx - 1, i0 + 1);
      const ax = fx - i0;
      const mix = (a) => (a[j0 * tx + i0] * (1 - ax) + a[j0 * tx + i1] * ax) * (1 - ay) + (a[j1 * tx + i0] * (1 - ax) + a[j1 * tx + i1] * ax) * ay;
      const t = mix(thr);
      const d = Math.max(8, mix(half));
      const v = values[y * w + x];
      bits[y * w + x] = v < t ? 1 : 0;
      z[y * w + x] = (t - v) / d;
      thrAt[y * w + x] = t;
      scaleAt[y * w + x] = d;
    }
  }
  return { bits, z, thr: thrAt, scale: scaleAt };
}
var log = (opts, m) => opts.log?.(m);
async function readSheet(img, profile, marks = findMarks(img), opts = {}) {
  let best = null;
  let deltas = opts.effort === "fast" ? [0, 1, -1, 2, -2] : [0, 1, -1, 2, -2, 3, -3, 4, -4, 5, -5, 6, -6, 7, -7, 8, -8, 9, -9, 10, -10, 12, -12];
  const tried = /* @__PURE__ */ new Set();
  while (deltas.length) {
    const delta = deltas.shift();
    if (tried.has(delta)) continue;
    tried.add(delta);
    const r = await readSheetRows(img, profile, marks, delta, opts);
    if (!r) continue;
    if (!best || r.blocks.length > best.blocks.length) best = r;
    opts.onBlocks?.(opts.page ?? 0, best.states);
    if (best.blocks.length > best.total * 0.5) break;
    if (tried.size === 1 && r.pilots && r.pilots.slopeY) {
      const guess = delta - r.pilots.slopeY * r.h / r.pitch;
      log(opts, `${profile.id}: the pilots suggest ${guess >= 0 ? "+" : ""}${guess.toFixed(1)} rows`);
      const size = Math.abs(guess) + 0.8;
      const key = (x) => Math.abs(Math.abs(x) - size) + (Math.sign(x) === Math.sign(guess) ? 0 : 0.25);
      deltas.sort((x, y) => key(x) - key(y));
    }
  }
  return best;
}
async function readSheetRows(img, profile, marks, delta, opts) {
  const log2 = opts.log;
  if (!marks) return null;
  const sw = profile.w + 2 * MARGIN;
  const pitch = Math.hypot(marks.tr[0] - marks.tl[0], marks.tr[1] - marks.tl[1]) / (sw - MARK);
  const sh = Math.round(Math.hypot(marks.bl[0] - marks.tl[0], marks.bl[1] - marks.tl[1]) / pitch) + MARK + delta;
  const h = sh - 2 * MARGIN;
  if (h < 2 || h > profile.hMax + 8 || blocksFor(profile, h) < 1) return null;
  const c = markCentres(sw, sh);
  const H = homography([c.tl, c.tr, c.bl, c.br], [marks.tl, marks.tr, marks.bl, marks.br]);
  const warp = locatePilots(img, H, profile.w, h, pitch);
  const sampled = sampleDots(img, H, profile.w, h, warp);
  const th = thresholdDots(sampled);
  const zc = clippedZ(th.z);
  let patch = null;
  let patchCoef = null;
  const patches = () => patch ??= patchFeatures(sampleLattice(img, H, profile.w, h, warp, th.thr, th.scale), profile.w, h);
  const map = blockMap(profile, h);
  const B = map.cell.length;
  const got = new Array(B).fill(null);
  const states = new Uint8Array(B);
  let have = 0;
  let coef = DEFAULT_COEF;
  let llr = detect(zc, profile.w, h, coef);
  const decoder = opts.decoder ?? localDecoder;
  const run = async (indices, patient = false) => {
    const todo = indices.filter((j) => !got[j]);
    const res = await decoder(todo.map((j) => ({ llr: blockLlr(map, llr, j), nsym: profile.nsym, patient })));
    let n = 0;
    res.forEach((b, t) => {
      if (b) {
        got[todo[t]] = b;
        states[todo[t]] = patient ? 2 : 1;
        n++;
      }
    });
    have += n;
    if (n) opts.onBlocks?.(opts.page ?? 0, states);
    return n;
  };
  const all = [...Array(B).keys()];
  const probe = all.filter((_, k) => k % Math.max(1, Math.floor(B / 48)) === 0);
  let ok = false;
  for (const c2 of DEFAULT_PATCHES) {
    llr = detectLinear(patches(), profile.w, h, [c2]);
    if (ok = await run(probe) > 0) {
      patchCoef = c2.slice();
      break;
    }
  }
  if (!ok) {
    for (const f of [1, 0.6, 1.5]) {
      coef = DEFAULT_COEF.map((v, k) => k === 0 ? v : v * f);
      llr = detect(zc, profile.w, h, coef);
      if (ok = await run(probe) > 0) break;
    }
  }
  if (ok) {
    log2?.(`${profile.id}: first pass (rows ${delta >= 0 ? "+" : ""}${delta})`);
    const sample = all.filter((_, k) => k % Math.max(1, Math.floor(B / 240)) === 0);
    await run(sample);
    if (have < 60) await run(all);
    log2?.(`${profile.id}: ${have} / ${B} blocks read`);
    for (let round = 0; round < 4 && have < B; round++) {
      const k = knownDots(map, got, profile.nsym, 2e5);
      const fitted = fitLinear(patches(), k.cells, k.black, patchCoef);
      if (fitted) {
        patchCoef = fitted;
        llr = detectLinear(patches(), profile.w, h, [fitted]);
      } else {
        const learned = fitDetector(zc, profile.w, h, k.cells, k.black, coef);
        if (!learned) break;
        coef = learned;
        llr = detect(zc, profile.w, h, coef);
      }
      if (!await run(all)) break;
      log2?.(`${profile.id}: ${have} / ${B} blocks read`);
    }
    if (have < B && opts.effort !== "fast") {
      log2?.(`${profile.id}: ${have} / ${B} blocks read, trying harder on the others`);
      await run(all, true);
    }
    if (opts.effort !== "fast") {
      const grids = opts.effort === "thorough" ? [[6, 8], [6, 8], [10, 14], [10, 14]] : [[6, 8], [6, 8]];
      for (const [rx, ry] of grids) {
        if (have >= B) break;
        log2?.(`${profile.id}: ${have} / ${B} blocks read, adapting to each part of the page`);
        const k = knownDots(map, got, profile.nsym, 6e5);
        if (k.cells.length < 2e4) break;
        llr = patchCoef ? detectLinear(patches(), profile.w, h, fitLinearRegions(patches(), profile.w, h, k.cells, k.black, rx, ry, patchCoef), rx, ry) : detectRegional(zc, profile.w, h, fitRegional(zc, profile.w, h, k.cells, k.black, rx, ry, coef));
        if (!await run(all, true)) break;
      }
    }
  }
  const bits = new Uint8Array(profile.w * h);
  const live = new Uint8Array(profile.w * h);
  for (const k of dataCells(profile.w, h)) live[k] = 1;
  for (let k = 0; k < bits.length; k++) bits[k] = live[k] && llr[k] > 0 ? 1 : 0;
  let badRate = 0;
  if (have) {
    const k = knownDots(map, got, profile.nsym, 6e4);
    let bad = 0;
    for (let i = 0; i < k.cells.length; i++) if ((llr[k.cells[i]] > 0 ? 1 : 0) !== k.black[i]) bad++;
    badRate = bad / Math.max(1, k.cells.length);
  }
  for (let j = 0; j < B; j++) if (!got[j]) states[j] = 3;
  return { profile, h, blocks: got.filter((b) => !!b), states, total: B, pitch, badRate, values: sampled.values, bits, pilots: warp ? { found: warp.found, total: warp.total, max: warp.max, slopeY: warp.slopeY } : null };
}
function knownDots(map, got, nsym, maxSamples) {
  const read = got.map((b, j) => b ? j : -1).filter((j) => j >= 0);
  const stride = Math.max(1, Math.floor(read.length * BLOCK_N * 8 / maxSamples));
  const cells = [];
  const black = [];
  for (const j of read) {
    const word = sealBlock(got[j], nsym);
    for (let i = j % stride; i < BLOCK_N * 8; i += stride) {
      const cell = map.cell[j][i];
      if (cell < 0) continue;
      cells.push(cell);
      black.push(word[i >> 3] >> 7 - (i & 7) & 1 ^ map.flip[j][i]);
    }
  }
  return { cells: Int32Array.from(cells), black: Uint8Array.from(black) };
}
async function decodeImages(images, profiles2 = PROFILES, opts = {}) {
  const bySet = /* @__PURE__ */ new Map();
  const sheets = [];
  let used = null;
  for (const [page, img] of images.entries()) {
    const marks = findMarks(img);
    let best = null;
    if (marks) for (const p of used ? [used, ...profiles2.filter((x) => x !== used)] : profiles2) {
      const r = await readSheet(img, p, marks, { ...opts, page });
      if (r && (!best || r.blocks.length > best.blocks.length)) best = r;
      if (best && best.blocks.length > best.total * 0.5) break;
    }
    if (!best) {
      sheets.push({ profile: "?", h: 0, blocks: 0, ok: 0, slow: 0, deform: 0, badRate: 0, marks: !!marks });
      continue;
    }
    used = best.profile;
    opts.onBlocks?.(page, best.states);
    const slow = best.states.reduce((n, s) => n + (s === 2 ? 1 : 0), 0);
    const votes = /* @__PURE__ */ new Map();
    for (const b of best.blocks) votes.set(b.set, (votes.get(b.set) ?? 0) + 1);
    const set = [...votes.entries()].sort((a, b) => b[1] - a[1])[0]?.[0];
    const full = blocksFor(best.profile, best.profile.hMax);
    const mineIdx = best.blocks.filter((b) => b.set === set).map((b) => b.idx);
    const sheetNo = mineIdx.length ? Math.floor(Math.min(...mineIdx) / full) + 1 : 0;
    sheets.push({ profile: best.profile.id, h: best.h, blocks: best.total, ok: best.blocks.length, slow, deform: best.pilots?.max ?? 0, badRate: best.badRate, marks: true, set, sheetNo });
    if (set === void 0) continue;
    const group = bySet.get(set) ?? { blocks: [], nsym: best.profile.nsym, pages: [], full, sheetNos: [] };
    group.blocks.push(...best.blocks.filter((b) => b.set === set));
    group.pages.push(page);
    if (sheetNo) group.sheetNos.push(sheetNo);
    bySet.set(set, group);
  }
  const sets = [...bySet.entries()].sort((a, b) => b[1].blocks.length - a[1].blocks.length).map(([set, g]) => {
    const r = assembleSet(g.blocks, g.nsym);
    const totalSheets = r.d + r.q > 0 ? Math.ceil((r.d + r.q) / g.full) : 0;
    const sheetsSeen = [...new Set(g.sheetNos)].sort((a, b) => a - b);
    const sheetsMissing = [];
    for (let n = 1; n <= totalSheets; n++) if (!sheetsSeen.includes(n)) sheetsMissing.push(n);
    return { set, payload: r.payload, direct: r.direct, rebuilt: r.rebuilt, missing: r.missing, pages: g.pages, totalSheets, sheetsSeen, sheetsMissing };
  });
  const first = sets[0] ?? { payload: null, direct: 0, rebuilt: 0, missing: 0 };
  return { payload: first.payload, sheets, direct: first.direct, rebuilt: first.rebuilt, missing: first.missing, sets };
}
async function decodeAllFiles(images, profiles2 = PROFILES, opts = {}) {
  const info = await decodeImages(images, profiles2, opts);
  const sets = info.sets.map((s) => {
    let files = null;
    if (s.payload) try {
      files = unpackBundle(s.payload);
    } catch {
      files = null;
    }
    return { ...s, files };
  });
  return { sets, info };
}

// src/encode.ts
function encodeBytes(payload, opts = {}) {
  const profile = opts.profile ?? PROFILES[0];
  const nsym = profile.nsym;
  const d = dataBlockCount(payload.length, nsym);
  const qMin = Math.max(2, Math.ceil(d * (opts.parity ?? 0.12)));
  const full = blocksFor(profile, profile.hMax);
  const t0 = d + qMin;
  const pagesFull = Math.floor(t0 / full);
  const rest2 = t0 - pagesFull * full;
  const lastH = rest2 ? rowsFor(profile, rest2) : 0;
  const total = pagesFull * full + (rest2 ? blocksFor(profile, lastH) : 0);
  const q = total - d;
  if (total > 65535) throw new Error("page codec: payload too large for one set");
  const set = opts.set ?? Math.floor(Math.random() * 65536);
  const sealed = makeBlocks(payload, nsym, q, set).map((b) => sealBlock(b, nsym));
  const sheets = [];
  for (let at = 0, page = 0; at < total; page++) {
    const h = page < pagesFull ? profile.hMax : lastH;
    const n = blocksFor(profile, h);
    const data = blocksToDots(profile, h, sealed.slice(at, at + n));
    const sh = sheetDots(profile, h, data);
    sheets.push({ profile, h, data, ...sh, blocks: [at, at + n - 1] });
    at += n;
  }
  return { sheets, set, dataBlocks: d, parityBlocks: q, payloadBytes: payload.length };
}
function encodeFiles(files, opts = {}) {
  return encodeBytes(packBundle(files), opts);
}

// src/font5x7.ts
var GLYPHS = {
  " ": [0, 0, 0, 0, 0, 0, 0],
  A: [14, 17, 17, 31, 17, 17, 17],
  B: [30, 17, 17, 30, 17, 17, 30],
  C: [14, 17, 16, 16, 16, 17, 14],
  D: [30, 17, 17, 17, 17, 17, 30],
  E: [31, 16, 16, 30, 16, 16, 31],
  F: [31, 16, 16, 30, 16, 16, 16],
  G: [14, 17, 16, 23, 17, 17, 15],
  H: [17, 17, 17, 31, 17, 17, 17],
  I: [14, 4, 4, 4, 4, 4, 14],
  J: [7, 2, 2, 2, 2, 18, 12],
  K: [17, 18, 20, 24, 20, 18, 17],
  L: [16, 16, 16, 16, 16, 16, 31],
  M: [17, 27, 21, 21, 17, 17, 17],
  N: [17, 17, 25, 21, 19, 17, 17],
  O: [14, 17, 17, 17, 17, 17, 14],
  P: [30, 17, 17, 30, 16, 16, 16],
  Q: [14, 17, 17, 17, 21, 18, 13],
  R: [30, 17, 17, 30, 20, 18, 17],
  S: [15, 16, 16, 14, 1, 1, 30],
  T: [31, 4, 4, 4, 4, 4, 4],
  U: [17, 17, 17, 17, 17, 17, 14],
  V: [17, 17, 17, 17, 17, 10, 4],
  W: [17, 17, 17, 21, 21, 21, 10],
  X: [17, 17, 10, 4, 10, 17, 17],
  Y: [17, 17, 17, 10, 4, 4, 4],
  Z: [31, 1, 2, 4, 8, 16, 31],
  "0": [14, 17, 19, 21, 25, 17, 14],
  "1": [4, 12, 4, 4, 4, 4, 14],
  "2": [14, 17, 1, 2, 4, 8, 31],
  "3": [31, 2, 4, 2, 1, 17, 14],
  "4": [2, 6, 10, 18, 31, 2, 2],
  "5": [31, 16, 30, 1, 1, 17, 14],
  "6": [6, 8, 16, 30, 17, 17, 14],
  "7": [31, 1, 2, 4, 8, 8, 8],
  "8": [14, 17, 17, 14, 17, 17, 14],
  "9": [14, 17, 17, 15, 1, 2, 12],
  "-": [0, 0, 0, 31, 0, 0, 0],
  ".": [0, 0, 0, 0, 0, 12, 12],
  ",": [0, 0, 0, 0, 12, 4, 8],
  ":": [0, 12, 12, 0, 12, 12, 0],
  "/": [0, 1, 2, 4, 8, 16, 0],
  "(": [2, 4, 8, 8, 8, 4, 2],
  ")": [8, 4, 2, 2, 2, 4, 8],
  "'": [4, 4, 8, 0, 0, 0, 0],
  "+": [0, 4, 4, 31, 4, 4, 0],
  "%": [24, 25, 2, 4, 8, 19, 3],
  "^": [4, 10, 17, 0, 0, 0, 0],
  "#": [10, 10, 31, 10, 31, 10, 10],
  "?": [14, 17, 1, 2, 4, 0, 4]
};
var fontText = (t) => t.normalize("NFD").replace(/[̀-ͯ]/g, "").toUpperCase().replace(/./g, (c) => c in GLYPHS ? c : "?");
function drawText(img, stride, x0, y0, text, scale) {
  const s = fontText(text);
  for (let k = 0; k < s.length; k++) {
    const g = GLYPHS[s[k]];
    for (let r = 0; r < 7; r++)
      for (let c = 0; c < 5; c++) {
        if (!(g[r] >> 4 - c & 1)) continue;
        for (let dy = 0; dy < scale; dy++)
          for (let dx = 0; dx < scale; dx++) {
            const px = x0 + (k * 6 + c) * scale + dx;
            const py = y0 + r * scale + dy;
            if (px < 0 || py < 0 || px >= stride * 8) continue;
            img[py * stride + (px >> 3)] &= ~(128 >> (px & 7));
          }
      }
  }
}

// src/render.ts
var DPI = 360;
var PW = 2976;
var PH = 4208;
var TOP_PX = Math.round(17 / 25.4 * DPI);
function rasterSheet(sheet, pitch, dot, levels) {
  const stride = PW / 8;
  const img = new Uint8Array(stride * PH).fill(255);
  const ox = Math.round((PW - sheet.sw * pitch) / 2);
  const oy = TOP_PX;
  if (ox < 0 || oy + sheet.sh * pitch > PH) throw new Error("sheet does not fit the page");
  const off = Math.floor((pitch - dot) / 2);
  for (let y = 0; y < sheet.sh; y++)
    for (let x = 0; x < sheet.sw; x++) {
      const lv = levels ? levels[y * sheet.sw + x] : 255;
      if (lv !== 255) {
        for (let n = 0; n < lv; n++) {
          const o2 = GRAY_ORDER[n];
          const px = ox + x * pitch + o2 % 3;
          const py = oy + y * pitch + Math.floor(o2 / 3);
          img[py * stride + (px >> 3)] &= ~(128 >> (px & 7));
        }
        continue;
      }
      if (!sheet.dots[y * sheet.sw + x]) continue;
      const mark = sheet.solid[y * sheet.sw + x] === 1;
      const s = mark ? pitch : dot;
      const o = mark ? 0 : off;
      for (let j = 0; j < s; j++) {
        const py = oy + y * pitch + o + j;
        for (let i = 0; i < s; i++) {
          const px = ox + x * pitch + o + i;
          img[py * stride + (px >> 3)] &= ~(128 >> (px & 7));
        }
      }
    }
  return img;
}
var GRAY_ORDER = [4, 1, 7, 3, 5, 0, 8, 2, 6];
function label(title, detail, extra = "") {
  const mm = (v) => (v / 25.4 * 72).toFixed(2);
  const y = (fromTop) => mm(297 - fromTop);
  const safe = (t) => t.replace(/[^\x20-\x7e]/g, "?").replace(/([()\\])/g, "\\$1");
  return [
    // arrow pointing up, on the left of the band
    `0 g ${mm(10)} ${y(4.5)} m ${mm(15)} ${y(10)} l ${mm(12.4)} ${y(10)} l ${mm(12.4)} ${y(15)} l ${mm(7.6)} ${y(15)} l ${mm(7.6)} ${y(10)} l ${mm(5)} ${y(10)} h f`,
    `BT /F1 20 Tf ${mm(20)} ${y(10.5)} Td (${safe(title)}) Tj ET`,
    `BT /F2 8 Tf ${mm(20)} ${y(14.5)} Td (${safe(detail)}) Tj ET`,
    ...extra ? [`BT /F2 6 Tf ${mm(20)} ${y(16.6)} Td (${safe(extra)}) Tj ET`] : [],
    // a 50 mm ruler, vector (exact at any printer resolution): measured on paper, it says whether the page came out at 100 %
    `0 G 0.4 w ${mm(150)} ${y(6)} m ${mm(200)} ${y(6)} l S`,
    ...[0, 10, 20, 30, 40, 50].map((k) => `${mm(150 + k)} ${y(6)} m ${mm(150 + k)} ${y(k % 50 ? 7.2 : 8)} l S`),
    `BT /F2 6 Tf ${mm(150)} ${y(10.5)} Td (50 mm a la regle = imprime a 100 %) Tj ET`
  ].join("\n");
}
var latin1 = (t) => Uint8Array.from(t, (c) => c.charCodeAt(0) & 255);
function concat(parts) {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) out.set(p, at), at += p.length;
  return out;
}
function zlibStored(data) {
  const blocks = Math.max(1, Math.ceil(data.length / 65535));
  const out = new Uint8Array(2 + data.length + blocks * 5 + 4);
  out[0] = 120;
  out[1] = 1;
  let at = 2;
  for (let b = 0; b < blocks; b++) {
    const chunk = data.subarray(b * 65535, (b + 1) * 65535);
    out[at++] = b === blocks - 1 ? 1 : 0;
    out[at++] = chunk.length & 255;
    out[at++] = chunk.length >> 8;
    out[at++] = ~chunk.length & 255;
    out[at++] = ~chunk.length >> 8 & 255;
    out.set(chunk, at);
    at += chunk.length;
  }
  let a1 = 1, a2 = 0;
  for (let i = 0; i < data.length; i++) {
    a1 = (a1 + data[i]) % 65521;
    a2 = (a2 + a1) % 65521;
  }
  const ad = (a2 << 16 | a1) >>> 0;
  out[at++] = ad >>> 24;
  out[at++] = ad >>> 16 & 255;
  out[at++] = ad >>> 8 & 255;
  out[at++] = ad & 255;
  return out;
}
function pagePdfDots(sheet, pitch, dot, title, detail, extra = "") {
  if (dot !== pitch) throw new Error("pagePdfDots: the dots must fill their cells (dot = pitch)");
  const ox = Math.round((PW - sheet.sw * pitch) / 2);
  const oy = TOP_PX;
  if (ox < 0 || oy + sheet.sh * pitch > PH) throw new Error("sheet does not fit the page");
  const iw = sheet.sw * pitch;
  const ih = sheet.sh * pitch;
  const stride = Math.ceil(iw / 8);
  const bits = new Uint8Array(stride * ih).fill(255);
  for (let y = 0; y < sheet.sh; y++)
    for (let x = 0; x < sheet.sw; x++) {
      if (!sheet.dots[y * sheet.sw + x]) continue;
      for (let dy = 0; dy < pitch; dy++)
        for (let dx = 0; dx < pitch; dx++) {
          const X = x * pitch + dx;
          bits[(y * pitch + dy) * stride + (X >> 3)] &= ~(128 >> (X & 7));
        }
    }
  const pt = (px) => (px / DPI * 72).toFixed(4);
  const place = `${pt(iw)} 0 0 ${pt(ih)} ${pt(ox)} ${pt(PH - oy - ih)} cm`;
  return pdfWith(bits, iw, ih, place, title, detail, extra);
}
function pagePdf(raster, title, detail, extra = "") {
  const wpt = (PW / DPI * 72).toFixed(4);
  const hpt = (PH / DPI * 72).toFixed(4);
  return pdfWith(raster, PW, PH, `${wpt} 0 0 ${hpt} 0 0 cm`, title, detail, extra);
}
function pdfWith(bits, iw, ih, place, title, detail, extra) {
  const parts = [];
  const offsets = [];
  let len = 0;
  const add = (b) => {
    const buf = typeof b === "string" ? latin1(b) : b;
    parts.push(buf);
    len += buf.length;
  };
  const obj = (n, body) => {
    offsets[n] = len;
    add(`${n} 0 obj
`);
    add(body);
    add("\nendobj\n");
  };
  const wpt = (PW / DPI * 72).toFixed(4);
  const hpt = (PH / DPI * 72).toFixed(4);
  add("%PDF-1.4\n");
  obj(1, "<< /Type /Catalog /Pages 2 0 R /ViewerPreferences << /PrintScaling /None /PickTrayByPDFSize true >> >>");
  obj(2, "<< /Type /Pages /Kids [3 0 R] /Count 1 >>");
  obj(3, `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${wpt} ${hpt}] /Contents 4 0 R /Resources << /XObject << /Im0 5 0 R >> /Font << /F1 6 0 R /F2 7 0 R >> >> >>`);
  const content = `q ${place} /Im0 Do Q
${label(title, detail, extra)}`;
  obj(4, `<< /Length ${content.length} >>
stream
${content}
endstream`);
  const z = zlibStored(bits);
  obj(5, concat([latin1(`<< /Type /XObject /Subtype /Image /Width ${iw} /Height ${ih} /ColorSpace /DeviceGray /BitsPerComponent 1 /Interpolate false /Filter /FlateDecode /Length ${z.length} >>
stream
`), z, latin1("\nendstream")]));
  obj(6, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>");
  obj(7, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>");
  const xref = len;
  add(`xref
0 8
0000000000 65535 f 
${[1, 2, 3, 4, 5, 6, 7].map((n) => `${String(offsets[n]).padStart(10, "0")} 00000 n 
`).join("")}`);
  add(`trailer
<< /Size 8 /Root 1 0 R >>
startxref
${xref}
%%EOF
`);
  return concat(parts);
}
function pageBmp(raster) {
  const row = Math.ceil(PW / 4) * 4;
  const head = new Uint8Array(54 + 1024);
  const dv = new DataView(head.buffer);
  head[0] = 66;
  head[1] = 77;
  dv.setUint32(2, head.length + row * PH, true);
  dv.setUint32(10, head.length, true);
  dv.setUint32(14, 40, true);
  dv.setInt32(18, PW, true);
  dv.setInt32(22, -PH, true);
  dv.setUint16(26, 1, true);
  dv.setUint16(28, 8, true);
  dv.setUint32(46, 256, true);
  for (let i = 0; i < 256; i++) dv.setUint32(54 + i * 4, i << 16 | i << 8 | i, true);
  const px = new Uint8Array(row * PH);
  for (let y = 0; y < PH; y++) for (let x = 0; x < PW; x++) px[y * row + x] = raster[y * (PW / 8) + (x >> 3)] & 128 >> (x & 7) ? 255 : 0;
  return concat([head, px]);
}

// src/vaultpage.ts
var DENSE_PROFILES = ["A4s-180j", "A4s-180k", "A4s-180", "A4s-180m", "A4s-120", "A4s-90"].map((id) => PROFILES.find((p) => p.id === id));
function grayFromBmp(b) {
  if (b.length < 54 || b[0] !== 66 || b[1] !== 77) return null;
  const dv = new DataView(b.buffer, b.byteOffset, b.byteLength);
  const off = dv.getUint32(10, true), hdr = dv.getUint32(14, true);
  const w = dv.getInt32(18, true), hh = dv.getInt32(22, true), bpp = dv.getUint16(28, true), comp = dv.getUint32(30, true);
  const h = Math.abs(hh);
  if (w <= 0 || !h || comp !== 0 && comp !== 3 || ![8, 24, 32].includes(bpp)) return null;
  const stride = (w * bpp >> 3) + 3 & ~3;
  if (off + stride * h > b.length) return null;
  const pal = new Uint8Array(256);
  if (bpp === 8) {
    const n = dv.getUint32(46, true) || 256;
    for (let i = 0; i < Math.min(256, n); i++) {
      const p = 14 + hdr + i * 4;
      pal[i] = (b[p + 2] * 299 + b[p + 1] * 587 + b[p] * 114) / 1e3;
    }
  }
  const data = new Uint8Array(w * h);
  const px = bpp >> 3;
  for (let y = 0; y < h; y++) {
    const row = off + (hh < 0 ? y : h - 1 - y) * stride;
    if (bpp === 8) for (let x = 0; x < w; x++) data[y * w + x] = pal[b[row + x]];
    else
      for (let x = 0; x < w; x++) {
        const p = row + x * px;
        data[y * w + x] = (b[p + 2] * 299 + b[p + 1] * 587 + b[p] * 114) / 1e3;
      }
  }
  return { width: w, height: h, data };
}

// tools/paperdata-files.ts
var OFFERED = [
  { id: "A4s-180j", pitch: 2, dot: 2, dpi: 180, note: "safe: read flat, folded and crumpled" },
  { id: "A4s-180k", pitch: 2, dot: 2, dpi: 180, note: "maximum: read flat, little margin" },
  { id: "A4s-180", pitch: 2, dot: 2, dpi: 180, note: "earlier safe setting, wide margin" },
  { id: "A4s-120", pitch: 3, dot: 3, dpi: 120, note: "very wide margin" },
  { id: "A4s-90", pitch: 4, dot: 4, dpi: 90, note: "widest margin" }
];
var READ_ORDER = ["A4s-180j", "A4s-180k", "A4s-180", "A4s-180m", "A4s-120", "A4s-90"].map((id) => PROFILES.find((p) => p.id === id));
var DEFAULT_PARITY = 0.2;
function fail(msg) {
  process.stderr.write(`${msg}
`);
  process.exit(1);
}
function args(list) {
  const opts = /* @__PURE__ */ new Map(), flags = /* @__PURE__ */ new Set(), rest2 = [];
  for (let i = 0; i < list.length; i++) {
    const a = list[i];
    if (a === "--bmp") flags.add(a);
    else if (a.startsWith("--")) {
      if (i + 1 >= list.length) fail(`${a}: value missing`);
      opts.set(a, list[++i]);
    } else rest2.push(a);
  }
  return { opts, flags, rest: rest2 };
}
function profiles() {
  const out = OFFERED.map((o) => {
    const p = PROFILES.find((x) => x.id === o.id);
    return { ...o, nsym: p.nsym, blocksPerPage: blocksFor(p, p.hMax), bodyBytes: bodyBytes(p.nsym) };
  });
  process.stdout.write(`${JSON.stringify({ profiles: out, defaultParity: DEFAULT_PARITY })}
`);
}
function identLine(enc, index, label2, profile) {
  const set = enc.set.toString(16).toUpperCase().padStart(4, "0");
  return [label2, (/* @__PURE__ */ new Date()).toISOString().slice(0, 10), profile, `print ${set}`, `page ${index + 1}/${enc.sheets.length}`].filter(Boolean).join(" - ");
}
function encode(list) {
  const { opts, flags, rest: rest2 } = args(list);
  const out = opts.get("--out") ?? fail("encode: --out DIR missing");
  if (!rest2.length) fail("encode: no file given");
  const offer = OFFERED.find((o) => o.id === (opts.get("--profile") ?? OFFERED[0].id)) ?? fail(`unknown profile ${opts.get("--profile")}`);
  const parity = Number(opts.get("--parity") ?? DEFAULT_PARITY);
  if (!(parity >= 0.05 && parity <= 1)) fail("encode: --parity between 0.05 and 1");
  const label2 = opts.get("--label") ?? "";
  const set = opts.has("--set") ? Number(opts.get("--set")) & 65535 : void 0;
  const names = /* @__PURE__ */ new Set();
  const files = rest2.map((path) => {
    const name = basename(path);
    if (names.has(name)) fail(`two files named ${name}: the names are kept on paper, they must differ`);
    names.add(name);
    return { name, data: new Uint8Array(readFileSync(path)) };
  });
  const profile = PROFILES.find((p) => p.id === offer.id);
  const enc = encodeFiles(files, { profile, parity, set });
  mkdirSync(out, { recursive: true });
  const pages = [];
  const width = String(enc.sheets.length).length < 2 ? 2 : String(enc.sheets.length).length;
  enc.sheets.forEach((sheet, k) => {
    const raster = rasterSheet(sheet, offer.pitch, offer.dot);
    const stem = `page-${String(k + 1).padStart(width, "0")}`;
    const ident = identLine(enc, k, label2, offer.id);
    const title = `HAUT / TOP - page ${k + 1}/${enc.sheets.length}`;
    const detail = `Paper Data - ${offer.dpi} points/pouce - imprimer a 100 %, sans ajuster a la page - scanner ce bord en premier`;
    const pdf = offer.dot === offer.pitch ? pagePdfDots(sheet, offer.pitch, offer.dot, title, detail, ident) : pagePdf(raster, title, detail, ident);
    writeFileSync(join(out, `${stem}.pdf`), pdf);
    if (flags.has("--bmp")) {
      const mm = (v) => Math.round(v / 25.4 * DPI);
      drawText(raster, PW / 8, mm(10), mm(5), `^ ${title} - ${offer.dpi} DPI - SCAN THIS EDGE FIRST`, 4);
      drawText(raster, PW / 8, mm(10), mm(10.5), ident, 3);
      writeFileSync(join(out, `${stem}.bmp`), pageBmp(raster));
    }
    pages.push(`${stem}.pdf`);
    process.stderr.write(`page ${k + 1}/${enc.sheets.length}
`);
  });
  const summary = {
    set: enc.set,
    profile: offer.id,
    parity,
    pages,
    payloadBytes: enc.payloadBytes,
    dataBlocks: enc.dataBlocks,
    parityBlocks: enc.parityBlocks,
    files: files.map((f) => ({ name: f.name, size: f.data.length }))
  };
  writeFileSync(join(out, "print.json"), `${JSON.stringify(summary, null, 2)}
`);
  process.stdout.write(`${JSON.stringify(summary)}
`);
}
function grayFromPgm(b) {
  const head = Buffer.from(b.subarray(0, 64)).toString("latin1").match(/^P5\s+(?:#[^\n]*\s+)*(\d+)\s+(\d+)\s+(\d+)\s/);
  if (!head || Number(head[3]) !== 255) return null;
  const w = Number(head[1]), h = Number(head[2]);
  if (b.length < head[0].length + w * h) return null;
  return { width: w, height: h, data: b.subarray(head[0].length, head[0].length + w * h) };
}
function safeName(name, taken) {
  let n = name.replace(/[\\/:*?"<>|\x00-\x1f]/g, "_").replace(/^\.+/, "_").slice(0, 200) || "file";
  for (let k = 2; taken.has(n.toLowerCase()); k++) n = `${k}-${n}`;
  taken.add(n.toLowerCase());
  return n;
}
async function decode(list) {
  const { opts, rest: rest2 } = args(list);
  const out = opts.get("--out") ?? fail("decode: --out DIR missing");
  const effort = opts.get("--effort") ?? "full";
  if (!["fast", "full", "thorough"].includes(effort)) fail("decode: --effort fast, full or thorough");
  if (!rest2.length) fail("decode: no scan given");
  const images = rest2.map((path) => {
    const raw = new Uint8Array(readFileSync(path));
    return grayFromPgm(raw) ?? grayFromBmp(raw) ?? fail(`${basename(path)}: not an 8-bit PGM or a BMP`);
  });
  const here = dirname(fileURLToPath(import.meta.url));
  const threads = Math.max(1, Math.min(8, availableParallelism() - 1));
  const pool = poolDecoder(
    Array.from({ length: threads }, () => {
      const w = new Worker(join(here, "paperdata-blockworker.mjs"));
      return { send: (m, t) => w.postMessage(m, t), listen: (fn) => w.on("message", fn), close: () => void w.terminate() };
    })
  );
  const log2 = (m) => void process.stderr.write(`${m}
`);
  try {
    const onBlocks = (page, states) => void process.stderr.write(`@blocks ${page} ${states.join("")}
`);
    const { sets, info } = await decodeAllFiles(images, READ_ORDER, { log: log2, effort, decoder: pool, onBlocks });
    const found = info.sheets.some((s) => s.profile !== "?");
    const written = [];
    const perSet = sets.map((s) => {
      const hex = s.set.toString(16).toUpperCase().padStart(4, "0");
      const dir = sets.length > 1 ? join(out, `print-${hex}`) : out;
      const mine = [];
      if (s.files) {
        mkdirSync(dir, { recursive: true });
        const taken = /* @__PURE__ */ new Set();
        for (const f of s.files.files) {
          const stored = safeName(f.name, taken);
          writeFileSync(join(dir, stored), f.data);
          mine.push({ name: f.name, stored: sets.length > 1 ? `print-${hex}/${stored}` : stored, size: f.data.length, crcOk: !s.files.bad.includes(f.name), set: s.set });
        }
      }
      written.push(...mine);
      const ok2 = !!s.files && !s.files.bad.length;
      return { set: s.set, ok: ok2, pages: s.pages, direct: s.direct, rebuilt: s.rebuilt, missing: s.missing, files: mine.length, totalSheets: s.totalSheets, sheetsSeen: s.sheetsSeen, sheetsMissing: s.sheetsMissing };
    });
    const ok = perSet.length > 0 && perSet.every((s) => s.ok);
    process.stdout.write(
      `${JSON.stringify({ ok, found, files: written, sheets: info.sheets, direct: info.direct, rebuilt: info.rebuilt, missing: perSet.reduce((n, s) => n + s.missing, 0), sets: perSet, canTryHarder: !ok && found && effort !== "thorough" })}
`
    );
    return ok ? 0 : 2;
  } finally {
    pool.close();
  }
}
var [cmd, ...rest] = process.argv.slice(2);
if (cmd === "profiles") profiles();
else if (cmd === "encode") encode(rest);
else if (cmd === "decode") process.exitCode = await decode(rest);
else fail("usage: profiles | encode --out DIR [--profile ID] [--parity P] [--label T] [--bmp] FILE... | decode --out DIR [--effort E] SCAN...");
