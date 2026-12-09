/*
 * Exact ground-truth labels for simulated CCTV renders. Pure Node, no browser.
 * Vehicle states come from the same replay interpolation as the twin viewer (junction-simulation.js).
 */
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import * as THREE from '../twin-viewer/node_modules/three/build/three.module.js';
import { overlapsZone, simulationDuration, vehiclesAt } from '../twin-viewer/junction-simulation.js';
import {
  RENDERER_VERSION, STOPPED_SPEED_MPS, boxCorners, cameraPose, intrinsics, makeCamera, occluderProxies,
  sunFor, vehicleBox, vehicleColour, lightBarOn, lightBarPhase, LIGHT_BAR_HZ,
} from './world.js';

const here = path.dirname(fileURLToPath(import.meta.url));
export const SCENARIO_IDS = ['normal-traffic', 'blocked-access', 'permitted-stop', 'approaching-conflict', 'car-breakdown',
  'signal-queue', 'growing-queue', 'ambulance-blocked', 'junction-zero-full', 'junction-zero-full-failed', 'ambulance-traffic'];
export const REPLAY_DIR = path.resolve(here, '../../projects/static/projects/sumo-replays');
export const CODE_FILES = ['world.js', 'scene.js', 'labels.mjs', 'render.mjs', '../twin-viewer/junction-simulation.js'];
const VISIBILITY_GRID = 24;
const round = (value, digits = 6) => Math.round(value * 10 ** digits) / 10 ** digits;

export function loadScenario(id) {
  return JSON.parse(readFileSync(path.join(REPLAY_DIR, `${id}.json`), 'utf8'));
}

export function codeSha256() {
  const hash = createHash('sha256');
  for (const file of CODE_FILES) {
    hash.update(file + '\0');
    hash.update(readFileSync(path.join(here, file)));
  }
  return hash.digest('hex');
}

export function frameCount(scene, fps) {
  return Math.round(simulationDuration(scene) * fps);
}

export function frameTime(index, fps) {
  return Number((index / fps).toFixed(6));
}

/* Normalized image coordinates (top-left origin) from three's NDC. */
export function projectPoint(camera, point) {
  const v = new THREE.Vector3(point.x, point.y, point.z).project(camera);
  return [(v.x + 1) / 2, (1 - v.y) / 2];
}

function toCameraSpace(camera, point) {
  return new THREE.Vector3(point.x, point.y, point.z).applyMatrix4(camera.matrixWorldInverse);
}

function cameraToImage(camera, p) {
  const v = p.clone().applyMatrix4(camera.projectionMatrix);
  return [(v.x + 1) / 2, (1 - v.y) / 2];
}

/* Bounding box of a convex 3D box projected to the image, clipped against the near plane, then the frame. */
export function projectBox(camera, box) {
  const near = camera.near;
  const corners = boxCorners(box).map(corner => toCameraSpace(camera, corner));
  const front = corner => corner.z <= -near;
  const points = corners.filter(front);
  // Box edges join corners that differ in exactly one local axis (bit index of the corner order).
  for (let a = 0; a < 8; a += 1) for (const bit of [1, 2, 4]) {
    const b = a ^ bit;
    if (b < a) continue;
    const ca = corners[a], cb = corners[b];
    if (front(ca) !== front(cb)) {
      const t = (-near - ca.z) / (cb.z - ca.z);
      points.push(ca.clone().lerp(cb, t));
    }
  }
  if (!points.length) return null;
  const image = points.map(point => cameraToImage(camera, point));
  const xs = image.map(p => p[0]), ys = image.map(p => p[1]);
  const raw = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
  const clipped = [Math.max(0, raw[0]), Math.max(0, raw[1]), Math.min(1, raw[2]), Math.min(1, raw[3])];
  return { raw, clipped, empty: clipped[2] <= clipped[0] || clipped[3] <= clipped[1],
    truncated: raw[0] < 0 || raw[1] < 0 || raw[2] > 1 || raw[3] > 1 };
}

