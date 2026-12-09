/* Junction Zero phases 03-04: recorded, camera-mapped junction page.
   Data comes from the owner-scoped JSON API. Positions are drawn only as a snapshot returns them
   (no interpolation). Phase 04 adds the conflict rule's estimates for the same time: observed
   trails (measurements) and dashed estimated paths (estimates), kept visibly apart.
   Zoom and pan change the view, never the data. */
import { attachConflictLayer } from './junction-conflict-layer.js';
import { attachLaneLayer } from './junction-lane-layer.js';
import { LEGEND, ZONE_WORDS, arrivalWords, forecastWords, normalizeLanesAt } from './junction-lane-model.js';
import {
  PAIR_STATUS_WORDS, REASON_WORDS, conflictVehicleIds, normalizeConflictsAt, undecidedSummary,
} from './junction-conflict-model.js';
import { createJunctionRenderer } from './junction-renderer.js';
import { attachRecordedLayer } from './junction-recorded-layer.js';
import {
  CAMERA_STATUS_WORDS, STATUS_WORDS, createSnapshotScheduler, errorSentence, footageTime,
  formatMetres, formatSeconds, formatSigned, incidentsForSource, normalizeDetail,
  normalizeMatchSetList, normalizeSnapshot,
} from './junction-recorded-model.js';

// During playback a snapshot may trail the clock by up to the server's hold-last window.
const PLAY_TOLERANCE_S = 1.0;
const root = document.getElementById('jr');
if (root) mount(root);

