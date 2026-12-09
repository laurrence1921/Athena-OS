/* Junction Zero Solution Brief: the five prototype scenarios and the incident timeline.
   Pure functions, no DOM. The recorded page uses them to offer only the storyboard scenarios
   and to show what has happened by the playback time. */

export const BRIEF_SCENARIOS = [
  { id: 'normal-traffic', number: '01', name: 'Normal conditions' },
  { id: 'growing-queue', number: '02', name: 'Emerging congestion' },
  { id: 'blocked-access', number: '03', name: 'Vehicle stalled' },
  { id: 'ambulance-blocked', number: '04', name: 'Ambulance approaching' },
  { id: 'junction-zero-full', number: '05', name: 'Coordinated response' },
];

/** The scenario id a match set was made from. Names look like "growing-queue · west + east (simulated)". */
export function scenarioIdOf(name) {
  const match = /^\s*([a-z0-9-]+)(?:\s|·|$)/.exec(String(name ?? ''));
  return match ? match[1] : null;
}

/** Keep only the five storyboard scenarios, in storyboard order, one match set each: the newest that has
    forecasts (the analysis the timeline needs), else the newest. */
export function briefMatchSets(sets) {
  const chosen = [];
  for (const scenario of BRIEF_SCENARIOS) {
    const found = sets.filter(item => scenarioIdOf(item.name) === scenario.id);
    if (!found.length) continue;
    const rank = item => `${item.hasForecast ? 1 : 0}${item.createdAt}`;
    const newest = found.reduce((best, item) => (rank(item) > rank(best) ? item : best));
    chosen.push({ ...newest, scenario, label: `${scenario.number} ${scenario.name}` });
  }
  return chosen;
}

const STAGE_ORDER = ['predict', 'detect', 'assess', 'respond', 'verify'];

/** The brief's five prototype stages. "Respond & verify" is one stage made of the respond and verify entries. */
export const STAGES = [
  { id: 'observe', label: 'Observe', entryStages: [] },
  { id: 'predict', label: 'Predict', entryStages: ['predict'] },
  { id: 'detect', label: 'Detect', entryStages: ['detect'] },
  { id: 'assess', label: 'Assess', entryStages: ['assess'] },
  { id: 'respond', label: 'Respond & verify', entryStages: ['respond', 'verify'] },
];

export const RESPONDER_STEPS = [
  { state: 'notified', label: 'Notified' },
  { state: 'acknowledged', label: 'Acknowledged' },
  { state: 'on_scene', label: 'On scene' },
  { state: 'cleared', label: 'Cleared' },
];

/** Responder chain of a respond entry (see the timeline contract). Missing or malformed data gives []. */
function normalizeResponders(raw) {
  if (!Array.isArray(raw)) return [];
  const time = value => (typeof value === 'number' && Number.isFinite(value) ? value : null);
  return raw.filter(item => item && typeof item === 'object' && (item.role || item.role_id)).map(item => {
    const given = Array.isArray(item.steps) ? item.steps : [];
    return {
      roleId: String(item.role_id || item.role),
      role: String(item.role || item.role_id),
      channel: typeof item.channel === 'string' ? item.channel : '',
      task: typeof item.task === 'string' ? item.task : '',
      steps: RESPONDER_STEPS.map(step => {
        const found = given.find(entry => entry && entry.state === step.state) || {};
        const source = ['recorded', 'observed', 'estimate', 'not_needed'].includes(found.source) ? found.source : (time(found.t) === null ? null : 'estimate');
        return { state: step.state, label: step.label, t: time(found.t), source };
      }),
    };
  });
}

/** A responder's step at playback time ``t``: the last step whose time has come, or -1 before they are notified. */
export function responderStepAt(responder, t) {
  let current = -1;
  responder.steps.forEach((step, index) => { if (step.t !== null && step.t <= t + 1e-9) current = index; });
  return current;
}

/** Responders of a (shown) respond entry with their current step and per-step reached flag. */
export function respondersAt(entry, t) {
  return (entry.responders || []).map(responder => {
    const current = responderStepAt(responder, t);
    return {
      ...responder, current,
      called: current >= 0,
      cleared: current === RESPONDER_STEPS.length - 1,
      steps: responder.steps.map((step, index) => ({ ...step, reached: index <= current && step.t !== null, current: index === current })),
    };
  });
}

/** Who is currently called at ``t``: notified and not yet cleared, one row per role (latest entry wins). */
export function calledAt(entries, t) {
  const byRole = new Map();
  for (const entry of entries) {
    if (entry.stage !== 'respond' || entry.t > t + 1e-9) continue;
    for (const responder of respondersAt(entry, t)) byRole.set(responder.roleId, responder);
  }
  const called = [...byRole.values()].filter(item => item.called);
  return {
    active: called.filter(item => !item.cleared).map(item => ({ role: item.role, step: item.steps[item.current].label, estimated: item.steps[item.current].source === 'estimate' })),
    cleared: called.filter(item => item.cleared).map(item => item.role),
    respondShown: entries.some(entry => entry.stage === 'respond' && entry.t <= t + 1e-9),
  };
}

/** Where the five-stage stepper stands at ``t``. A stage is reached once its first entry has happened;
    Observe is reached from the start. ``current`` is the furthest stage reached in the brief's order, so a
    response that started before an ambulance was assessed still leaves the stepper at Respond & verify.
    ``verifiedT`` is the first verify entry up to ``t``, shown in place of the respond start once verified. */
