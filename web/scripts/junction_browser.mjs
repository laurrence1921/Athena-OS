// Real browser checks for the illustrative junction. The Python runner supplies disposable data.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require(require.resolve('playwright', {
  paths: [process.env.PLAYWRIGHT_NODE_MODULES || path.resolve('scripts/.smoke/node_modules')],
}));
const args = Object.fromEntries(process.argv.slice(2).reduce((pairs, value, index, all) => {
  if (index % 2 === 0) pairs.push([value.replace(/^--/, ''), all[index + 1]]);
  return pairs;
}, []));
assert.ok(args.base && args['session-file'] && args.artifacts, 'Use run_junction_browser.py.');
const session = fs.readFileSync(args['session-file'], 'utf8').trim();
fs.mkdirSync(args.artifacts, { recursive: true });
const browser = await chromium.launch({ headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const results = [];

async function context(options = {}) {
  const result = await browser.newContext({ viewport: { width: 1440, height: 1100 }, reducedMotion: 'reduce', ...options });
  await result.addCookies([{ name: 'sessionid', value: session, url: args.base }]);
  return result;
}

async function ready(page, expected = 'ready', target = '/junction') {
  await page.goto(args.base + target);
  await page.waitForFunction(state => document.getElementById('junction-workspace')?.dataset.renderState === state, expected);
  await page.evaluate(() => document.fonts.ready);
}

async function capture(page, name) {
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: path.join(args.artifacts, name + '.png'), fullPage: true });
}

