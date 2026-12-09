/*
 * Shared, DOM-free description of the simulated CCTV world.
 * Used by the browser scene (scene.js) and by the Node label computation (labels.mjs),
 * so the rendered geometry, the camera and the ground-truth labels come from one source.
 * Coordinates follow the SUMO replay exports: metres, X east-west, Z north-south, Y up.
 * Vehicle `heading` follows junction-renderer.js: rotation about +Y, zero points along -Z.
 */

export const RENDERER_VERSION = '1.0.0';
export const CREATION_TIME = '2026-12-08T09:00:00Z';
export const STOPPED_SPEED_MPS = 0.3;

/* Fixed aim points per camera (ground level). The mast positions come from the replay layout. */
const CAMERA_AIM = {
  'camera-west': { x: -2, y: 0, z: -6.5 },
  'camera-east': { x: 0, y: 0, z: -7 },
};
const BASE_FOV_DEG = 60;

/* Deterministic hash + PRNG (mulberry32). */
export function hashString(text) {
  let h = 2166136261 >>> 0;
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return h >>> 0;
}

export function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const CAR_PALETTE = [0xe9e9e6, 0xb7bbbf, 0x6c7075, 0x1d1e21, 0x223a5e, 0x8f1d1d, 0x2f5fa6, 0xc9bfa6, 0x2f4b3b, 0x5a1f2e];
const VAN_PALETTE = [0xf1f1ee, 0xe4e4e0, 0xb9bdc1, 0x2b4f86, 0xd9d2c3];

/* Ambulance light bar: flashes LIGHT_BAR_HZ times per second; each vehicle has its own phase (0-1). */
export const LIGHT_BAR_HZ = 2;
export function lightBarPhase(vehicle) {
  return (hashString(`${vehicle.id}|light-bar`) % 1000) / 1000;
}
export function lightBarOn(vehicle, time) {
  const cycle = time * LIGHT_BAR_HZ + lightBarPhase(vehicle);
  return cycle - Math.floor(cycle) < 0.5;
}

export function vehicleColour(vehicle, variant) {
  if (vehicle.kind === 'ambulance') return 0xf4f4ef;
  const palette = vehicle.kind === 'van' ? VAN_PALETTE : CAR_PALETTE;
  // Variant 0 is the canonical evaluation look: vans white, cars from a stable per-id hash.
  if (variant === 0 && vehicle.kind === 'van') return palette[0];
  const random = rng(hashString(`${vehicle.id}|colour|${variant}`));
  return palette[Math.floor(random() * palette.length)];
}

export function sunFor(variant) {
  if (variant === 0) return { azimuth_deg: 215, elevation_deg: 48, intensity: 2.6 };
  const random = rng(hashString(`sun|${variant}`));
  return {
    azimuth_deg: Math.round(random() * 360 * 10) / 10,
    elevation_deg: Math.round((28 + random() * 40) * 10) / 10,
    intensity: Math.round((2.1 + random() * 1.1) * 100) / 100,
  };
}

export function sunDirection(sun) {
  const az = (sun.azimuth_deg * Math.PI) / 180, el = (sun.elevation_deg * Math.PI) / 180;
  return { x: Math.cos(el) * Math.sin(az), y: Math.sin(el), z: Math.cos(el) * Math.cos(az) };
}

/* Camera pose for a layout camera, with a small seeded jitter for variants > 0. */
export function cameraPose(layout, cameraId, variant) {
  const mount = (layout.cameras || []).find(item => item.id === cameraId);
  if (!mount) throw new Error(`Unknown camera ${cameraId}.`);
  const aim = CAMERA_AIM[cameraId] || { x: 0, y: 0, z: -6 };
  const position = { x: mount.x, y: mount.height ?? 7, z: mount.z };
  const target = { ...aim };
  let fov = BASE_FOV_DEG, roll = 0;
  if (variant !== 0) {
    const random = rng(hashString(`${cameraId}|pose|${variant}`));
    const jitter = span => (random() * 2 - 1) * span;
    position.x += jitter(0.4); position.y += jitter(0.25); position.z += jitter(0.4);
    target.x += jitter(0.8); target.z += jitter(0.8);
    fov += jitter(2);
    roll = jitter(0.8);
  }
  const round = value => Math.round(value * 1e4) / 1e4;
  for (const point of [position, target]) for (const key of ['x', 'y', 'z']) point[key] = round(point[key]);
  return { camera_id: cameraId, position, target, up: { x: 0, y: 1, z: 0 }, roll_deg: round(roll),
    fov_vertical_deg: round(fov), near: 0.1, far: 600 };
}

