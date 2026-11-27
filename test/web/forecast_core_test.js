// Tests web/forecast-core.js under Node against maps packed by core/forecast.py.
// Usage: node forecast_core_test.js <forecast-core.js> <fixture.json>
// Run by test/test_forecast.py, which writes the fixture.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');

const Core = require(process.argv[2]);
const fixture = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const near = (a, b, tol, what) => assert.ok(Math.abs(a - b) <= tol, `${what}: ${a} vs ${b}`);

async function main() {
  // -- maps -------------------------------------------------------------------------
  const em = await Core.Emulator.load(fixture);
  const ex = fixture.expect;
  assert.deepEqual(Array.from(em.position), ex.positions);
  ex.onsets.forEach((o, i) => {
    if (o === null) assert.equal(em.onset[i], Infinity, `cell ${i} never floods`);
    else near(em.onset[i], o, 1e-4, `onset of cell ${i}`);
  });
  assert.equal(em.normalCells, 1, 'one cell is wet with no rain');
  Array.from(em.depthAt(7.5)).forEach((d, i) => near(d, ex.at75[i], 1e-5, `depth at 7.5, cell ${i}`));
  Array.from(em.depthAt(20)).forEach((d, i) => near(d, ex.at20[i], 1e-5, `depth at 20, cell ${i}`));
  Array.from(em.depthAt(99)).forEach((d, i) => near(d, ex.at20[i], 1e-5, 'above the top level, the top map'));
  Array.from(em.depthAt(-1)).forEach((d) => assert.ok(d >= 0));

  // flooding at a rate agrees with depth at that rate, cell by cell
  for (const rain of [0.5, 3, 4.5, 11, 12.5, 17, 19.9]) {
    const depth = em.depthAt(rain);
    let count = 0;
    for (let i = 0; i < em.n; i++) if (em.onset[i] >= 0 && depth[i] >= em.threshold - 1e-6) count++;
    assert.equal(em.floodedCells(rain), count, `flooded cells at ${rain} mm/hr`);
  }
  assert.equal(em.rainToFlood(0), em.sortedOnsets[0], 'the first cell to flood');
  assert.equal(em.rainToFlood(1.5), em.sortedOnsets[1], 'more than 1.5 cells means 2');
  assert.equal(em.rainToFlood(10), Infinity, 'never that many');
  const chance = em.chance(Float64Array.from([2, 6, 15, 30]));
  assert.equal(chance[1], -1, 'normal water has no chance of flooding');
  assert.equal(chance[3], 0, 'a cell that never floods');
  near(chance[4], 1, 1e-9, 'a cell flooding from 1 mm/hr floods in every member');
  near(chance[0], 0.5, 1e-9, 'a cell flooding from about 12 mm/hr floods in 2 of 4');

  // -- arithmetic ---------------------------------------------------------------------
  assert.equal(Core.percentile([1, 2, 3, 4], 50), 2.5);
  near(Core.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 90), 9.1, 1e-12, 'numpy linear percentile');
  assert.equal(Core.lowerBound([1, 2, 2, 3], 2), 1);
  assert.equal(Core.upperBound([1, 2, 2, 3], 2), 3);
  const rm = Core.rollingMean([1, 2, 3, null, 5, 6, 7], 3);
  assert.ok(isNaN(rm[0]) && isNaN(rm[1]));
  assert.equal(rm[2], 2);
  assert.ok(isNaN(rm[3]) && isNaN(rm[4]) && isNaN(rm[5]), 'a gap spoils the windows across it');
  assert.equal(rm[6], 6);
  assert.deepEqual(Core.memberKeys({ time: [], precipitation_member02: [], precipitation: [],
                                     precipitation_member01: [], temperature: [] }),
                   ['precipitation', 'precipitation_member01', 'precipitation_member02']);

  // -- the forecast ---------------------------------------------------------------------
  const start = Date.UTC(2026, 0, 1) / 1000;
  const times = [], control = [], member = [];
  for (let t = 0; t < 72; t++) {
    times.push(start + t * 3600);
    control.push(t >= 10 && t <= 12 ? 6 : 0);    // 6 mm/hr in the hours ending 10:00..12:00
    member.push(t < 60 ? 2 : null);               // 2 mm/hr, then past the model's horizon
  }
  const response = { utc_offset_seconds: 0,
                     hourly: { time: times, precipitation: control, precipitation_member01: member } };
  const a = Core.analyse(response, 3, start + 3600);
  assert.equal(a.members, 2);
  assert.deepEqual(a.days.map((d) => d.key), ['2026-01-01', '2026-01-02', '2026-01-03']);
  assert.deepEqual(Array.from(a.days[0].spells), [6, 2]);
  assert.deepEqual(Array.from(a.days[0].sorted), [2, 6]);
  assert.equal(a.days[0].when[0], start + 12 * 3600, 'the heaviest window ends at 12:00');
  assert.deepEqual(Array.from(a.days[1].spells), [0, 2]);
  assert.ok(a.days[2].partial, 'the last day stops at the end of the forecast');
  assert.deepEqual(Array.from(a.days[2].sorted), [0, 2], 'members past their horizon drop out');
  assert.deepEqual(Array.from(a.overall.sorted), [2, 6]);
  assert.equal(a.bands[0].time, times[a.days[0].first]);
  near(a.bands[12 - a.days[0].first].p50, 4, 1e-12, 'median of 6 and 2');
  // days before today are left out
  const later = Core.analyse(response, 3, start + 30 * 3600);
  assert.equal(later.days[0].key, '2026-01-02');

  // a test storm lands tomorrow and spreads across the members
  const realNow = Date.now;
  Date.now = () => (start + 3600) * 1000;
  try {
    const stormy = Core.analyse(Core.addTestStorm(response, 3, 40), 3, start + 3600);
    const tomorrow = stormy.days[1];
    near(tomorrow.spells[0], 40 * (0.25 + 0.75 * 0.25), 1e-9, 'control storm rate');
    near(tomorrow.spells[1], 40 * (0.25 + 0.75 * 0.75), 1e-9, 'member storm rate');
    assert.equal(tomorrow.when[0], start + (24 + 15) * 3600, 'three hours from noon');
    assert.deepEqual(Array.from(stormy.days[0].spells), [6, 2], 'today is left alone');
  } finally {
    Date.now = realNow;
  }
  assert.throws(() => Core.analyse({ hourly: { time: [] } }, 3), /no rainfall/);
  console.log('forecast core: all passed');
}

main().catch((e) => { console.error(e); process.exit(1); });
