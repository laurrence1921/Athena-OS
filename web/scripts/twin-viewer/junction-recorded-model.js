/* Junction Zero phase 03: pure helpers for the recorded junction page (no DOM, no three.js).
   Everything here is testable with node --test. */

export const MIN_FETCH_INTERVAL_MS = 200; // at most 5 snapshot requests per second
export const STATUS_WORDS = {
  matched: 'Matched across cameras',
  single_camera: 'One camera only',
  uncertain: 'Uncertain match',
};
export const CAMERA_STATUS_WORDS = { active: 'Active', stale: 'Stale', no_data: 'No data' };

function num(value) {
  if (value === null || value === undefined || value === '') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function point(value) {
  if (Array.isArray(value) && value.length >= 2) {
    const x = num(value[0]), z = num(value[1]);
    return x === null || z === null ? null : [x, z];
  }
  if (value && typeof value === 'object') {
    const x = num(value.x), z = num(value.z);
    return x === null || z === null ? null : [x, z];
  }
  return null;
}

function polygon(value) {
  if (!Array.isArray(value)) return [];
  const points = value.map(point);
  return points.length >= 3 && points.every(Boolean) ? points : [];
}

function text(value, fallback = '') {
  return typeof value === 'string' && value.trim() ? value.trim() : fallback;
}

/** Plain seconds, one decimal: "12.4 s". */
export function formatSeconds(value) {
  const number = num(value);
  return number === null ? 'unknown' : `${number.toFixed(1)} s`;
}

export function formatSigned(value) {
  const number = num(value);
  if (number === null) return 'unknown';
  return `${number >= 0 ? '+' : '−'}${Math.abs(number).toFixed(2)} s`;
}

export function formatMetres(value, digits = 1) {
  const number = num(value);
  return number === null ? 'unknown' : `${number.toFixed(digits)} m`;
}

/** The server's refusal sentence, if it sent one. */
export function errorSentence(body, fallback) {
  if (body && typeof body === 'object') {
    for (const key of ['error', 'detail', 'message']) {
      if (typeof body[key] === 'string' && body[key].trim()) return body[key].trim();
    }
  }
  return fallback;
}

export function normalizeMatchSetList(body) {
  const raw = Array.isArray(body) ? body : body?.match_sets || body?.items || body?.results || [];
  if (!Array.isArray(raw)) return [];
  return raw.filter(item => item && item.id !== undefined && item.id !== null).map(item => {
    const range = timeRange(item);
    const cameras = Array.isArray(item.cameras) ? item.cameras.length : num(item.camera_count ?? item.stats?.cameras);
    return {
      id: String(item.id),
      name: text(item.name, text(item.label, `Match set ${item.id}`)),
      createdAt: text(item.created_at),
      hasForecast: item.has_forecast === true,
      cameras,
      range,
    };
  });
}

function timeRange(item) {
  const source = item?.time_range ?? item?.common_time_range ?? item?.range ?? null;
  let start = null, end = null;
  if (Array.isArray(source)) { start = num(source[0]); end = num(source[1]); }
  else if (source && typeof source === 'object') {
    start = num(source.start ?? source.start_t ?? source.min ?? source.from);
    end = num(source.end ?? source.end_t ?? source.max ?? source.to);
  }
  if (start === null) start = num(item?.start_t ?? item?.time_start);
  if (end === null) end = num(item?.end_t ?? item?.time_end);
  if (start === null || end === null || end < start) return null;
  return { start, end };
}

function layoutBounds(layout) {
  const bounds = layout.bounds;
  if (bounds && ['min_x', 'max_x', 'min_z', 'max_z'].every(key => num(bounds[key]) !== null)
    && bounds.min_x < bounds.max_x && bounds.min_z < bounds.max_z) return bounds;
  const xs = [], zs = [];
  for (const item of [...(layout.roads || []), ...(layout.buildings || []), ...(layout.zones || [])]) {
    const x = num(item.x), z = num(item.z);
    if (x === null || z === null) continue;
    const w = num(item.width) || 0, d = num(item.depth) || 0;
    xs.push(x - w / 2, x + w / 2); zs.push(z - d / 2, z + d / 2);
  }
  for (const item of layout.cameras || []) {
    const x = num(item.x), z = num(item.z);
    if (x !== null && z !== null) { xs.push(x); zs.push(z); }
  }
  if (!xs.length) return { min_x: -40, max_x: 40, min_z: -30, max_z: 30 };
  return { min_x: Math.min(...xs) - 4, max_x: Math.max(...xs) + 4, min_z: Math.min(...zs) - 4, max_z: Math.max(...zs) + 4 };
}

function dataSource(body, cameras) {
  const value = body?.data_source;
  let kind = '', label = '';
  if (typeof value === 'string') { kind = value; }
  else if (value && typeof value === 'object') { kind = text(value.kind); label = text(value.label); }
  if (!kind && (body?.simulated === true || cameras.some(camera => camera.simulated))) kind = 'simulated';
  const simulated = /simulat/i.test(kind) || /simulat/i.test(label);
  return {
    simulated,
    label: label || (simulated ? 'Simulated footage' : kind ? kind.replace(/_/g, ' ') : 'Recorded footage'),
  };
}

export function normalizeCamera(item, index) {
  const calibration = item.calibration || {};
  const alignment = item.alignment || item.clock || {};
  const recording = item.recording || {};
  const check = calibration.check || {};
  return {
    sourceId: String(item.source_id ?? item.id ?? `camera-${index + 1}`),
    name: text(item.name, text(item.camera_name, `Camera ${index + 1}`)),
    layoutCameraId: text(item.layout_camera_id, text(item.layout_id)),
    executionId: item.execution_id ?? null,
    recordingId: recording.id ?? item.recording_id ?? null,
    contentUrl: text(recording.content_url, text(item.content_url)),
    duration: num(recording.duration_seconds ?? item.duration_seconds),
    simulated: recording.simulated === true || /simulat/i.test(text(recording.data_source)),
    offset: num(alignment.offset_seconds ?? item.offset_seconds) ?? 0,
    offsetKnown: num(alignment.offset_seconds ?? item.offset_seconds) !== null,
    residual: num(alignment.residual_error_seconds ?? item.residual_error_seconds),
    alignmentMethod: text(alignment.method),
    clockLabel: text(alignment.clock_label),
    calibrationVersion: calibration.version ?? null,
    calibrationStatus: text(calibration.status),
    reviewReason: text(calibration.review_reason),
    rmsCheck: num(calibration.rms_check_m ?? check.rms_check_m),
    maxCheck: num(calibration.max_check_m ?? check.max_check_m),
    coverage: polygon(calibration.valid_region_road ?? item.coverage_road),
  };
}

export function normalizeDetail(body) {
  if (!body || typeof body !== 'object') throw new Error('The match set could not be read.');
  const layoutSource = body.layout?.layout ?? body.layout ?? body.layout_version?.layout;
  if (!layoutSource || typeof layoutSource !== 'object') throw new Error('This match set has no road layout.');
  const layout = {
    roads: Array.isArray(layoutSource.roads) ? layoutSource.roads : [],
    buildings: Array.isArray(layoutSource.buildings) ? layoutSource.buildings : [],
    zones: Array.isArray(layoutSource.zones) ? layoutSource.zones : [],
    cameras: Array.isArray(layoutSource.cameras) ? layoutSource.cameras : [],
  };
  layout.bounds = layoutBounds({ ...layoutSource, ...layout });
  const cameras = (Array.isArray(body.cameras) ? body.cameras : []).filter(Boolean).map(normalizeCamera);
  const range = timeRange(body);
  return {
    id: String(body.id),
    name: text(body.name, text(body.label, `Match set ${body.id}`)),
    layout,
    layoutVersion: body.layout_version?.version ?? body.layout?.version ?? null,
    cameras,
    range,
    stats: body.stats && typeof body.stats === 'object' ? body.stats : {},
    source: dataSource(body, cameras),
  };
}

/** Drops anything without a finite road position. Invalid input is never drawn at the origin. */
export function normalizeSnapshot(body) {
  const t = num(body?.t);
  if (!body || typeof body !== 'object' || t === null) throw new Error('The snapshot could not be read.');
  let dropped = 0;
  const vehicles = [];
  for (const item of Array.isArray(body.vehicles) ? body.vehicles : []) {
    const road = point(item?.road);
    if (!item || item.id === undefined || item.id === null || !road) { dropped += 1; continue; }
    const status = ['matched', 'single_camera', 'uncertain'].includes(item.status) ? item.status : 'uncertain';
    const age = num(item.age_s);
    vehicles.push({
      id: String(item.id),
      status,
      label: text(item.label, 'vehicle'),
      road,
      radius: Math.max(0, num(item.radius_m) ?? 0),
      heading: num(item.heading),
      age,
      stale: item.stale === true || (age !== null && age > 0.5),
      sources: (Array.isArray(item.sources) ? item.sources : []).filter(Boolean).map(source => ({
        sourceId: String(source.source_id ?? ''),
        cameraName: text(source.camera_name, text(source.name, text(source.camera))),
        executionId: source.execution_id ?? null,
        recordingId: source.recording_id ?? null,
        trackId: source.track_id ?? null,
        pts: num(source.pts),
        commonT: num(source.common_t),
        contentUrl: text(source.content_url),
        radius: num(source.radius_m),
      })),
    });
  }
  const cameras = (Array.isArray(body.cameras) ? body.cameras : []).filter(Boolean).map(item => ({
    sourceId: String(item.source_id ?? ''),
    name: text(item.name),
    coverage: polygon(item.coverage_road),
    status: ['active', 'stale', 'no_data'].includes(item.status) ? item.status : 'no_data',
    lastCommonT: num(item.last_common_t),
  }));
  const incidents = (Array.isArray(body.incidents) ? body.incidents : []).filter(item => item && item.id !== undefined).map(item => ({
    id: String(item.id),
    state: text(item.state, 'unknown'),
    zoneId: text(item.zone_id),
    zoneName: text(item.zone_name),
    kind: text(item.kind, 'blocked_access'),
    url: typeof item.url === 'string' && item.url.startsWith('/') ? item.url : '',
    pts: num(item.source_pts ?? item.pts),
    sourceId: item.source_id !== undefined && item.source_id !== null ? String(item.source_id) : '',
    recordingId: item.recording_id ?? null,
    executionId: item.execution_id ?? null,
  }));
  const gaps = (Array.isArray(body.gaps) ? body.gaps : []).filter(Boolean).map(item => ({
    sourceId: String(item.source_id ?? ''),
    trackId: item.track_id ?? null,
    since: num(item.since_common_t),
  }));
  return { t, vehicles, dropped, cameras, incidents, gaps };
}

/** Local footage time for a common time: pts = t − offset. Null when the footage does not cover it. */
export function footageTime(t, offset, duration) {
  const local = num(t) - (num(offset) ?? 0);
  if (!Number.isFinite(local) || local < 0) return null;
  if (duration !== null && duration !== undefined && Number.isFinite(duration) && local > duration) return null;
  return local;
}

/** Incidents that belong to one vehicle source (same recording, execution or camera). */
export function incidentsForSource(incidents, source) {
  return incidents.filter(incident =>
    (incident.recordingId !== null && incident.recordingId !== undefined && String(incident.recordingId) === String(source.recordingId))
    || (incident.executionId !== null && incident.executionId !== undefined && String(incident.executionId) === String(source.executionId))
    || (incident.sourceId && incident.recordingId == null && incident.executionId == null && incident.sourceId === source.sourceId));
}

/**
 * Snapshot request scheduler. At most one request starts per `interval` ms and the newest
 * wished time wins. A request marked `replace` (the operator moved the time) aborts the one
 * in flight; playback requests wait for it instead, so slow replies still reach the page.
 * A reply that is not for the newest started request is ignored (no out-of-order display).
 */
export function createSnapshotScheduler({
  load, onResult, onError = () => {}, onStart = () => {},
  now = () => Date.now(), setTimer = setTimeout, clearTimer = clearTimeout,
  interval = MIN_FETCH_INTERVAL_MS,
}) {
  let lastStart = -Infinity;
  let pending = null;
  let timer = null;
  let controller = null;
  let sequence = 0;
  let disposed = false;

  function pump() {
    if (disposed || !pending) return;
    if (controller && !pending.replace) return;
    const wait = lastStart + interval - now();
    if (wait > 0) {
      if (!timer) timer = setTimer(() => { timer = null; pump(); }, wait);
      return;
    }
    const request = pending;
    pending = null;
    start(request);
  }

  function start(request) {
    controller?.abort();
    const own = new AbortController();
    controller = own;
    const id = ++sequence;
    lastStart = now();
    onStart(request);
    Promise.resolve()
      .then(() => load(request, own.signal))
      .then(result => {
        if (id !== sequence || own.signal.aborted || disposed) return;
        controller = null;
        onResult(result, request);
        pump();
      }, error => {
        if (id !== sequence || own.signal.aborted || disposed) return;
        controller = null;
        if (error?.name !== 'AbortError') onError(error, request);
        pump();
      });
  }

  return {
    /** Ask for a snapshot; `replace: true` drops the request in flight. */
    request(request) {
      if (disposed) return;
      pending = pending?.replace && !request.replace ? { ...request, replace: true } : request;
      pump();
    },
    /** Forget queued and in-flight work (match set changed or page left). */
    cancel() {
      pending = null;
      if (timer) { clearTimer(timer); timer = null; }
      controller?.abort();
      controller = null;
      sequence += 1;
    },
    get busy() { return Boolean(controller || pending); },
    dispose() { this.cancel(); disposed = true; },
  };
}
