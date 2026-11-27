/*
 * Arithmetic for the flood forecast page: unpacking the emulator's depth maps and
 * reducing an Open-Meteo forecast to each member's heaviest spell of rain.
 *
 * No DOM here, so the plugin's tests run this same file under Node. The export
 * inlines it into index.html. The layout it reads is described in core/forecast.py.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.ForecastCore = factory();
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  // -- unpacking ----------------------------------------------------------------
  function fromBase64(text) {
    const bin = atob(text);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  async function gunzip(bytes) {
    if (typeof DecompressionStream === 'undefined') {
      throw new Error('This browser cannot unpack the flood maps. ' +
                      'Chrome 80+, Edge 80+, Firefox 113+ or Safari 16.4+ is needed.');
    }
    const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
    return new Uint8Array(await new Response(stream).arrayBuffer());
  }

  /** First index whose value is >= x, in an ascending array. */
  function lowerBound(sorted, x) {
    let lo = 0, hi = sorted.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (sorted[mid] < x) lo = mid + 1; else hi = mid;
    }
    return lo;
  }

  /** First index whose value is > x, in an ascending array. */
  function upperBound(sorted, x) {
    let lo = 0, hi = sorted.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (sorted[mid] <= x) lo = mid + 1; else hi = mid;
    }
    return lo;
  }

  /** Percentile of an ascending array, interpolating like numpy's default. */
  function percentile(sorted, pct) {
    if (!sorted.length) return NaN;
    const pos = ((sorted.length - 1) * pct) / 100;
    const k = Math.floor(pos);
    const next = sorted[Math.min(k + 1, sorted.length - 1)];
    return sorted[k] + (pos - k) * (next - sorted[k]);
  }

  /**
   * The depth maps. Cell i sits at pixel position[i] of the web grid; its depth at
   * level j is code[j * n + i], decoded as (code / 255)^2 * dmax metres.
   */
  class Emulator {
    constructor(meta, bytes) {
      const n = meta.grid.cells;
      const k = meta.levels.length;
      if (bytes.length !== n * 4 + n * k) {
        throw new Error('The flood maps are damaged: expected ' + (n * (4 + k)) +
                        ' bytes, found ' + bytes.length + '.');
      }
      this.meta = meta;
      this.n = n;
      this.k = k;
      this.levels = meta.levels;
      this.threshold = meta.threshold;
      // copy so the typed array is aligned whatever offset the bytes came at
      this.position = new Uint32Array(bytes.buffer.slice(bytes.byteOffset,
                                                         bytes.byteOffset + 4 * n));
      this.codes = bytes.subarray(4 * n);
      this.lut = new Float32Array(256);
      for (let c = 0; c < 256; c++) this.lut[c] = (c / 255) * (c / 255) * meta.dmax;
      this._findOnsets();
    }

    static async load(data) {
      return new Emulator(data.meta, await gunzip(fromBase64(data.data)));
    }

    /** The level just below `rain` and the weight of the one above it. */
    bracket(rain) {
      const L = this.levels;
      const top = L.length - 1;
      if (!(rain > L[0])) return [0, 0];
      if (rain >= L[top]) return [top, 0];
      let j = 0;
      while (L[j + 1] < rain) j++;
      return [j, (rain - L[j]) / (L[j + 1] - L[j])];
    }

    /** Depth of every cell at a rainfall rate, in metres. */
    depthAt(rain, out) {
      const n = this.n;
      const depth = out || new Float32Array(n);
      const [j, w] = this.bracket(rain);
      const lut = this.lut;
      const a = this.codes.subarray(j * n, (j + 1) * n);
      if (w === 0) {
        for (let i = 0; i < n; i++) depth[i] = lut[a[i]];
        return depth;
      }
      const b = this.codes.subarray((j + 1) * n, (j + 2) * n);
      for (let i = 0; i < n; i++) {
        const lo = lut[a[i]];
        depth[i] = lo + w * (lut[b[i]] - lo);
      }
      return depth;
    }

    /**
     * The rate at which each cell first reaches the flood depth, on the same linear
     * interpolation as depthAt: Infinity if it never does, -1 if it is that deep with
     * no rain at all (a river or pond, which is not flooding).
     */
    _findOnsets() {
      const { n, k, codes, lut, levels, threshold } = this;
      const onset = new Float32Array(n).fill(Infinity);
      let normal = 0;
      for (let i = 0; i < n; i++) {
        let prev = lut[codes[i]];
        if (prev >= threshold) {
          onset[i] = -1;
          normal++;
          continue;
        }
        for (let j = 1; j < k; j++) {
          const d = lut[codes[j * n + i]];
          if (d >= threshold) {
            onset[i] = levels[j - 1] +
              ((threshold - prev) / (d - prev)) * (levels[j] - levels[j - 1]);
            break;
          }
          prev = d;
        }
      }
      const finite = [];
      for (let i = 0; i < n; i++) if (onset[i] >= 0 && onset[i] !== Infinity) finite.push(onset[i]);
      this.onset = onset;
      this.sortedOnsets = Float64Array.from(finite).sort();
      this.normalCells = normal;
    }

    /** Cells flooding (not counting normal water) at a rainfall rate. */
    floodedCells(rain) {
      return upperBound(this.sortedOnsets, rain);
    }

    /** The lowest rate at which more than `cells` cells flood; Infinity if none does. */
    rainToFlood(cells) {
      const need = Math.floor(cells) + 1;
      return need <= this.sortedOnsets.length ? this.sortedOnsets[need - 1] : Infinity;
    }

    /** Share of the members (ascending spells) that flood each cell; -1 for normal water. */
    chance(sortedSpells, out) {
      const n = this.n;
      const m = sortedSpells.length;
      const result = out || new Float32Array(n);
      for (let i = 0; i < n; i++) {
        const o = this.onset[i];
        if (o < 0) result[i] = -1;
        else if (o === Infinity || !m) result[i] = 0;
        else result[i] = (m - lowerBound(sortedSpells, o)) / m;
      }
      return result;
    }
  }

  // -- the forecast -------------------------------------------------------------
  /** Member series in an Open-Meteo response: the control run first, then members. */
  function memberKeys(hourly) {
    const keys = Object.keys(hourly).filter(
      (k) => k === 'precipitation' || k.startsWith('precipitation_member'));
    return keys.sort((a, b) => (a === 'precipitation' ? -1 : b === 'precipitation' ? 1
                                : a.localeCompare(b)));
  }

  /** Mean rate over the `hours` hours ending at each hour; NaN until a window is whole. */
  function rollingMean(values, hours) {
    const n = values.length;
    const out = new Float64Array(n).fill(NaN);
    let sum = 0;
    let missing = 0;
    for (let t = 0; t < n; t++) {
      const v = values[t];
      if (v === null || v === undefined || !isFinite(v)) missing++;
      else sum += v;
      if (t >= hours) {
        const old = values[t - hours];
        if (old === null || old === undefined || !isFinite(old)) missing--;
        else sum -= old;
      }
      if (t >= hours - 1 && missing === 0) out[t] = Math.max(sum, 0) / hours;
    }
    return out;
  }

  /** Local calendar day of a time, as YYYY-MM-DD. */
  function localDay(seconds, offset) {
    return new Date((seconds + offset) * 1000).toISOString().slice(0, 10);
  }

  /**
   * A copy of the response with a test storm on the second day: `hours` hours from
   * local noon at a rate spread across the members from a quarter of `peak` up to
   * `peak`, so the page can be seen flooding when the real forecast is dry.
   */
  function addTestStorm(response, hours, peak) {
    const hourly = Object.assign({}, response.hourly);
    const times = hourly.time || [];
    const offset = response.utc_offset_seconds || 0;
    const today = localDay(Date.now() / 1000, offset);
    let start = -1;
    for (let t = 0; t < times.length; t++) {
      const local = new Date((times[t] + offset) * 1000);
      if (local.toISOString().slice(0, 10) > today && local.getUTCHours() === 13) {
        start = t;          // the hour ending 13:00, so the storm starts at noon
        break;
      }
    }
    const keys = memberKeys(hourly);
    if (start < 0) return response;
    keys.forEach((key, m) => {
      const rate = peak * (0.25 + 0.75 * (m + 0.5) / keys.length);
      const values = hourly[key].slice();
      for (let t = start; t < Math.min(start + hours, values.length); t++) values[t] = rate;
      hourly[key] = values;
    });
    return Object.assign({}, response, { hourly: hourly });
  }

  /**
   * Each member's heaviest spell: per local day from today, and over the whole
   * forecast. A spell is the mean rate over `hours` hours, assigned to the day its
   * window ends in. The hour's total is reported at the end of the hour, so a window
   * ending at midnight belongs to the day before.
   */
  function analyse(response, hours, nowSeconds) {
    const hourly = response.hourly || {};
    const times = hourly.time || [];
    const offset = response.utc_offset_seconds || 0;
    const keys = memberKeys(hourly);
    if (!keys.length || !times.length) {
      throw new Error('The forecast has no rainfall for this location.');
    }
    const members = keys.map((k) => rollingMean(hourly[k], hours));
    const today = localDay(nowSeconds === undefined ? Date.now() / 1000 : nowSeconds, offset);
    const days = [];
    const byKey = {};
    for (let t = 0; t < times.length; t++) {
      const key = localDay(times[t] - 1, offset);
      if (key < today) continue;
      let day = byKey[key];
      if (!day) {
        day = byKey[key] = { key: key, first: t, last: t, hours: 0,
                             spells: new Float64Array(keys.length).fill(NaN),
                             when: new Float64Array(keys.length).fill(NaN) };
        days.push(day);
      }
      let any = false;
      for (let m = 0; m < keys.length; m++) {
        const v = members[m][t];
        if (isNaN(v)) continue;
        any = true;
        if (isNaN(day.spells[m]) || v > day.spells[m]) {
          day.spells[m] = v;
          day.when[m] = times[t];
        }
      }
      if (any) {
        day.hours++;
        day.last = t;
      }
    }
    const kept = days.filter((d) => d.hours >= 6);
    if (!kept.length) throw new Error('The forecast has no complete days of rainfall.');

    const sortedOf = (spells) => Float64Array.from(spells.filter((v) => !isNaN(v))).sort();
    kept.forEach((d) => {
      d.sorted = sortedOf(Array.from(d.spells));
      d.partial = d.hours < 24;
    });
    const overall = new Float64Array(keys.length).fill(NaN);
    kept.forEach((d) => {
      for (let m = 0; m < keys.length; m++) {
        if (!isNaN(d.spells[m]) && (isNaN(overall[m]) || d.spells[m] > overall[m])) {
          overall[m] = d.spells[m];
        }
      }
    });

    const first = kept[0].first;
    const last = kept[kept.length - 1].last;
    const bands = [];
    for (let t = first; t <= last; t++) {
      const vals = [];
      for (let m = 0; m < keys.length; m++) if (!isNaN(members[m][t])) vals.push(members[m][t]);
      vals.sort((a, b) => a - b);
      bands.push({
        time: times[t],
        n: vals.length,
        p10: percentile(vals, 10), p25: percentile(vals, 25), p50: percentile(vals, 50),
        p75: percentile(vals, 75), p90: percentile(vals, 90),
      });
    }
    return {
      hours: hours,
      offset: offset,
      members: keys.length,
      days: kept,
      overall: { key: 'all', spells: overall, sorted: sortedOf(Array.from(overall)) },
      bands: bands,
    };
  }

  return {
    fromBase64: fromBase64,
    gunzip: gunzip,
    lowerBound: lowerBound,
    upperBound: upperBound,
    percentile: percentile,
    Emulator: Emulator,
    memberKeys: memberKeys,
    rollingMean: rollingMean,
    localDay: localDay,
    addTestStorm: addTestStorm,
    analyse: analyse,
  };
}));
