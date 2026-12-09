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
  })).sort((a, b) => a.t - b.t || a.id.localeCompare(b.id));
}

/** What the timeline shows at playback time ``t``: entries that have happened, each Ongoing or Resolved. */
export function timelineAt(entries, t) {
  return entries.filter(entry => entry.t <= t + 1e-9).map(entry => {
    const resolved = entry.resolvedT !== null && entry.resolvedT <= t + 1e-9 && entry.resolution !== null;
    return { ...entry, resolved, status: resolved ? `Resolved — ${entry.resolution}` : 'Ongoing' };
  });
}