try {
  const active = await context();
  const page = await active.newPage();
  const errors = [];
  const failures = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  page.on('response', response => { if (response.status() >= 400) failures.push(`${response.status()} ${response.url()}`); });
  await ready(page);
  const workspace = page.getByTestId('junction-workspace');
  const canvas = page.getByTestId('junction-canvas');
  assert.equal(await workspace.getAttribute('data-projection'), 'orthographic');
  assert.equal(await workspace.getAttribute('data-view-azimuth'), '45');
  assert.ok(Math.abs(Number(await workspace.getAttribute('data-view-elevation')) - 35.26438968) < 0.001);
  assert.match(await page.getByTestId('junction-source-notice').innerText(), /No camera connected/);
  assert.equal(await page.getByTestId('nav-junction-link').getAttribute('aria-current'), 'page');
  assert.equal(await page.getByTestId('junction-selection-name').innerText(), 'Blocked access example');

  const basePixels = await canvas.screenshot();
  await page.getByTestId('junction-zoom-in').click();
  assert.ok(Number(await workspace.getAttribute('data-view-zoom')) > 1);
  assert.ok(!basePixels.equals(await canvas.screenshot()), 'Zoom must change the rendered scene.');
  await page.getByRole('button', { name: 'Pan right', exact: true }).click();
  assert.notEqual(await workspace.getAttribute('data-view-target'), '{"x":0,"y":0,"z":0}');
  await page.getByTestId('junction-reset').click();
  assert.equal(await workspace.getAttribute('data-view-zoom'), '1');
  assert.equal(await workspace.getAttribute('data-view-target'), '{"x":0,"y":0,"z":0}');
  assert.ok(basePixels.equals(await canvas.screenshot()), 'Reset must restore the original rendered framing.');
  results.push('Actual rendered zoom, pan and reset; orthographic isometric default');

  for (const [id, name] of [['van-01', 'Delivery van'], ['access-zone', 'Keep access clear'], ['camera-west', 'West camera'], ['example-access', 'Blocked access example']]) {
    const button = page.getByTestId('junction-object-' + id);
    await button.focus();
    await page.keyboard.press('Enter');
    assert.equal(await button.getAttribute('aria-pressed'), 'true');
    assert.equal(await page.getByTestId('junction-selection-name').innerText(), name);
    assert.equal(await page.locator('[data-object-id][aria-pressed="true"]').count(), 1);
  }
  // Click the visible protected-area footprint near the van, then verify scene-to-list synchronization.
  const bounds = await canvas.boundingBox();
  let picked = false;
  for (const [x, y] of [[0.57, 0.45], [0.57, 0.47], [0.55, 0.46], [0.56, 0.43], [0.60, 0.48], [0.50, 0.50]]) {
    await canvas.click({ position: { x: bounds.width * x, y: bounds.height * y } });
    if (await workspace.getAttribute('data-selected-id') !== 'example-access') { picked = true; break; }
  }
  assert.ok(picked, 'A visible scene object must be selectable by pointer.');
  const pickedId = await workspace.getAttribute('data-selected-id');
  assert.equal(await page.getByTestId('junction-object-' + pickedId).getAttribute('aria-pressed'), 'true');
  results.push('Keyboard object selection, pointer picking and synchronized details');

  for (const theme of ['light', 'dark']) {
    await page.evaluate(value => {
      document.documentElement.dataset.theme = value;
      localStorage.setItem('athena-theme', value);
    }, theme);
    for (const width of [1440, 1024, 820, 390, 320]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.getByTestId('junction-reset').click();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      assert.equal(overflow, false, `${theme} at ${width}px must not overflow horizontally.`);
      assert.equal(await workspace.getAttribute('data-render-state'), 'ready');
      const size = await canvas.boundingBox();
      assert.ok(size.width > 100 && size.height > 200);
      if ([1440, 390].includes(width)) await capture(page, `junction-${theme}-${width}`);
    }
  }
  results.push('Light/dark themes at 1440, 1024, 820, 390 and 320px; no browser/CSP/request errors');

  for (const [width, height] of [[1440, 858], [1366, 768], [1280, 720]]) {
    await page.setViewportSize({ width, height });
    await page.evaluate(() => window.scrollTo(0, 0));
    const controls = await page.locator('.junction-controls').boundingBox();
    assert.ok(controls.y >= 0 && controls.y + controls.height <= height, `View controls must fit ${width}x${height}.`);
  }
  results.push('Static scene controls fit common laptop window heights without page scrolling');

  await page.setViewportSize({ width: 1440, height: 858 });
  const simulationWrites = [];
  const recordWrite = request => { if (!['GET', 'HEAD'].includes(request.method())) simulationWrites.push(request.method() + ' ' + request.url()); };
  page.on('request', recordWrite);
  await ready(page, 'ready', '/junction/simulation');
  assert.equal(await workspace.getAttribute('data-incident-state'), 'No alert');
  assert.match(await page.getByTestId('junction-source-notice').innerText(), /No camera or AI detector/);
  const initialSimulationPixels = await canvas.screenshot();
  await page.getByTestId('simulation-play').click();
  await page.waitForFunction(() => Number(document.getElementById('junction-workspace').dataset.simulationTime) > 0.4);
  await page.getByTestId('simulation-play').click();
  assert.equal(await workspace.getAttribute('data-playing'), 'false');
  assert.ok(!initialSimulationPixels.equals(await canvas.screenshot()), 'Simulation playback must move rendered vehicles.');
  await page.getByRole('button', { name: 'Conflict warning', exact: true }).click();
  assert.equal(await workspace.getAttribute('data-conflict'), 'true');
  assert.equal(await workspace.getAttribute('data-incident-state'), 'Needs review');
  await page.getByTestId('simulation-confirm').click();
  await page.getByTestId('simulation-respond').click();
  assert.equal(await workspace.getAttribute('data-incident-state'), 'Monitoring');
  assert.ok(await page.getByTestId('simulation-close').isDisabled());
  await capture(page, 'junction-simulation-conflict');
  await page.getByTestId('simulation-play').click();
  await page.waitForFunction(() => document.getElementById('junction-workspace').dataset.clearanceReady === 'true', null, { timeout: 25000 });
  await page.getByTestId('simulation-play').click();
  assert.equal(await workspace.getAttribute('data-incident-state'), 'Clearance pending');
  await page.getByTestId('simulation-close').click();
  assert.equal(await workspace.getAttribute('data-incident-state'), 'Closed');
  assert.match(await page.locator('#simulation-history').innerText(), /Simulated clearance confirmed/);
  await page.getByRole('button', { name: 'Blocked access', exact: true }).click();
  assert.equal(await workspace.getAttribute('data-incident-state'), 'Needs review');
  await page.getByTestId('simulation-dismiss').click();
  assert.equal(await workspace.getAttribute('data-incident-state'), 'Dismissed');
  await page.getByTestId('simulation-restart').click();
  assert.equal(await workspace.getAttribute('data-simulation-time'), '0.000');
  assert.equal(await workspace.getAttribute('data-incident-state'), 'No alert');
  assert.deepEqual(simulationWrites, [], 'Simulated review must not write to the server.');
  page.off('request', recordWrite);
  results.push('Simulation playback, proximity warning, review, response, clearance, dismissal and reset without server writes');

  for (const [width, height] of [[1440, 858], [1366, 768], [1280, 720], [390, 844], [320, 740]]) {
    await page.setViewportSize({ width, height });
    await page.evaluate(() => window.scrollTo(0, 0));
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1), false);
    if (width >= 1000) {
      const controls = await page.getByTestId('simulation-playback').boundingBox();
      assert.ok(controls.y >= 0 && controls.y + controls.height <= height, `Playback controls must fit ${width}x${height}.`);
    }
    if (width === 390) await capture(page, 'junction-simulation-mobile');
  }
  results.push('Simulation controls fit laptop windows and stack without overflow on phones');

  // Load actual SUMO exports through the same read-only Athena page.
  await page.setViewportSize({ width: 1366, height: 768 });
  for (const [scenario, at, expected, warning] of [
    ['normal-traffic', 20, 'No alert', false],
    ['blocked-access', 18, 'Needs review', false],
    ['permitted-stop', 18, 'No alert', false],
    ['approaching-conflict', 3, 'No alert', true],
  ]) {
    await page.getByTestId('simulation-scenario-select').selectOption(scenario);
    await Promise.all([
      page.waitForURL('**/junction/simulation?scenario=' + scenario),
      page.getByTestId('simulation-scenario-load').click(),
    ]);
    await page.waitForFunction(() => document.getElementById('junction-workspace')?.dataset.renderState === 'ready');
    assert.equal(await workspace.getAttribute('data-scenario'), scenario);
    assert.match(await page.getByTestId('junction-source-notice').innerText(), /SUMO replay/);
    assert.equal(await page.getByTestId('simulation-scrub').getAttribute('max'), '60');
    await page.getByTestId('simulation-scrub').evaluate((element, value) => {
      element.value = value;
      element.dispatchEvent(new Event('input', { bubbles: true }));
    }, String(at));
    assert.equal(await workspace.getAttribute('data-incident-state'), expected, scenario);
    assert.equal(await workspace.getAttribute('data-conflict'), String(warning), scenario);
    assert.match(await page.getByTestId('simulation-evidence').innerText(), /SUMO telemetry/);
    if (scenario === 'blocked-access') {
      await page.getByTestId('simulation-confirm').click();
      await page.getByTestId('simulation-respond').click();
      assert.equal(await workspace.getAttribute('data-incident-state'), 'Monitoring');
    }
    await capture(page, 'junction-sumo-' + scenario);
    await page.getByTestId('simulation-scrub').evaluate(element => {
      element.value = '60'; element.dispatchEvent(new Event('input', { bubbles: true }));
    });
    assert.equal(await workspace.getAttribute('data-vehicle-count'), '0');
    assert.equal(await page.getByTestId('junction-object-van-01').getAttribute('data-present'), 'false');
    await page.getByTestId('junction-object-van-01').click();
    assert.match(await page.getByTestId('junction-selection-details').innerText(), /Not present at this replay time/);
    assert.match(await page.getByTestId('simulation-time').innerText(), /60.0 \/ 60.0 s/);
    for (const [width, height] of [[1366, 768], [1280, 720], [390, 844]]) {
      await page.setViewportSize({ width, height });
      await page.evaluate(() => window.scrollTo(0, 0));
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1), false);
      if (width >= 1000) {
        const box = await page.getByTestId('simulation-playback').boundingBox();
        assert.ok(box.y + box.height <= height, `SUMO playback must fit ${width}x${height}`);
      }
    }
  }
  results.push('Four real SUMO replays: selector, rule outcomes, dynamic clock, vehicle departures, laptop/mobile layout');
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page, 'ready', '/junction/simulation?scenario=car-breakdown');
  await page.getByRole('button', { name: 'Traffic and queue', exact: true }).click();
  assert.ok(Number(await workspace.getAttribute('data-vehicle-count')) >= 8);
  assert.equal(await workspace.getAttribute('data-incident-state'), 'Needs review');
  await page.getByTestId('junction-object-example-access').click();
  assert.match(await page.getByTestId('junction-selection-details').innerText(), /Broken-down car/);
  await page.getByTestId('simulation-confirm').click();
  await page.getByTestId('simulation-respond').click();
  assert.equal(await workspace.getAttribute('data-incident-state'), 'Monitoring');
  assert.ok(await page.getByTestId('simulation-close').isDisabled());
  await capture(page, 'junction-sumo-breakdown-traffic');
  await page.getByTestId('simulation-scrub').evaluate(element => {
    element.value = '60'; element.dispatchEvent(new Event('input', { bubbles: true }));
  });
  assert.equal(await workspace.getAttribute('data-vehicle-count'), '3');
  assert.equal(await workspace.getAttribute('data-clearance-ready'), 'false');
  assert.equal(await page.getByTestId('junction-object-breakdown-car').getAttribute('data-present'), 'true');
  assert.ok(await page.getByTestId('simulation-close').isDisabled());
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1), false);
  results.push('23-car breakdown replay: busy traffic, linked incident, manual response, queue and unresolved final occupancy');

  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto(args.base + '/operations');
  await page.getByTestId('twin-preview').locator('summary').click();
  await page.waitForFunction(() => document.getElementById('twin-model-canvas')?.width > 0);
  assert.ok(await page.locator('#twin-model-canvas').isVisible());
  await page.locator('#twin-left').click();
  assert.match(await page.locator('#twin-status').innerText(), /View rotated/);
  assert.deepEqual(errors, [], 'The working pages must not log browser or CSP errors.');
  assert.deepEqual(failures, [], 'All page assets and requests must succeed.');
  results.push('Existing People counting page and generic 3D preview remain usable');
  await active.close();

  const unavailable = await context();
  await unavailable.addInitScript(() => {
    const original = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (kind, ...rest) {
      return /^webgl/.test(kind) ? null : original.call(this, kind, ...rest);
    };
  });
  const fallback = await unavailable.newPage();
  const fallbackErrors = [];
  fallback.on('pageerror', error => fallbackErrors.push(error.message));
  await ready(fallback, 'unavailable');
  assert.ok(await fallback.locator('#junction-fallback').isVisible());
  assert.ok(await fallback.getByTestId('junction-zoom-in').isDisabled());
  await fallback.getByTestId('junction-object-camera-west').click();
  assert.equal(await fallback.getByTestId('junction-selection-name').innerText(), 'West camera');
  assert.deepEqual(fallbackErrors, []);
  await capture(fallback, 'junction-webgl-fallback');
  await unavailable.close();
  results.push('Unavailable WebGL keeps text selection and details usable');

  for (const scenario of ['empty', 'invalid', 'missing-dimensions']) {
    const altered = await context();
    const alteredPage = await altered.newPage();
    const alteredErrors = [];
    alteredPage.on('pageerror', error => alteredErrors.push(error.message));
    await alteredPage.route(args.base + '/junction', async route => {
      const response = await route.fetch();
      let html = await response.text();
      html = html.replace(/(<script[^>]+id="junction-scene-data"[^>]*>)([\s\S]*?)(<\/script>)/, (_, start, value, end) => {
        const data = JSON.parse(value);
        if (scenario === 'invalid') data.schema_version = 999;
        else if (scenario === 'missing-dimensions') delete data.vehicles[0].length;
        else {
          for (const key of ['roads', 'buildings', 'zones', 'cameras']) data.layout[key] = [];
          data.vehicles = []; data.incidents = []; data.projected_paths = [];
        }
        return start + JSON.stringify(data) + end;
      });
      await route.fulfill({ response, body: html });
    });
    await ready(alteredPage, scenario === 'empty' ? 'empty' : 'invalid');
    assert.ok(await alteredPage.locator('#junction-fallback').isVisible());
    assert.ok(await alteredPage.getByTestId('junction-reset').isDisabled());
    assert.deepEqual(alteredErrors, []);
    await altered.close();
  }
  results.push('Empty, unsupported and incomplete scene payloads show explicit fallback states');
  fs.writeFileSync(path.join(args.artifacts, 'report.json'), JSON.stringify({ passed: results }, null, 2));
  console.log(JSON.stringify({ passed: results, artifacts: args.artifacts }, null, 2));
} finally {
  await browser.close();
}
