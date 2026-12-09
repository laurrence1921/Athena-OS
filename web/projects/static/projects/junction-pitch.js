(() => {
  const run = JSON.parse(document.getElementById('pitch-run').textContent);
  const root = document.body;
  const find = selector => root.querySelector(selector);
  const stages = [...root.querySelectorAll('[data-pitch-select]')];
  const play = find('[data-pitch-play]');
  const previous = find('[data-pitch-prev]');
  const next = find('[data-pitch-next]');
  const scrub = find('[data-pitch-scrub]');
  const operator = find('[data-pitch-operator]');
  const announcement = find('[data-pitch-announcement]');
  const access = find('[data-pitch-access]');
  const clock = find('[data-pitch-time]');
  const stageName = find('[data-pitch-stage-name]');
  const title = find('[data-pitch-title]');
  const summary = find('[data-pitch-summary]');
  const evidence = find('[data-pitch-evidence]');
  const projection = find('[data-pitch-projection]');
  const protectedZone = find('.pitch-protected-zone');
  const fullscreen = find('[data-pitch-fullscreen]');
  const modeSwitch = find('[data-pitch-mode-switch]');
  const presentationHead = find('[data-pitch-presentation-head]');
  const operatorHead = find('[data-pitch-ops-head]');
  const activity = find('[data-pitch-activity]');
  const incidentCount = find('[data-pitch-incident-count]');
  const trackCount = find('[data-pitch-track-count]');
  const responseState = find('[data-pitch-response-state]');
  const log = find('[data-pitch-log]');
  const lastStage = stages.length - 1;
  const { forecast, incident, arrival, recommendation, clearance } = run;
  const [zoneStart, zoneWidth] = run.protected;
  protectedZone.style.left = `${zoneStart}%`;
  protectedZone.style.width = `${zoneWidth}%`;
  projection.style.left = `${run.turn_in_end}%`;
  projection.style.width = `${forecast.queue.rear_s - run.turn_in_end}%`;
  const tracks = run.tracks.map(track => {
    const marker = document.createElement('span');
    marker.className = 'pitch-vehicle';
    marker.classList.toggle('pitch-ambulance', track.kind === 'ambulance');
    marker.dataset.track = track.id;
    find(`[data-pitch-lane="${track.lane}"]`).append(marker);
    return { ...track, marker };
  });
  const seconds = value => `${value.toFixed(1)} s`;
  let time = 0;
  let frame = 0;
  let lastWall = null;
  let playing = false;
  let responseRecorded = false;
  let verified = false;
  let previousEvidence = '';
  let currentStatus = '';
  let previousLog = '';

  const setText = (element, value) => {
    if (element.textContent !== value) element.textContent = value;
  };

  function activeStage() {
    if (responseRecorded && time >= run.response_time) return lastStage;
    return run.stages.findLastIndex(stage => stage.time <= time);
  }

  function sampleAt(track) {
    const start = track.samples[0][0];
    if (time < start || time > track.samples.at(-1)[0]) return null;
    const index = Math.floor((time - start) / run.step + 1e-7);
    const [t, x, speed] = track.samples[index];
    const following = track.samples[index + 1];
    const progress = following ? Math.max(0, (time - t) / run.step) : 0;
    return { x: x + (following ? (following[1] - x) * progress : 0), speed };
  }

  function drawVehicles() {
    const observed = [];
    for (const track of tracks) {
      const observation = sampleAt(track);
      track.marker.hidden = !observation;
      if (!observation) continue;
      track.marker.style.left = `${observation.x}%`;
      track.marker.classList.toggle('pitch-stalled',
        track.track === incident.track && time >= incident.time && observation.speed === 0 && time < clearance.from);
      observed.push({ ...observation, id: track.track, kind: track.kind, lane: track.lane });
    }
    return observed;
  }

  function stageContent(id, observed) {
    switch (id) {
      case 'observe': {
        const sample = observed[0];
        return ['Traffic observations', 'Each track has a vehicle class, position, lane, and speed.',
          [['Vehicles on screen', String(observed.length)],
           ['Sample track', sample ? `${sample.id} · ${sample.kind}` : 'Waiting for observations'],
           ['Position / speed', sample ? `${sample.x.toFixed(1)} m / ${sample.speed.toFixed(1)} m/s` : 'No sample']]];
      }
      case 'predict':
        return ['Queue spillback warning', 'The forecast projects the rear of the queue toward the hospital turn-in.',
          [['Queue at warning', `${forecast.queue.length_vehicles} vehicles · ${forecast.queue.length_m} m`],
           ['Traffic state', forecast.queue_state],
           ['Estimated time to turn-in', forecast.estimate.label],
           ['Warning raised', seconds(forecast.time)]]];
      case 'detect':
        return ['Stopped van raised an alert', 'The van stayed inside the protected zone long enough to satisfy the dwell rule.',
          [['Source track', `${incident.track} · van`],
           ['Zone', incident.zone],
           ['Stop began', seconds(incident.stopped_since)],
           ['Dwell rule / alert time', `${incident.threshold} s / ${seconds(incident.time)}`]]];
      case 'assess':
        return ['Ambulance priority review', recommendation.action,
          [['Priority track', `${arrival.track} · ambulance`],
           ['Estimated arrival', `${seconds(arrival.estimate.seconds)} (${arrival.estimate.range.join('–')} s)`],
           ['Required capability', recommendation.capabilities.join(', ')],
           ['Response review', `${recommendation.deadline} s deadline`]]];
      case 'respond': {
        const held = Math.max(0, Math.min(clearance.hold, time - clearance.from));
        return [
          verified ? 'Emergency access restored' : 'Verify the response',
          verified ? 'The operator confirmed clearance after the full hold was observed.'
            : 'The run shows the van leaving. Confirm clearance once the lane stays empty for the configured hold.',
          [['Response recorded', seconds(run.response_time)],
           ['First clear observation', time >= clearance.from ? seconds(clearance.from) : 'Waiting for clearance'],
           ['Observed clear hold', `${held.toFixed(1)} / ${clearance.hold} s`],
           ['Outcome rule', clearance.rule]],
        ];
      }
    }
  }

  function renderEvidence(rows) {
    const key = JSON.stringify(rows);
    if (key === previousEvidence) return;
    previousEvidence = key;
    evidence.replaceChildren(...rows.map(([label, value]) => {
      const row = document.createElement('div');
      const term = document.createElement('dt');
      term.textContent = label;
      const description = document.createElement('dd');
      description.textContent = value;
      row.append(term, description);
      return row;
    }));
  }

  function renderOperator(trackTotal, ready) {
    if (root.dataset.pitchMode !== 'operator') return;
    const incidentOpen = time >= incident.time && !verified;
    setText(incidentCount, incidentOpen ? '1' : '0');
    setText(trackCount, String(trackTotal));
    setText(responseState, verified ? 'Closed' : ready ? 'Ready to verify' : responseRecorded ? 'Monitoring'
      : incidentOpen ? 'Needs review' : 'Idle');

    // One incident chain: every entry stays Ongoing until the operator confirms clearance, then shows how it ended.
    const resolution = verified ? 'Resolved \u2014 cleared after diversion and removal' : 'Ongoing';
    const lower = text => text.charAt(0).toLowerCase() + text.slice(1);
    const events = [
      [forecast.time, `Queue growth flagged near ${lower(forecast.target)}`, `Estimated time to turn-in ${forecast.estimate.label}`, true],
      [incident.time, `Van stopped in emergency lane \u2014 incident candidate`, `${incident.track} stopped for ${incident.threshold} s in the protected zone`, true],
      [arrival.time, `Ambulance detected, ETA ${seconds(arrival.estimate.seconds)}`, `${arrival.track} \u00b7 estimated arrival ${arrival.estimate.range.join('\u2013')} s`, true],
      [run.response_time, `Recommended: ${lower(recommendation.action)}`, 'Response recorded for review', responseRecorded],
      [clearance.time, 'Clearance confirmed', `Lane observed clear for ${clearance.hold} s`, verified],
    ].filter(([at, , , occurred]) => occurred && time >= at).reverse()
      .map(([at, event, proof]) => [at, event, proof, resolution]);

    const key = JSON.stringify(events);
    if (key === previousLog) return;
    previousLog = key;
    if (!events.length) {
      const row = document.createElement('tr');
      const cell = row.insertCell();
      cell.colSpan = 4;
      cell.textContent = 'Activity appears as the replay reaches each event.';
      log.replaceChildren(row);
      return;
    }
    log.replaceChildren(...events.map(([at, event, proof, status]) => {
      const row = document.createElement('tr');
      for (const value of [seconds(at), event, proof, status]) row.insertCell().textContent = value;
      row.dataset.status = status === 'Ongoing' ? 'ongoing' : 'resolved';
      return row;
    }));
  }

  function draw() {
    const index = activeStage();
    const stage = run.stages[index];
    const observed = drawVehicles();
    const [heading, body, rows] = stageContent(stage.id, observed);
    const ready = responseRecorded && time >= clearance.time;
    const awaitingResponse = !responseRecorded && time >= run.response_time;
    root.dataset.pitchStage = stage.id;
    root.dataset.accessState = verified || time >= clearance.from ? 'clear'
      : time >= incident.time ? 'blocked' : time >= forecast.time ? 'risk' : 'clear';
    setText(access, verified ? 'Clearance verified' : ready ? 'Ready to verify'
      : time >= clearance.from ? 'Clearance hold' : time >= incident.time ? 'Access blocked'
        : time >= forecast.time ? 'Access at risk' : 'Access clear');
    setText(clock, `${time.toFixed(1)} / ${run.duration} s`);
    scrub.value = String(time);
    setText(stageName, stage.name);
    setText(title, heading);
    setText(summary, body);
    renderEvidence(rows);
    renderOperator(observed.length, ready);
    for (const [position, button] of stages.entries()) {
      if (position === index) button.setAttribute('aria-current', 'step');
      else button.removeAttribute('aria-current');
    }
    stages[lastStage].disabled = !responseRecorded;
    operator.hidden = !awaitingResponse && !(ready && !verified);
    setText(operator, awaitingResponse ? 'Record simulated response' : 'Confirm clearance');
    previous.disabled = index === 0 && time === 0;
    next.disabled = awaitingResponse || (index === lastStage && ready && !verified);
    setText(next.querySelector('span'), verified ? 'Restart' : 'Next');
    play.disabled = awaitingResponse || (ready && !verified);
    play.dataset.playing = String(playing);
    setText(play.querySelector('span'), playing ? 'Pause demo' : time >= run.duration ? 'Replay demo' : 'Play demo');
    projection.hidden = stage.id !== 'predict';

    const state = `${stage.id}:${access.textContent}`;
    if (state !== currentStatus) {
      currentStatus = state;
      setText(announcement, `${heading}. ${access.textContent}.`);
    }
  }

  function pause() {
    playing = false;
    lastWall = null;
    window.cancelAnimationFrame(frame);
  }

  function seek(target) {
    pause();
    if (target <= run.response_time) {
      responseRecorded = false;
    }
    if (target < clearance.time) {
      verified = false;
    }
    time = Math.min(target, verified ? run.duration : responseRecorded ? clearance.time : run.response_time);
    draw();
  }

  function tick(now) {
    if (!playing) return;
    const stop = verified ? run.duration : responseRecorded ? clearance.time : run.response_time;
    if (lastWall !== null) time = Math.min(stop, time + Math.min((now - lastWall) / 1000, .15) * 2);
    lastWall = now;
    if (time >= stop) pause();
    draw();
    if (playing) frame = window.requestAnimationFrame(tick);
  }

  function start() {
    playing = true;
    frame = window.requestAnimationFrame(tick);
    draw();
  }

  play.addEventListener('click', () => {
    if (playing) {
      pause();
      draw();
      return;
    }
    if (time >= run.duration) seek(0);
    start();
  });
  previous.addEventListener('click', () => seek(run.stages[Math.max(0, activeStage() - 1)].time));
  next.addEventListener('click', () => seek(verified ? 0 : run.stages[Math.min(lastStage, activeStage() + 1)].time));
  scrub.addEventListener('input', () => seek(Number(scrub.value)));
  find('[data-pitch-open-rules]').addEventListener('click', () => {
    pause();
    draw();
    const rules = find('#pitch-rules');
    rules.open = true;
    rules.querySelector('input').focus();
  });
  modeSwitch.addEventListener('click', () => {
    const isOperator = root.dataset.pitchMode !== 'operator';
    root.dataset.pitchMode = isOperator ? 'operator' : 'presentation';
    presentationHead.hidden = isOperator;
    operatorHead.hidden = !isOperator;
    activity.hidden = !isOperator;
    setText(modeSwitch.querySelector('span'), isOperator ? 'Back to pitch' : 'Operator preview');
    draw();
  });
  operator.addEventListener('click', () => {
    if (!responseRecorded && time === run.response_time) {
      responseRecorded = true;
      play.focus();
      start();
    } else if (responseRecorded && time === clearance.time) {
      verified = true;
      play.focus();
      start();
    }
  });
  for (const [index, button] of stages.entries()) {
    button.addEventListener('click', () => seek(run.stages[index].time));
    button.addEventListener('keydown', event => {
      const limit = responseRecorded ? lastStage : lastStage - 1;
      const destinations = { ArrowLeft: Math.max(0, index - 1), ArrowRight: Math.min(limit, index + 1), Home: 0, End: limit };
      if (!Object.hasOwn(destinations, event.key)) return;
      event.preventDefault();
      const destination = destinations[event.key];
      seek(run.stages[destination].time);
      stages[destination].focus();
    });
  }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && playing) {
      pause();
      draw();
    }
  });

  if (document.fullscreenEnabled) {
    fullscreen.hidden = false;
    fullscreen.addEventListener('click', async () => {
      try {
        if (document.fullscreenElement) await document.exitFullscreen();
        else await document.documentElement.requestFullscreen();
      } catch {
        setText(announcement, 'Full screen was unavailable.');
      }
    });
    document.addEventListener('fullscreenchange', () => {
      setText(fullscreen.querySelector('span'), document.fullscreenElement ? 'Exit full screen' : 'Full screen');
    });
  }
  draw();
})();
