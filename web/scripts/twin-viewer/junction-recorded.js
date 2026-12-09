/* Junction Zero operator dashboard: the five brief scenarios on recorded, camera-mapped footage.
   Data comes from the owner-scoped JSON API. Positions are drawn only as a snapshot returns them
   (no interpolation). The incident timeline is fetched once per scenario and filtered by the playback time.
   Zoom and pan change the view, never the data. */
import {
  RESPONDER_STEPS, accessStatus, briefMatchSets, calledAt, incidentLabels, normalizeTimeline, respondersAt, stageProgress, timelineAt,
} from './junction-brief.js';
import { attachLaneLayer } from './junction-lane-layer.js';
import { LEGEND, ZONE_WORDS, arrivalWords, forecastWords, normalizeLanesAt } from './junction-lane-model.js';
import { createJunctionRenderer } from './junction-renderer.js';
import { attachRecordedLayer } from './junction-recorded-layer.js';
import {
  CAMERA_STATUS_WORDS, STATUS_WORDS, createSnapshotScheduler, errorSentence, footageTime,
  formatMetres, formatSeconds, formatSigned, incidentsForSource, normalizeDetail,
  normalizeMatchSetList, normalizeSnapshot,
} from './junction-recorded-model.js';

// During playback a snapshot may trail the clock by up to the server's hold-last window.
const PLAY_TOLERANCE_S = 1.0;
// The junction should fill the frame: zoom in on the renderer's default fit.
const INITIAL_ZOOM = 1.35;
const root = document.getElementById('jr');
if (root) mount(root);