function mount(root) {
  const $ = id => document.getElementById(id);
  const api = root.dataset.api || '/api/junction/match-sets';
  const conflictApi = root.dataset.conflictApi || '/api/junction/conflict-analyses';
  const queueApi = root.dataset.queueApi || '/api/junction/queue-analyses';
  const forecastApi = root.dataset.forecastApi || '/api/junction/forecast-analyses';
  const laneStatus = $('jr-lane-status');
  const conflictStatus = $('jr-conflict-status');
  const conflictRun = $('jr-conflict-run');
  const undecidedList = $('jr-undecided-list');
  const undecidedCount = $('jr-undecided-count');
  const setSelect = $('jr-set');
  const setHelp = $('jr-set-help');
  const errorBox = $('jr-error');
  const errorText = $('jr-error-text');
  const empty = $('jr-empty');
  const emptyHeading = $('jr-empty-heading');
  const emptyText = $('jr-empty-text');
  const body = $('jr-body');
  const stage = $('jr-stage');
  const fallback = $('jr-fallback');
  const fallbackHeading = $('jr-fallback-heading');
  const fallbackText = $('jr-fallback-text');
  const renderStatus = $('jr-render-status');
  const sceneHeading = $('jr-scene-heading');
  const sceneHelp = $('jr-scene-help');
  const viewControls = [...root.querySelectorAll('[data-jr-action]')];
  const fullscreenButton = $('jr-fullscreen');
  const playButton = $('jr-play');
  const backButton = $('jr-back');
  const forwardButton = $('jr-forward');
  const scrub = $('jr-scrub');
  const timeOutput = $('jr-time');
  const snapshotStatus = $('jr-snapshot-status');
  const videos = $('jr-videos');
  const detailKind = $('jr-detail-kind');
  const detailName = $('jr-detail-name');
  const detailText = $('jr-detail-text');
  const detailList = $('jr-detail-list');
  const sourcesWrap = $('jr-detail-sources-wrap');
  const sourcesList = $('jr-detail-sources');
  const lists = {
    vehicles: [$('jr-vehicle-list'), $('jr-vehicle-count')],
    incidents: [$('jr-incident-list'), $('jr-incident-count')],
    cameras: [$('jr-camera-list'), $('jr-camera-count')],
    gaps: [$('jr-gap-list'), $('jr-gap-count')],
    warnings: [$('jr-warning-list'), $('jr-warning-count')],
    laneVehicles: [$('jr-lane-vehicle-list'), $('jr-lane-vehicle-count')],
    queues: [$('jr-queue-list'), $('jr-queue-count')],
    forecasts: [$('jr-forecast-list'), $('jr-forecast-count')],
  };
  const sourceTitle = $('jr-source-title');
  const sourceText = $('jr-source-text');
  const sourceChip = $('jr-source-chip');
  const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)');

  let detail = null;           // normalized match set detail
  let snapshot = null;         // the snapshot on screen (null = cleared)
  let t = 0;
  let playing = false;
  let frame = 0;
  let lastFrameAt = 0;
  let lastVideoSync = 0;
  let selectedId = null;
  let renderer = null;
  let orientation = 'isometric';
  let layer = null;
  let conflictLayer = null;
  let laneLayer = null;
  let laneAnalyses = null;     // { setId, queueId, forecastId, ruleVersion, forecastVersion }
  let lanes = null;            // normalized lane states and estimates at the shown time
  let laneError = '';
  let analysis = null;         // { id, setId, ruleVersion, warnings } for the shown match set
  let conflicts = null;        // normalized conflict estimates at the shown time
  let conflictError = '';
  let detailController = null;
  let setToken = 0;
  const panels = new Map();    // sourceId → { video, message, status, camera, manual }
  let fetchCount = 0;

  const scheduler = createSnapshotScheduler({
    load: async ({ setId, time }, signal) => {
      fetchCount += 1;
      root.dataset.fetchCount = String(fetchCount);
      const wanted = analysis && analysis.setId === setId ? analysis.id : null;
      const laneIds = laneAnalyses && laneAnalyses.setId === setId ? laneAnalyses : null;
      const soft = promise => promise.catch(error => { if (error?.name === 'AbortError') throw error; return { error: error.message }; });
      const [body, conflictBody, queueBody, forecastBody] = await Promise.all([
        getJSON(`${api}/${encodeURIComponent(setId)}/snapshot?t=${time.toFixed(3)}`, signal),
        wanted
          ? getJSON(`${conflictApi}/${encodeURIComponent(wanted)}/at?t=${time.toFixed(3)}`, signal)
            .catch(error => { if (error?.name === 'AbortError') throw error; return { error: error.message }; })
          : Promise.resolve(null),
        laneIds?.queueId ? soft(getJSON(`${queueApi}/${encodeURIComponent(laneIds.queueId)}/at?t=${time.toFixed(3)}`, signal)) : Promise.resolve(null),
        laneIds?.forecastId ? soft(getJSON(`${forecastApi}/${encodeURIComponent(laneIds.forecastId)}/at?t=${time.toFixed(3)}`, signal)) : Promise.resolve(null),
      ]);
      return { setId, body, conflictBody, queueBody, forecastBody };
    },
    onStart: () => { root.dataset.snapshotState = 'loading'; },
    onResult: ({ setId, body: data, conflictBody, queueBody, forecastBody }, request) => {
      if (!detail || setId !== detail.id) return;
      let parsed;
      try { parsed = normalizeSnapshot(data); } catch (error) { return snapshotFailed(error.message); }
      // While playing, a reply for a time we have already left is not shown.
      if (Math.abs(parsed.t - t) > (playing ? PLAY_TOLERANCE_S : 0.05) && Math.abs(request.time - t) > 0.05) return;
      showSnapshot(parsed, conflictBody, queueBody, forecastBody);
    },
    onError: error => snapshotFailed(error.message),
  });

  /* ---------- fetching ---------- */

  async function getJSON(url, signal) {
    let response;
    try {
      response = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' }, signal });
    } catch (error) {
      if (error?.name === 'AbortError') throw error;
      throw new Error('The server could not be reached. Check the connection and try again.');
    }
    let data = null;
    try { data = await response.json(); } catch (_) { data = null; }
    if (!response.ok) {
      const fallbackSentence = response.status === 404 ? 'This match set was not found.'
        : response.status === 401 || response.status === 403 ? 'You do not have access to this match set.'
          : `The server could not answer (status ${response.status}).`;
      throw new Error(errorSentence(data, fallbackSentence));
    }
    if (data === null) throw new Error('The server sent a reply that could not be read.');
    return data;
  }

  function showError(message) {
    errorText.textContent = message;
    errorBox.hidden = !message;
  }

  /* ---------- match sets ---------- */

  async function loadSets() {
    try {
      const sets = normalizeMatchSetList(await getJSON(api));
      setSelect.replaceChildren();
      if (!sets.length) {
        setSelect.append(new Option('No match sets', ''));
        setSelect.disabled = true;
        setHelp.textContent = 'There are no match sets yet.';
        empty.hidden = false;
        root.dataset.renderState = 'empty';
        return;
      }
      for (const item of sets) {
        const parts = [item.name];
        if (item.cameras) parts.push(`${item.cameras} camera${item.cameras === 1 ? '' : 's'}`);
        if (item.range) parts.push(`${formatSeconds(item.range.end - item.range.start)} common time`);
        setSelect.append(new Option(parts.join(' · '), item.id));
      }
      setSelect.disabled = false;
      setHelp.textContent = `${sets.length} match set${sets.length === 1 ? '' : 's'}. Changing the set clears the scene.`;
      const params = new URLSearchParams(location.search);
      const wanted = params.get('set');
      const initial = sets.some(item => item.id === wanted) ? wanted : sets[0].id;
      setSelect.value = initial;
      const time = Number(params.get('t'));
      loadDetail(initial, params.get('t') !== null && Number.isFinite(time) ? time : null);
    } catch (error) {
      setSelect.replaceChildren(new Option('Match sets unavailable', ''));
      setSelect.disabled = true;
      setHelp.textContent = 'The match sets could not be loaded.';
      showError(error.message);
      root.dataset.renderState = 'error';
    }
  }

  async function loadDetail(id, initialTime = null) {
    const token = ++setToken;
    pause();
    scheduler.cancel();
    detailController?.abort();
    detailController = new AbortController();
    clearScene('Loading the match set…');
    showError('');
    detail = null;
    selectedId = null;
    resetDetail();
    teardownVideos();
    root.dataset.renderState = 'loading';
    root.dataset.setId = id;
    setControlsEnabled(false);
    try {
      const data = normalizeDetail(await getJSON(`${api}/${encodeURIComponent(id)}`, detailController.signal));
      if (token !== setToken) return;
      detail = data;
      const params = new URLSearchParams(location.search);
      params.set('set', id);
      params.delete('t');
      history.replaceState(null, '', `${location.pathname}?${params}`);
      applySource();
      body.hidden = false;
      empty.hidden = true;
      sceneHeading.textContent = detail.name;
      updateOrientationLabel();
      buildScene();
      buildVideos();
      renderCameraList();
      await loadAnalysis(id, detailController.signal);
      await loadLaneAnalyses(id, detailController.signal);
      if (token !== setToken) return;
      if (!detail.range) {
        setScrubRange(0, 0);
        snapshotStatus.textContent = 'This match set has no common time range. There is nothing to play.';
        root.dataset.renderState = root.dataset.renderState === 'unavailable' ? 'unavailable' : 'no-time';
        return;
      }
      setScrubRange(detail.range.start, detail.range.end);
      setControlsEnabled(true);
      const start = initialTime !== null ? clampTime(initialTime) : detail.range.start;
      seek(start);
    } catch (error) {
      if (error?.name === 'AbortError' || token !== setToken) return;
      body.hidden = true;
      empty.hidden = false;
      emptyHeading.textContent = 'Match set unavailable';
      emptyText.textContent = 'Choose another match set or reload the page.';
      showError(error.message);
      root.dataset.renderState = 'error';
    }
  }

  function applySource() {
    const simulated = detail.source.simulated;
    sourceTitle.textContent = simulated ? 'Simulated camera recordings.' : `${detail.source.label}.`;
    sourceText.textContent = simulated
      ? 'The videos are rendered scenes. Positions are estimates mapped from detections in those videos.'
      : 'Positions are estimates mapped from camera detections.';
    sourceChip.textContent = simulated ? 'Simulated footage' : 'Recorded playback';
    root.dataset.source = simulated ? 'simulated' : 'recorded';
  }

  /* ---------- scene ---------- */

  function buildScene() {
    layer = null;
    conflictLayer = null;
    laneLayer = null;
    renderer?.dispose();
    renderer = null;
    // A fresh canvas per match set: the old WebGL state never carries over.
    const old = $('jr-canvas');
    const canvas = old.cloneNode(true);
    old.replaceWith(canvas);
    const objectCount = detail.layout.roads.length + detail.layout.buildings.length + detail.layout.zones.length;
    if (!objectCount) return setRender('empty', 'This match set has no road layout to draw. The lists and footage still work.');
    try {
      renderer = createJunctionRenderer({
        canvas,
        data: { layout: detail.layout, vehicles: [], incidents: [] },
        onSelect: id => select(id, { fromScene: true }),
        onStatus: ({ state }) => setRender(state === 'ready' ? 'ready' : 'unavailable',
          state === 'ready' ? readyMessage() : 'The 3D view is unavailable. Use the position list, the details and the footage.'),
      });
      renderer.setOrientation(orientation);
      layer = attachRecordedLayer(renderer);
      layer?.setZones(detail.layout.zones);
      conflictLayer = attachConflictLayer(renderer);
      laneLayer = attachLaneLayer(renderer);
      laneLayer?.setZones(detail.layout.zones);
      syncViewState();
    } catch (_) {
      renderer = null;
      layer = null;
      setRender('unavailable', 'The 3D view is unavailable in this browser. Use the position list, the details and the footage.');
    }
  }

  function readyMessage() {
    return `${detail?.source.simulated ? 'Simulated footage' : 'Recorded playback'}. ${detail?.cameras.length || 0} camera${detail?.cameras.length === 1 ? '' : 's'} in this match set.`;
  }

  function setRender(state, message) {
    const ready = state === 'ready';
    if (root.dataset.renderState !== 'error') root.dataset.renderState = state;
    renderStatus.textContent = message;
    fallback.hidden = ready;
    stage.querySelector('canvas')?.setAttribute('aria-hidden', ready ? 'false' : 'true');
    for (const control of viewControls) control.disabled = !ready;
    if (!ready) {
      fallbackHeading.textContent = state === 'empty' ? 'No road layout' : '3D view unavailable';
      fallbackText.textContent = message;
    }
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

  function updateOrientationLabel() {
    const mode = orientation === 'overhead' ? 'Overhead' : 'Isometric';
    const version = detail?.layoutVersion;
    sceneHelp.textContent = `${mode} view · road plane in metres${version == null ? '' : ` · layout version ${version}`}`;
    $('jr-canvas')?.setAttribute('aria-label', `${mode} map with recorded vehicle positions`);
    for (const button of viewControls.filter(control => control.hasAttribute('aria-pressed'))) {
      button.setAttribute('aria-pressed', String(button.dataset.jrAction === orientation));
    }
  }

  for (const button of viewControls) {
    button.addEventListener('click', () => {
      if (!renderer) return;
      const action = button.dataset.jrAction;
      if (action === 'isometric' || action === 'overhead') {
        orientation = action;
        renderer.setOrientation(orientation);
        updateOrientationLabel();
        syncViewState();
        return;
      }
      const across = orientation === 'overhead' ? 0 : 3;
      if (action === 'zoom-in') renderer.zoom(1.2);
      else if (action === 'zoom-out') renderer.zoom(1 / 1.2);
      else if (action === 'pan-left') renderer.pan(-3, across);
      else if (action === 'pan-right') renderer.pan(3, -across);
      else if (action === 'pan-up') renderer.pan(-across, -3);
      else if (action === 'pan-down') renderer.pan(across, 3);
      else if (action === 'reset') renderer.reset();
      syncViewState();
      renderStatus.textContent = action === 'reset' ? 'Map view reset.' : 'Map view adjusted.';
    });
  }

  if (document.fullscreenEnabled) {
    fullscreenButton.hidden = false;
    fullscreenButton.addEventListener('click', async () => {
      try {
        if (document.fullscreenElement === root) await document.exitFullscreen();
        else await root.requestFullscreen();
      } catch (_) {
        setHelp.textContent = 'Full screen is unavailable in this browser.';
      }
    });
    document.addEventListener('fullscreenchange', () => {
      fullscreenButton.querySelector('span').textContent = document.fullscreenElement === root ? 'Exit full screen' : 'Full screen';
    });
  }

  /* ---------- time ---------- */

  function clampTime(value) {
    if (!detail?.range) return 0;
    return Math.min(detail.range.end, Math.max(detail.range.start, value));
  }

  function setScrubRange(min, max) {
    scrub.min = String(min);
    scrub.max = String(max);
    scrub.value = String(min);
  }

  function setControlsEnabled(enabled) {
    for (const control of [playButton, backButton, forwardButton, scrub]) control.disabled = !enabled;
  }

  function writeTime() {
    const text = detail?.range ? `${formatSeconds(t)} of ${formatSeconds(detail.range.end)}` : '–';
    timeOutput.textContent = text;
    scrub.setAttribute('aria-valuetext', `${t.toFixed(1)} seconds common time`);
    root.dataset.time = t.toFixed(3);
  }

  /** Jump to a time: the old markers go at once, then the new snapshot is requested. */
  function seek(value) {
    if (!detail?.range) return;
    t = clampTime(value);
    scrub.value = String(t);
    writeTime();
    clearScene(`Loading positions at ${formatSeconds(t)}…`);
    scheduler.request({ setId: detail.id, time: t, replace: true });
    for (const panel of panels.values()) panel.manual = false;
    syncVideos(true);
  }

  function tick() {
    if (!playing) return;
    const now = performance.now();
    const elapsed = Math.min(0.25, (now - lastFrameAt) / 1000);
    lastFrameAt = now;
    t = clampTime(t + elapsed);
    scrub.value = String(t);
    writeTime();
    // Markers for a time we have left by more than the tolerance are not kept on screen.
    if (snapshot && Math.abs(snapshot.t - t) > PLAY_TOLERANCE_S) clearScene(`Waiting for positions at ${formatSeconds(t)}…`);
    scheduler.request({ setId: detail.id, time: t });
    if (now - lastVideoSync > 250) { lastVideoSync = now; syncVideos(false); }
    if (t >= detail.range.end) { pause(); return; }
    frame = setTimeout(tick, 40);
  }

  function play() {
    if (!detail?.range || playing) return;
    if (t >= detail.range.end) seek(detail.range.start);
    playing = true;
    for (const panel of panels.values()) panel.manual = false;
    playButton.textContent = 'Pause';
    playButton.setAttribute('aria-pressed', 'true');
    root.dataset.playing = 'true';
    lastFrameAt = performance.now();
    lastVideoSync = 0;
    frame = setTimeout(tick, 40);
  }

  function pause() {
    if (!playing) return;
    playing = false;
    clearTimeout(frame);
    playButton.textContent = 'Play';
    playButton.setAttribute('aria-pressed', 'false');
    root.dataset.playing = 'false';
    for (const panel of panels.values()) panel.video.pause();
    syncVideos(true);
    scheduler.request({ setId: detail.id, time: t, replace: true });
  }

  playButton.addEventListener('click', () => (playing ? pause() : play()));
  backButton.addEventListener('click', () => { pause(); seek(t - 1); });
  forwardButton.addEventListener('click', () => { pause(); seek(t + 1); });
  scrub.addEventListener('input', () => { pause(); seek(Number(scrub.value)); });
  setSelect.addEventListener('change', () => { if (setSelect.value) loadDetail(setSelect.value); });

  /* ---------- snapshot display ---------- */

  function clearScene(message) {
    snapshot = null;
    conflicts = null;
    lanes = null;
    layer?.clear();
    conflictLayer?.clear();
    laneLayer?.clear();
    undecidedList.replaceChildren();
    undecidedCount.textContent = '0';
    for (const [list, count] of Object.values(lists)) {
      if (list === lists.cameras[0] && detail) continue;
      list.replaceChildren();
      count.textContent = '0';
    }
    if (message !== undefined) snapshotStatus.textContent = message;
    root.dataset.markerCount = '0';
    root.dataset.snapshotT = '';
    if (selectedId && !detail?.cameras.some(camera => camera.sourceId === selectedId)) renderDetail();
  }

  function snapshotFailed(message) {
    root.dataset.snapshotState = 'error';
    clearScene();
    snapshotStatus.textContent = `Positions at ${formatSeconds(t)} could not be loaded. ${message}`;
  }

  const names = new Map();
  function shortName(vehicle) {
    const match = /^cam:(.+):track:(\d+)$/.exec(vehicle.id);
    if (match) {
      const camera = detail?.cameras.find(item => item.sourceId === match[1]);
      return { short: `T${match[2]}`, long: `${camera?.name || 'Camera'} track ${match[2]}` };
    }
    const tail = vehicle.id.length > 8 ? vehicle.id.slice(-6) : vehicle.id;
    return { short: tail, long: `Vehicle ${vehicle.id}` };
  }

  function showSnapshot(value, conflictBody = null, queueBody = null, forecastBody = null) {
    snapshot = value;
    conflicts = null;
    conflictError = '';
    lanes = null;
    laneError = queueBody?.error || forecastBody?.error || '';
    if (!laneError && (queueBody || forecastBody)) {
      try { lanes = normalizeLanesAt(queueBody, forecastBody); } catch (error) { laneError = error.message; }
    }
    laneLayer?.show(lanes);
    root.dataset.laneState = lanes ? 'ready' : laneAnalyses?.queueId ? 'error' : 'none';
    if (conflictBody && conflictBody.error) conflictError = conflictBody.error;
    else if (conflictBody) {
      try { conflicts = normalizeConflictsAt(conflictBody); } catch (error) { conflictError = error.message; }
    }
    conflictLayer?.show(conflicts, conflictVehicleIds(conflicts));
    root.dataset.snapshotState = 'ready';
    root.dataset.snapshotT = value.t.toFixed(3);
    root.dataset.markerCount = String(value.vehicles.length);
    names.clear();
    const labels = new Map();
    for (const vehicle of value.vehicles) {
      const name = shortName(vehicle);
      names.set(vehicle.id, name.long);
      labels.set(vehicle.id, name.short);
    }
    layer?.show(value, labels);
    layer?.select(selectedId);
    renderLists();
    renderDetail();
    const stale = value.cameras.filter(camera => camera.status === 'stale');
    const parts = [];
    parts.push(value.vehicles.length
      ? `${value.vehicles.length} vehicle position${value.vehicles.length === 1 ? '' : 's'} at ${formatSeconds(value.t)}.`
      : `No vehicle positions at ${formatSeconds(value.t)}.`);
    if (stale.length) parts.push(`${stale.map(camera => cameraName(camera.sourceId, camera.name)).join(' and ')} ${stale.length === 1 ? 'has' : 'have'} no new observations. Shown as stale.`);
    if (value.dropped) parts.push(`${value.dropped} position${value.dropped === 1 ? ' was' : 's were'} invalid and not drawn.`);
    snapshotStatus.textContent = parts.join(' ');
    for (const camera of value.cameras) updatePanelStatus(camera);
  }

  function cameraName(sourceId, fallbackName = '') {
    return detail?.cameras.find(camera => camera.sourceId === sourceId)?.name || fallbackName || `Camera ${sourceId}`;
  }

  function listButton(id, kind, title, lines, extraClass = '') {
    const item = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = `junction-object ${extraClass}`.trim();
    button.dataset.id = id;
    button.dataset.testid = `jr-item-${id}`;
    button.setAttribute('aria-pressed', String(id === selectedId));
    const kindLine = document.createElement('span');
    kindLine.className = 'junction-object-kind';
    kindLine.textContent = kind;
    const strong = document.createElement('strong');
    strong.textContent = title;
    button.append(kindLine, strong);
    for (const line of lines) {
      const span = document.createElement('span');
      span.className = 'junction-object-position';
      span.textContent = line;
      button.append(span);
    }
    button.addEventListener('click', () => select(id));
    item.append(button);
    return item;
  }

  function emptyItem(text) {
    const item = document.createElement('li');
    item.className = 'junction-empty';
    item.textContent = text;
    return item;
  }

  function fill(key, items, emptyText) {
    const [list, count] = lists[key];
    const focused = list.contains(document.activeElement) ? document.activeElement.dataset.id : null;
    list.replaceChildren(...(items.length ? items : [emptyItem(emptyText)]));
    count.textContent = String(items.length);
    if (focused) list.querySelector(`[data-id="${CSS.escape(focused)}"]`)?.focus();
  }

  function renderLists() {
    if (!snapshot) return;
    fill('vehicles', snapshot.vehicles.map(vehicle => listButton(vehicle.id,
      STATUS_WORDS[vehicle.status] + (vehicle.stale ? ' · stale' : ''),
      `${names.get(vehicle.id)} · ${vehicle.label}`,
      [`X ${vehicle.road[0].toFixed(1)} m · Z ${vehicle.road[1].toFixed(1)} m · ± ${formatMetres(vehicle.radius)}`,
        `Seen ${formatSeconds(vehicle.age)} ago · ${vehicle.sources.length} camera source${vehicle.sources.length === 1 ? '' : 's'}`],
      `jr-object--${vehicle.status}${vehicle.stale ? ' jr-object--stale' : ''}`)), 'No vehicle positions at this time.');
    fill('incidents', snapshot.incidents.map(incident => listButton(incident.id, `Incident · ${incident.state.replace(/_/g, ' ')}`,
      `Incident ${incident.id.slice(0, 8)}`, [incident.kind === 'possible_conflict' ? 'Possible conflict' : zoneName(incident.zoneId)])), 'No incidents at this time.');
    fill('gaps', snapshot.gaps.map(gap => {
      const item = document.createElement('li');
      item.className = 'jr-gap';
      item.textContent = `${cameraName(gap.sourceId)} track ${gap.trackId ?? '?'}: no observation since ${formatSeconds(gap.since)}.`;
      return item;
    }), 'No track gaps at this time.');
    renderCameraList();
    renderConflicts();
    renderLanes();
  }

  /* ---------- lane states and forecasts (phases 05 and 06) ---------- */

  async function loadLaneAnalyses(setId, signal) {
    laneAnalyses = null;
    laneStatus.textContent = 'Loading lane states…';
    try {
      const data = await getJSON(`${queueApi}?match_set=${encodeURIComponent(setId)}`, signal);
      const row = (Array.isArray(data.analyses) ? data.analyses : [])[0];
      if (!row?.id) {
        laneStatus.textContent = 'The queue rule has not been run on this match set. The phase 05 run script does this.';
        return;
      }
      laneAnalyses = { setId, queueId: String(row.id), ruleVersion: String(row.rule_version || ''), obstructions: Number(row.obstruction_count) || 0 };
      const forecasts = await getJSON(forecastApi, signal);
      const match = (forecasts.analyses || []).find(item => String(item.queue_analysis_id) === laneAnalyses.queueId);
      if (match) {
        laneAnalyses.forecastId = String(match.id);
        laneAnalyses.forecastVersion = String(match.rule_version || '');
      }
      root.dataset.queueAnalysisId = laneAnalyses.queueId;
      root.dataset.forecastAnalysisId = laneAnalyses.forecastId || '';
      laneStatus.textContent = `Queue rule ${laneAnalyses.ruleVersion}: ${laneAnalyses.obstructions} obstruction${laneAnalyses.obstructions === 1 ? '' : 's'} in this match set.`
        + (match ? ` Forecasts ${laneAnalyses.forecastVersion}: estimates use only observations up to the shown time.` : ' No forecast has been run yet.');
    } catch (error) {
      if (error?.name === 'AbortError') throw error;
      laneStatus.textContent = `Lane states could not be loaded. ${error.message}`;
    }
  }

  function renderLegend() {
    const legend = $('jr-lane-legend');
    if (!legend || legend.childElementCount) return;
    for (const item of LEGEND) {
      const li = document.createElement('li');
      const swatch = document.createElement('span');
      swatch.className = `jr-swatch jr-swatch--${item.mark}`;
      swatch.style.setProperty('--swatch', `var(${item.role})`);
      swatch.setAttribute('aria-hidden', 'true');
      li.append(swatch, document.createTextNode(item.words));
      legend.append(li);
    }
  }

  function renderLanes() {
    renderLegend();
    if (!laneAnalyses?.queueId) {
      for (const key of ['laneVehicles', 'queues', 'forecasts']) fill(key, [], 'The queue rule has not been run on this match set.');
      return;
    }
    if (!lanes) {
      const words = laneError ? `Lane states at ${formatSeconds(t)} could not be loaded. ${laneError}` : 'Waiting for lane states at this time.';
      for (const key of ['laneVehicles', 'queues', 'forecasts']) fill(key, [], words);
      return;
    }
    const shown = lanes.vehicles.filter(vehicle => vehicle.state !== 'moving' || vehicle.emergency);
    fill('laneVehicles', shown.map(vehicle => listButton(vehicle.id,
      `${vehicle.stateLabel}${vehicle.emergency ? ' · emergency vehicle (detected)' : ''}`,
      `${vehicleName(vehicle.id)} · ${vehicle.label}`,
      [vehicle.reason || '—', vehicle.lane ? `Lane ${vehicle.lane}` : 'Not on a mapped lane'],
      `jr-object--lane-${vehicle.state}`)),
    `No stopped or emergency vehicle at ${formatSeconds(t)}. ${lanes.vehicles.length} moving.`);
    const queueItems = lanes.queues.filter(item => item.isQueue || ['obstruction', 'blocked_access'].includes(item.headState)).map(item => {
      const li = document.createElement('li');
      li.className = 'jr-lane-row';
      li.textContent = `${item.lane}: ${item.vehicles} vehicle${item.vehicles === 1 ? '' : 's'}${item.lengthM !== null ? `, ${item.lengthM.toFixed(0)} m` : ''} · head ${item.headStateLabel.toLowerCase()} (${item.reason || 'no reason'}).`;
      return li;
    });
    fill('queues', queueItems, `No queue at ${formatSeconds(t)}.`);
    const rows = [];
    for (const item of lanes.forecasts) {
      if (!lanes.queues.some(queueRow => queueRow.isQueue && queueRow.lane === item.lane)) continue;
      const li = document.createElement('li');
      li.className = 'jr-lane-row';
      li.textContent = `${item.lane}: ${forecastWords(item)}`;
      rows.push(li);
    }
    for (const zone of lanes.zones) {
      if (zone.state === 'clear') continue;
      const li = document.createElement('li');
      li.className = `jr-lane-row jr-lane-row--${zone.state}`;
      li.textContent = `${zoneName(zone.id)}: ${ZONE_WORDS[zone.state]}${zone.causes.length ? ` (${zone.causes.join(', ').replace(/_/g, ' ')})` : ''}.`;
      rows.push(li);
    }
    for (const item of lanes.arrivals) {
      const li = document.createElement('li');
      li.className = 'jr-lane-row jr-lane-row--emergency';
      li.textContent = arrivalWords(item);
      rows.push(li);
    }
    for (const item of lanes.spillback) {
      const li = document.createElement('li');
      li.className = 'jr-lane-row jr-lane-row--warning';
      li.textContent = `Spillback warning ${item.id} on ${item.lane}: raised ${formatSeconds(item.raisedAt)}, reaches ${item.zoneName} in ${item.label || '?'} (estimate)${item.open ? '' : `; ended ${formatSeconds(item.endAt)}`}.`;
      rows.push(li);
    }
    for (const item of lanes.emergencyWarnings) {
      const li = document.createElement('li');
      li.className = 'jr-lane-row jr-lane-row--warning';
      li.textContent = `Emergency access warning ${item.id}: raised ${formatSeconds(item.raisedAt)}; ${item.zoneName} ${item.zoneState === 'blocked' ? 'blocked' : 'at risk'}, arrival in about ${item.seconds === null ? '?' : item.seconds.toFixed(0)} s (estimate).`;
      rows.push(li);
    }
    fill('forecasts', rows, lanes.hasForecast ? `No forecast or warning at ${formatSeconds(t)}.` : 'No forecast has been run on this queue analysis.');
  }

  /* ---------- possible conflicts (phase 04) ---------- */

  function csrfToken() {
    const match = /(?:^|;\s*)csrftoken=([^;]+)/.exec(document.cookie);
    return match ? decodeURIComponent(match[1]) : '';
  }

  async function loadAnalysis(setId, signal) {
    analysis = null;
    conflictRun.hidden = true;
    conflictStatus.textContent = 'Loading the conflict rule…';
    root.dataset.analysisId = '';
    try {
      const data = await getJSON(`${conflictApi}?match_set=${encodeURIComponent(setId)}`, signal);
      const row = (Array.isArray(data.analyses) ? data.analyses : [])[0];
      if (row && row.id) {
        analysis = { id: String(row.id), setId, ruleVersion: String(row.rule_version || ''), warnings: Number(row.warning_count) || 0 };
        root.dataset.analysisId = analysis.id;
        conflictStatus.textContent = `Conflict rule ${analysis.ruleVersion}: ${analysis.warnings} warning${analysis.warnings === 1 ? '' : 's'} in this match set. The list shows warnings already raised at this time.`;
      } else {
        conflictStatus.textContent = 'The conflict rule has not been run on this match set.';
        conflictRun.hidden = false;
      }
    } catch (error) {
      if (error?.name === 'AbortError') throw error;
      conflictStatus.textContent = `The conflict rule results could not be loaded. ${error.message}`;
    }
  }

  conflictRun.addEventListener('click', async () => {
    if (!detail) return;
    conflictRun.disabled = true;
    conflictStatus.textContent = 'Running the conflict rule on this match set…';
    try {
      const response = await fetch(conflictApi, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
        body: JSON.stringify({ match_set_id: detail.id }),
      });
      let data = null;
      try { data = await response.json(); } catch (_) { data = null; }
      if (!response.ok) throw new Error(errorSentence(data, `The server could not run the rule (status ${response.status}).`));
      await loadAnalysis(detail.id);
      seek(t);
    } catch (error) {
      conflictStatus.textContent = `The conflict rule could not run. ${error.message}`;
    } finally {
      conflictRun.disabled = false;
    }
  });

  function vehicleName(id) {
    const vehicle = snapshot?.vehicles.find(item => item.id === id);
    if (vehicle) return names.get(id) || shortName(vehicle).long;
    return shortName({ id }).long;
  }

  function renderConflicts() {
    if (!analysis) {
      fill('warnings', [], 'The conflict rule has not been run on this match set.');
      return;
    }
    if (!conflicts) {
      fill('warnings', [], conflictError ? `Conflict estimates at ${formatSeconds(t)} could not be loaded. ${conflictError}` : 'Waiting for conflict estimates at this time.');
      return;
    }
    const raised = new Set(conflicts.warnings.map(item => item.pair));
    const items = conflicts.warnings.map(item => listButton(`warning:${item.id}`,
      `Warning · ${item.incident ? item.incident.stateLabel : 'no incident'}`,
      `Possible conflict · ${item.labels.join(' × ')}`,
      [`Raised at ${formatSeconds(item.raisedAt)}${item.closest && item.closest.gap !== null ? ` · closest predicted gap ${formatMetres(item.closest.gap)}` : ''}`,
        item.endAt !== null ? `Ends at ${formatSeconds(item.endAt)}${item.clearance.clearFrom !== null ? ' · observed clear' : ' · clearance not observed'}` : 'Still open in the recording'],
      'jr-object--conflict'));
    for (const pair of conflicts.pairs) {
      if (pair.status !== 'conflict' || raised.has(pair.key)) continue;
      items.push(listButton(`pair:${pair.key}`, 'Estimate · not yet a warning',
        `${vehicleName(pair.a)} × ${vehicleName(pair.b)}`,
        [`Predicted gap ${formatMetres(pair.gap)} in ${formatSeconds(pair.timeToClosest)}`, 'A warning needs 0.5 s of repeated estimates.'],
        'jr-object--estimate'));
    }
    fill('warnings', items, `No possible conflict is estimated at ${formatSeconds(t)}.`);
    const summary = undecidedSummary(conflicts);
    undecidedList.replaceChildren(...(summary.length ? summary.map(row => {
      const item = document.createElement('li');
      item.textContent = `${row.count} pair${row.count === 1 ? '' : 's'} · ${row.words}`;
      return item;
    }) : [emptyItem('Every pair present at this time was decided.')]));
    undecidedCount.textContent = String(summary.reduce((total, row) => total + row.count, 0));
  }

  function conflictVehicle(id) {
    return conflicts?.vehicles.find(item => item.id === id) || null;
  }

  function describeVehicle(id) {
    const item = conflictVehicle(id);
    const name = `${vehicleName(id)}${item ? ` · ${item.label}` : ''}`;
    if (!item) return [name, 'No estimate at this time.', ''];
    const last = item.trail[item.trail.length - 1];
    const measured = last
      ? `Measured: last camera position X ${last.road[0].toFixed(1)} m, Z ${last.road[1].toFixed(1)} m at ${formatSeconds(last.t)}.`
      : 'Measured: no camera position in the last 3 s.';
    const estimated = item.ok
      ? `Estimated: ${item.moving ? `${item.speed.toFixed(1)} m/s ± ${(item.sigmaVelocity ?? 0).toFixed(1)} m/s` : 'stopped'}, position ± ${formatMetres(item.sigma)}, from ${item.observations ?? '?'} observations between ${formatSeconds(item.interval?.[0])} and ${formatSeconds(item.interval?.[1])}.`
      : `Estimated: none. ${item.reason}.`;
    return [name, measured, estimated];
  }

  function addVehicleSources(ids) {
    sourcesWrap.hidden = false;
    let added = 0;
    for (const id of ids) {
      const vehicle = snapshot?.vehicles.find(item => item.id === id);
      for (const source of vehicle?.sources || []) { sourcesList.append(sourceItem(source)); added += 1; }
    }
    if (!added) sourcesList.append(emptyItem('No camera position is shown for these vehicles at this time.'));
  }

  function renderWarningDetail(item) {
    detailKind.textContent = 'Possible conflict · estimate';
    setTitle(`Possible conflict · ${item.labels.join(' × ')}`);
    detailText.textContent = item.explanation || 'A possible conflict was estimated.';
    detailText.classList.add('jr-explanation');
    addDetail('First estimate', formatSeconds(item.firstConflict));
    addDetail('Warning raised', `${formatSeconds(item.raisedAt)} (after 0.5 s of repeated estimates)`);
    if (item.closest) addDetail('Closest predicted gap', `${formatMetres(item.closest.gap)} at about ${formatSeconds(item.closest.at)}`);
    addDetail('Warning ended', item.endAt === null ? 'not yet' : `${formatSeconds(item.endAt)} · ${item.clearance.reason || 'no reason given'}`);
    addDetail('Observed clear from', item.clearance.clearFrom === null ? 'Not observed for this warning. Leaving view or the end of the footage never counts as clearance.' : formatSeconds(item.clearance.clearFrom));
    for (const [index, id] of item.vehicleIds.entries()) {
      const [name, measured, estimated] = describeVehicle(id);
      addDetail(`Vehicle ${index + 1}`, `${name}. ${measured} ${estimated}`.trim());
    }
    addDetail('Incident', item.incident ? `${item.incident.stateLabel} · ${item.incident.id}` : 'Not recorded');
    addVehicleSources(item.vehicleIds);
    if (item.incident?.url) {
      const li = document.createElement('li');
      const link = document.createElement('a');
      link.className = 'a-btn a-btn--sm';
      link.href = item.incident.url;
      link.textContent = 'Review this warning';
      link.dataset.testid = 'jr-warning-incident';
      link.setAttribute('aria-label', `Review warning ${item.incident.id} in incident review`);
      li.append(link);
      sourcesList.prepend(li);
    }
  }

  function renderPairDetail(pair) {
    detailKind.textContent = `${PAIR_STATUS_WORDS[pair.status]} · estimate`;
    setTitle(`${vehicleName(pair.a)} × ${vehicleName(pair.b)}`);
    detailText.textContent = pair.explanation || REASON_WORDS[pair.code] || pair.reason;
    detailText.classList.add('jr-explanation');
    if (pair.gap !== null) addDetail('Predicted gap', `${formatMetres(pair.gap)} in ${formatSeconds(pair.timeToClosest)} (threshold 0.5 m + ${formatMetres(pair.margin)} uncertainty)`);
    for (const [index, id] of [pair.a, pair.b].entries()) {
      const [name, measured, estimated] = describeVehicle(id);
      addDetail(`Vehicle ${index + 1}`, `${name}. ${measured} ${estimated}`.trim());
    }
    addDetail('Status', 'Not a warning yet. A warning needs 0.5 s of repeated estimates.');
    addVehicleSources([pair.a, pair.b]);
  }

  function zoneName(id) {
    return detail?.layout.zones.find(zone => zone.id === id)?.name || (id ? `Zone ${id}` : 'Zone unknown');
  }

  function cameraState(sourceId) {
    return snapshot?.cameras.find(camera => camera.sourceId === sourceId) || null;
  }

  function renderCameraList() {
    if (!detail) return;
    fill('cameras', detail.cameras.map(camera => {
      const state = cameraState(camera.sourceId);
      const status = state ? CAMERA_STATUS_WORDS[state.status] : 'Unknown';
      return listButton(camera.sourceId, `Camera · ${status}`, camera.name, [
        `Check error ${camera.rmsCheck === null ? 'unknown' : formatMetres(camera.rmsCheck, 2)}${camera.calibrationStatus === 'needs_review' ? ' · needs review' : ''}`,
        `Clock offset ${formatSigned(camera.offset)}${camera.residual !== null ? ` ± ${camera.residual.toFixed(2)} s` : ''}`,
      ], state?.status === 'stale' ? 'jr-object--stale' : '');
    }), 'This match set has no cameras.');
  }

  /* ---------- selection and details ---------- */

  function select(id, { fromScene = false } = {}) {
    if (fromScene && detail) {
      // The road layout's own camera masts map onto the match set cameras when they share an id or name.
      const layoutCamera = detail.layout.cameras.find(camera => camera.id === id);
      if (layoutCamera) {
        const linked = detail.cameras.find(camera => camera.layoutCameraId === id || camera.sourceId === id || camera.name === layoutCamera.name);
        if (linked) id = linked.sourceId;
      }
    }
    selectedId = id;
    root.dataset.selectedId = id || '';
    renderer?.select(null);
    layer?.select(id);
    for (const button of root.querySelectorAll('.jr-objects [data-id]')) button.setAttribute('aria-pressed', String(button.dataset.id === id));
    renderDetail();
  }

  function resetDetail() {
    detailKind.textContent = 'Nothing selected';
    detailName.textContent = 'Choose a vehicle';
    detailText.textContent = 'Select a marker in the scene or a row in the position list.';
    detailList.replaceChildren();
    sourcesList.replaceChildren();
    sourcesWrap.hidden = true;
  }

  function addDetail(label, value) {
    const row = document.createElement('div');
    const term = document.createElement('dt');
    const definition = document.createElement('dd');
    term.textContent = label;
    definition.textContent = String(value);
    row.append(term, definition);
    detailList.append(row);
  }

  function setTitle(text) {
    if (detailName.textContent !== text) detailName.textContent = text;
  }

  function renderDetail() {
    detailText.classList.remove('jr-explanation');
    if (!selectedId || !detail) return resetDetail();
    detailList.replaceChildren();
    sourcesList.replaceChildren();
    sourcesWrap.hidden = true;
    const camera = detail.cameras.find(item => item.sourceId === selectedId);
    if (camera) return renderCameraDetail(camera);
    const layoutCamera = detail.layout.cameras.find(item => item.id === selectedId);
    if (layoutCamera) {
      detailKind.textContent = 'Camera position';
      setTitle(layoutCamera.name || layoutCamera.id);
      detailText.textContent = 'A camera mast from the road layout. It is not linked to a camera in this match set.';
      return;
    }
    const zone = detail.layout.zones.find(item => item.id === selectedId);
    if (zone) {
      detailKind.textContent = 'Protected zone';
      setTitle(zone.name || zone.id);
      detailText.textContent = zone.description || 'A protected area from the road layout.';
      return;
    }
    if (selectedId.startsWith('warning:')) {
      const item = conflicts?.warnings.find(entry => `warning:${entry.id}` === selectedId);
      if (item) return renderWarningDetail(item);
    }
    if (selectedId.startsWith('pair:')) {
      const pair = conflicts?.pairs.find(entry => `pair:${entry.key}` === selectedId);
      if (pair) return renderPairDetail(pair);
    }
    const incident = snapshot?.incidents.find(item => item.id === selectedId);
    if (incident) return renderIncidentDetail(incident);
    const vehicle = snapshot?.vehicles.find(item => item.id === selectedId);
    if (vehicle) return renderVehicleDetail(vehicle);
    detailKind.textContent = 'Not shown at this time';
    setTitle(names.get(selectedId) || `Item ${selectedId}`);
    detailText.textContent = snapshot
      ? `There is no position for this item at ${formatSeconds(t)}. Choose another time or another item.`
      : 'Waiting for positions at this time.';
  }

  function renderVehicleDetail(vehicle) {
    detailKind.textContent = STATUS_WORDS[vehicle.status];
    setTitle(names.get(vehicle.id) || vehicle.id);
    detailText.textContent = vehicle.status === 'matched'
      ? 'Two or more cameras likely saw this vehicle. This is an estimate, not proof of identity.'
      : vehicle.status === 'uncertain'
        ? 'The cameras could not tell which vehicle this is. The tracks are kept apart.'
        : 'Only one camera saw this vehicle at this time.';
    addDetail('Status', `${STATUS_WORDS[vehicle.status]}${vehicle.stale ? ' · stale' : ''}`);
    addDetail('Label', vehicle.label);
    addDetail('Position', `X ${vehicle.road[0].toFixed(1)} m · Z ${vehicle.road[1].toFixed(1)} m`);
    addDetail('Uncertainty', `± ${formatMetres(vehicle.radius)} (about 95 %)`);
    addDetail('Age', vehicle.age === null ? 'unknown' : `${formatSeconds(vehicle.age)} since the last observation${vehicle.stale ? '. Older than 0.5 s.' : ''}`);
    addDetail('Heading', vehicle.heading === null ? 'Unknown. It moved less than 0.5 m.' : `${Math.round((vehicle.heading * 180 / Math.PI + 360) % 360)}°`);
    sourcesWrap.hidden = false;
    if (!vehicle.sources.length) sourcesList.append(emptyItem('No camera source was sent for this position.'));
    for (const source of vehicle.sources) sourcesList.append(sourceItem(source));
  }

  function sourceItem(source) {
    const item = document.createElement('li');
    item.className = 'jr-source';
    const title = document.createElement('strong');
    title.textContent = source.cameraName || cameraName(source.sourceId);
    const facts = document.createElement('span');
    facts.className = 'jr-source-facts';
    facts.textContent = `Local time ${formatSeconds(source.pts)} · common ${formatSeconds(source.commonT)} · track ${source.trackId ?? '?'}${source.radius !== null ? ` · ± ${formatMetres(source.radius)}` : ''}`;
    const actions = document.createElement('div');
    actions.className = 'jr-source-actions';
    const show = document.createElement('button');
    show.type = 'button';
    show.className = 'a-btn a-btn--sm';
    show.textContent = 'Show in footage';
    show.dataset.testid = 'jr-show-in-footage';
    const panel = panels.get(source.sourceId);
    if (!panel || source.pts === null) {
      show.disabled = true;
      show.title = 'No footage for this camera.';
    }
    show.addEventListener('click', () => showInFootage(source));
    actions.append(show);
    for (const incident of incidentsForSource(snapshot?.incidents || [], source)) {
      if (!incident.url) continue;
      const link = document.createElement('a');
      link.className = 'a-btn a-btn--sm a-btn--ghost';
      link.href = incident.url;
      link.textContent = `Open incident ${String(incident.id).slice(0, 8)}`;
      link.setAttribute('aria-label', `Open incident ${incident.id} in incident review`);
      actions.append(link);
    }
    item.append(title, facts, actions);
    return item;
  }

  function renderIncidentDetail(incident) {
    detailKind.textContent = 'Incident';
    setTitle(`Incident ${incident.id}`);
    detailText.textContent = incident.kind === 'possible_conflict'
      ? 'A possible-conflict warning covers this time. Review it in incident review.'
      : 'An incident from the access rule is open at this time. Review it in incident review.';
    addDetail('State', incident.state.replace(/_/g, ' '));
    addDetail(incident.kind === 'possible_conflict' ? 'Kind' : 'Zone', incident.kind === 'possible_conflict' ? 'Possible conflict' : zoneName(incident.zoneId));
    if (incident.pts !== null) addDetail('Local time', formatSeconds(incident.pts));
    if (incident.sourceId) addDetail('Camera', cameraName(incident.sourceId));
    if (incident.url) {
      sourcesWrap.hidden = false;
      const item = document.createElement('li');
      const link = document.createElement('a');
      link.className = 'a-btn a-btn--sm';
      link.href = incident.url;
      link.textContent = 'Open in incident review';
      item.append(link);
      sourcesList.append(item);
    }
  }

  function renderCameraDetail(camera) {
    const state = cameraState(camera.sourceId);
    detailKind.textContent = 'Camera';
    setTitle(camera.name);
    detailText.textContent = state?.status === 'stale'
      ? `No new observations since ${formatSeconds(state.lastCommonT)}. Its markers are faded.`
      : state?.status === 'no_data' ? 'This camera has no footage at this time.' : 'This camera contributes positions at this time.';
    addDetail('Status', state ? CAMERA_STATUS_WORDS[state.status] : 'Unknown');
    if (state?.lastCommonT !== null && state?.lastCommonT !== undefined) addDetail('Last observation', `${formatSeconds(state.lastCommonT)} common time`);
    addDetail('Calibration', `${camera.calibrationVersion !== null ? `Version ${camera.calibrationVersion}` : 'Version unknown'}${camera.calibrationStatus ? ` · ${camera.calibrationStatus === 'needs_review' ? 'needs review' : camera.calibrationStatus}` : ''}`);
    addDetail('Check error (RMS)', camera.rmsCheck === null ? 'unknown' : formatMetres(camera.rmsCheck, 2));
    if (camera.reviewReason) addDetail('Review reason', camera.reviewReason);
    addDetail('Clock offset', `${formatSigned(camera.offset)}${camera.residual !== null ? ` ± ${camera.residual.toFixed(2)} s` : ''}${camera.alignmentMethod ? ` · ${camera.alignmentMethod.replace(/_/g, ' ')}` : ''}`);
  }

  /* ---------- footage ---------- */

  function teardownVideos() {
    for (const panel of panels.values()) {
      panel.video.pause();
      panel.video.removeAttribute('src');
      panel.video.load();
    }
    panels.clear();
    videos.replaceChildren();
  }

  function buildVideos() {
    teardownVideos();
    if (!detail.cameras.length) {
      const note = document.createElement('p');
      note.className = 'junction-empty jr-video-empty';
      note.textContent = 'This match set has no cameras.';
      videos.append(note);
      return;
    }
    for (const camera of detail.cameras) {
      const card = document.createElement('article');
      card.className = 'jr-video';
      card.dataset.sourceId = camera.sourceId;
      card.dataset.testid = `jr-video-${camera.sourceId}`;
      const head = document.createElement('div');
      head.className = 'jr-video-head';
      const title = document.createElement('h3');
      title.className = 'a-h3';
      title.tabIndex = -1;
      title.textContent = camera.name;
      const status = document.createElement('span');
      status.className = 'a-tag jr-video-status';
      status.textContent = 'Loading';
      head.append(title, status);
      const frameBox = document.createElement('div');
      frameBox.className = 'jr-video-frame';
      const video = document.createElement('video');
      video.muted = true;
      video.playsInline = true;
      video.preload = 'metadata';
      video.setAttribute('aria-label', `${camera.name} footage`);
      const message = document.createElement('p');
      message.className = 'jr-video-message';
      message.setAttribute('role', 'status');
      frameBox.append(video, message);
      const facts = document.createElement('dl');
      facts.className = 'jr-video-facts';
      const fact = (label, value) => {
        const row = document.createElement('div');
        const term = document.createElement('dt');
        const definition = document.createElement('dd');
        term.textContent = label;
        definition.textContent = value;
        row.append(term, definition);
        facts.append(row);
        return definition;
      };
      const local = fact('Local time', '–');
      fact('Clock offset', camera.offsetKnown ? `${formatSigned(camera.offset)}${camera.residual !== null ? ` ± ${camera.residual.toFixed(2)} s` : ' · error unknown'}` : 'Unknown. Treated as 0 s.');
      fact('Calibration check', `${camera.rmsCheck === null ? 'unknown' : `${formatMetres(camera.rmsCheck, 2)} RMS`}${camera.calibrationStatus === 'needs_review' ? ' · needs review' : ''}`);
      const panel = { camera, video, message, status, local, card, title, manual: false, ready: false, failed: false };
      if (camera.contentUrl) {
        video.addEventListener('loadedmetadata', () => {
          panel.ready = true;
          if (camera.duration === null && Number.isFinite(video.duration)) camera.duration = video.duration;
          syncPanel(panel, true);
        });
        video.addEventListener('error', () => {
          panel.failed = true;
          showPanelMessage(panel, 'The footage could not be loaded.');
          status.textContent = 'Unavailable';
        });
        video.src = camera.contentUrl;
      } else {
        panel.failed = true;
        showPanelMessage(panel, 'No footage is stored for this camera.');
        status.textContent = 'Unavailable';
      }
      card.append(head, frameBox, facts);
      videos.append(card);
      panels.set(camera.sourceId, panel);
    }
  }

  function showPanelMessage(panel, text) {
    panel.message.textContent = text;
    panel.message.hidden = !text;
    panel.video.classList.toggle('jr-video--hidden', Boolean(text));
    panel.card.dataset.footage = text ? 'none' : 'shown';
  }

  function syncPanel(panel, exact) {
    if (panel.failed || panel.manual) return;
    const local = footageTime(t, panel.camera.offset, panel.camera.duration);
    panel.local.textContent = local === null ? 'Outside this footage' : formatSeconds(local);
    if (local === null) {
      panel.video.pause();
      showPanelMessage(panel, 'No footage at this time.');
      return;
    }
    showPanelMessage(panel, '');
    if (!panel.ready) return;
    if (playing) {
      if (Math.abs(panel.video.currentTime - local) > 0.3) panel.video.currentTime = local;
      if (panel.video.paused) panel.video.play().catch(() => {});
    } else if (exact || Math.abs(panel.video.currentTime - local) > 0.02) {
      panel.video.currentTime = local;
    }
  }

  function syncVideos(exact) {
    for (const panel of panels.values()) syncPanel(panel, exact);
  }

  function updatePanelStatus(cameraStatus) {
    const panel = panels.get(cameraStatus.sourceId);
    if (!panel || panel.failed) return;
    panel.status.textContent = CAMERA_STATUS_WORDS[cameraStatus.status];
    panel.card.dataset.status = cameraStatus.status;
  }

  function showInFootage(source) {
    const panel = panels.get(source.sourceId);
    if (!panel || source.pts === null) return;
    pause();
    panel.manual = true;
    const duration = panel.camera.duration;
    if (duration !== null && (source.pts < 0 || source.pts > duration)) {
      showPanelMessage(panel, 'No footage at this time.');
    } else {
      showPanelMessage(panel, '');
      const apply = () => { panel.video.currentTime = source.pts; };
      if (panel.ready) apply(); else panel.video.addEventListener('loadedmetadata', apply, { once: true });
    }
    panel.local.textContent = `${formatSeconds(source.pts)} (track ${source.trackId ?? '?'}). Move the time to sync again.`;
    panel.card.scrollIntoView({ block: 'nearest', behavior: reducedMotion?.matches ? 'auto' : 'smooth' });
    panel.title.focus({ preventScroll: true });
  }

  window.addEventListener('pagehide', event => {
    pause();
    if (!event.persisted) { scheduler.dispose(); renderer?.dispose(); teardownVideos(); }
  });

  loadSets();
}
