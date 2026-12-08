#!/usr/bin/env node
/*
 * Render Junction Zero SUMO replays as simulated fixed-camera MP4 footage with exact labels.
 *
 *   node web/scripts/simulated-footage/render.mjs --scenario blocked-access --out <dir>
 *     [--camera camera-west] [--fps 10] [--width 1280 --height 720] [--variant 0]
 *     [--all] [--jobs 3] [--keep-frames] [--tmp <dir>]
 *
 * --scenario and --variant accept comma lists; --variant also accepts ranges such as 1-3.
 * --all renders every scenario. Variant 0 is the canonical evaluation render.
 */
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { CREATION_TIME, RENDERER_VERSION } from './world.js';
import { SCENARIO_IDS, codeSha256, computeLabels } from './labels.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const PLAYWRIGHT_DIRS = [process.env.PLAYWRIGHT_NODE_MODULES,
  '/Users/laurrence/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules',
  path.resolve(here, '../.smoke/node_modules')].filter(Boolean);
const FFMPEG = process.env.FFMPEG || (fs.existsSync('/opt/homebrew/bin/ffmpeg') ? '/opt/homebrew/bin/ffmpeg' : 'ffmpeg');
const MAX_BYTES = 50 * 1024 * 1024;
const MAX_SECONDS = 300;

function parseArgs(argv) {
  const options = { camera: 'camera-west', fps: 10, width: 1280, height: 720, variant: '0', jobs: 3, all: false, keepFrames: false };
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i];
    const next = () => { if (i + 1 >= argv.length) throw new Error(`${key} needs a value.`); return argv[++i]; };
    if (key === '--all') options.all = true;
    else if (key === '--keep-frames') options.keepFrames = true;
    else if (key === '--scenario') options.scenario = next();
    else if (key === '--camera') options.camera = next();
    else if (key === '--fps') options.fps = Number(next());
    else if (key === '--width') options.width = Number(next());
    else if (key === '--height') options.height = Number(next());
    else if (key === '--variant') options.variant = next();
    else if (key === '--jobs') options.jobs = Number(next());
    else if (key === '--out') options.out = next();
    else if (key === '--tmp') options.tmp = next();
    else if (key === '--help' || key === '-h') options.help = true;
    else throw new Error(`Unknown argument ${key}.`);
  }
  return options;
}

function parseList(text) {
  return String(text).split(',').flatMap(part => {
    const range = part.match(/^(\d+)-(\d+)$/);
    if (range) return Array.from({ length: Number(range[2]) - Number(range[1]) + 1 }, (_, k) => Number(range[1]) + k);
    return [Number(part)];
  });
}

export function sha256File(file) {
  return createHash('sha256').update(fs.readFileSync(file)).digest('hex');
}

export function renderName(scenario, camera, variant) {
  return `${scenario}.${camera}.v${variant}`;
}

async function bundleScene() {
  const esbuild = require(path.resolve(here, '../twin-viewer/node_modules/esbuild/lib/main.js'));
  const result = await esbuild.build({ entryPoints: [path.join(here, 'scene.js')], bundle: true, format: 'iife', write: false,
    logLevel: 'silent', legalComments: 'none' });
  return result.outputFiles[0].text;
}

/* Use Playwright's own browser if installed, else the newest cached headless shell (or $CHROMIUM_EXECUTABLE). */
export function chromiumLaunchOptions(chromium) {
  const options = { headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] };
  if (process.env.CHROMIUM_EXECUTABLE) return { ...options, executablePath: process.env.CHROMIUM_EXECUTABLE };
  try { if (fs.existsSync(chromium.executablePath())) return options; } catch { /* fall through */ }
  const cache = path.join(os.homedir(), 'Library/Caches/ms-playwright');
  const candidates = fs.existsSync(cache) ? fs.readdirSync(cache).filter(name => name.startsWith('chromium_headless_shell-'))
    .sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1])) : [];
  for (const name of candidates) {
    const executable = path.join(cache, name, 'chrome-headless-shell-mac-arm64', 'chrome-headless-shell');
    if (fs.existsSync(executable)) return { ...options, executablePath: executable };
  }
  return options;
}

function loadPlaywright() {
  const resolved = require.resolve('playwright', { paths: PLAYWRIGHT_DIRS });
  return require(resolved);
}

