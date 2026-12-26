// Tests web/flow-core.js under Node against a flood packed by core/flow.py.
// Usage: node flow_core_test.js <flow-core.js> <fixture.json>
// Run by test/test_flow.py, which writes the fixture.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');

const Core = require(process.argv[2]);
const fixture = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const near = (a, b, tol, what) => assert.ok(Math.abs(a - b) <= tol, `${what}: ${a} vs ${b}`);

/** A made-up flood, given as rows of text: '.' dry, '#' wet, one grid per keyframe. */
function toy(grids, change) {
  const H = grids[0].length, W = grids[0][0].length, size = W * H, frames = grids.length;
  const wet = grids.map((g) => g.join('').split('').map((c) => c === '#'));
  const cells = [];
  for (let i = 0; i < size; i++) if (wet.some((w) => w[i])) cells.push(i);
  const n = cells.length, bits = Math.ceil(size / 8);
  const pack = (flags) => { const b = new Uint8Array(bits); flags.forEach((v, i) => { if (v) b[i >> 3] |= 128 >> (i & 7); }); return b; };
  const terrain = new Uint8Array(size * 2 + bits);
  terrain.set(pack(new Array(size).fill(true)), size * 2);
  const depth = new Uint8Array(n * 2 * frames), speed = new Uint8Array(n * 2 * frames);
  for (let f = 0; f < frames; f++) {
    cells.forEach((c, i) => {
      const d = ((wet[f][c] ? 1000 : 0) - (f && wet[f - 1][c] ? 1000 : 0)) & 0xFFFF;
      depth[f * n * 2 + i] = d & 255;
      depth[f * n * 2 + n + i] = d >> 8;
      speed[f * n * 2 + i] = wet[f][c] ? 127 : 0;           // 1 m/s to the east
    });
  }
  const meta = Object.assign({
    grid: { width: W, height: H, dx: 10, dy: 10 }, terrain: { low: 5, step: 0.001 }, cells: n,
    times: grids.map((_, k) => k * 100), quantum: 0.001, umax: 1, dmax: 1, min_depth: 0.05,
    typical_speed: 1, arrival_top: 0,
  }, change && change.meta);
  return new Core.Flood(meta, Object.assign({ terrain, mask: pack(Array.from({ length: size }, (_, i) => cells.includes(i))), depth, speed, arrival: null }, change && change.bytes));
}

