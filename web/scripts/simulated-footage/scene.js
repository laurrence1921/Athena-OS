/*
 * Browser half of the simulated CCTV renderer. Bundled by render.mjs with esbuild.
 * Builds a fixed perspective scene from a SUMO replay layout and renders one frame per call.
 * Vehicle poses are computed in Node and passed in, so labels and pixels share one source.
 */
import * as THREE from '../twin-viewer/node_modules/three/build/three.module.js';
import {
  BACKGROUND_BUILDINGS, BOLLARDS, EXTENDED_MAIN_ROAD_HALF_LENGTH, POLE_HEIGHT, ROAD_SURFACE_Y, SIDEWALK,
  STREET_LIGHTS, TREES, hashString, hospitalExtras, lightBarOn, makeCamera, rng, sunDirection, vehicleColour,
} from './world.js';

let state = null;

function canvasTexture(width, height, paint, { repeat = null, srgb = true } = {}) {
  const source = document.createElement('canvas');
  source.width = width;
  source.height = height;
  paint(source.getContext('2d'), width, height);
  const texture = new THREE.CanvasTexture(source);
  if (srgb) texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 8;
  if (repeat) {
    texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
    texture.repeat.set(repeat[0], repeat[1]);
  }
  return texture;
}

function speckle(ctx, width, height, base, spread, count, seed, size = 2) {
  ctx.fillStyle = base;
  ctx.fillRect(0, 0, width, height);
  const random = rng(seed);
  for (let i = 0; i < count; i += 1) {
    const shade = Math.floor((random() * 2 - 1) * spread);
    ctx.fillStyle = `rgba(${shade > 0 ? 255 : 0},${shade > 0 ? 255 : 0},${shade > 0 ? 255 : 0},${Math.abs(shade) / 255})`;
    ctx.fillRect(random() * width, random() * height, size * (0.5 + random()), size * (0.5 + random()));
  }
}

function standard(color, options = {}) {
  return new THREE.MeshStandardMaterial({ color, roughness: 0.85, metalness: 0, ...options });
}

function addBox(parent, material, x, y, z, sx, sy, sz, { cast = true, receive = true } = {}) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(sx, sy, sz), material);
  mesh.position.set(x, y, z);
  mesh.castShadow = cast;
  mesh.receiveShadow = receive;
  parent.add(mesh);
  return mesh;
}

function flatPlane(parent, material, x, z, sx, sz, y, offset = 0) {
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(sx, sz), material);
  mesh.rotation.x = -Math.PI / 2;
  mesh.position.set(x, y, z);
  mesh.receiveShadow = true;
  if (offset) {
    material.polygonOffset = true;
    material.polygonOffsetFactor = -offset;
    material.polygonOffsetUnits = -offset * 4;
  }
  parent.add(mesh);
  return mesh;
}

/* Extrude a side profile (u = forward, v = up) across the vehicle width (local X). */
function profileGeometry(points, width) {
  const shape = new THREE.Shape(points.map(([u, v]) => new THREE.Vector2(u, v)));
  const geometry = new THREE.ExtrudeGeometry(shape, { depth: width, bevelEnabled: false });
  // x' = w - width/2, y' = v, z' = -u (forward is local -Z). A proper rotation, so normals stay outward.
  const matrix = new THREE.Matrix4().set(0, 0, 1, -width / 2, 0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 0, 1);
  geometry.applyMatrix4(matrix);
  geometry.computeVertexNormals();
  return geometry;
}

/* Point on segment A->B at height v, pushed outward (to the front/top side) by `offset` metres. */
function onEdge(a, b, v, offset) {
  const t = (v - a[1]) / (b[1] - a[1]);
  const u = a[0] + (b[0] - a[0]) * t;
  const du = b[0] - a[0], dv = b[1] - a[1];
  const length = Math.hypot(du, dv);
  let nu = dv / length, nv = -du / length;
  if (nu * (a[0] > 0 ? 1 : -1) < 0) { nu = -nu; nv = -nv; }
  return [u + nu * offset, v + nv * offset];
}

