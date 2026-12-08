import { assessSimulation, createSimulationReview, simulationDuration, simulationSnapshot } from './junction-simulation.js';

export function mountJunctionSimulation({ root, data, renderer, onSnapshot }) {
  const play = root.querySelector('#simulation-play');
  const restart = root.querySelector('#simulation-restart');
  const scrub = root.querySelector('#simulation-scrub');
  const clock = root.querySelector('#simulation-time');
  const stage = root.querySelector('#simulation-stage');
  const evidence = root.querySelector('#simulation-evidence');
  const conflict = root.querySelector('#simulation-conflict');
  const state = root.querySelector('#simulation-review-state');
  const history = root.querySelector('#simulation-history');
  const actions = [...root.querySelectorAll('[data-simulation-action]')];
  const chapters = [...root.querySelectorAll('[data-simulation-time]')];
  const review = createSimulationReview();
  const duration = simulationDuration(data);
  const isSumo = data.simulation?.kind === 'sumo-replay';
  const sourceLabel = isSumo ? 'SUMO telemetry replay' : 'Scripted simulation';
  scrub.max = String(duration);
  scrub.step = String(data.replay?.step_seconds || 0.1);
  const words = { confirm: 'Example confirmed', dismiss: 'Example dismissed', respond: 'Simulated response recorded', close: 'Simulated clearance confirmed' };
  let time = 0, playing = false, frame = 0, lastWall = null, lastDraw = 0, disposed = false, historyKey = '';
  let world = assessSimulation(data, time);

  function text(element, value) {
    if (element.textContent !== value) element.textContent = value;
  }

  function draw() {
    world = assessSimulation(data, time);
    const currentState = review.state(world);
    const snapshot = simulationSnapshot(data, world);
    snapshot.incidents = snapshot.incidents.map(incident => ({ ...incident, status: currentState,
      active: incident.active && !['Closed', 'Dismissed'].includes(currentState) }));
    renderer?.update(snapshot);
    onSnapshot(snapshot, world);
    root.dataset.simulationTime = time.toFixed(3);
    root.dataset.incidentState = currentState;
    root.dataset.conflict = String(Boolean(world.conflict));
    root.dataset.clearanceReady = String(world.clearanceReady);
    text(clock, `${time.toFixed(1)} / ${duration.toFixed(1)} s`);
    scrub.value = time.toFixed(1);
    scrub.setAttribute('aria-valuetext', `${time.toFixed(1)} seconds of ${duration} simulated seconds`);
    text(stage, world.phase);
    text(state, currentState);
    text(evidence, world.candidate
      ? `Vehicle ${world.candidate.vehicle_id} stopped in the protected zone from ${world.candidate.stopped_since.toFixed(1)} s. The ${world.stopSeconds} s rule raised an alert at ${world.candidate.raised_at.toFixed(1)} s. ${sourceLabel}.`
      : `Alert rule: a non-permitted vehicle must stop in the protected zone for ${world.stopSeconds} seconds. ${sourceLabel}.`);
    const warning = world.conflict;
    conflict.dataset.active = String(Boolean(warning));
    text(conflict, warning
      ? `Possible conflict within ${warning.horizon} s. Estimated separation: ${warning.distance.toFixed(1)} m. Constant-velocity estimate from ${isSumo ? 'SUMO telemetry' : 'scripted positions'} only.`
      : world.clearanceReady ? `The zone has been empty for at least ${world.clearSeconds} simulated seconds.` : 'No conflict warning');
    for (const button of actions) button.disabled = !review.allowed(button.dataset.simulationAction, world);
    const records = review.history();
    const key = JSON.stringify([world.candidate?.raised_at, records]);
    if (key !== historyKey) {
      historyKey = key;
      history.replaceChildren();
      if (world.candidate) {
        const row = document.createElement('li');
        row.textContent = `${world.candidate.raised_at.toFixed(1)} s · Simulation rule raised an alert`;
        history.append(row);
      }
      for (const action of records) {
        const row = document.createElement('li');
        row.textContent = `${action.time.toFixed(1)} s · ${words[action.type]}`;
        history.append(row);
      }
    }
  }

  function pause() {
    playing = false;
    lastWall = null;
    cancelAnimationFrame(frame);
    root.dataset.playing = 'false';
    text(play, time >= duration ? 'Replay scenario' : 'Play scenario');
  }

  function seek(value) {
    pause();
    time = Math.max(0, Math.min(duration, value));
    review.reset();
    draw();
  }

  function tick(now) {
    if (!playing || disposed) return;
    if (lastWall !== null) time = Math.min(duration, time + Math.min((now - lastWall) / 1000, 0.25));
    lastWall = now;
    if (now - lastDraw >= 50 || time >= duration) { draw(); lastDraw = now; }
    if (time >= duration) { pause(); return; }
    frame = requestAnimationFrame(tick);
  }

  function toggle() {
    if (playing) { pause(); draw(); return; }
    if (time >= duration) seek(0);
    playing = true;
    root.dataset.playing = 'true';
    text(play, 'Pause scenario');
    lastWall = null;
    frame = requestAnimationFrame(tick);
  }

  play.addEventListener('click', toggle);
  restart.addEventListener('click', () => seek(0));
  scrub.addEventListener('input', () => seek(Number(scrub.value)));
  for (const button of chapters) button.addEventListener('click', () => seek(Number(button.dataset.simulationTime)));
  for (const button of actions) button.addEventListener('click', () => {
    if (review.dispatch(button.dataset.simulationAction, world)) draw();
  });
  const visibility = () => { if (document.hidden) pause(); };
  document.addEventListener('visibilitychange', visibility);
  root.dataset.playing = 'false';
  draw();
  return {
    pause,
    dispose() {
      disposed = true;
      pause();
      document.removeEventListener('visibilitychange', visibility);
    },
  };
}