/* Ray against a y-rotated box. Returns entry distance or Infinity. */
function rayBox(origin, direction, box) {
  const c = Math.cos(box.heading), s = Math.sin(box.heading);
  // World -> local: inverse rotation about Y.
  const ox = origin.x - box.cx, oy = origin.y - box.cy, oz = origin.z - box.cz;
  const lo = [ox * c - oz * s, oy, ox * s + oz * c];
  const ld = [direction.x * c - direction.z * s, direction.y, direction.x * s + direction.z * c];
  const half = [box.hx, box.hy, box.hz];
  let tmin = -Infinity, tmax = Infinity;
  for (let axis = 0; axis < 3; axis += 1) {
    if (Math.abs(ld[axis]) < 1e-12) {
      if (Math.abs(lo[axis]) > half[axis]) return Infinity;
      continue;
    }
    let t1 = (-half[axis] - lo[axis]) / ld[axis], t2 = (half[axis] - lo[axis]) / ld[axis];
    if (t1 > t2) [t1, t2] = [t2, t1];
    tmin = Math.max(tmin, t1);
    tmax = Math.min(tmax, t2);
    if (tmin > tmax) return Infinity;
  }
  if (tmax < 0) return Infinity;
  return Math.max(tmin, 0);
}

function raySphere(origin, direction, sphere) {
  const ox = origin.x - sphere.cx, oy = origin.y - sphere.cy, oz = origin.z - sphere.cz;
  const b = ox * direction.x + oy * direction.y + oz * direction.z;
  const c = ox * ox + oy * oy + oz * oz - sphere.r * sphere.r;
  const disc = b * b - c;
  if (disc < 0) return Infinity;
  const t = -b - Math.sqrt(disc);
  return t >= 0 ? t : (-b + Math.sqrt(disc) >= 0 ? 0 : Infinity);
}

function rayProxy(origin, direction, proxy) {
  return proxy.type === 'sphere' ? raySphere(origin, direction, proxy) : rayBox(origin, direction, proxy);
}

/*
 * Fraction of the vehicle's projected 3D box that is inside the frame and not hidden by another
 * vehicle box or static scenery proxy. Estimated on a regular grid of camera rays over its unclipped bbox.
 */
function visibleFraction(camera, target, others, statics, bbox) {
  const [x0, y0, x1, y1] = [Math.max(-1, bbox.raw[0]), Math.max(-1, bbox.raw[1]), Math.min(2, bbox.raw[2]), Math.min(2, bbox.raw[3])];
  if (x1 <= x0 || y1 <= y0) return 0;
  const origin = camera.position;
  const point = new THREE.Vector3();
  let silhouette = 0, seen = 0;
  for (let i = 0; i < VISIBILITY_GRID; i += 1) for (let j = 0; j < VISIBILITY_GRID; j += 1) {
    const nx = x0 + ((i + 0.5) / VISIBILITY_GRID) * (x1 - x0);
    const ny = y0 + ((j + 0.5) / VISIBILITY_GRID) * (y1 - y0);
    point.set(nx * 2 - 1, 1 - ny * 2, 0.5).unproject(camera);
    const direction = point.sub(origin).normalize();
    const distance = rayBox(origin, direction, target);
    if (distance === Infinity) continue;
    silhouette += 1;
    if (nx < 0 || nx > 1 || ny < 0 || ny > 1) continue;
    let hidden = false;
    for (const proxy of others) if (rayProxy(origin, direction, proxy) < distance) { hidden = true; break; }
    if (!hidden) for (const proxy of statics) if (rayProxy(origin, direction, proxy) < distance) { hidden = true; break; }
    if (!hidden) seen += 1;
  }
  return silhouette ? seen / silhouette : 0;
}

function clipPolygonToFrame(polygon) {
  let output = polygon;
  const edges = [[0, 0, 1], [0, 1, -1], [1, 0, 1], [1, 1, -1]]; // [axis, bound, sign]: keep sign*(p[axis]-bound) >= 0
  for (const [axis, bound, sign] of edges) {
    const input = output;
    output = [];
    for (let k = 0; k < input.length; k += 1) {
      const current = input[k], previous = input[(k + input.length - 1) % input.length];
      const inside = p => sign * (p[axis] - bound) >= 0;
      const cross = () => {
        const t = (bound - previous[axis]) / (current[axis] - previous[axis]);
        return [previous[0] + (current[0] - previous[0]) * t, previous[1] + (current[1] - previous[1]) * t];
      };
      if (inside(current)) {
        if (!inside(previous)) output.push(cross());
        output.push(current);
      } else if (inside(previous)) output.push(cross());
    }
    if (!output.length) break;
  }
  return output;
}