export function stageProgress(entries, t, start = 0) {
  const stages = STAGES.map(stage => {
    const own = entries.filter(entry => stage.entryStages.includes(entry.stage));
    const first = stage.id === 'observe' ? start : (own.length ? Math.min(...own.map(entry => entry.t)) : null);
    return { id: stage.id, label: stage.label, t: first, available: first !== null, reached: first !== null && first <= t + 1e-9 };
  });
  let current = 0;
  stages.forEach((stage, index) => { if (stage.reached) current = index; });
  const verifies = entries.filter(entry => entry.stage === 'verify' && entry.t <= t + 1e-9).map(entry => entry.t);
  const verifiedT = verifies.length ? Math.min(...verifies) : null;
  return stages.map((stage, index) => ({
    ...stage, current: index === current,
    verified: stage.id === 'respond' && verifiedT !== null,
    verifiedT: stage.id === 'respond' ? verifiedT : null,
  }));
}

const ordinalWords = { van: 'van', car: 'car', truck: 'truck', bus: 'bus' };

/** "Incident 1 · van, emergency lane" for each incident id, numbered in order of first appearance. */
export function incidentLabels(entries) {
  const labels = new Map();
  for (const entry of entries) {
    if (!entry.incidentId || labels.has(entry.incidentId)) continue;
    const match = /^([A-Za-z]+) (?:stopped|parked) in the (.+?)(?: —|$)/.exec(entry.text);
    const what = match ? `${ordinalWords[match[1].toLowerCase()] || match[1].toLowerCase()}, ${match[2]}` : '';
    labels.set(entry.incidentId, `Incident ${labels.size + 1}${what ? ` · ${what}` : ''}`);
  }
  return labels;
}

const LEVEL_WORDS = { clear: 'CLEAR', at_risk: 'AT RISK', blocked: 'BLOCKED', resolved: 'RESOLVED', unknown: 'CHECKING' };

/** The headline: overall access state at ``t`` from the measured/estimated zone states and the timeline.
    ``lanes`` is the normalised lane reply (or null while it is not available). */
export function accessStatus({ lanes, entries, t }) {
  const make = (level, detail = '') => ({
    level, word: LEVEL_WORDS[level], detail,
    phrase: detail ? `${LEVEL_WORDS[level]} — ${detail}` : LEVEL_WORDS[level],
    text: `Hospital access ${detail ? `${LEVEL_WORDS[level]} — ${detail}` : LEVEL_WORDS[level]}`,
  });
  // An open incident in the emergency lane blocks access even when no zone state is available.
  const shownNow = timelineAt(entries || [], t);
  const open = shownNow.find(entry => entry.stage === 'detect' && entry.incidentId && !entry.resolved && /emergency lane|protected zone|entrance/i.test(entry.text));
  const openWords = open ? `${(/^([A-Za-z]+) (?:stopped|parked)/.exec(open.text)?.[1] || 'vehicle').toLowerCase()} stopped in emergency lane` : '';
  if (!lanes) return open ? make('blocked', openWords) : make('unknown');
  const zones = lanes.zones || [];
  const blocked = zones.some(zone => zone.state === 'blocked');
  const atRisk = zones.some(zone => zone.state === 'at_risk');
  const arrival = (lanes.arrivals || []).find(item => item.status === 'ok' && item.seconds !== null);
  const arrivalWords = arrival ? (Math.round(arrival.seconds) <= 0 ? 'ambulance at the entrance' : `ambulance in ${Math.round(arrival.seconds)} s`) : '';
  if (blocked) {
    if (arrivalWords) return make('blocked', arrivalWords);
    const stopped = (lanes.vehicles || []).filter(item => ['obstruction', 'blocked_access'].includes(item.state))
      .sort((a, b) => (b.stoppedFor ?? 0) - (a.stoppedFor ?? 0))[0];
    if (stopped) return make('blocked', `${stopped.label || 'vehicle'} stopped${stopped.stoppedFor !== null ? ` ${Math.round(stopped.stoppedFor)} s` : ''}`);
    return make('blocked', 'access obstructed');
  }
  if (atRisk) return make('at_risk', arrivalWords || 'queue growing');
  if (open) return make('blocked', openWords);
  const shown = shownNow;
  const ongoingIncident = shown.some(entry => entry.incidentId && !entry.resolved);
  const resolved = shown.filter(entry => entry.resolved && entry.resolvedT !== null).sort((a, b) => b.resolvedT - a.resolvedT)[0];
  if (resolved && !ongoingIncident) return make('resolved', resolved.resolution);
  return make('clear');
}
/** Normalise the timeline reply. Entries without a numeric time are dropped. */
export function normalizeTimeline(body) {
  const raw = Array.isArray(body?.entries) ? body.entries : [];
  const number = value => (typeof value === 'number' && Number.isFinite(value) ? value : null);
  return raw.filter(item => item && typeof item.text === 'string' && number(item.t) !== null).map(item => ({
    id: String(item.id ?? `${item.t}:${item.text}`),
    t: item.t,
    stage: STAGE_ORDER.includes(item.stage) ? item.stage : 'detect',
    stageLabel: String(item.stage_label || ''),
    text: item.text,
    detail: typeof item.detail === 'string' ? item.detail : '',
    resolvedT: number(item.resolved_t),
    resolution: typeof item.resolution === 'string' && item.resolution ? item.resolution : null,
    incidentId: item.incident_id ? String(item.incident_id) : null,
    responders: normalizeResponders(item.responders),
  })).sort((a, b) => a.t - b.t || a.id.localeCompare(b.id));
}

/** What the timeline shows at playback time ``t``: entries that have happened, each Ongoing or Resolved. */
export function timelineAt(entries, t) {
  return entries.filter(entry => entry.t <= t + 1e-9).map(entry => {
    const resolved = entry.resolvedT !== null && entry.resolvedT <= t + 1e-9 && entry.resolution !== null;
    return { ...entry, resolved, status: resolved ? `Resolved — ${entry.resolution}` : 'Ongoing' };
  });
}