/* Builds the three.js camera from a pose. Same code in the browser and in Node. */
export function makeCamera(THREE, pose, width, height) {
  const camera = new THREE.PerspectiveCamera(pose.fov_vertical_deg, width / height, pose.near, pose.far);
  camera.position.set(pose.position.x, pose.position.y, pose.position.z);
  camera.up.set(pose.up.x, pose.up.y, pose.up.z);
  camera.lookAt(pose.target.x, pose.target.y, pose.target.z);
  if (pose.roll_deg) camera.rotateZ((pose.roll_deg * Math.PI) / 180);
  camera.updateMatrixWorld(true);
  camera.updateProjectionMatrix();
  return camera;
}

export function intrinsics(pose, width, height) {
  const fy = (height / 2) / Math.tan((pose.fov_vertical_deg * Math.PI) / 360);
  return { model: 'pinhole', fx: fy, fy, cx: width / 2, cy: height / 2, skew: 0, distortion: null,
    fov_vertical_deg: pose.fov_vertical_deg,
    fov_horizontal_deg: (2 * Math.atan((width / 2) / fy) * 180) / Math.PI };
}

/* Static scenery. Every item that can occlude a vehicle has a proxy used for visibility labels. */
export const ROAD_SURFACE_Y = 0.01;
export const SIDEWALK = { width: 3, height: 0.15 };
export const EXTENDED_MAIN_ROAD_HALF_LENGTH = 160;

export const TREES = [
  { x: 12, z: -14, trunk: 2.4, crown: 2.1 },
  { x: 9.5, z: -21, trunk: 2.6, crown: 2.4 },
  { x: 9.5, z: -33, trunk: 2.2, crown: 2.0 },
  { x: -20, z: 8, trunk: 2.6, crown: 2.3 },
  { x: -4, z: 8.5, trunk: 2.3, crown: 2.0 },
  { x: 14, z: 8, trunk: 2.7, crown: 2.5 },
  { x: 32, z: 8.5, trunk: 2.4, crown: 2.2 },
  { x: -31, z: -17, trunk: 2.2, crown: 1.8 },
  { x: 24, z: -8, trunk: 2.5, crown: 2.3 },
  { x: 46, z: 8, trunk: 2.5, crown: 2.3 },
  { x: -46, z: -7, trunk: 2.5, crown: 2.3 },
];

export const STREET_LIGHTS = [
  { x: -24, z: -4.9, arm: 1 }, { x: 12, z: -4.9, arm: 1 }, { x: 34, z: -4.9, arm: 1 },
  { x: -8, z: 4.9, arm: -1 }, { x: 22, z: 4.9, arm: -1 }, { x: -38, z: 4.9, arm: -1 },
  { x: 5, z: -26, arm: 0 },
];
export const POLE_HEIGHT = 6.2;

export const BOLLARDS = [
  { x: -9, z: -16.5 }, { x: -11, z: -16.5 }, { x: -13, z: -16.5 }, { x: -15, z: -16.5 },
];

/* Background blocks frame the horizon. Kept away from both camera masts and sight lines. */
export const BACKGROUND_BUILDINGS = [
  { x: -30, z: 19, width: 16, depth: 8, height: 12 },
  { x: -10, z: 20, width: 14, depth: 9, height: 9 },
  { x: 9, z: 19, width: 15, depth: 8, height: 15 },
  { x: 47, z: 21, width: 18, depth: 10, height: 11 },
  { x: 62, z: -12, width: 12, depth: 20, height: 14 },
  { x: 70, z: 12, width: 14, depth: 10, height: 20 },
  { x: 30, z: -32, width: 18, depth: 14, height: 10 },
  { x: -58, z: 16, width: 14, depth: 10, height: 13 },
  { x: -64, z: -22, width: 14, depth: 18, height: 10 },
  { x: -40, z: -46, width: 22, depth: 10, height: 12 },
  { x: 8, z: -52, width: 20, depth: 10, height: 9 },
  { x: 110, z: 0 - 20, width: 20, depth: 14, height: 18 },
  { x: 120, z: 22, width: 22, depth: 12, height: 24 },
];