export function zoneLabel(camera, zone) {
  const world = [
    { x: zone.x - zone.width / 2, y: 0, z: zone.z - zone.depth / 2 },
    { x: zone.x + zone.width / 2, y: 0, z: zone.z - zone.depth / 2 },
    { x: zone.x + zone.width / 2, y: 0, z: zone.z + zone.depth / 2 },
    { x: zone.x - zone.width / 2, y: 0, z: zone.z + zone.depth / 2 },
  ];
  const inFront = world.every(point => toCameraSpace(camera, point).z <= -camera.near);
  const corners = world.map(point => projectPoint(camera, point).map(value => round(value)));
  const inside = corners.every(([x, y]) => x >= 0 && x <= 1 && y >= 0 && y <= 1);
  return { id: zone.id, name: zone.name, ground_corners_world: world.map(p => [p.x, p.y, p.z]),
    corner_order: 'world (x-w/2,z-d/2), (x+w/2,z-d/2), (x+w/2,z+d/2), (x-w/2,z+d/2)',
    corners: corners, all_corners_in_front_of_camera: inFront, fully_in_frame: inFront && inside,
    clipped_polygon: inFront ? clipPolygonToFrame(corners).map(p => p.map(value => round(value))) : null };
}

export function centreInZone(vehicle, zone) {
  return Math.abs(vehicle.x - zone.x) <= zone.width / 2 && Math.abs(vehicle.z - zone.z) <= zone.depth / 2;
}

function deriveEvents(scene, frames, fps) {
  const permitted = new Set(scene.simulation?.permitted_vehicle_ids || []);
  const kinds = Object.fromEntries(scene.vehicles.map(vehicle => [vehicle.id, vehicle.kind]));
  const events = [];
  const open = new Map();
  const close = (key, endFrame) => {
    const start = open.get(key);
    open.delete(key);
    const [vehicleId, type] = key.split('|');
    events.push({ type, vehicle_id: vehicleId, kind: kinds[vehicleId], permitted: permitted.has(vehicleId),
      start_frame: start, end_frame: endFrame, start_seconds: frameTime(start, fps), end_seconds: frameTime(endFrame + 1, fps),
      duration_seconds: round((endFrame + 1 - start) / fps, 6) });
  };
  frames.forEach(frame => {
    const active = new Set();
    for (const vehicle of frame.vehicles) {
      if (vehicle.in_zone) active.add(`${vehicle.id}|in_zone`);
      if (vehicle.in_zone && vehicle.speed_mps < STOPPED_SPEED_MPS) active.add(`${vehicle.id}|stopped_in_zone`);
    }
    for (const key of [...open.keys()]) if (!active.has(key)) close(key, frame.index - 1);
    for (const key of active) if (!open.has(key)) open.set(key, frame.index);
  });
  for (const key of [...open.keys()]) close(key, frames.length - 1);
  return events.sort((a, b) => a.start_frame - b.start_frame || a.vehicle_id.localeCompare(b.vehicle_id) || a.type.localeCompare(b.type));
}

/*
 * Everything except the MP4 hash. Deterministic for (scenario, camera, fps, size, variant).
 * Also returns per-frame vehicle poses for the browser renderer.
 */