function buildVehicle(vehicle, colour, shared) {
  const group = new THREE.Group();
  const L = vehicle.length, W = vehicle.width, H = vehicle.height;
  const ambulance = vehicle.kind === 'ambulance';
  const van = vehicle.kind === 'van' || ambulance;
  const paint = new THREE.MeshStandardMaterial({ color: colour, roughness: 0.38, metalness: 0.15 });
  const add = (geometry, material) => {
    const mesh = new THREE.Mesh(geometry, material);
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    group.add(mesh);
    return mesh;
  };
  const half = L / 2;
  let body, glass;
  if (van) {
    const bottom = 0.36;
    const hoodFront = [half, 1.05], hoodBack = [half - 0.55, 1.22], roofFront = [half - 1.35, H];
    body = [[-half, bottom], [half, bottom], hoodFront, hoodBack, roofFront, [-half, H]];
    const lower = onEdge(hoodBack, roofFront, 1.32, 0.02), upper = onEdge(hoodBack, roofFront, H - 0.14, 0.02);
    glass = [lower, upper, [half - 2.05, H - 0.14], [half - 2.05, 1.32]];
    add(profileGeometry(body, W), paint);
    add(profileGeometry(glass, W + 0.03), shared.glass);
    // Rear doors seam and a dark bumper band.
    addBox(group, shared.trim, 0, 0.42, 0, W + 0.02, 0.14, L + 0.02);
    addBox(group, shared.trim, 0, 1.45, half + 0.006, 0.03, 1.8, 0.01, { cast: false });
  } else {
    const bottom = 0.3;
    const bumper = [half, 0.74], cowl = [half - 0.95, 0.9], roofFront = [half - 1.75, H];
    const roofBack = [-half + 1.05, H], deck = [-half + 0.32, 0.98];
    body = [[-half, bottom], [half, bottom], bumper, cowl, roofFront, roofBack, deck, [-half, 0.9]];
    glass = [onEdge(cowl, roofFront, 0.94, 0.02), onEdge(cowl, roofFront, H - 0.07, 0.02),
      onEdge(roofBack, deck, H - 0.07, 0.02), onEdge(roofBack, deck, 1.0, 0.02)];
    add(profileGeometry(body, W), paint);
    add(profileGeometry(glass, W + 0.02), shared.glass);
    addBox(group, shared.trim, 0, 0.36, 0, W + 0.02, 0.12, L + 0.02);
  }
  const radius = van ? 0.38 : 0.33;
  const axle = van ? L / 2 - 0.85 : L / 2 - 0.82;
  for (const side of [-1, 1]) {
    for (const end of [-1, 1]) {
      const tyre = new THREE.Mesh(shared.tyreGeometry(radius), shared.tyre);
      tyre.rotation.z = Math.PI / 2;
      tyre.position.set(side * (W / 2 - 0.13), radius, end * axle);
      tyre.castShadow = true;
      group.add(tyre);
      const hub = new THREE.Mesh(shared.hubGeometry(radius), shared.hub);
      hub.rotation.z = Math.PI / 2;
      hub.position.set(side * (W / 2 - 0.005), radius, end * axle);
      group.add(hub);
    }
    // Headlights at the front (-Z), tail lights at the back (+Z).
    addBox(group, shared.headlight, side * (W / 2 - 0.32), van ? 0.85 : 0.64, -half - 0.005, 0.38, 0.13, 0.02, { cast: false });
    addBox(group, shared.taillight, side * (W / 2 - 0.2), van ? 1.0 : 0.78, half + 0.005, 0.24, van ? 0.3 : 0.14, 0.02, { cast: false });
  }
  addBox(group, shared.plate, 0, 0.5, -half - 0.008, 0.52, 0.12, 0.01, { cast: false });
  addBox(group, shared.plate, 0, 0.55, half + 0.008, 0.52, 0.12, 0.01, { cast: false });
  if (ambulance) {
    // Procedural ambulance: chequered side band, red stripe, and a two-lamp blue light bar on the roof.
    const yellow = new THREE.MeshStandardMaterial({ color: 0xe9d72a, roughness: 0.5 });
    const green = new THREE.MeshStandardMaterial({ color: 0x2f8f4e, roughness: 0.5 });
    const red = new THREE.MeshStandardMaterial({ color: 0xc8202a, roughness: 0.5 });
    const cells = 8, cell = (L - 0.4) / cells;
    for (const side of [-1, 1]) {
      for (let i = 0; i < cells; i += 1) {
        for (let row = 0; row < 2; row += 1) {
          const material = (i + row) % 2 === 0 ? yellow : green;
          addBox(group, material, side * (W / 2 + 0.012), 0.75 + row * 0.32, -half + 0.2 + cell * (i + 0.5), 0.01, 0.32, cell, { cast: false });
        }
      }
      addBox(group, red, side * (W / 2 + 0.012), 1.55, 0, 0.01, 0.12, L - 0.6, { cast: false });
    }
    for (let i = 0; i < 2; i += 1) addBox(group, i ? yellow : green, 0, 0.75 + i * 0.32, half + 0.012, W - 0.3, 0.32, 0.01, { cast: false });
    addBox(group, shared.trim, 0, H + 0.05, -half + 1.0, W - 0.4, 0.1, 0.35);
    const lamps = [];
    for (const side of [-1, 1]) {
      const material = new THREE.MeshStandardMaterial({ color: 0x1a2340, emissive: 0x000000, roughness: 0.3 });
      addBox(group, material, side * (W / 4), H + 0.17, -half + 1.0, W / 2 - 0.3, 0.16, 0.3, { cast: false });
      lamps.push(material);
    }
    group.userData.lamps = lamps;
  }
  group.visible = false;
  return group;
}