function mount(root) {
  const $ = id => document.getElementById(id);
  const api = root.dataset.api || '/api/junction/match-sets';
  const queueApi = root.dataset.queueApi || '/api/junction/queue-analyses';
  const forecastApi = root.dataset.forecastApi || '/api/junction/forecast-analyses';
  const laneStatus = $('jr-lane-status');
  const timelineList = $('jr-timeline-list');
  const timelineStatus = $('jr-timeline-status');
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
    laneVehicles: [$('jr-lane-vehicle-list'), $('jr-lane-vehicle-count')],
    queues: [$('jr-queue-list'), $('jr-queue-count')],
    forecasts: [$('jr-forecast-list'), $('jr-forecast-count')],
  };
  const sourceTitle = $('jr-source-title');
  const sourceText = $('jr-source-text');
  const sourceChip = $('jr-source-chip');
  const statusBox = $('jr-status');
  const statusIcon = $('jr-status-icon');
  const statusHeadline = $('jr-status-headline');
  const statusCalled = $('jr-status-called');
  const stepper = $('jr-stepper');
  const detailCard = $('jr-detail-card');
  const detailClose = $('jr-detail-close');
  const row2 = $('jr-row2');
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
  let laneLayer = null;
  let laneAnalyses = null;     // { setId, queueId, forecastId, ruleVersion, forecastVersion }
  let lanes = null;            // normalized lane states and estimates at the shown time
  let laneError = '';
  let timeline = [];           // normalized timeline entries of the shown scenario
  let timelineKey = null;      // what the list on screen was built from
  let incidentNames = new Map(); // incident id to 'Incident 1 · van, emergency lane'
  let stepperKey = null;
  let calledKey = null;
  let statusKey = null;
  let detailController = null;
  let setToken = 0;
  const scenarioLabels = new Map(); // match set id to '05 Coordinated response'
  const panels = new Map();    // sourceId → { video, message, status, camera, manual }
  let fetchCount = 0;

  const scheduler = createSnapshotScheduler({
    load: async ({ setId, time }, signal) => {
      fetchCount += 1;
      root.dataset.fetchCount = String(fetchCount);
      const laneIds = laneAnalyses && laneAnalyses.setId === setId ? laneAnalyses : null;
      const soft = promise => promise.catch(error => { if (error?.name === 'AbortError') throw error; return { error: error.message }; });
      const [body, queueBody, forecastBody] = await Promise.all([
        getJSON(`${api}/${encodeURIComponent(setId)}/snapshot?t=${time.toFixed(3)}`, signal),
        laneIds?.queueId ? soft(getJSON(`${queueApi}/${encodeURIComponent(laneIds.queueId)}/at?t=${time.toFixed(3)}`, signal)) : Promise.resolve(null),
        laneIds?.forecastId ? soft(getJSON(`${forecastApi}/${encodeURIComponent(laneIds.forecastId)}/at?t=${time.toFixed(3)}`, signal)) : Promise.resolve(null),
      ]);
      return { setId, body, queueBody, forecastBody };
    },
    onStart: () => { root.dataset.snapshotState = 'loading'; },
    onResult: ({ setId, body: data, queueBody, forecastBody }, request) => {
      if (!detail || setId !== detail.id) return;
      let parsed;
      try { parsed = normalizeSnapshot(data); } catch (error) { return snapshotFailed(error.message); }
      // While playing, a reply for a time we have already left is not shown.
      if (Math.abs(parsed.t - t) > (playing ? PLAY_TOLERANCE_S : 0.05) && Math.abs(request.time - t) > 0.05) return;
      showSnapshot(parsed, queueBody, forecastBody);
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
      const sets = briefMatchSets(normalizeMatchSetList(await getJSON(api)));
      setSelect.replaceChildren();
      if (!sets.length) {
        setSelect.append(new Option('No scenarios', ''));
        setSelect.disabled = true;
        setHelp.textContent = 'No Junction Zero scenario has been prepared yet.';
        empty.hidden = false;
        root.dataset.renderState = 'empty';
        return;
      }
      for (const item of sets) {
        scenarioLabels.set(item.id, item.label);
        const parts = [item.label];
        if (item.range) parts.push(formatSeconds(item.range.end - item.range.start));
        setSelect.append(new Option(parts.join(' \u00b7 '), item.id));
      }
      setSelect.disabled = false;
      setHelp.textContent = 'Five scenarios from the solution brief. Changing the scenario clears the scene.';
      const params = new URLSearchParams(location.search);
      const wanted = params.get('set');
      const initial = sets.some(item => item.id === wanted) ? wanted : sets[0].id;
      setSelect.value = initial;
      const time = Number(params.get('t'));
      loadDetail(initial, params.get('t') !== null && Number.isFinite(time) ? time : null);
    } catch (error) {
      setSelect.replaceChildren(new Option('Scenarios unavailable', ''));
      setSelect.disabled = true;
      setHelp.textContent = 'The scenarios could not be loaded.';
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
    clearScene('Loading the scenario…');
    showError('');
    detail = null;
    selectedId = null;
    resetDetail();
    teardownVideos();
    resetTimeline();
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
      sceneHeading.textContent = scenarioLabels.get(id) || detail.name;
      updateOrientationLabel();
      buildScene();
      buildVideos();
      renderCameraList();
      await loadTimeline(id, detailController.signal);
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
      emptyHeading.textContent = 'Scenario unavailable';
      emptyText.textContent = 'Choose another scenario or reload the page.';
      showError(error.message);
      root.dataset.renderState = 'error';
    }
  }

  function applySource() {
    const simulated = detail.source.simulated;
    sourceTitle.textContent = simulated ? 'Simulated footage, not a live camera feed.' : `${detail.source.label}, not a live camera feed.`;
    sourceText.textContent = 'Positions and camera matches are estimates, not proof of identity.';
    sourceChip.textContent = simulated ? 'Simulated footage' : 'Recorded playback';
    root.dataset.source = simulated ? 'simulated' : 'recorded';
  }

  /* ---------- scene ---------- */

  function buildScene() {
    layer = null;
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
        data: { layout: detail.layout, vehicles: [], incidents: [], view: { zoom: INITIAL_ZOOM } },
        onSelect: id => select(id, { fromScene: true }),
        onStatus: ({ state }) => setRender(state === 'ready' ? 'ready' : 'unavailable',
          state === 'ready' ? readyMessage() : 'The 3D view is unavailable. Use the position list, the details and the footage.'),
      });
      renderer.setOrientation(orientation);
      layer = attachRecordedLayer(renderer);
      layer?.setZones(detail.layout.zones);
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
    return `${detail?.source.simulated ? 'Simulated footage' : 'Recorded playback'}. ${detail?.cameras.length || 0} camera${detail?.cameras.length === 1 ? '' : 's'} in this scenario.`;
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
    sceneHelp.textContent = `${mode} view · metres`;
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
    renderTimeline();
    renderStepper();
    renderCalled();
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
    lanes = null;
    layer?.clear();
    laneLayer?.clear();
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

  function showSnapshot(value, queueBody = null, forecastBody = null) {
    value.incidents = value.incidents.filter(incident => incident.kind !== 'possible_conflict');
    snapshot = value;
    lanes = null;
    laneError = queueBody?.error || forecastBody?.error || '';
    if (!laneError && (queueBody || forecastBody)) {
      try { lanes = normalizeLanesAt(queueBody, forecastBody); } catch (error) { laneError = error.message; }
    }
    laneLayer?.show(lanes);
    root.dataset.laneState = lanes ? 'ready' : laneAnalyses?.queueId ? 'error' : 'none';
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
    renderHeadline();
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
      incidentName(incident.id), [zoneName(incident.zoneId)])), 'No incidents at this time.');
    fill('gaps', snapshot.gaps.map(gap => {
      const item = document.createElement('li');
      item.className = 'jr-gap';
      item.textContent = `${cameraName(gap.sourceId)} track ${gap.trackId ?? '?'}: no observation since ${formatSeconds(gap.since)}.`;
      return item;
    }), 'No track gaps at this time.');
    renderCameraList();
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
        laneStatus.textContent = 'Lane analysis has not been run on this scenario.';
        return;
      }
      laneAnalyses = { setId, queueId: String(row.id), ruleVersion: String(row.rule_version || ''), obstructions: Number(row.obstruction_count) || 0 };
      root.dataset.queueRuleVersion = laneAnalyses.ruleVersion;
      const forecasts = await getJSON(forecastApi, signal);
      const match = (forecasts.analyses || []).find(item => String(item.queue_analysis_id) === laneAnalyses.queueId);
      if (match) {
        laneAnalyses.forecastId = String(match.id);
        laneAnalyses.forecastVersion = String(match.rule_version || '');
        root.dataset.forecastRuleVersion = laneAnalyses.forecastVersion;
      }
      root.dataset.queueAnalysisId = laneAnalyses.queueId;
      root.dataset.forecastAnalysisId = laneAnalyses.forecastId || '';
      laneStatus.textContent = `${laneAnalyses.obstructions} obstruction${laneAnalyses.obstructions === 1 ? '' : 's'} in this scenario.`
        + (match ? ' Estimates use only observations up to the shown time.' : ' No forecast has been run yet.');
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
      for (const key of ['laneVehicles', 'queues', 'forecasts']) fill(key, [], 'Lane analysis has not been run on this scenario.');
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
      li.textContent = `Queue warning on ${item.lane}: raised ${formatSeconds(item.raisedAt)}, reaches ${item.zoneName} in ${item.label || '?'} (estimate)${item.open ? '' : `; ended ${formatSeconds(item.endAt)}`}.`;
      rows.push(li);
    }
    // One line per emergency warning, and none when the arrival line above already says the same.
    if (!lanes.arrivals.some(item => item.status === 'ok')) {
      const seen = new Set();
      for (const item of lanes.emergencyWarnings) {
        const key = `${item.zoneName}|${item.vehicleId}`;
        if (seen.has(key)) continue;
        seen.add(key);
        const li = document.createElement('li');
        li.className = 'jr-lane-row jr-lane-row--warning';
        li.textContent = `Emergency access warning: raised ${formatSeconds(item.raisedAt)}; ${item.zoneName} ${item.zoneState === 'blocked' ? 'blocked' : 'at risk'}, arrival in about ${item.seconds === null ? '?' : item.seconds.toFixed(0)} s (estimate).`;
        rows.push(li);
      }
    }
    fill('forecasts', rows, lanes.hasForecast ? `No forecast or warning at ${formatSeconds(t)}.` : 'No forecast has been run on this queue analysis.');
  }

  /* ---------- incident timeline ---------- */

  async function loadTimeline(setId, signal) {
    timeline = [];
    try {
      timeline = normalizeTimeline(await getJSON(`${api}/${encodeURIComponent(setId)}/timeline`, signal));
      root.dataset.timelineCount = String(timeline.length);
      incidentNames = incidentLabels(timeline);
    } catch (error) {
      if (error?.name === 'AbortError') throw error;
      timelineStatus.textContent = `The timeline could not be loaded. ${error.message}`;
      root.dataset.timelineCount = 'error';
    }
  }

  function resetTimeline() {
    timeline = [];
    incidentNames = new Map();
    timelineKey = null;
    stepperKey = null;
    calledKey = null;
    statusKey = null;
    delete root.dataset.accessLevel;
    statusBox.dataset.level = 'unknown';
    statusIcon.textContent = LEVEL_ICONS.unknown;
    statusHeadline.textContent = 'Checking…';
    statusCalled.textContent = '';
    stepper.replaceChildren();
    delete root.dataset.timelineCount;
    timelineList.replaceChildren();
    timelineStatus.textContent = 'Loading the timeline…';
  }

  /** Redraw only when what is shown changes: the list follows the playback time without a new request. */
  function renderTimeline() {
    if (!detail || root.dataset.timelineCount === 'error') return;
    const shown = timelineAt(timeline, t);
    const responders = new Map(shown.filter(item => item.stage === 'respond').map(item => [item.id, respondersAt(item, t)]));
    const key = shown.map(item => `${item.id}:${item.status}:${(responders.get(item.id) || []).map(r => r.current).join('.')}`).join('|');
    root.dataset.timelineShown = String(shown.length);
    root.dataset.timelineOngoing = String(shown.filter(item => !item.resolved).length);
    if (key === timelineKey) return;
    timelineKey = key;
    timelineStatus.textContent = shown.length
      ? `${shown.length} of ${timeline.length} entr${timeline.length === 1 ? 'y' : 'ies'} up to ${formatSeconds(t)}.`
      : timeline.length ? `Nothing flagged up to ${formatSeconds(t)}.` : 'Nothing was flagged. Vans queue normally and emergency access is clear.';
    timelineList.replaceChildren(...shown.map(item => timelineRow(item, responders.get(item.id) || [])));
    timelineList.parentElement.dataset.shown = String(shown.length);
  }

  function timelineRow(item, chain) {
    const li = document.createElement('li');
    li.className = `jr-tl jr-tl--${item.resolved ? 'resolved' : 'ongoing'}`;
    li.dataset.stage = item.stage;
    li.dataset.status = item.resolved ? 'resolved' : 'ongoing';
    const time = document.createElement('time');
    time.className = 'jr-tl-time';
    time.textContent = formatSeconds(item.t);
    const stage = document.createElement('span');
    stage.className = 'jr-tl-stage';
    stage.textContent = item.stageLabel || item.stage;
    const main = document.createElement('div');
    main.className = 'jr-tl-main';
    const text = document.createElement('p');
    text.className = 'jr-tl-text';
    text.textContent = item.text;
    const status = document.createElement('span');
    status.className = `a-chip jr-tl-status ${item.resolved ? 'a-chip--clear' : 'a-chip--attention'}`;
    status.textContent = item.status;
    main.append(text);
    if (item.incidentId && incidentNames.has(item.incidentId)) {
      const tag = document.createElement('span');
      tag.className = 'jr-tl-incident';
      tag.textContent = incidentNames.get(item.incidentId);
      main.append(tag);
    }
    if (item.detail) {
      const note = document.createElement('p');
      note.className = 'a-help jr-tl-detail';
      note.textContent = item.detail;
      main.append(note);
    }
    if (chain.length) main.append(responderChain(chain));
    li.append(time, stage, main, status);
    return li;
  }

  function responderChain(chain) {
    const list = document.createElement('ul');
    list.className = 'jr-resp-list';
    list.setAttribute('aria-label', 'Who is called');
    for (const responder of chain) {
      const card = document.createElement('li');
      card.className = `jr-resp${responder.called ? '' : ' jr-resp--waiting'}${responder.cleared ? ' jr-resp--cleared' : ''}`;
      card.dataset.role = responder.roleId;
      card.dataset.current = String(responder.current);
      const head = document.createElement('div');
      head.className = 'jr-resp-head';
      const name = document.createElement('strong');
      name.textContent = responder.role;
      const channel = document.createElement('span');
      channel.className = 'jr-resp-channel';
      channel.textContent = responder.channel;
      head.append(name, channel);
      const task = document.createElement('p');
      task.className = 'jr-resp-task';
      task.textContent = responder.task;
      const steps = document.createElement('ol');
      steps.className = 'jr-resp-steps';
      const now = responder.current >= 0 ? responder.steps[responder.current].label : 'Not called yet';
      steps.setAttribute('aria-label', `${responder.role}: ${now}`);
      for (const step of responder.steps) {
        const item = document.createElement('li');
        item.className = `jr-resp-step${step.reached ? ' is-reached' : ''}${step.current ? ' is-current' : ''}`;
        if (step.current) item.setAttribute('aria-current', 'step');
        const label = document.createElement('span');
        label.className = 'jr-resp-step-label';
        label.textContent = step.label;
        const when = document.createElement('span');
        when.className = 'jr-resp-step-time';
        const skipped = step.source === 'not_needed';
        when.textContent = skipped ? 'not needed' : step.t === null ? '–' : formatSeconds(step.t);
        if (skipped) {
          item.classList.add('is-skipped');
          when.title = 'The access was clear before this step was expected.';
        }
        item.append(label, when);
        if (step.source === 'estimate' && step.t !== null) {
          const badge = document.createElement('span');
          badge.className = 'jr-est';
          badge.textContent = 'est.';
          badge.title = 'Expected timing from the playbook, not recorded.';
          item.append(badge);
        }
        steps.append(item);
      }
      card.append(head, task, steps);
      list.append(card);
    }
    return list;
  }

  /* ---------- headline status, stepper, who is called ---------- */

  const LEVEL_ICONS = { clear: '✓', resolved: '✓', at_risk: '!', blocked: '✕', unknown: '…' };

  function renderHeadline() {
    if (!detail) return;
    let status = accessStatus({ lanes, entries: timeline, t });
    if (!lanes && snapshot && !laneAnalyses?.queueId) {
      status = { level: 'unknown', word: 'UNKNOWN', detail: 'no lane analysis', phrase: 'UNKNOWN — no lane analysis', text: 'Hospital access UNKNOWN — no lane analysis' };
    } else if (!lanes) {
      return; // keep the last word while the next snapshot loads
    }
    if (status.phrase === statusKey) return;
    statusKey = status.phrase;
    statusBox.dataset.level = status.level;
    statusIcon.textContent = LEVEL_ICONS[status.level];
    statusHeadline.textContent = status.phrase;
    root.dataset.accessLevel = status.level;
  }

  function renderCalled() {
    if (!detail) return;
    const called = calledAt(timeline, t);
    const key = JSON.stringify(called);
    if (key === calledKey) return;
    calledKey = key;
    let words;
    if (called.active.length) {
      words = `Called: ${called.active.map(item => `${item.role} (${item.step.toLowerCase()}${item.estimated ? ', est.' : ''})`).join(' · ')}`;
    } else if (called.cleared.length) {
      words = `Responders cleared: ${called.cleared.join(', ')}`;
    } else if (called.respondShown) {
      words = 'Response recommended';
    } else {
      words = 'No one called yet';
    }
    statusCalled.textContent = words;
    statusCalled.dataset.called = String(called.active.length);
  }

  function renderStepper() {
    if (!detail?.range) return;
    const progress = stageProgress(timeline, t, detail.range.start);
    const key = progress.map(item => `${item.reached ? 1 : 0}${item.current ? 'c' : ''}${item.verified ? 'v' : ''}${item.t}`).join('|');
    if (key === stepperKey) return;
    const hadFocus = stepper.contains(document.activeElement) ? document.activeElement.dataset.stage : null;
    stepperKey = key;
    stepper.replaceChildren(...progress.map((stage, index) => {
      const li = document.createElement('li');
      const button = document.createElement('button');
      button.type = 'button';
      button.className = `jr-step${stage.reached ? ' is-reached' : ''}${stage.current ? ' is-current' : ''}${stage.available ? '' : ' is-na'}`;
      button.dataset.stage = stage.id;
      button.dataset.testid = `jr-step-${stage.id}`;
      if (stage.current) button.setAttribute('aria-current', 'step');
      const number = document.createElement('span');
      number.className = 'jr-step-n';
      number.setAttribute('aria-hidden', 'true');
      number.textContent = stage.reached && !stage.current ? '✓' : String(index + 1);
      const label = document.createElement('span');
      label.className = 'jr-step-label';
      label.textContent = stage.label;
      const when = document.createElement('span');
      when.className = 'jr-step-time';
      when.textContent = !stage.available ? 'not needed'
        : stage.verifiedT !== null && stage.verifiedT !== undefined ? `verified ${formatSeconds(stage.verifiedT)}`
          : stage.id === 'respond' ? `from ${formatSeconds(stage.t)}` : formatSeconds(stage.t);
      if (stage.verified) button.dataset.verified = 'true';
      button.append(number, label, when);
      if (stage.available) {
        button.title = `Jump to ${stage.label} at ${formatSeconds(stage.t)}`;
        button.addEventListener('click', () => { pause(); seek(stage.t); });
      } else {
        button.setAttribute('aria-disabled', 'true');
        button.title = 'Nothing in this scenario reaches this stage.';
      }
      li.append(button);
      return li;
    }));
    if (hadFocus) stepper.querySelector(`[data-stage="${hadFocus}"]`)?.focus();
  }

  function incidentName(id) {
    if (incidentNames.has(id)) return incidentNames.get(id);
    const index = (snapshot?.incidents || []).findIndex(item => item.id === id);
    return `Incident ${incidentNames.size + Math.max(index, 0) + 1}`;
  }

  function vehicleName(id) {
    const vehicle = snapshot?.vehicles.find(item => item.id === id);
    if (vehicle) return names.get(id) || shortName(vehicle).long;
    return shortName({ id }).long;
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
    detailCard.hidden = true;
    row2.classList.remove('jr-row2--detail');
    detailKind.textContent = 'Nothing selected';
    detailName.textContent = 'Choose a vehicle';
    detailText.textContent = 'Select a marker in the scene or a row in the position list.';
    detailList.replaceChildren();
    sourcesList.replaceChildren();
    sourcesWrap.hidden = true;
  }

  detailClose.addEventListener('click', () => select(null));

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
    if (!selectedId || !detail) return resetDetail();
    detailCard.hidden = false;
    row2.classList.add('jr-row2--detail');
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
      link.textContent = `Open ${incidentName(incident.id).split(' · ')[0].toLowerCase()}`;
      link.setAttribute('aria-label', `Open ${incidentName(incident.id)} in incident review`);
      actions.append(link);
    }
    item.append(title, facts, actions);
    return item;
  }

  function renderIncidentDetail(incident) {
    detailKind.textContent = 'Incident';
    setTitle(incidentName(incident.id));
    detailText.textContent = 'An incident from the access rule is open at this time. Review it in incident review.';
    addDetail('State', incident.state.replace(/_/g, ' '));
    addDetail('Zone', zoneName(incident.zoneId));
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
      const line = document.createElement('p');
      line.className = 'jr-video-line';
      line.append(document.createTextNode('Footage time '));
      const local = document.createElement('strong');
      local.textContent = '–';
      line.append(local);
      const more = document.createElement('details');
      more.className = 'jr-video-more';
      const summary = document.createElement('summary');
      summary.textContent = 'Camera details';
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
      fact('Clock offset', camera.offsetKnown ? `${formatSigned(camera.offset)}${camera.residual !== null ? ` ± ${camera.residual.toFixed(2)} s` : ' · error unknown'}` : 'Unknown. Treated as 0 s.');
      fact('Calibration check', `${camera.rmsCheck === null ? 'unknown' : `${formatMetres(camera.rmsCheck, 2)} RMS`}${camera.calibrationStatus === 'needs_review' ? ' · needs review' : ''}`);
      more.append(summary, facts);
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
      const foot = document.createElement('div');
      foot.className = 'jr-video-foot';
      foot.append(line, more);
      card.append(head, frameBox, foot);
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
