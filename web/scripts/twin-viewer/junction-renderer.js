/* Prepared junction geometry. Input positions are illustrative, not camera telemetry. */
import * as THREE from 'three';

const ISO_DIRECTION = new THREE.Vector3(1, 1, 1).normalize();
const TOKEN_ROLES = {
  background: '--c-surface',
  ground: '--c-surface-2',
  road: '--c-surface-3',
  edge: '--c-line-strong',
  marking: '--c-text-3',
  building: '--c-surface',
  roof: '--c-line-strong',
  glass: '--c-accent',
  vehicle: '--c-text-2',
  van: '--c-accent',
  warning: '--c-warn',
  selection: '--c-accent',
};

function finite(value, fallback = 0) {
  return Number.isFinite(Number(value)) ? Number(value) : fallback;
}

function positive(value, fallback) {
  const number = finite(value, fallback);
  return number > 0 ? number : fallback;
}

/**
 * Render one immutable example-road-plane snapshot. No timers or model inference.
 * `heading` is in radians; zero points along negative Z, with Y as the up axis.
 */
export function createJunctionRenderer({ canvas, data, onSelect = () => {}, onStatus = () => {} }) {
  if (!canvas || !data?.layout) throw new Error('A canvas and junction layout are required.');
  const layout = data.layout;
  const bounds = layout.bounds || {};
  const minX = finite(bounds.min_x, -40), maxX = finite(bounds.max_x, 40);
  const minZ = finite(bounds.min_z, -30), maxZ = finite(bounds.max_z, 30);
  const sceneWidth = Math.max(12, maxX - minX);
  const sceneDepth = Math.max(12, maxZ - minZ);
  const center = new THREE.Vector3((minX + maxX) / 2, 0, (minZ + maxZ) / 2);
  const initialTarget = new THREE.Vector3(finite(data.view?.target?.x, center.x), 0, finite(data.view?.target?.z, center.z));
  const target = initialTarget.clone();
  const materials = new Set();
  const textures = new Set();
  const themedMaterials = [];
  const labels = [];
  const selectable = new Map();
  const vehicleObjects = new Map();
  const incidentMarkers = new Map();
  const layers = [];
  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  const scene = new THREE.Scene();
  const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 1000);
  const initialZoom = THREE.MathUtils.clamp(positive(data.view?.zoom, 1), 0.6, 3);
  camera.zoom = initialZoom;
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  const content = new THREE.Group();
  scene.add(content);
  const hemisphere = new THREE.HemisphereLight(0xffffff, 0x7a8798, 2.25);
  scene.add(hemisphere);
  const sunlight = new THREE.DirectionalLight(0xffffff, 2.4);
  sunlight.position.set(-25, 65, 30);
  scene.add(sunlight);

  let disposed = false;
  let selectedId = null;
  let orientation = 'isometric';
  let currentIncidents = data.incidents || [];
  let selectionOutline = null;
  let width = 1;
  let height = 1;
  let baseHeight = 80;

  function token(role) {
    return getComputedStyle(document.documentElement)
      .getPropertyValue(TOKEN_ROLES[role] || TOKEN_ROLES.edge).trim() || '#838fa1';
  }

  function material(role, options = {}) {
    const result = new THREE.MeshLambertMaterial({ color: token(role), ...options });
    materials.add(result);
    themedMaterials.push({ material: result, role });
    return result;
  }

  function lineMaterial(role, options = {}) {
    const result = new THREE.LineBasicMaterial({ color: token(role), ...options });
    materials.add(result);
    themedMaterials.push({ material: result, role });
    return result;
  }

  const groundMaterial = material('ground');
  const roadMaterial = material('road');
  const edgeMaterial = material('edge');
  const markingMaterial = material('marking');
  const buildingMaterial = material('building');
  const roofMaterial = material('roof');
  const windowMaterial = material('glass', { transparent: true, opacity: 0.52 });
  const tireMaterial = material('marking');
  const glassMaterial = material('glass', { transparent: true, opacity: 0.72 });
  const zoneMaterial = material('warning', { transparent: true, opacity: 0.12, depthWrite: false });
  const zoneLineMaterial = lineMaterial('warning');
  const edgeLineMaterial = lineMaterial('edge');
  const predictionMaterial = new THREE.LineDashedMaterial({ color: token('warning'), dashSize: 1, gapSize: 0.65 });
  materials.add(predictionMaterial);
  themedMaterials.push({ material: predictionMaterial, role: 'warning' });
  const predictions = new THREE.Group();
  content.add(predictions);

  function box(parent, x, y, z, sx, sy, sz, surface) {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(sx, sy, sz), surface);
    mesh.position.set(x, y, z);
    parent.add(mesh);
    return mesh;
  }

  function line(parent, points, surface, closed = false) {
    const geometry = new THREE.BufferGeometry().setFromPoints(points.map(point => new THREE.Vector3(...point)));
    const object = closed ? new THREE.LineLoop(geometry, surface) : new THREE.Line(geometry, surface);
    parent.add(object);
    return object;
  }

  function outline(parent, x, z, sx, sz, y, surface) {
    return line(parent, [
      [x - sx / 2, y, z - sz / 2], [x + sx / 2, y, z - sz / 2],
      [x + sx / 2, y, z + sz / 2], [x - sx / 2, y, z + sz / 2],
    ], surface, true);
  }

  function register(item, group) {
    if (!item.id) return;
    group.userData.selectableId = item.id;
    selectable.set(item.id, group);
  }

  function label(parent, text, x, y, z, worldWidth = 10) {
    const source = document.createElement('canvas');
    source.width = 768;
    source.height = 128;
    const context = source.getContext('2d');
    if (!context) return;
    const texture = new THREE.CanvasTexture(source);
    texture.colorSpace = THREE.SRGBColorSpace;
    textures.add(texture);
    const surface = new THREE.SpriteMaterial({ map: texture, depthTest: false, transparent: true });
    materials.add(surface);
    const sprite = new THREE.Sprite(surface);
    sprite.position.set(x, y, z);
    sprite.scale.set(worldWidth, worldWidth / 6, 1);
    sprite.renderOrder = 3;
    parent.add(sprite);
    labels.push({ source, context, texture, text });
  }

  function paintLabels() {
    for (const item of labels) {
      item.context.clearRect(0, 0, item.source.width, item.source.height);
      if (item.badge) {
        const middle = item.source.width / 2;
        item.context.beginPath();
        item.context.arc(middle, middle, middle - 6, 0, Math.PI * 2);
        item.context.fillStyle = token('background');
        item.context.fill();
        item.context.strokeStyle = token('warning');
        item.context.lineWidth = 7;
        item.context.stroke();
        item.context.fillStyle = token('warning');
        item.context.font = `700 78px ${getComputedStyle(canvas).fontFamily || 'sans-serif'}`;
        item.context.textAlign = 'center';
        item.context.textBaseline = 'middle';
        item.context.fillText('!', middle, middle + 3);
        item.texture.needsUpdate = true;
        continue;
      }
      item.context.fillStyle = token('background');
      item.context.fillRect(12, 18, 744, 92);
      item.context.strokeStyle = token('edge');
      item.context.lineWidth = 3;
      item.context.strokeRect(12, 18, 744, 92);
      item.context.fillStyle = token('vehicle');
      item.context.font = `600 46px ${getComputedStyle(canvas).fontFamily || 'sans-serif'}`;
      item.context.textAlign = 'center';
      item.context.textBaseline = 'middle';
      item.context.fillText(item.text, 384, 66, 700);
      item.texture.needsUpdate = true;
    }
  }

  // A shallow site plinth and thin outlines keep the scene legible in both themes.
  box(content, center.x, -0.7, center.z, sceneWidth, 1.2, sceneDepth, groundMaterial);
  outline(content, center.x, center.z, sceneWidth, sceneDepth, -0.06, edgeLineMaterial);

  const roads = layout.roads || [];
  for (const road of roads) {
    const x = finite(road.x), z = finite(road.z);
    const sx = positive(road.width, 12), sz = positive(road.depth, 12);
    box(content, x, -0.02, z, sx, 0.22, sz, roadMaterial);
    // Mark outer edges only. The crossing remains visually continuous.
    const alongX = sx >= sz;
    const length = alongX ? sx : sz;
    const span = alongX ? sz : sx;
    for (let step = -length / 2 + 2; step < length / 2 - 1; step += 5) {
      const px = alongX ? x + step : x;
      const pz = alongX ? z : z + step;
      const inCrossing = roads.some(other => other !== road &&
        Math.abs(px - finite(other.x)) < positive(other.width, 12) / 2 + 1 &&
        Math.abs(pz - finite(other.z)) < positive(other.depth, 12) / 2 + 1);
      if (!inCrossing) box(content, px, 0.11, pz, alongX ? 2.5 : 0.14, 0.025, alongX ? 0.14 : 2.5, markingMaterial);
    }
    for (const side of [-1, 1]) {
      for (let step = -length / 2 + 1; step < length / 2; step += 2) {
        const px = alongX ? x + step : x + side * (span / 2 + 0.23);
        const pz = alongX ? z + side * (span / 2 + 0.23) : z + step;
        const inCrossing = roads.some(other => other !== road &&
          Math.abs(px - finite(other.x)) < positive(other.width, 12) / 2 + 0.5 &&
          Math.abs(pz - finite(other.z)) < positive(other.depth, 12) / 2 + 0.5);
        if (!inCrossing) box(content, px, 0.16, pz, alongX ? 1.95 : 0.4, 0.35, alongX ? 0.4 : 1.95, edgeMaterial);
      }
    }
  }

  for (const building of layout.buildings || []) {
    const x = finite(building.x), z = finite(building.z);
    const sx = positive(building.width, 12), sz = positive(building.depth, 9);
    const sy = positive(building.height, 7);
    box(content, x, sy / 2, z, sx, sy, sz, buildingMaterial);
    box(content, x, sy + 0.18, z, sx + 0.25, 0.36, sz + 0.25, roofMaterial);
    box(content, x, sy + 0.65, z, sx * 0.6, 0.65, sz * 0.58, buildingMaterial);
    const front = z + sz / 2 + 0.03;
    for (let row = 1.8; row < sy - 0.5; row += 2.1) {
      for (let column = -sx / 2 + 1.6; column < sx / 2 - 0.7; column += 3.1) {
        box(content, x + column, row, front, 1.7, 0.9, 0.06, windowMaterial);
      }
    }
    box(content, x + sx / 2 + 0.7, 0.5, z, 1.4, 1, sz * 0.38, roofMaterial);
    label(content, building.name || 'Hospital', x, sy + 2.1, z, Math.min(sx, 14));
  }

  for (const zone of layout.zones || []) {
    const group = new THREE.Group();
    const x = finite(zone.x), z = finite(zone.z);
    const sx = positive(zone.width, 10), sz = positive(zone.depth, 12);
    box(group, x, 0.14, z, sx, 0.03, sz, zoneMaterial);
    outline(group, x, z, sx, sz, 0.19, zoneLineMaterial);
    // Clip diagonal stripes to the rectangular protected area.
    for (let offset = -sx / 2 - sz / 2; offset <= sx / 2 + sz / 2; offset += 2.5) {
      const xa = Math.max(-sx / 2, -sz / 2 - offset);
      const xb = Math.min(sx / 2, sz / 2 - offset);
      if (xa < xb) line(group, [[x + xa, 0.2, z + xa + offset], [x + xb, 0.2, z + xb + offset]], zoneLineMaterial);
    }
    content.add(group);
    register(zone, group);
  }

  for (const vehicle of data.vehicles || []) {
    const group = new THREE.Group();
    const sx = positive(vehicle.width, 2), sz = positive(vehicle.length, 4.4);
    const sy = positive(vehicle.height, 1.6);
    const bodyMaterial = material(vehicle.kind === 'van' ? 'van' : 'vehicle');
    box(group, 0, sy * 0.48 + 0.2, 0, sx, sy * 0.6, sz, bodyMaterial);
    const cabinLength = vehicle.kind === 'van' ? sz * 0.78 : sz * 0.53;
    box(group, 0, sy * 0.82 + 0.2, vehicle.kind === 'van' ? 0.15 : 0.08, sx * 0.88, sy * 0.34, cabinLength, bodyMaterial);
    box(group, 0, sy * 0.83 + 0.2, -cabinLength / 2 - 0.01, sx * 0.78, sy * 0.22, 0.04, glassMaterial);
    for (const side of [-1, 1]) {
      for (const end of [-1, 1]) {
        const wheel = new THREE.Mesh(new THREE.CylinderGeometry(0.36, 0.36, 0.2, 12), tireMaterial);
        wheel.rotation.z = Math.PI / 2;
        wheel.position.set(side * sx / 2, 0.38, end * sz * 0.3);
        group.add(wheel);
      }
      box(group, side * sx * 0.29, 0.64, -sz / 2 - 0.025, 0.32, 0.16, 0.06, buildingMaterial);
    }
    group.position.set(finite(vehicle.x), 0.07, finite(vehicle.z));
    group.rotation.y = finite(vehicle.heading);
    content.add(group);
    register(vehicle, group);
    vehicleObjects.set(vehicle.id, group);
  }

  for (const source of layout.cameras || []) {
    const group = new THREE.Group();
    const sy = positive(source.height, 7);
    const mast = new THREE.Mesh(new THREE.CylinderGeometry(0.12, 0.2, sy, 10), edgeMaterial);
    mast.position.y = sy / 2;
    group.add(mast);
    box(group, 0, 0.15, 0, 1, 0.3, 1, roofMaterial);
    box(group, 0, sy, 0, 1.3, 0.65, 0.6, buildingMaterial);
    box(group, 0, sy, -0.34, 0.55, 0.4, 0.08, glassMaterial);
    group.position.set(finite(source.x), 0, finite(source.z));
    group.rotation.y = Math.atan2(group.position.x - center.x, group.position.z - center.z);
    content.add(group);
    register(source, group);
    label(content, source.name || 'Camera', group.position.x, sy + 1.1, group.position.z, 7);
  }

  // Incident examples remain visible independently of the current selection.
  // Their records identify them as illustrative; the badge is a selection target.
  for (const incident of data.incidents || []) {
    const subject = selectable.get(incident.vehicle_id) || selectable.get(incident.zone_id);
    if (!subject) continue;
    const subjectBounds = new THREE.Box3().setFromObject(subject);
    const anchor = subjectBounds.getCenter(new THREE.Vector3());
    const source = document.createElement('canvas');
    source.width = source.height = 128;
    const context = source.getContext('2d');
    if (!context) continue;
    const texture = new THREE.CanvasTexture(source);
    texture.colorSpace = THREE.SRGBColorSpace;
    textures.add(texture);
    const surface = new THREE.SpriteMaterial({ map: texture, depthTest: false, transparent: true });
    materials.add(surface);
    const marker = new THREE.Sprite(surface);
    marker.scale.set(2.1, 2.1, 1);
    marker.renderOrder = 5;
    const group = new THREE.Group();
    group.position.set(anchor.x, subjectBounds.max.y + 1.5, anchor.z);
    group.add(marker);
    content.add(group);
    register(incident, group);
    group.visible = incident.active !== false;
    incidentMarkers.set(incident.id, group);
    labels.push({ source, context, texture, badge: true });
  }

  // Reserve enough vertical space for building and source labels when fitting.
  const tallest = Math.max(4, ...(layout.buildings || []).map(item => positive(item.height, 7) + 4),
    ...(layout.cameras || []).map(item => positive(item.height, 7) + 3));
  const fitCorners = [];
  for (const x of [minX, maxX]) for (const y of [-1, tallest]) for (const z of [minZ, maxZ]) {
    fitCorners.push(new THREE.Vector3(x, y, z).sub(center));
  }
  const viewRight = new THREE.Vector3(1, 0, -1).normalize();
  const viewUp = new THREE.Vector3(-1, 2, -1).normalize();
  const horizontalExtent = Math.max(...fitCorners.map(point => Math.abs(point.dot(viewRight)))) * 2;
  const verticalExtent = Math.max(...fitCorners.map(point => Math.abs(point.dot(viewUp)))) * 2;

  function render() {
    if (disposed) return;
    const overhead = orientation === 'overhead';
    camera.position.copy(target);
    if (overhead) camera.position.y += 170;
    else camera.position.addScaledVector(ISO_DIRECTION, 170);
    camera.up.set(0, overhead ? 0 : 1, overhead ? -1 : 0);
    camera.lookAt(target);
    camera.updateMatrixWorld();
    renderer.render(scene, camera);
  }

  function resize() {
    if (disposed) return;
    const rect = canvas.getBoundingClientRect();
    width = Math.max(1, rect.width);
    height = Math.max(1, rect.height);
    const aspect = width / height;
    baseHeight = (orientation === 'overhead'
      ? Math.max(sceneDepth, sceneWidth / aspect)
      : Math.max(verticalExtent, horizontalExtent / aspect)) * 1.08;
    camera.left = -baseHeight * aspect / 2;
    camera.right = baseHeight * aspect / 2;
    camera.top = baseHeight / 2;
    camera.bottom = -baseHeight / 2;
    camera.updateProjectionMatrix();
    renderer.setSize(width, height, false);
    render();
  }

  function clearOutline() {
    if (!selectionOutline) return;
    scene.remove(selectionOutline);
    selectionOutline.geometry.dispose();
    selectionOutline.material.dispose();
    selectionOutline = null;
  }

  function refreshSelection() {
    clearOutline();
    let object = selectable.get(selectedId);
    const incident = currentIncidents.find(item => item.id === selectedId);
    if (incident) object = selectable.get(incident.vehicle_id) || selectable.get(incident.zone_id);
    if (object?.visible) {
      const selectedBounds = new THREE.Box3().setFromObject(object).expandByScalar(0.45);
      selectionOutline = new THREE.Box3Helper(selectedBounds, token('selection'));
      selectionOutline.material.depthTest = false;
      selectionOutline.renderOrder = 4;
      scene.add(selectionOutline);
    }
    render();
  }

  function select(id) {
    selectedId = id || null;
    refreshSelection();
  }

  function update(snapshot) {
    if (disposed) return;
    currentIncidents = snapshot.incidents || [];
    for (const object of vehicleObjects.values()) object.visible = false;
    for (const vehicle of snapshot.vehicles || []) {
      const object = selectable.get(vehicle.id);
      if (!object) continue;
      object.position.set(vehicle.x, 0.07, vehicle.z);
      object.rotation.y = vehicle.heading;
      object.visible = vehicle.x >= minX && vehicle.x <= maxX && vehicle.z >= minZ && vehicle.z <= maxZ;
    }
    for (const incident of snapshot.incidents || []) {
      const marker = incidentMarkers.get(incident.id);
      const subject = selectable.get(incident.vehicle_id) || selectable.get(incident.zone_id);
      if (!marker || !subject) continue;
      const bounds = new THREE.Box3().setFromObject(subject);
      const anchor = bounds.getCenter(new THREE.Vector3());
      marker.position.set(anchor.x, bounds.max.y + 1.5, anchor.z);
      marker.visible = incident.active !== false && subject.visible;
    }
    for (const child of [...predictions.children]) {
      child.geometry.dispose();
      predictions.remove(child);
    }
    for (const path of snapshot.projected_paths || []) {
      const geometry = new THREE.BufferGeometry().setFromPoints(path.points.map(point => new THREE.Vector3(...point)));
      const object = new THREE.Line(geometry, predictionMaterial);
      object.computeLineDistances();
      predictions.add(object);
    }
    refreshSelection();
  }

  function hitAt(event) {
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    pointer.set((event.clientX - rect.left) / rect.width * 2 - 1,
      -(event.clientY - rect.top) / rect.height * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    for (const hit of raycaster.intersectObjects(content.children, true)) {
      let object = hit.object;
      let selected = null, visible = true;
      while (object && object !== content) {
        if (!object.visible) { visible = false; break; }
        if (!selected && object.userData.selectableId) selected = object.userData.selectableId;
        object = object.parent;
      }
      if (visible && selected) return selected;
    }
    return null;
  }

  function click(event) {
    if (disposed) return;
    const id = hitAt(event);
    if (id) { select(id); onSelect(id); }
  }

  function hover(event) {
    if (!disposed) canvas.style.cursor = hitAt(event) ? 'pointer' : 'default';
  }

  function contextLost(event) {
    event.preventDefault();
    onStatus({ state: 'unavailable', message: 'The 3D view is unavailable. Use the object list and details.' });
  }

  function contextRestored() {
    if (disposed) return;
    render();
    onStatus({ state: 'ready', message: 'Example junction ready. No camera source is connected.' });
  }

  function updateTheme() {
    if (disposed) return;
    // Light-theme surface tokens are already near white. Keep their combined
    // illumination below one so the road and ground retain distinct colors.
    // Dark tokens need the stronger illumination to preserve readable objects.
    const dark = document.documentElement.dataset.theme === 'dark';
    hemisphere.intensity = dark ? 2.25 : 0.75;
    sunlight.intensity = dark ? 2.4 : 0.25;
    scene.background = new THREE.Color(token('background'));
    for (const entry of themedMaterials) entry.material.color.set(token(entry.role));
    for (const layer of layers) layer.updateTheme?.();
    paintLabels();
    refreshSelection();
  }

  canvas.addEventListener('click', click);
  canvas.addEventListener('pointermove', hover);
  canvas.addEventListener('webglcontextlost', contextLost);
  canvas.addEventListener('webglcontextrestored', contextRestored);
  const resizeObserver = new ResizeObserver(resize);
  resizeObserver.observe(canvas);
  const themeObserver = new MutationObserver(updateTheme);
  themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  updateTheme();
  resize();
  document.fonts?.ready.then(() => {
    if (disposed) return;
    paintLabels();
    render();
  });
  onStatus({ state: 'ready', message: 'Example junction ready. No camera source is connected.' });

  return {
    select,
    update,
    /**
     * Add an extra drawing layer on the same road plane (used by recorded playback).
     * `build` receives the layer group and the theme token reader; it may return
     * { updateTheme(), dispose() }. Objects with userData.selectableId are clickable.
     */
    attachLayer(build) {
      if (disposed || typeof build !== 'function') return null;
      const group = new THREE.Group();
      content.add(group);
      const layer = build({ THREE, group, token: role => token(role), cssToken: name => getComputedStyle(document.documentElement).getPropertyValue(name).trim(), render }) || {};
      layers.push(layer);
      render();
      return layer;
    },
    zoom(factor) {
      if (disposed || !Number.isFinite(factor) || factor <= 0) return;
      camera.zoom = THREE.MathUtils.clamp(camera.zoom * factor, 0.6, 3);
      camera.updateProjectionMatrix();
      render();
    },
    pan(dx, dz) {
      if (disposed) return;
      target.x = THREE.MathUtils.clamp(target.x + finite(dx), center.x - sceneWidth / 3, center.x + sceneWidth / 3);
      target.z = THREE.MathUtils.clamp(target.z + finite(dz), center.z - sceneDepth / 3, center.z + sceneDepth / 3);
      render();
    },
    reset() {
      if (disposed) return;
      target.copy(initialTarget);
      camera.zoom = initialZoom;
      camera.updateProjectionMatrix();
      render();
    },
    setOrientation(mode) {
      if (disposed || !['isometric', 'overhead'].includes(mode) || mode === orientation) return;
      orientation = mode;
      resize();
    },
    getViewState() {
      return {
        projection: 'orthographic',
        azimuth: orientation === 'overhead' ? 0 : 45,
        elevation: orientation === 'overhead' ? 90 : THREE.MathUtils.radToDeg(Math.asin(1 / Math.sqrt(3))),
        zoom: camera.zoom,
        target: { x: target.x, y: target.y, z: target.z },
        position: { x: camera.position.x, y: camera.position.y, z: camera.position.z },
        frustum: { left: camera.left, right: camera.right, top: camera.top, bottom: camera.bottom },
        width, height, selectedId,
      };
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      resizeObserver.disconnect();
      themeObserver.disconnect();
      canvas.removeEventListener('click', click);
      canvas.removeEventListener('pointermove', hover);
      canvas.removeEventListener('webglcontextlost', contextLost);
      canvas.removeEventListener('webglcontextrestored', contextRestored);
      canvas.style.removeProperty('cursor');
      clearOutline();
      for (const layer of layers.splice(0)) layer.dispose?.();
      content.traverse(object => { if (!object.isSprite) object.geometry?.dispose(); });
      materials.forEach(item => item.dispose());
      textures.forEach(item => item.dispose());
      renderer.dispose();
      scene.clear();
    },
  };
}