export function init(config) {
  const { layout, vehicles, pose, width, height, variant, sun } = config;
  const canvas = document.getElementById('gl');
  canvas.width = width;
  canvas.height = height;
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true, alpha: false });
  renderer.setPixelRatio(1);
  renderer.setSize(width, height, false);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.0;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFShadowMap;

  const scene = new THREE.Scene();
  const random = rng(hashString(`scene|${variant}`));
  scene.background = canvasTexture(16, 256, (ctx, w, h) => {
    const gradient = ctx.createLinearGradient(0, 0, 0, h);
    gradient.addColorStop(0, '#7f9fc2');
    gradient.addColorStop(0.55, '#b9cadb');
    gradient.addColorStop(1, '#d9dfe4');
    ctx.fillStyle = gradient;
    ctx.fillRect(0, 0, w, h);
  });
  scene.fog = new THREE.Fog(0xc9d3dc, 90, 420);

  scene.add(new THREE.HemisphereLight(0xcfdcec, 0x5d5a50, 1.15));
  const sunLight = new THREE.DirectionalLight(0xfff4e2, sun.intensity);
  const direction = sunDirection(sun);
  sunLight.position.set(direction.x * 120, direction.y * 120, direction.z * 120);
  sunLight.target.position.set(0, 0, -6);
  sunLight.castShadow = true;
  sunLight.shadow.mapSize.set(2048, 2048);
  Object.assign(sunLight.shadow.camera, { left: -60, right: 60, top: 60, bottom: -60, near: 1, far: 320 });
  sunLight.shadow.bias = -0.0004;
  sunLight.shadow.normalBias = 0.03;
  scene.add(sunLight, sunLight.target);

  // Ground: grass verges and paved forecourt.
  const grass = standard(0xffffff, { map: canvasTexture(256, 256, (ctx, w, h) => speckle(ctx, w, h, '#5f7046', 40, 5000, 11), { repeat: [80, 80] }) });
  flatPlane(scene, grass, 0, 0, 800, 800, 0);
  const paving = standard(0xffffff, { map: canvasTexture(256, 256, (ctx, w, h) => {
    speckle(ctx, w, h, '#a39f97', 22, 3000, 12);
    ctx.strokeStyle = 'rgba(60,55,50,0.35)';
    ctx.lineWidth = 2;
    for (let i = 0; i <= w; i += 64) { ctx.beginPath(); ctx.moveTo(i, 0); ctx.lineTo(i, h); ctx.stroke(); ctx.beginPath(); ctx.moveTo(0, i); ctx.lineTo(w, i); ctx.stroke(); }
  }, { repeat: [14, 6] }) });
  flatPlane(scene, paving, -19, -12.6, 30, 30, 0.004, 1);

  // Roads: asphalt with the layout's dimensions; the main road extends past the layout bounds.
  const asphaltTexture = (repeatX, repeatY) => canvasTexture(512, 512, (ctx, w, h) => speckle(ctx, w, h, '#3d3f42', 26, 16000, 21, 2), { repeat: [repeatX, repeatY] });
  const roads = layout.roads || [];
  const main = roads.find(road => road.width >= road.depth) || { x: 0, z: 0, width: 80, depth: 6.4 };
  const access = roads.find(road => road.depth > road.width) || { x: 0, z: -17.5, width: 6.4, depth: 35 };
  const mainLength = EXTENDED_MAIN_ROAD_HALF_LENGTH * 2;
  flatPlane(scene, standard(0xffffff, { map: asphaltTexture(mainLength / 8, main.depth / 8), roughness: 0.95 }), main.x, main.z, mainLength, main.depth, ROAD_SURFACE_Y, 2);
  const accessTop = main.z - main.depth / 2, accessBottom = access.z - access.depth / 2;
  flatPlane(scene, standard(0xffffff, { map: asphaltTexture(access.width / 8, (accessTop - accessBottom) / 8), roughness: 0.95 }), access.x, (accessTop + accessBottom) / 2, access.width, accessTop - accessBottom, ROAD_SURFACE_Y, 2);

  // Sidewalks with kerbs, leaving the junction mouth open.
  const sidewalk = standard(0xffffff, { map: canvasTexture(128, 128, (ctx, w, h) => {
    speckle(ctx, w, h, '#9c9a95', 18, 1500, 31);
    ctx.strokeStyle = 'rgba(50,50,50,0.4)'; ctx.lineWidth = 2; ctx.strokeRect(1, 1, w - 2, h - 2);
  }, { repeat: [1, 1] }) });
  const kerb = standard(0xbdbab3);
  const sw = SIDEWALK.width, sh = SIDEWALK.height;
  const addSidewalk = (x0, x1, z0, z1) => {
    const mesh = addBox(scene, sidewalk.clone(), (x0 + x1) / 2, sh / 2, (z0 + z1) / 2, x1 - x0, sh, z1 - z0, { cast: false });
    mesh.material.map = mesh.material.map.clone();
    mesh.material.map.repeat.set((x1 - x0) / 3, (z1 - z0) / 3);
    mesh.material.map.needsUpdate = true;
  };
  const mz0 = main.z - main.depth / 2, mz1 = main.z + main.depth / 2;
  const ax0 = access.x - access.width / 2, ax1 = access.x + access.width / 2;
  const far = EXTENDED_MAIN_ROAD_HALF_LENGTH;
  addSidewalk(-far, far, mz1, mz1 + sw);
  addSidewalk(-far, ax0 - 1.5, mz0 - sw, mz0);
  addSidewalk(ax1 + 1.5, far, mz0 - sw, mz0);
  addSidewalk(ax0 - sw, ax0, accessBottom, mz0 - sw);
  addSidewalk(ax1, ax1 + sw, accessBottom, mz0 - sw);
  // Kerb lips along the carriageway edges.
  addBox(scene, kerb, 0, sh / 2 + 0.01, mz1 + 0.08, far * 2, sh + 0.02, 0.16, { cast: false });
  addBox(scene, kerb, (-far + ax0 - 1.5) / 2, sh / 2 + 0.01, mz0 - 0.08, far + ax0 - 1.5, sh + 0.02, 0.16, { cast: false });
  addBox(scene, kerb, (far + ax1 + 1.5) / 2, sh / 2 + 0.01, mz0 - 0.08, far - ax1 - 1.5, sh + 0.02, 0.16, { cast: false });
  addBox(scene, kerb, ax0 - 0.08, sh / 2 + 0.01, (accessBottom + mz0 - sw) / 2, 0.16, sh + 0.02, mz0 - sw - accessBottom, { cast: false });
  addBox(scene, kerb, ax1 + 0.08, sh / 2 + 0.01, (accessBottom + mz0 - sw) / 2, 0.16, sh + 0.02, mz0 - sw - accessBottom, { cast: false });

  // Lane markings.
  const white = new THREE.MeshStandardMaterial({ color: 0xe8e6df, roughness: 0.7, polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -16 });
  const markings = new THREE.Group();
  scene.add(markings);
  const stripe = (x, z, sx, sz) => {
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(sx, sz), white);
    mesh.rotation.x = -Math.PI / 2;
    mesh.position.set(x, ROAD_SURFACE_Y + 0.004, z);
    mesh.receiveShadow = true;
    markings.add(mesh);
  };
  for (let x = -far; x < far; x += 6) {
    if (Math.abs(x + 1.5 - access.x) > ax1 - access.x + 1) stripe(x + 1.5, main.z, 3, 0.14);
  }
  for (const edge of [mz0 + 0.3, mz1 - 0.3]) {
    for (const [x0, x1] of edge < main.z ? [[-far, ax0 - 0.5], [ax1 + 0.5, far]] : [[-far, far]]) stripe((x0 + x1) / 2, edge, x1 - x0, 0.12);
  }
  for (let z = accessBottom + 1; z < mz0 - 2; z += 4.5) stripe(access.x, z + 1, 0.12, 2);
  // Give-way line at the junction mouth.
  for (let x = ax0 + 0.3; x < access.x - 0.2; x += 0.9) stripe(x + 0.25, mz0 - 0.4, 0.5, 0.25);

  // Painted keep-clear box for each protected zone.
  for (const zone of layout.zones || []) {
    const pxPerM = 64;
    const texture = canvasTexture(Math.round(zone.width * pxPerM), Math.round(zone.depth * pxPerM), (ctx, w, h) => {
      ctx.clearRect(0, 0, w, h);
      ctx.strokeStyle = '#e8b81e';
      ctx.fillStyle = '#e8b81e';
      const border = 0.2 * pxPerM;
      ctx.lineWidth = border;
      ctx.strokeRect(border / 2 + 2, border / 2 + 2, w - border - 4, h - border - 4);
      ctx.save();
      ctx.beginPath();
      ctx.rect(border, border, w - 2 * border, h - 2 * border);
      ctx.clip();
      ctx.lineWidth = 0.15 * pxPerM;
      for (let o = -h; o < w + h; o += 1.1 * pxPerM) {
        ctx.beginPath(); ctx.moveTo(o, 0); ctx.lineTo(o + h, h); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(o + h, 0); ctx.lineTo(o, h); ctx.stroke();
      }
      ctx.restore();
      // "KEEP CLEAR" reads for traffic arriving from the main road (looking south, -Z).
      ctx.save();
      ctx.translate(w / 2, h * 0.82);
      ctx.fillStyle = '#3d3f42';
      ctx.fillRect(-w * 0.42, -0.75 * pxPerM, w * 0.84, 1.5 * pxPerM);
      ctx.fillStyle = '#ece6cf';
      ctx.font = `bold ${Math.round(0.85 * pxPerM)}px sans-serif`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('KEEP CLEAR', 0, 0, w * 0.8);
      ctx.restore();
    });
    const material = new THREE.MeshStandardMaterial({ map: texture, transparent: true, roughness: 0.7, depthWrite: false,
      polygonOffset: true, polygonOffsetFactor: -6, polygonOffsetUnits: -24 });
    const plane = flatPlane(scene, material, zone.x, zone.z, zone.width, zone.depth, ROAD_SURFACE_Y + 0.006);
    plane.renderOrder = 2;
  }

  // Hospital and its entrance canopy.
  for (const building of layout.buildings || []) {
    const facade = (floors, bays, base, seed) => canvasTexture(512, 256, (ctx, w, h) => {
      speckle(ctx, w, h, base, 14, 1200, seed);
      const rowH = h / floors;
      for (let row = 0; row < floors; row += 1) {
        ctx.fillStyle = 'rgba(80,80,80,0.25)';
        ctx.fillRect(0, row * rowH, w, 4);
        for (let column = 0; column < bays; column += 1) {
          const cw = w / bays;
          ctx.fillStyle = (row * 7 + column * 3) % 5 === 0 ? '#5f7487' : '#344250';
          ctx.fillRect(column * cw + cw * 0.15, row * rowH + rowH * 0.25, cw * 0.7, rowH * 0.5);
        }
      }
    });
    const walls = standard(0xffffff, { map: facade(2, 8, '#d8d2c6', 41) });
    const roof = standard(0x7b7d80);
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(building.width, building.height, building.depth), [walls, walls, roof, roof, walls, walls]);
    mesh.position.set(building.x, building.height / 2, building.z);
    mesh.castShadow = mesh.receiveShadow = true;
    scene.add(mesh);
    addBox(scene, standard(0x9a9c9f), building.x, building.height + 0.15, building.z, building.width + 0.3, 0.3, building.depth + 0.3);
    const { canopy } = hospitalExtras(building);
    addBox(scene, standard(0xf0f0ee), canopy.x, canopy.y, canopy.z, canopy.width, canopy.height, canopy.depth);
    for (const dz of [-1, 1]) addBox(scene, standard(0x8c8f93), canopy.x + canopy.width / 2 - 0.2, canopy.y / 2, canopy.z + dz * (canopy.depth / 2 - 0.2), 0.15, canopy.y, 0.15);
    // Red-cross sign on the east wall.
    const sign = canvasTexture(128, 128, (ctx, w, h) => {
      ctx.fillStyle = '#f4f4f2'; ctx.fillRect(0, 0, w, h);
      ctx.fillStyle = '#c4161c'; ctx.fillRect(w * 0.38, h * 0.15, w * 0.24, h * 0.7); ctx.fillRect(w * 0.15, h * 0.38, w * 0.7, h * 0.24);
    });
    const signMesh = new THREE.Mesh(new THREE.PlaneGeometry(1.6, 1.6), new THREE.MeshStandardMaterial({ map: sign, roughness: 0.6 }));
    signMesh.position.set(building.x + building.width / 2 + 0.02, 5.4, canopy.z);
    signMesh.rotation.y = Math.PI / 2;
    scene.add(signMesh);
  }

  // Background blocks.
  BACKGROUND_BUILDINGS.forEach((item, index) => {
    const tones = ['#b7ada0', '#9fa4a8', '#c5bba9', '#a6998a', '#8f969c'];
    const walls = standard(0xffffff, { map: canvasTexture(256, 256, (ctx, w, h) => {
      const floors = Math.max(2, Math.round(item.height / 3));
      speckle(ctx, w, h, tones[index % tones.length], 10, 600, 50 + index);
      for (let row = 0; row < floors; row += 1) for (let column = 0; column < 6; column += 1) {
        ctx.fillStyle = (row + column + index) % 4 === 0 ? '#6e8092' : '#3c4752';
        ctx.fillRect(column * w / 6 + 6, row * h / floors + h / floors * 0.25, w / 6 - 12, h / floors * 0.5);
      }
    }) });
    const roof = standard(0x6f7174);
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(item.width, item.height, item.depth), [walls, walls, roof, roof, walls, walls]);
    mesh.position.set(item.x, item.height / 2, item.z);
    mesh.castShadow = mesh.receiveShadow = true;
    scene.add(mesh);
  });

  // Trees, street lights, bollards and camera masts as clutter.
  const bark = standard(0x4a3a2c);
  const leaves = [standard(0x3f5a2e, { flatShading: true }), standard(0x4c6a33, { flatShading: true }), standard(0x35502a, { flatShading: true })];
  TREES.forEach((tree, index) => {
    const trunk = new THREE.Mesh(new THREE.CylinderGeometry(0.12, 0.17, tree.trunk + 0.6, 8), bark);
    trunk.position.set(tree.x, (tree.trunk + 0.6) / 2, tree.z);
    trunk.castShadow = true;
    scene.add(trunk);
    const crown = new THREE.Mesh(new THREE.IcosahedronGeometry(tree.crown, 1), leaves[index % leaves.length]);
    crown.position.set(tree.x, tree.trunk + tree.crown * 0.8, tree.z);
    crown.scale.set(1, 0.95, 1);
    crown.castShadow = crown.receiveShadow = true;
    scene.add(crown);
  });
  const metal = standard(0x5d6166, { roughness: 0.5, metalness: 0.4 });
  for (const light of STREET_LIGHTS) {
    const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.07, 0.1, POLE_HEIGHT, 8), metal);
    pole.position.set(light.x, POLE_HEIGHT / 2, light.z);
    pole.castShadow = true;
    scene.add(pole);
    if (light.arm) {
      addBox(scene, metal, light.x, POLE_HEIGHT - 0.1, light.z + light.arm * 0.9, 0.08, 0.08, 1.8);
      addBox(scene, standard(0xdedbd0), light.x, POLE_HEIGHT - 0.2, light.z + light.arm * 1.7, 0.3, 0.12, 0.6);
    }
  }
  for (const bollard of BOLLARDS) {
    const mesh = new THREE.Mesh(new THREE.CylinderGeometry(0.1, 0.1, 0.9, 8), standard(0x2f3235));
    mesh.position.set(bollard.x, 0.45, bollard.z);
    mesh.castShadow = true;
    scene.add(mesh);
  }
  for (const mast of layout.cameras || []) {
    const top = (mast.height ?? 7) - 0.6;
    const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.1, 0.14, top, 8), metal);
    pole.position.set(mast.x, top / 2, mast.z);
    pole.castShadow = true;
    scene.add(pole);
  }

  // Vehicles, hidden until a frame places them.
  const shared = {
    glass: new THREE.MeshStandardMaterial({ color: 0x141a20, roughness: 0.12, metalness: 0.5 }),
    trim: standard(0x202224, { roughness: 0.7 }),
    tyre: standard(0x161616, { roughness: 0.95 }),
    hub: standard(0x9ea2a6, { roughness: 0.4, metalness: 0.5 }),
    headlight: new THREE.MeshStandardMaterial({ color: 0xf4f1e6, emissive: 0x8c8a80, roughness: 0.2 }),
    taillight: new THREE.MeshStandardMaterial({ color: 0x9e1010, emissive: 0x400404, roughness: 0.3 }),
    plate: standard(0xe6e4d8, { roughness: 0.5 }),
    tyreGeometry: radius => new THREE.CylinderGeometry(radius, radius, 0.24, 18),
    hubGeometry: radius => new THREE.CylinderGeometry(radius * 0.55, radius * 0.55, 0.02, 14),
  };
  const vehicleObjects = new Map();
  for (const vehicle of vehicles) {
    const object = buildVehicle(vehicle, vehicleColour(vehicle, variant), shared);
    scene.add(object);
    vehicleObjects.set(vehicle.id, object);
  }

  const camera = makeCamera(THREE, pose, width, height);
  const output = document.createElement('canvas');
  output.width = width;
  output.height = height;
  state = { renderer, scene, camera, vehicleObjects, output, width, height, cameraLabel: pose.camera_id, random };
  return { ok: true, projection: camera.projectionMatrix.elements.slice(), view: camera.matrixWorldInverse.elements.slice() };
}