export function hospitalExtras(building) {
  // Entrance canopy on the hospital's east side, facing the access road.
  return {
    canopy: { x: building.x + building.width / 2 + 1.4, y: 3.1, z: building.z + 1.5, width: 2.8, depth: 4.5, height: 0.25 },
  };
}

/* Axis-aligned or y-rotated boxes and spheres that occlude rays, for visible_fraction. */
export function occluderProxies(layout) {
  const proxies = [];
  for (const building of layout.buildings || []) {
    proxies.push({ type: 'box', id: building.id, cx: building.x, cy: building.height / 2, cz: building.z,
      hx: building.width / 2, hy: building.height / 2, hz: building.depth / 2, heading: 0 });
    const { canopy } = hospitalExtras(building);
    proxies.push({ type: 'box', id: `${building.id}-canopy`, cx: canopy.x, cy: canopy.y, cz: canopy.z,
      hx: canopy.width / 2, hy: canopy.height / 2, hz: canopy.depth / 2, heading: 0 });
  }
  for (const item of BACKGROUND_BUILDINGS) {
    proxies.push({ type: 'box', id: 'background', cx: item.x, cy: item.height / 2, cz: item.z,
      hx: item.width / 2, hy: item.height / 2, hz: item.depth / 2, heading: 0 });
  }
  for (const tree of TREES) {
    proxies.push({ type: 'box', id: 'tree-trunk', cx: tree.x, cy: tree.trunk / 2, cz: tree.z, hx: 0.16, hy: tree.trunk / 2, hz: 0.16, heading: 0 });
    proxies.push({ type: 'sphere', id: 'tree-crown', cx: tree.x, cy: tree.trunk + tree.crown * 0.8, cz: tree.z, r: tree.crown * 0.92 });
  }
  for (const light of STREET_LIGHTS) {
    proxies.push({ type: 'box', id: 'pole', cx: light.x, cy: POLE_HEIGHT / 2, cz: light.z, hx: 0.09, hy: POLE_HEIGHT / 2, hz: 0.09, heading: 0 });
  }
  for (const mast of layout.cameras || []) {
    const top = (mast.height ?? 7) - 0.6;
    proxies.push({ type: 'box', id: 'camera-mast', cx: mast.x, cy: top / 2, cz: mast.z, hx: 0.14, hy: top / 2, hz: 0.14, heading: 0 });
  }
  for (const bollard of BOLLARDS) {
    proxies.push({ type: 'box', id: 'bollard', cx: bollard.x, cy: 0.45, cz: bollard.z, hx: 0.1, hy: 0.45, hz: 0.1, heading: 0 });
  }
  return proxies;
}

/* The labelled 3D box of a vehicle: footprint length x width, from the ground to its height. */
export function vehicleBox(vehicle) {
  return { type: 'box', id: vehicle.id, cx: vehicle.x, cy: vehicle.height / 2, cz: vehicle.z,
    hx: vehicle.width / 2, hy: vehicle.height / 2, hz: vehicle.length / 2, heading: vehicle.heading };
}

export function boxCorners(box) {
  const c = Math.cos(box.heading), s = Math.sin(box.heading);
  const corners = [];
  for (const lx of [-box.hx, box.hx]) for (const ly of [-box.hy, box.hy]) for (const lz of [-box.hz, box.hz]) {
    // Rotation about +Y by heading (three.js convention).
    corners.push({ x: box.cx + lx * c + lz * s, y: box.cy + ly, z: box.cz - lx * s + lz * c });
  }
  return corners;
}
