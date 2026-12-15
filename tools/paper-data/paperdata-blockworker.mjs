// tools/blockworker-node.ts
import { parentPort } from "node:worker_threads";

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

// src/blocks.ts
var BLOCK_N = 255;
var HEADER_BYTES = 8;
var CRC_BYTES = 2;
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

// src/pool.ts
function runJobs(jobs) {
  return jobs.map((j) => openBlock(j.llr, j.nsym, j.patient).block);
}

// tools/blockworker-node.ts
parentPort.on("message", (m) => parentPort.postMessage({ id: m.id, blocks: runJobs(m.jobs) }));
