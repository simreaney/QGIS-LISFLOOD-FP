// Film the two web pages the plugin made, in Chromium: the 3D flow animation, frame by
// frame, and the forecast page, at the size the Reel shows them full-frame.
//
//   node pages.js <capture folder> [flow|page|docs ...]
//
// The flow page is stepped rather than recorded, so a slow machine films it as smoothly as
// a fast one. The forecast page fetches its real forecast. Leaflet comes from
// build/leaflet, unpacked from npm, where unpkg.com cannot be reached.
const fs = require('fs'), path = require('path');
const { chromium } = require('playwright');
const [folder, ...only] = process.argv.slice(2);
const wanted = (name) => !only.length || only.includes(name);
const LEAFLET = path.join(__dirname, 'build', 'leaflet', 'package', 'dist');
const FPS = 30, SECONDS = 11;
const GL = ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'];
const ease = (u) => (u < 0.5 ? 4 * u ** 3 : 1 - (-2 * u + 2) ** 3 / 2);

async function flow(browser, view, out) {
  const page = await browser.newPage({ viewport: { width: view.width, height: view.height }, deviceScaleFactor: view.scale });
  page.on('pageerror', (e) => console.log('flow page error', e.message));
  await page.goto('file://' + path.resolve(folder, 'flow.html'));
  await page.waitForFunction(() => window.flowPage);
  await page.evaluate(() => {
    const p = window.flowPage;
    p.steady = true;
    p.setPlaying(false);
    window.home = Object.assign({}, p.view.camera, { at: p.view.camera.at && p.view.camera.at.slice() });
  });
  // The page's own loop goes on: freeze it, and step it by hand.
  await page.evaluate(() => { window.requestAnimationFrame = () => 0; });
  await page.waitForTimeout(300);
  const fps = view.fps || FPS, total = Math.round((view.seconds || SECONDS) * fps);
  const camera = view.camera;
  for (let i = 0; i < total; i++) {
    const u = i / (total - 1);
    await page.evaluate(([u, k, dt, c, warm]) => {
      const p = window.flowPage, lerp = (a, b) => a + (b - a) * k;
      const f = p.flood, t0 = f.times[0], t1 = f.times[f.times.length - 1];
      p.seek(t0 + (t1 - t0) * (c.from + (c.to - c.from) * u));
      p.view.camera.yaw = window.home.yaw + lerp(...c.yaw);
      p.view.camera.pitch = lerp(...c.pitch);
      p.view.camera.distance = window.home.distance * lerp(...c.distance);
      if (c.at) p.view.camera.at = window.home.at.map((v, j) => v + lerp(c.at[0][j], c.at[1][j]));
      for (let n = 0; n < (warm ? 60 : 1); n++) p.advance(dt);
      p.paint();
      p.words();
    }, [u, ease(u), 1 / fps, camera, i === 0]);
    await page.screenshot({ path: path.join(out, `flow_${String(i).padStart(4, '0')}.jpg`), type: 'jpeg', quality: 93 });
    if (i % 60 === 0) console.log('flow', i, '/', total);
  }
  await page.close();
}

async function forecast(browser, view, shots) {
  const page = await browser.newPage({ viewport: { width: view.width, height: view.height }, deviceScaleFactor: view.scale });
  page.on('pageerror', (e) => console.log('forecast page error', e.message));
  await page.route('https://unpkg.com/leaflet@1.9.4/dist/**', (route) => route.fulfill({
    path: path.join(LEAFLET, new URL(route.request().url()).pathname.split('/dist/')[1]),
    headers: { 'access-control-allow-origin': '*' } }));
  await page.goto('file://' + path.resolve(folder, 'page', 'index.html'));
  await page.waitForSelector('#days-panel:not([hidden])', { timeout: 60000 });
  await page.waitForTimeout(5000);
  await shots(page);
  await page.close();
}

(async () => {
  const browser = await chromium.launch({ args: GL });
  const phone = { width: 432, height: 636, scale: 2.5 };
  const fresh = (name) => {
    const out = path.join(folder, name);
    fs.rmSync(out, { recursive: true, force: true });
    fs.mkdirSync(out);
    return out;
  };
  if (wanted('docs')) {  // 16:9, for the README's picture
    await flow(browser, { width: 960, height: 540, scale: 1, fps: 12, seconds: 8, camera: {
      from: 0.06, to: 0.75, yaw: [-0.2, 0.15], pitch: [0.8, 0.62], distance: [0.74, 0.62] } }, fresh('flow-docs'));
  }
  if (wanted('flow')) {
    const out = fresh('flow');
    await flow(browser, { width: 540, height: 795, scale: 2, camera: {
      from: 0.1, to: 0.72, yaw: [-0.35, 0.25], pitch: [0.95, 0.6], distance: [0.62, 0.42], at: [[0.5, 0, 0], [-0.35, 0, 0]] } }, out);
  }
  if (wanted('page')) {
    await forecast(browser, phone, async (page) => {
      const shot = (name) => page.screenshot({ path: path.join(folder, name) });
      const show = async (id) => { await page.evaluate((i) => document.getElementById(i).scrollIntoView({ block: 'start' }), id); await page.waitForTimeout(2500); };
      console.log('status:', await page.textContent('#status-text'));
      console.log('verdict:', await page.textContent('#verdict'));
      await shot('page_0_top.png');
      await show('verdict'); await shot('page_1_map.png');
      await show('chart-panel'); await shot('page_2_chart.png');
      await page.click('#view-explore');
      await show('controls-panel');
      for (let i = 0; i < 2; i++) { await page.click('.leaflet-control-zoom-in'); await page.waitForTimeout(600); }
      for (const rain of [5, 12, 20, 30]) {
        await page.evaluate((v) => { const r = document.getElementById('rain'); r.value = v; r.dispatchEvent(new Event('input', { bubbles: true })); r.dispatchEvent(new Event('change', { bubbles: true })); }, rain);
        await show('map'); await shot(`page_3_explore_${rain}.png`);
      }
    });
  }
  await browser.close();
})();
