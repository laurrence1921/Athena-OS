/* Junction Zero: progressive enhancement for an explicitly illustrative scene. */
import { createJunctionRenderer } from './junction-renderer.js';

const root = document.getElementById('junction-workspace');
if (root) {
  const canvas = root.querySelector('#junction-canvas');
  const status = root.querySelector('#junction-render-status');
  const fallback = root.querySelector('#junction-fallback');
  const fallbackHeading = root.querySelector('#junction-fallback-heading');
  const fallbackText = root.querySelector('#junction-fallback-text');
  const controls = [...root.querySelectorAll('[data-junction-action]')];
  const objectButtons = [...root.querySelectorAll('[data-object-id]')];
  const selectionKind = root.querySelector('#junction-selection-kind');
  const selectionName = root.querySelector('#junction-selection-name');
  const selectionDescription = root.querySelector('#junction-selection-description');
  const details = root.querySelector('#junction-selection-details');
  const records = new Map();
  let renderer = null;
  let data = null;
  let selectedId = null;

  function setStatus({ state, message }) {
    const ready = state === 'ready';
    root.dataset.renderState = state;
    status.textContent = message;
    fallback.hidden = ready;
    canvas.setAttribute('aria-hidden', ready ? 'false' : 'true');
    for (const control of controls) control.disabled = !ready;
    if (!ready) {
      fallbackHeading.textContent = state === 'empty' ? 'No scene data' : state === 'invalid' ? 'Scene data unavailable' : '3D view unavailable';
      fallbackText.textContent = message;
    }
  }

  function validateScene(value) {
    if (!value || value.schema_version !== 1 || value.origin !== 'illustrative') throw new Error('Unsupported scene data.');
    if (!value.layout || value.coordinate_system?.type !== 'example-road-plane' || value.coordinate_system?.unit !== 'm') throw new Error('Unsupported coordinates.');
    const bounds = value.layout.bounds;
    if (!bounds || !['min_x', 'max_x', 'min_z', 'max_z'].every(key => Number.isFinite(bounds[key])) || bounds.min_x >= bounds.max_x || bounds.min_z >= bounds.max_z) throw new Error('Invalid layout bounds.');
    const groups = [value.layout.roads, value.layout.buildings, value.layout.zones, value.layout.cameras, value.vehicles, value.incidents, value.projected_paths];
    if (!groups.every(Array.isArray)) throw new Error('Missing scene collections.');
    const ids = new Set();
    for (const group of groups) {
      for (const item of group) {
        if (!item || typeof item.id !== 'string' || !item.id || ids.has(item.id)) throw new Error('Invalid scene object.');
        ids.add(item.id);
      }
    }
    const requiredDimensions = [
      [value.layout.roads, ['width', 'depth']],
      [value.layout.buildings, ['width', 'depth', 'height']],
      [value.layout.zones, ['width', 'depth']],
      [value.layout.cameras, ['height']],
      [value.vehicles, ['length', 'width', 'height']],
    ];
    for (const [items, dimensions] of requiredDimensions) {
      for (const item of items) {
        if (![item.x, item.z].every(Number.isFinite)) throw new Error('Invalid object position.');
        if (!dimensions.every(key => Number.isFinite(item[key]) && item[key] > 0)) throw new Error('Invalid object dimensions.');
      }
    }
    if (!value.vehicles.every(item => Number.isFinite(item.heading))) throw new Error('Invalid vehicle heading.');
    for (const item of value.incidents) {
      if (!value.vehicles.some(vehicle => vehicle.id === item.vehicle_id) || !value.layout.zones.some(zone => zone.id === item.zone_id)) throw new Error('Invalid incident reference.');
    }
    return value;
  }

  function addDetail(label, value) {
    const row = document.createElement('div');
    const term = document.createElement('dt');
    const definition = document.createElement('dd');
    term.textContent = label;
    definition.textContent = String(value);
    row.append(term, definition);
    details.append(row);
  }

  function coordinate(value) {
    return Number.isInteger(value) ? String(value) : value.toFixed(1);
  }

  function syncViewState() {
    if (!renderer) return;
    const view = renderer.getViewState();
    root.dataset.projection = view.projection;
    root.dataset.viewZoom = String(view.zoom);
    root.dataset.viewTarget = JSON.stringify(view.target);
    root.dataset.viewAzimuth = String(view.azimuth);
    root.dataset.viewElevation = String(view.elevation);
  }

  function selectObject(id) {
    const record = records.get(id);
    if (!record) return;
    selectedId = id;
    root.dataset.selectedId = id;
    for (const button of objectButtons) button.setAttribute('aria-pressed', String(button.dataset.objectId === id));
    selectionKind.textContent = record.category;
    selectionName.textContent = record.item.name || id;
    selectionDescription.textContent = record.item.description || 'This object is part of the illustrative junction.';
    details.replaceChildren();
    addDetail('Data origin', 'Illustrative example');
    const item = record.item;
    if (Number.isFinite(item.x) && Number.isFinite(item.z)) addDetail('Example position', `X ${coordinate(item.x)} m · Z ${coordinate(item.z)} m`);
    if (record.category === 'Example vehicle') {
      addDetail('Vehicle type', item.kind === 'van' ? 'Van' : 'Car');
      addDetail('Example dimensions', `${coordinate(item.length)} m long · ${coordinate(item.width)} m wide`);
      addDetail('Detection', 'Not connected to a detector');
    } else if (record.category === 'Protected zone') {
      addDetail('Zone', 'Protected access');
      addDetail('Example area', `${coordinate(item.width)} m × ${coordinate(item.depth)} m`);
      addDetail('Monitoring', 'No active rule');
    } else if (record.category === 'Camera position') {
      addDetail('Camera connection', 'Not connected');
      addDetail('Example mounting height', `${coordinate(item.height)} m`);
    } else if (record.category === 'Incident example') {
      addDetail('Status', 'Example only · Not a detected incident');
      addDetail('Vehicle', records.get(item.vehicle_id)?.item.name || item.vehicle_id);
      addDetail('Protected zone', records.get(item.zone_id)?.item.name || item.zone_id);
    }
    renderer?.select(id);
    syncViewState();
  }

  for (const button of objectButtons) button.addEventListener('click', () => selectObject(button.dataset.objectId));
  for (const button of controls) {
    button.addEventListener('click', () => {
      if (!renderer || root.dataset.renderState !== 'ready') return;
      const action = button.dataset.junctionAction;
      if (action === 'zoom-in') renderer.zoom(1.2);
      else if (action === 'zoom-out') renderer.zoom(1 / 1.2);
      else if (action === 'pan-left') renderer.pan(-3, 3);
      else if (action === 'pan-right') renderer.pan(3, -3);
      else if (action === 'pan-up') renderer.pan(-3, -3);
      else if (action === 'pan-down') renderer.pan(3, 3);
      else if (action === 'reset') renderer.reset();
      syncViewState();
      status.textContent = action === 'reset' ? 'Isometric view reset. Example data only.' : 'Example view updated. No camera connected.';
    });
  }

  try {
    const source = document.getElementById('junction-scene-data');
    data = validateScene(JSON.parse(source?.textContent || 'null'));
    for (const item of data.vehicles) records.set(item.id, { item, category: 'Example vehicle' });
    for (const item of data.layout.zones) records.set(item.id, { item, category: 'Protected zone' });
    for (const item of data.layout.cameras) records.set(item.id, { item, category: 'Camera position' });
    for (const item of data.incidents) records.set(item.id, { item, category: 'Incident example' });
    const first = data.incidents[0] || data.vehicles[0] || data.layout.zones[0] || data.layout.cameras[0];
    if (first) selectObject(first.id);
    const objectCount = data.layout.roads.length + data.layout.buildings.length + records.size;
    if (!objectCount) {
      setStatus({ state: 'empty', message: 'This example has no scene objects. No camera is connected.' });
    } else {
      try {
        renderer = createJunctionRenderer({ canvas, data, onSelect: selectObject, onStatus: setStatus });
        if (selectedId) renderer.select(selectedId);
        syncViewState();
      } catch (_) {
        setStatus({ state: 'unavailable', message: 'The 3D view is unavailable in this browser. Use the scene object list and details below.' });
      }
    }
  } catch (_) {
    setStatus({ state: 'invalid', message: 'The scene data could not be loaded. The text list remains available. Reload the page to try again.' });
  }

  window.addEventListener('pagehide', event => {
    if (!event.persisted) renderer?.dispose();
  });
}