/* Render one frame. `vehicles` are poses for vehicles present at this time. Returns a PNG data URL. */
export function render({ index, time, vehicles, grain = 1.2 }) {
  const { renderer, scene, camera, vehicleObjects, output, width, height } = state;
  for (const object of vehicleObjects.values()) object.visible = false;
  for (const vehicle of vehicles) {
    const object = vehicleObjects.get(vehicle.id);
    if (!object) continue;
    object.visible = true;
    object.position.set(vehicle.x, 0, vehicle.z);
    if (object.userData.lamps) {
      const on = lightBarOn(vehicle, time);
      for (const lamp of object.userData.lamps) {
        lamp.color.setHex(on ? 0x8fb4ff : 0x1a2340);
        lamp.emissive.setHex(on ? 0x2f6bff : 0x000000);
        lamp.emissiveIntensity = on ? 2.4 : 0;
      }
    }
    object.rotation.set(0, vehicle.heading, 0);
  }
  renderer.render(scene, camera);
  const ctx = output.getContext('2d', { willReadFrequently: true });
  ctx.drawImage(renderer.domElement, 0, 0);
  if (grain > 0) {
    // Mild deterministic sensor grain, seeded by frame index.
    const image = ctx.getImageData(0, 0, width, height);
    const data = image.data;
    const random = rng(hashString(`grain|${index}`));
    for (let i = 0; i < data.length; i += 4) {
      const n = (random() + random() - 1) * grain * 2;
      data[i] += n; data[i + 1] += n; data[i + 2] += n;
    }
    ctx.putImageData(image, 0, 0);
  }
  // Honesty tag, top-left over the sky / background buildings.
  const seconds = time.toFixed(1).padStart(4, '0');
  const fontSize = Math.max(11, Math.round(height / 48));
  ctx.font = `600 ${fontSize}px monospace`;
  ctx.textBaseline = 'top';
  const text = `SIMULATED  ${state.cameraLabel}  t=${seconds}s`;
  const textWidth = ctx.measureText(text).width;
  ctx.fillStyle = 'rgba(0,0,0,0.45)';
  ctx.fillRect(8, 8, textWidth + 12, fontSize + 8);
  ctx.fillStyle = 'rgba(255,255,255,0.9)';
  ctx.fillText(text, 14, 12);
  return output.toDataURL('image/png');
}

window.footage = { init, render };