async function renderOne(job, shared) {
  const { scenario, camera, variant, fps, width, height, out, tmpRoot, keepFrames } = job;
  const name = renderName(scenario, camera, variant);
  const started = Date.now();
  const { labels, poses, scene, pose, sun } = computeLabels({ scenarioId: scenario, cameraId: camera, fps, width, height, variant });
  const frameDir = fs.mkdtempSync(path.join(tmpRoot, `${name}-`));
  const browser = await shared.chromium.launch(chromiumLaunchOptions(shared.chromium));
  try {
    const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: 1 });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.setContent('<!doctype html><html><body style="margin:0;background:#000"><canvas id="gl"></canvas></body></html>');
    await page.addScriptTag({ content: shared.bundle });
    await page.evaluate(config => window.footage.init(config),
      { layout: scene.layout, vehicles: scene.vehicles, pose, width, height, variant, sun });
    for (let index = 0; index < labels.frame_count; index += 1) {
      const dataUrl = await page.evaluate(frame => window.footage.render(frame),
        { index, time: labels.frames[index].time_seconds, vehicles: poses[index] });
      if (errors.length) throw new Error(errors.join('\n'));
      fs.writeFileSync(path.join(frameDir, `frame_${String(index).padStart(5, '0')}.png`), Buffer.from(dataUrl.split(',')[1], 'base64'));
    }
  } finally {
    await browser.close();
  }
  const mp4 = path.join(out, `${name}.mp4`);
  execFileSync(FFMPEG, ['-y', '-hide_banner', '-loglevel', 'error', '-framerate', String(fps), '-i', path.join(frameDir, 'frame_%05d.png'),
    '-c:v', 'libx264', '-preset', 'slow', '-crf', '23', '-pix_fmt', 'yuv420p', '-r', String(fps), '-fps_mode', 'cfr',
    '-g', String(fps * 2), '-map_metadata', '-1', '-metadata', `creation_time=${CREATION_TIME}`,
    '-metadata', 'comment=SIMULATED render of a SUMO replay. Not real camera footage.',
    '-flags:v', '+bitexact', '-movflags', '+faststart', mp4]);
  const bytes = fs.statSync(mp4).size;
  if (bytes > MAX_BYTES) throw new Error(`${mp4} is ${bytes} bytes, above the 50 MB limit.`);
  if (labels.duration_seconds > MAX_SECONDS) throw new Error(`${mp4} exceeds ${MAX_SECONDS} s.`);
  labels.mp4_file = path.basename(mp4);
  labels.mp4_sha256 = sha256File(mp4);
  labels.mp4_bytes = bytes;
  labels.creation_time = CREATION_TIME;
  const labelFile = path.join(out, `${name}.labels.json`);
  fs.writeFileSync(labelFile, JSON.stringify(labels) + '\n');
  if (!keepFrames) fs.rmSync(frameDir, { recursive: true, force: true });
  console.log(`${name}: ${labels.frame_count} frames, ${(bytes / 1048576).toFixed(2)} MB, ${((Date.now() - started) / 1000).toFixed(0)} s${keepFrames ? `, frames in ${frameDir}` : ''}`);
}

export function writeIndex(out) {
  const renders = fs.readdirSync(out).filter(file => file.endsWith('.labels.json')).sort().map(file => {
    const labels = JSON.parse(fs.readFileSync(path.join(out, file), 'utf8'));
    const mp4 = path.join(out, labels.mp4_file);
    return { scenario: labels.scenario, camera: labels.camera.pose.camera_id, variant: labels.variant, role: labels.variant_role,
      mp4: labels.mp4_file, mp4_sha256: sha256File(mp4), mp4_bytes: fs.statSync(mp4).size,
      labels: file, labels_sha256: sha256File(path.join(out, file)),
      fps: labels.fps, width: labels.width, height: labels.height, frame_count: labels.frame_count, duration_seconds: labels.duration_seconds,
      replay_source_sha256: labels.replay_source_sha256, renderer_code_sha256: labels.renderer.code_sha256,
      stopped_in_zone: labels.events.filter(event => event.type === 'stopped_in_zone')
        .map(({ vehicle_id, permitted, start_seconds, end_seconds }) => ({ vehicle_id, permitted, start_seconds, end_seconds })) };
  });
  const index = { schema_version: 1, origin: 'simulated-render',
    notice: 'Simulated CCTV renders of SUMO replays. Not real camera footage. Variant 0 is for evaluation; other variants are for training.',
    renderer: { version: RENDERER_VERSION, code_sha256: codeSha256() }, creation_time: CREATION_TIME, renders };
  fs.writeFileSync(path.join(out, 'index.json'), JSON.stringify(index, null, 2) + '\n');
  return index;
}

async function main() {
  const options = parseArgs(process.argv.slice(2));
  if (options.help || !options.out || (!options.scenario && !options.all)) {
    console.log('Usage: node render.mjs (--scenario <id[,id]> | --all) --out <dir> [--camera camera-west|camera-east] [--fps 10] [--width 1280] [--height 720] [--variant 0|1-3|0,2] [--jobs 3] [--keep-frames] [--tmp <dir>]');
    process.exit(options.help ? 0 : 2);
  }
  const scenarios = options.all ? SCENARIO_IDS : options.scenario.split(',');
  for (const id of scenarios) if (!SCENARIO_IDS.includes(id)) throw new Error(`Unknown scenario ${id}.`);
  for (const key of ['fps', 'width', 'height', 'jobs']) if (!Number.isInteger(options[key]) || options[key] <= 0) throw new Error(`--${key} must be a positive integer.`);
  const variants = parseList(options.variant);
  if (variants.some(v => !Number.isInteger(v) || v < 0)) throw new Error('--variant must be non-negative integers.');
  const out = path.resolve(options.out);
  fs.mkdirSync(out, { recursive: true });
  const tmpRoot = fs.mkdtempSync(path.join(options.tmp ? path.resolve(options.tmp) : os.tmpdir(), 'athena-footage-'));
  const shared = { bundle: await bundleScene(), chromium: loadPlaywright().chromium };
  const jobs = [];
  for (const scenario of scenarios) for (const variant of variants) jobs.push({ scenario, camera: options.camera, variant,
    fps: options.fps, width: options.width, height: options.height, out, tmpRoot, keepFrames: options.keepFrames });
  let next = 0;
  const workers = Array.from({ length: Math.min(options.jobs, jobs.length) }, async () => {
    while (next < jobs.length) await renderOne(jobs[next++], shared);
  });
  await Promise.all(workers);
  if (!options.keepFrames) fs.rmSync(tmpRoot, { recursive: true, force: true });
  const index = writeIndex(out);
  console.log(`index.json: ${index.renders.length} renders in ${out}`);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch(error => { console.error(error); process.exit(1); });
}
