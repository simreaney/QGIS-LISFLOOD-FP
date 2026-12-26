/*
 * Arithmetic for the flow animation: unpacking a run's keyframes, moving the water
 * between them, and drifting particles on it.
 *
 * No DOM or WebGL here, so the plugin's tests run this same file under Node. The export
 * inlines it into the page. The layout it reads is described in core/flow.py.
 *
 * Positions are in cells: (0, 0) is the centre of the north-west cell, x runs east and
 * y south. Velocities are in m/s, v towards the south.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.FlowCore = factory();
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  // -- unpacking ----------------------------------------------------------------
  function fromBase64(text) {
    const bin = atob(text.trim());
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  async function gunzip(bytes) {
    if (typeof DecompressionStream === 'undefined') {
      throw new Error('This browser cannot unpack the animation. ' +
                      'Chrome 80+, Edge 80+, Firefox 113+ or Safari 16.4+ is needed.');
    }
    const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
    return new Uint8Array(await new Response(stream).arrayBuffer());
  }

  /** Two-byte codes stored as all the low bytes, then all the high bytes. */
  function joinBytes(bytes, start, n) {
    const out = new Uint16Array(n);
    for (let i = 0; i < n; i++) out[i] = bytes[start + i] | (bytes[start + n + i] << 8);
    return out;
  }

  function unpackBits(bytes, start, n) {
    const out = new Uint8Array(n);
    for (let i = 0; i < n; i++) out[i] = (bytes[start + (i >> 3)] >> (7 - (i & 7))) & 1;
    return out;
  }

  function expect(bytes, size, what) {
    if (bytes.length !== size) {
      throw new Error('The ' + what + ' is damaged: expected ' + size + ' bytes, found ' +
                      bytes.length + '.');
    }
  }

  /** Give cells without a value the mean of their neighbours, spreading outwards. */
  function spread(values, known, W, H, passes) {
    let edge = [];
    const have = Uint8Array.from(known);
    for (let i = 0; i < W * H; i++) if (!have[i]) edge.push(i);
    for (let pass = 0; pass < passes && edge.length; pass++) {
      const next = [], done = [], means = [];
      for (const i of edge) {
        const x = i % W, y = (i / W) | 0;
        let sum = 0, n = 0;
        for (let b = Math.max(y - 1, 0); b <= Math.min(y + 1, H - 1); b++) {
          for (let a = Math.max(x - 1, 0); a <= Math.min(x + 1, W - 1); a++) {
            const j = b * W + a;
            if (have[j]) { sum += values[j]; n++; }
          }
        }
        if (n) { done.push(i); means.push(sum / n); } else next.push(i);
      }
      if (!done.length) break;
      done.forEach((i, k) => { values[i] = means[k]; have[i] = 1; });
      edge = next;
    }
    return edge;
  }

  // -- the flood ----------------------------------------------------------------
  class Flood {
    static async load(meta, blobs) {
      const names = ['terrain', 'mask', 'depth', 'speed', 'arrival'];
      const parts = await Promise.all(names.map((k) => (blobs[k] ? gunzip(fromBase64(blobs[k])) : null)));
      return new Flood(meta, Object.fromEntries(names.map((k, i) => [k, parts[i]])));
    }

    constructor(meta, bytes) {
      this.meta = meta;
      const W = this.W = meta.grid.width, H = this.H = meta.grid.height;
      const size = this.size = W * H, n = this.n = meta.cells;
      const frames = this.frames = meta.times.length;
      this.times = meta.times;
      this.dx = meta.grid.dx;
      this.dy = meta.grid.dy;
      const bits = Math.ceil(size / 8);
      expect(bytes.terrain, size * 2 + bits, 'terrain');
      expect(bytes.mask, bits, 'flood outline');
      expect(bytes.depth, n * 2 * frames, 'depth data');
      expect(bytes.speed, n * 2 * frames, 'velocity data');

      // terrain: differences along each row
      this.valid = unpackBits(bytes.terrain, size * 2, size);
      this.bed = new Float32Array(size);
      const delta = joinBytes(bytes.terrain, 0, size);
      let high = -Infinity;
      for (let y = 0; y < H; y++) {
        let code = 0;
        for (let x = 0; x < W; x++) {
          const i = y * W + x;
          code = (code + delta[i]) & 0xFFFF;
          this.bed[i] = meta.terrain.low + code * meta.terrain.step;
          if (this.valid[i] && this.bed[i] > high) high = this.bed[i];
        }
      }
      this.low = meta.terrain.low;
      this.high = high;
      // cells with no terrain still feed the slope of their neighbours
      for (const i of spread(this.bed, this.valid, W, H, 3)) this.bed[i] = this.low;

      // where the kept cells are
      const mask = unpackBits(bytes.mask, 0, size);
      this.cell = new Uint32Array(n);
      let k = 0;
      for (let i = 0; i < size; i++) if (mask[i]) this.cell[k++] = i;
      if (k !== n) throw new Error('The flood outline is damaged.');

      // depth: change since the last keyframe
      this.depthCode = new Uint16Array(n * frames);
      for (let f = 0; f < frames; f++) {
        const change = joinBytes(bytes.depth, f * n * 2, n);
        const at = f * n;
        for (let i = 0; i < n; i++) {
          this.depthCode[at + i] = (change[i] + (f ? this.depthCode[at - n + i] : 0)) & 0xFFFF;
        }
      }
      this.speedCode = new Int8Array(bytes.speed.buffer, bytes.speed.byteOffset, bytes.speed.length);
      this.speedOf = new Float32Array(256);
      for (let c = -127; c <= 127; c++) {
        this.speedOf[c + 128] = Math.sign(c) * (c / 127) * (c / 127) * meta.umax;
      }
      this.arrival = null;
      if (bytes.arrival) {
        expect(bytes.arrival, n * 2, 'arrival data');
        this.arrival = joinBytes(bytes.arrival, 0, n);
      }
      this.cache = new Map();
      this.pairs = new Map();
    }

    /** Which two keyframes a time falls between, and how far along. */
    locate(t) {
      const times = this.times, last = times.length - 1;
      if (t <= times[0]) return { k: 0, f: 0 };
      if (t >= times[last]) return { k: last - 1, f: 1 };
      let lo = 0, hi = last;
      while (hi - lo > 1) {
        const mid = (lo + hi) >> 1;
        if (times[mid] <= t) lo = mid; else hi = mid;
      }
      return { k: lo, f: (t - times[lo]) / (times[hi] - times[lo]) };
    }

    /**
     * One keyframe as (water surface, depth, u, v) per cell.
     *
     * Next to the water, dry cells carry its surface level on for two cells. The
     * surface then meets the rising ground in a smooth shoreline instead of climbing
     * the bank cell by cell. Elsewhere the surface of a dry cell is the ground.
     */
    frame(k) {
      const found = this.cache.get(k);
      if (found) return found;
      const { W, H, size, n, cell, bed } = this;
      const out = new Float32Array(size * 4);
      for (let i = 0; i < size; i++) out[i * 4] = bed[i];
      const q = this.meta.quantum, at = k * n, sp = at * 2;
      const wet = new Uint8Array(size);
      for (let i = 0; i < n; i++) {
        const code = this.depthCode[at + i];
        if (!code) continue;
        const c = cell[i], h = code * q;
        wet[c] = 1;
        out[c * 4] = bed[c] + h;
        out[c * 4 + 1] = h;
        out[c * 4 + 2] = this.speedOf[this.speedCode[sp + i] + 128];
        out[c * 4 + 3] = this.speedOf[this.speedCode[sp + n + i] + 128];
      }
      for (let pass = 1; pass <= 2; pass++) {
        const found = [], level = [];
        for (let y = 0; y < H; y++) {
          for (let x = 0; x < W; x++) {
            const i = y * W + x;
            if (wet[i]) continue;
            let sum = 0, m = 0;
            for (let b = y > 0 ? y - 1 : 0; b <= y + 1 && b < H; b++) {
              for (let a = x > 0 ? x - 1 : 0; a <= x + 1 && a < W; a++) {
                const j = b * W + a;
                if (wet[j] && wet[j] <= pass) { sum += out[j * 4]; m++; }
              }
            }
            if (m) { found.push(i); level.push(sum / m); }
          }
        }
        for (let j = 0; j < found.length; j++) {
          wet[found[j]] = pass + 1;
          out[found[j] * 4] = level[j];
        }
      }
      this.cache.set(k, out);
      if (this.cache.size > 6) this.cache.delete(this.cache.keys().next().value);
      return out;
    }

    /**
     * When each cell changes between keyframes k and k + 1, as (start, end) fractions.
     *
     * Blending two saved grids would fade new water in everywhere at once. Instead the
     * edge moves: a cell that gets wet does so at the model's own time of first
     * inundation where that is known, otherwise in order of its distance from water
     * that was already there. Drying runs the other way. The saved grids themselves are
     * always shown exactly.
     */
    phases(k) {
      const found = this.pairs.get(k);
      if (found) return found;
      const { size, n, cell } = this;
      const out = new Float32Array(size * 2);
      for (let i = 0; i < size; i++) out[i * 2 + 1] = 1;
      const a = k * n, b = a + n;
      const wetA = new Uint8Array(size), wetB = new Uint8Array(size);
      for (let i = 0; i < n; i++) {
        if (this.depthCode[a + i]) wetA[cell[i]] = 1;
        if (this.depthCode[b + i]) wetB[cell[i]] = 1;
      }
      const reach = 0.85;
      const wetting = this.distances(wetA, wetB);
      const drying = this.distances(wetB, wetA);
      const t0 = this.times[k], span = this.times[k + 1] - t0;
      for (let i = 0; i < n; i++) {
        const c = cell[i];
        if (wetB[c] && !wetA[c]) {
          let start = wetting.at[c] > 0 ? reach * (wetting.at[c] - 1) / Math.max(wetting.top, 1) : 0;
          if (this.arrival && this.arrival[i]) {
            const when = (this.arrival[i] / 65535 * this.meta.arrival_top - t0) / span;
            if (when >= 0 && when <= 1) start = Math.min(when, 0.95);
          }
          out[c * 2] = start;
        } else if (wetA[c] && !wetB[c]) {
          out[c * 2 + 1] = drying.at[c] > 0
            ? 1 - reach * (drying.at[c] - 1) / Math.max(drying.top, 1) : 1;
        }
      }
      this.pairs.set(k, out);
      if (this.pairs.size > 4) this.pairs.delete(this.pairs.keys().next().value);
      return out;
    }

    /** Steps from `from` to each cell of `to` outside it, moving only through `to`. */
    distances(from, to) {
      const { W, H, size, n, cell } = this;
      const at = new Float32Array(size);           // 0 where not reached
      const rings = [[], [], [], []];              // steps cost 2 (side) or 3 (corner)
      const best = new Int32Array(size).fill(0x7fffffff);
      let waiting = 0, top = 0;
      const visit = (x, y, d) => {
        for (let b = Math.max(y - 1, 0); b <= Math.min(y + 1, H - 1); b++) {
          for (let a = Math.max(x - 1, 0); a <= Math.min(x + 1, W - 1); a++) {
            const j = b * W + a;
            if (!to[j] || from[j]) continue;
            const e = d + (a !== x && b !== y ? 3 : 2);
            if (e < best[j]) { best[j] = e; rings[e & 3].push(j); waiting++; }
          }
        }
      };
      for (let i = 0; i < n; i++) {
        const c = cell[i];
        if (from[c]) visit(c % W, (c / W) | 0, 0);
      }
      for (let d = 1; waiting; d++) {
        const ring = rings[d & 3];
        rings[d & 3] = [];
        waiting -= ring.length;
        for (const c of ring) {
          if (best[c] !== d) continue;
          at[c] = d / 2;
          if (at[c] > top) top = at[c];
          visit(c % W, (c / W) | 0, d);
        }
      }
      return { at, top };
    }

    /** A view of the water at one time, for sampling. */
    moment(t) {
      const { k, f } = this.locate(t);
      return new Moment(this, k, f);
    }

    /** Depth and speed at one cell in every keyframe. */
    history(x, y) {
      const c = Math.round(y) * this.W + Math.round(x);
      let lo = 0, hi = this.n;
      while (lo < hi) { const m = (lo + hi) >> 1; if (this.cell[m] < c) lo = m + 1; else hi = m; }
      const depth = new Array(this.frames).fill(0), speed = new Array(this.frames).fill(0);
      if (this.cell[lo] === c) {
        for (let f = 0; f < this.frames; f++) {
          depth[f] = this.depthCode[f * this.n + lo] * this.meta.quantum;
          speed[f] = Math.hypot(this.speedOf[this.speedCode[f * this.n * 2 + lo] + 128],
                                this.speedOf[this.speedCode[f * this.n * 2 + this.n + lo] + 128]);
        }
      }
      return { depth, speed };
    }

    /** Level of the ground at a position between cell centres. */
    ground(x, y) {
      const { W, H, bed } = this;
      const i = Math.min(Math.max(Math.floor(x), 0), W - 2), j = Math.min(Math.max(Math.floor(y), 0), H - 2);
      const a = Math.min(Math.max(x - i, 0), 1), b = Math.min(Math.max(y - j, 0), 1), c = j * W + i;
      return (1 - b) * ((1 - a) * bed[c] + a * bed[c + 1]) +
             b * ((1 - a) * bed[c + W] + a * bed[c + W + 1]);
    }
  }

  class Moment {
    constructor(flood, k, f) {
      this.flood = flood;
      this.k = k;
      this.set(f);
      this.A = flood.frame(k);
      this.B = flood.frame(k + 1);
      this.phase = flood.phases(k);
      this.out = new Float64Array(4);
    }

    set(f) { this.f = f; return this; }

    /** (surface, depth, u, v) between cell centres. The array returned is reused. */
    sample(x, y) {
      const { W, H } = this.flood, { A, B, phase, f, out } = this;
      const i = Math.min(Math.max(Math.floor(x), 0), W - 2), j = Math.min(Math.max(Math.floor(y), 0), H - 2);
      const a = Math.min(Math.max(x - i, 0), 1), b = Math.min(Math.max(y - j, 0), 1);
      out[0] = out[1] = out[2] = out[3] = 0;
      for (let q = 0; q < 4; q++) {
        const c = (j + (q >> 1)) * W + i + (q & 1);
        const part = ((q & 1) ? a : 1 - a) * ((q >> 1) ? b : 1 - b);
        if (!part) continue;
        const start = phase[c * 2], end = phase[c * 2 + 1];
        const w = Math.min(Math.max((f - start) / Math.max(end - start, 1e-4), 0), 1);
        for (let m = 0; m < 4; m++) out[m] += part * (A[c * 4 + m] * (1 - w) + B[c * 4 + m] * w);
      }
      return out;
    }

    /** Cells with water at either end of this step: where particles may start. */
    wetCells() {
      if (!this.wet) {
        const { n, cell, depthCode } = this.flood, a = this.k * n, b = a + n;
        const list = [];
        for (let i = 0; i < n; i++) if (depthCode[a + i] || depthCode[b + i]) list.push(cell[i]);
        this.wet = Uint32Array.from(list);
      }
      return this.wet;
    }
  }

  // -- particles ----------------------------------------------------------------
  /** Small, fast, repeatable random numbers in [0, 1). */
  function random(seed) {
    let s = seed >>> 0;
    return function () {
      s = (s + 0x6D2B79F5) >>> 0;
      let t = s;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  /**
   * Particles carried by the water.
   *
   * Each lives a few seconds of watching time and then starts again somewhere wet.
   * Only its position follows the model; how long it lives and how it fades are for show.
   */
  class Particles {
    constructor(flood, count, seed) {
      this.flood = flood;
      this.random = random(seed === undefined ? 1 : seed);
      this.resize(count);
    }

    resize(count) {
      this.count = count;
      this.x = new Float32Array(count);
      this.y = new Float32Array(count);
      this.speed = new Float32Array(count);
      this.alpha = new Float32Array(count);
      this.age = new Float32Array(count);
      this.life = new Float32Array(count);           // 0 while waiting for water
      this.steps = new Uint16Array(count);           // trail points since it started
      this.active = count;
    }

    reset() {
      this.life.fill(0);
      this.alpha.fill(0);
      this.steps.fill(0);
    }

    /**
     * Move everything on. `flow` is the model time (s) the water moves for and `dt` the
     * watching time (s). `visible(x, y)`, if given, keeps new particles in view. Only the
     * first `active` particles are kept going.
     */
    step(moment, flow, dt, visible) {
      const { dx, dy, W, H, meta } = this.flood;
      const fastest = meta.umax * flow / Math.min(dx, dy);
      const parts = Math.min(Math.max(Math.ceil(fastest / 0.5), 1), 12);
      const part = flow / parts;
      const wet = moment.wetCells();
      for (let i = 0; i < this.count; i++) {
        if (this.life[i] <= 0) {
          if (i < this.active) this.start(i, moment, wet, visible);
          continue;
        }
        let x = this.x[i], y = this.y[i], stopped = false, s = null;
        for (let p = 0; p < parts; p++) {
          s = moment.sample(x, y);
          const mx = x + 0.5 * part * s[2] / dx, my = y + 0.5 * part * s[3] / dy;
          s = moment.sample(mx, my);                 // midpoint rule: stays on curves
          const nx = x + part * s[2] / dx, ny = y + part * s[3] / dy;
          if (nx < 0 || ny < 0 || nx > W - 1 || ny > H - 1) { stopped = true; break; }
          x = nx; y = ny;
        }
        s = moment.sample(x, y);
        if (s[1] < meta.min_depth * 0.5) stopped = true;
        this.x[i] = x;
        this.y[i] = y;
        this.speed[i] = Math.hypot(s[2], s[3]);
        this.age[i] += dt;
        // out of the water or off the map: fade where it is
        if (stopped || i >= this.active) this.life[i] = Math.min(this.life[i], this.age[i] + 0.25);
        const left = this.life[i] - this.age[i];
        if (left <= 0) { this.life[i] = 0; this.alpha[i] = 0; this.steps[i] = 0; continue; }
        this.alpha[i] = Math.min(this.age[i] / 0.5, left / 0.6, 1);
      }
    }

    start(i, moment, wet, visible) {
      if (!wet.length) return;
      const { W, H, meta } = this.flood, rnd = this.random;
      for (let attempt = 0; attempt < 6; attempt++) {
        const c = wet[(rnd() * wet.length) | 0];
        const x = Math.min(Math.max(c % W + rnd() - 0.5, 0), W - 1);
        const y = Math.min(Math.max(((c / W) | 0) + rnd() - 0.5, 0), H - 1);
        if (visible && !visible(x, y)) continue;
        const s = moment.sample(x, y);
        if (s[1] < meta.min_depth) continue;
        const speed = Math.hypot(s[2], s[3]);
        // still water gets some, moving water more
        if (rnd() > 0.45 + 0.55 * speed / meta.typical_speed) continue;
        this.x[i] = x;
        this.y[i] = y;
        this.speed[i] = speed;
        this.age[i] = 0;
        this.life[i] = 2.5 + 4.5 * rnd();
        this.alpha[i] = 0;
        this.steps[i] = 0;
        return;
      }
    }

    /** Count one more trail point for every living particle. */
    mark(longest) {
      for (let i = 0; i < this.count; i++) {
        if (this.life[i] > 0 && this.steps[i] < longest) this.steps[i]++;
      }
    }

    /** (x, y, speed, trail points + opacity) per particle, for the graphics card. */
    write(out) {
      for (let i = 0; i < this.count; i++) {
        const o = i * 4;
        out[o] = this.x[i];
        out[o + 1] = this.y[i];
        out[o + 2] = this.speed[i];
        out[o + 3] = this.steps[i] + Math.min(this.alpha[i], 0.999);
      }
      return out;
    }
  }

  // -- light --------------------------------------------------------------------
  /**
   * Light on the ground, 0..1 per cell, as (openness, sun). Openness darkens hollows;
   * sun is 0 in the shadow of higher ground. `lift` turns metres of height into cells.
   */
  function light(flood, lift, sun) {
    const { W, H, bed, size } = flood;
    const out = new Float32Array(size * 2);
    const radius = Math.max(Math.round(Math.min(W, H) / 40), 2);
    const mean = blur(bed, W, H, radius);
    const step = 1 / Math.max(Math.abs(sun[0]), Math.abs(sun[1]));
    const ax = sun[0] * step, ay = sun[1] * step;
    const climb = sun[2] * step / lift;             // metres the ray rises per move
    for (let y = 0; y < H; y++) {
      for (let x = 0; x < W; x++) {
        const i = y * W + x;
        const hollow = (mean[i] - bed[i]) * lift / radius;
        out[i * 2] = Math.min(Math.max(1 - 0.9 * hollow, 0.45), 1.12);
        let level = bed[i], a = x, b = y, shade = 0;
        const last = (flood.high - bed[i]) / climb;
        for (let m = 1; m <= last; m++) {
          a += ax; b += ay; level += climb;
          if (a < 0 || b < 0 || a > W - 1 || b > H - 1) break;
          const over = bed[Math.round(b) * W + Math.round(a)] - level;
          if (over > 0) { shade = Math.max(shade, Math.min(over / climb * 0.7, 1)); if (shade >= 1) break; }
        }
        out[i * 2 + 1] = 1 - shade;
      }
    }
    const suns = new Float32Array(size);
    for (let i = 0; i < size; i++) suns[i] = out[i * 2 + 1];
    const soft = blur(suns, W, H, 1);
    for (let i = 0; i < size; i++) out[i * 2 + 1] = soft[i];
    return out;
  }

  /** Mean over a square, by running sums. */
  function blur(values, W, H, r) {
    const half = new Float32Array(W * H), out = new Float32Array(W * H);
    const line = (src, dst, start, stride, n) => {
      let sum = 0;
      for (let k = -r; k <= r; k++) sum += src[start + Math.min(Math.max(k, 0), n - 1) * stride];
      for (let k = 0; k < n; k++) {
        dst[start + k * stride] = sum / (2 * r + 1);
        sum += src[start + Math.min(k + r + 1, n - 1) * stride] - src[start + Math.max(k - r, 0) * stride];
      }
    };
    for (let y = 0; y < H; y++) line(values, half, y * W, 1, W);
    for (let x = 0; x < W; x++) line(half, out, x, W, H);
    return out;
  }

  /** A height stretch that makes the relief readable: 1, 1.5, 2, 3, 5, 7, 10, 15 or 20. */
  function stretch(flood) {
    const across = Math.max(flood.W * flood.dx, flood.H * flood.dy);
    const want = 0.13 * across / Math.max(flood.high - flood.low, 0.1);
    return [1.5, 2, 3, 5, 7, 10, 15, 20].reduce((best, v) => (v <= want * 1.15 ? v : best), 1);
  }

  /** Vertex numbers for the ground: two triangles per square, and its cut edges. */
  function mesh(flood) {
    const { W, H, valid } = flood;
    const whole = (x, y) => x >= 0 && y >= 0 && x < W - 1 && y < H - 1 &&
      valid[y * W + x] && valid[y * W + x + 1] && valid[(y + 1) * W + x] && valid[(y + 1) * W + x + 1];
    const top = [], wall = [];
    const cut = (a, b) => wall.push(a * 2, b * 2, a * 2 + 1, b * 2, b * 2 + 1, a * 2 + 1);
    for (let y = 0; y < H - 1; y++) {
      for (let x = 0; x < W - 1; x++) {
        if (!whole(x, y)) continue;
        const a = y * W + x, b = a + 1, c = a + W, d = c + 1;
        // alternate the diagonal so slopes show no grain
        if ((x + y) & 1) top.push(a, c, b, b, c, d); else top.push(a, c, d, a, d, b);
        if (!whole(x, y - 1)) cut(b, a);
        if (!whole(x, y + 1)) cut(c, d);
        if (!whole(x - 1, y)) cut(a, c);
        if (!whole(x + 1, y)) cut(d, b);
      }
    }
    return { top: Uint32Array.from(top), wall: Uint32Array.from(wall) };
  }

  // -- words --------------------------------------------------------------------
  /** Model time as 'h:mm' or, for short runs, 'm:ss'; days are added past two. */
  function clock(seconds, total) {
    const s = Math.max(Math.round(seconds), 0), two = (v) => String(v).padStart(2, '0');
    if (total < 3600) return Math.floor(s / 60) + ':' + two(s % 60) + ' min';
    const m = Math.floor(s / 60);
    if (total <= 172800) return Math.floor(m / 60) + ':' + two(m % 60) + ' h';
    return Math.floor(m / 1440) + ' d ' + two(Math.floor(m / 60) % 24) + ':' + two(m % 60);
  }

  function area(m2) {
    if (m2 >= 1e6) return (m2 / 1e6).toFixed(m2 >= 1e7 ? 1 : 2) + ' km²';
    if (m2 >= 1e4) return (m2 / 1e4).toFixed(m2 >= 1e5 ? 0 : 1) + ' ha';
    return Math.round(m2).toLocaleString('en-GB') + ' m²';
  }

  /** The compass point water heads for, from its velocity (v towards the south). */
  function heading(u, v) {
    const names = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
    return names[(Math.round(Math.atan2(u, -v) / (Math.PI / 4)) + 8) % 8];
  }

  // -- 4 x 4 matrices, column by column -----------------------------------------
  function multiply(a, b) {
    const out = new Float32Array(16);
    for (let c = 0; c < 4; c++) {
      for (let r = 0; r < 4; r++) {
        let s = 0;
        for (let k = 0; k < 4; k++) s += a[k * 4 + r] * b[c * 4 + k];
        out[c * 4 + r] = s;
      }
    }
    return out;
  }

  function perspective(fov, aspect, near, far) {
    const f = 1 / Math.tan(fov / 2), d = 1 / (near - far);
    return new Float32Array([f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (near + far) * d, -1,
                             0, 0, 2 * near * far * d, 0]);
  }

  function lookAt(eye, at, up) {
    const norm = (v) => { const l = Math.hypot(v[0], v[1], v[2]) || 1; return [v[0] / l, v[1] / l, v[2] / l]; };
    const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    const z = norm([eye[0] - at[0], eye[1] - at[1], eye[2] - at[2]]);
    const x = norm(cross(up, z)), y = cross(z, x);
    return new Float32Array([x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0,
                             -dot(x, eye), -dot(y, eye), -dot(z, eye), 1]);
  }

  return {
    fromBase64, gunzip, Flood, Moment, Particles, random, light, blur, stretch, mesh,
    clock, area, heading, multiply, perspective, lookAt,
  };
}));