async function main() {
  // -- what Python packed comes back -------------------------------------------------
  const flood = await Core.Flood.load(fixture.meta, fixture.blobs), W = flood.W;
  fixture.bed.forEach((z, i) => near(flood.bed[i], z, fixture.meta.terrain.step, `bed ${i}`));
  const top = fixture.meta.umax;
  for (let f = 0; f < flood.frames; f++) {
    const got = flood.frame(f);
    for (let i = 0; i < flood.size; i++) {
      const h = fixture.depth[f][i];
      near(got[i * 4 + 1], h, 0.00051, `depth, frame ${f} cell ${i}`);
      if (h > 0) near(got[i * 4], flood.bed[i] + h, 0.001, 'surface');
      const speed = Math.hypot(fixture.u[f][i], fixture.v[f][i]);
      if (speed > top) continue;                               // held to the top of the scale
      near(got[i * 4 + 2], fixture.u[f][i], top * 0.012, `u, frame ${f} cell ${i}`);
      near(got[i * 4 + 3], fixture.v[f][i], top * 0.012, `v, frame ${f} cell ${i}`);
    }
  }
  await assert.rejects(Core.Flood.load(Object.assign({}, fixture.meta, { cells: 3 }), fixture.blobs), /damaged/);

  // -- time --------------------------------------------------------------------------
  const times = flood.times, last = times.length - 1;
  assert.deepEqual(flood.locate(-5), { k: 0, f: 0 });
  assert.deepEqual(flood.locate(times[last] + 5), { k: last - 1, f: 1 });
  assert.deepEqual(flood.locate(times[2]), { k: 2, f: 0 });
  near(flood.locate(0.25 * times[1] + 0.75 * times[2]).f, 0.75, 1e-9, 'three quarters along');

  // the saved grids are shown exactly, whatever happens between them
  for (const k of [1, 3]) {
    const before = flood.moment(times[k]), after = new Core.Moment(flood, k - 1, 1);
    for (let i = 0; i < flood.size; i += 7) {
      const x = i % W, y = (i / W) | 0;
      near(before.sample(x, y)[1], fixture.depth[k][i], 0.001, 'at a keyframe');
      near(after.sample(x, y)[1], fixture.depth[k][i], 0.001, 'arriving at a keyframe');
    }
  }

  // -- the edge of the water moves outwards --------------------------------------------
  const spread = toy([['##........'], ['########..']].map((g) => [g[0], g[0], g[0]]));
  const width = (f) => { const m = new Core.Moment(spread, 0, f); let n = 0; for (let x = 0; x < 10; x++) if (m.sample(x, 1)[1] > 0.01) n++; return n; };
  assert.equal(width(0), 2);
  assert.equal(width(1), 8);
  const widths = [0.1, 0.3, 0.5, 0.7, 0.9].map(width);
  widths.forEach((w, i) => assert.ok(i === 0 || w >= widths[i - 1], 'never shrinks: ' + widths));
  assert.ok(widths[1] > 2 && widths[1] < 6 && widths[3] < 8, 'part way out, part way through: ' + widths);
  const shrink = toy([['########..'], ['##........']].map((g) => [g[0], g[0], g[0]]));
  const left = new Core.Moment(shrink, 0, 0.6);
  assert.equal(left.sample(7, 1)[1], 0, 'the far end dries first');
  assert.ok(left.sample(2, 1)[1] > 0.2, 'next to the water dries last');

  // the model's own time of first inundation is used when it falls in the step
  const code = Math.round(0.4 * 65535), known = new Uint8Array(24 * 2);
  known.fill(code & 255, 0, 24); known.fill(code >> 8, 24);
  const told = toy([['##........'], ['########..']].map((g) => [g[0], g[0], g[0]]),
    { bytes: { arrival: known }, meta: { arrival_top: 100 } });
  const phases = told.phases(0);
  for (let x = 2; x < 8; x++) near(phases[(10 + x) * 2], 0.4, 1e-4, 'arrives at 40 s of 100');

  // a dry cell beside the water carries its level on, so the shore is smooth
  near(spread.frame(0)[2 * 4], 6, 1e-6, 'one cell out');
  near(spread.frame(0)[5 * 4], 5, 1e-6, 'far away it is the ground');

  // -- particles -----------------------------------------------------------------------
  const pool = toy([new Array(9).fill('#'.repeat(60)), new Array(9).fill('#'.repeat(60))]);
  const p = new Core.Particles(pool, 50, 3), moment = pool.moment(0);
  p.step(moment, 0, 0.01);
  const alive = Array.from(p.life.keys()).filter((i) => p.life[i] > 0 && p.x[i] < 40);
  assert.ok(alive.length > 15, 'particles start in the water');
  const x0 = Array.from(p.x), y0 = Array.from(p.y);
  for (let i = 0; i < 20; i++) p.step(moment, 5, 0.05);        // 100 s at 1 m/s is 10 cells
  alive.forEach((i) => { near(p.x[i], x0[i] + 10, 1e-3, 'drifts east at the water speed'); near(p.y[i], y0[i], 1e-4, 'and nowhere else'); });
  p.mark(48);
  const out = p.write(new Float32Array(200));
  alive.forEach((i) => { assert.equal(Math.floor(out[i * 4 + 3]), 1); assert.ok(out[i * 4 + 3] % 1 > 0.9); });

  // round a whirlpool a particle keeps its distance from the middle
  const whirl = Object.assign(Object.create(Core.Moment.prototype), {
    flood: { W: 101, H: 101, dx: 10, dy: 10, meta: { umax: 3, min_depth: 0.05, typical_speed: 1 } },
    out: new Float64Array(4),
    sample(x, y) { this.out[0] = 0; this.out[1] = 1; this.out[2] = -(y - 50) * 0.1; this.out[3] = (x - 50) * 0.1; return this.out; },
    wetCells() { return Uint32Array.from([50 * 101 + 70]); },
  });
  const one = new Core.Particles(whirl.flood, 1, 1);
  while (one.life[0] <= 0) one.step(whirl, 0, 0.001);
  const r = Math.hypot(one.x[0] - 50, one.y[0] - 50);
  for (let i = 0; i < 60; i++) one.step(whirl, 10, 0.02);
  near(Math.hypot(one.x[0] - 50, one.y[0] - 50), r, r * 0.01, 'stays on its circle');

  // none on dry land, and none left when the water has gone
  const wide = new Core.Particles(flood, 400, 5);
  for (let i = 0; i < 40; i++) {
    const t = times[last] * i / 40, now = flood.moment(t);
    wide.step(now, 30, 0.05);
    for (let k = 0; k < 400; k++) {
      if (wide.alpha[k] >= 0.45) assert.ok(now.sample(wide.x[k], wide.y[k])[1] > 0, 'on the water');
      assert.ok(!Number.isNaN(wide.x[k] + wide.y[k] + wide.speed[k]));
    }
  }
  assert.ok(Array.from(wide.life).some((v) => v > 0));
  const dry = toy([['#...', '....'], ['....', '....']]);
  const gone = new Core.Particles(dry, 10, 1);
  for (let i = 0; i < 40; i++) gone.step(new Core.Moment(dry, 0, 1), 1, 0.05);
  assert.ok(gone.life.every((v) => v === 0));

  // -- drawing helpers -------------------------------------------------------------------
  const m = Core.mesh(toy([['###', '###', '###'], ['###', '###', '###']]));
  assert.equal(m.top.length, 4 * 6);
  assert.equal(m.wall.length, 8 * 6, 'two cut edges on each side');
  const lit = Core.light(flood, 0.05, [-0.55, -0.56, 0.62]);
  assert.ok(lit.every((v) => v >= 0 && v <= 1.13));
  assert.ok([1, 1.5, 2, 3, 5, 7, 10, 15, 20].includes(Core.stretch(flood)));
  const h = flood.history(10, 5), c = 5 * W + 10;
  h.depth.forEach((d, f) => near(d, fixture.depth[f][c], 0.001, 'history'));

  assert.equal(Core.clock(3725, 18000), '1:02 h');
  assert.equal(Core.clock(125, 600), '2:05 min');
  assert.equal(Core.clock(90000, 400000), '1 d 01:00');
  assert.deepEqual([850, 25000, 2.5e6].map(Core.area), ['850 m²', '2.5 ha', '2.50 km²']);
  assert.deepEqual([[1, 0], [0, 1], [0, -1], [-1, -1]].map((v) => Core.heading(v[0], v[1])), ['E', 'S', 'N', 'NW']);

  console.log('flow core: all passed');
}
main().catch((e) => { console.error(e); process.exit(1); });