export function computeLabels({ scenarioId, cameraId = 'camera-west', fps = 10, width = 1280, height = 720, variant = 0 }) {
  const scene = loadScenario(scenarioId);
  const pose = cameraPose(scene.layout, cameraId, variant);
  const camera = makeCamera(THREE, pose, width, height);
  const zone = scene.layout.zones.find(item => item.id === 'access-zone') || scene.layout.zones[0];
  const statics = occluderProxies(scene.layout);
  const count = frameCount(scene, fps);
  const frames = [];
  const poses = [];
  for (let index = 0; index < count; index += 1) {
    const time = frameTime(index, fps);
    const present = vehiclesAt(scene, time);
    const boxes = present.map(vehicle => vehicleBox(vehicle));
    poses.push(present.map(vehicle => ({ id: vehicle.id, x: vehicle.x, z: vehicle.z, heading: vehicle.heading })));
    const vehicles = present.map((vehicle, k) => {
      const bbox = projectBox(camera, boxes[k]);
      const inFrame = Boolean(bbox && !bbox.empty);
      const fraction = inFrame ? visibleFraction(camera, boxes[k], boxes.filter((_, o) => o !== k), statics, bbox) : 0;
      const [cx0, cy0, cx1, cy1] = inFrame ? bbox.clipped : [0, 0, 0, 0];
      return {
        id: vehicle.id, kind: vehicle.kind,
        bbox: inFrame ? [round(cx0), round(cy0), round(cx1 - cx0), round(cy1 - cy0)] : null,
        bbox_truncated: inFrame ? bbox.truncated : null,
        in_frame: inFrame,
        visible_fraction: round(fraction, 4),
        in_zone: centreInZone(vehicle, zone),
        footprint_overlaps_zone: overlapsZone(vehicle, zone),
        speed_mps: round(vehicle.speed, 4),
        world: { x: round(vehicle.x, 4), z: round(vehicle.z, 4), heading: round(vehicle.heading, 6) },
        ...(vehicle.kind === 'ambulance' ? { light_bar_on: lightBarOn(vehicle, time) } : {}),
      };
    });
    frames.push({ index, time_seconds: time, vehicles });
  }
  const labels = {
    schema_version: 1,
    origin: 'simulated-render',
    notice: 'Rendered from SUMO replay geometry. Not real camera footage. Labels are exact by construction.',
    scenario: scenarioId,
    scenario_description: scene.simulation?.description,
    replay_source_sha256: scene.replay.source_sha256,
    mp4_sha256: null,
    mp4_file: null,
    renderer: { name: 'athena-simulated-cctv', version: RENDERER_VERSION, code_sha256: codeSha256(), engine: `three.js r${THREE.REVISION}` },
    variant,
    variant_role: variant === 0 ? 'evaluation' : 'training',
    camera: { pose, intrinsics: intrinsics(pose, width, height),
      projection_matrix: camera.projectionMatrix.elements.map(value => round(value, 9)),
      view_matrix: camera.matrixWorldInverse.elements.map(value => round(value, 9)) },
    ...(scene.vehicles.some(v => v.kind === 'ambulance') ? { light_bar: { hz: LIGHT_BAR_HZ, duty: 0.5,
      phases: Object.fromEntries(scene.vehicles.filter(v => v.kind === 'ambulance').map(v => [v.id, lightBarPhase(v)])) } } : {}),
    look: { sun: sunFor(variant), vehicle_colours: Object.fromEntries(scene.vehicles.map(v => [v.id, '#' + vehicleColour(v, variant).toString(16).padStart(6, '0')])) },
    fps, width, height, frame_count: count, duration_seconds: count / fps,
    conventions: {
      image: 'normalized, top-left origin, x right, y down, 0-1',
      bbox: '[x, y, w, h] of the projected 3D box (footprint length x width, ground to roof height), near-plane clipped then clipped to frame; null when out of frame',
      visible_fraction: `share of ${VISIBILITY_GRID}x${VISIBILITY_GRID} rays over the projected box that hit it inside the frame before any other vehicle box or scenery proxy`,
      in_zone: 'vehicle centre inside the zone ground rectangle',
      footprint_overlaps_zone: 'twin rule: axis-aligned envelope of the rotated footprint overlaps the zone',
      stopped: `speed_mps < ${STOPPED_SPEED_MPS}`,
      time: 'frame index / fps; vehicle states use the twin viewer replay interpolation',
      events: 'derived from frame states; end_frame inclusive, end_seconds exclusive',
    },
    zone: zoneLabel(camera, zone),
    permitted_vehicle_ids: scene.simulation?.permitted_vehicle_ids || [],
    frames,
    events: deriveEvents(scene, frames, fps),
  };
  return { labels, poses, scene, pose, sun: sunFor(variant) };
}

export function labelsDigest(labels) {
  return createHash('sha256').update(JSON.stringify(labels)).digest('hex');
}
