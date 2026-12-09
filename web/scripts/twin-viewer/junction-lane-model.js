/* Junction Zero phases 05 and 06: pure helpers for lane states, queues, forecasts and emergency arrival
   on the recorded junction page. No DOM, no three.js; tested with node --test.
   Measured lane states and estimates (forecasts, arrival times) stay separate and are worded apart. */

export const STATE_WORDS = {
  moving: 'Moving',
  normal_queue: 'Normal queue',
  queued_behind_obstruction: 'Queued behind obstruction',
  obstruction: 'Obstruction',
  blocked_access: 'Blocked access',
  unknown: 'Unknown',
};

/* Colour role per state. A state is never shown by colour alone: lists and labels carry the words. */
export const STATE_ROLES = {
  moving: '--c-text-3',
  normal_queue: '--c-ok',
  queued_behind_obstruction: '--c-warn',
  obstruction: '--c-bad',
  blocked_access: '--c-bad',
  unknown: '--c-text-2',
};

export const ZONE_WORDS = { clear: 'Clear', at_risk: 'At risk (estimate)', blocked: 'Blocked (measured)' };

export const LEGEND = [
  { key: 'normal_queue', words: 'Normal queue: waiting at a red light or behind moving traffic', role: STATE_ROLES.normal_queue, mark: 'ring' },
  { key: 'queued_behind_obstruction', words: 'Queued behind an obstruction', role: STATE_ROLES.queued_behind_obstruction, mark: 'ring' },
  { key: 'obstruction', words: 'Obstruction or blocked access: stopped with the lane clear ahead, or in a protected zone', role: STATE_ROLES.obstruction, mark: 'ring' },
  { key: 'unknown', words: 'Unknown: the rule cannot decide (reason in the list)', role: STATE_ROLES.unknown, mark: 'ring' },
  { key: 'band', words: 'Dashed band: estimated queue growth over the next 30 s', role: '--c-warn', mark: 'dash' },
  { key: 'at_risk', words: 'Dashed zone outline: zone at risk (estimate)', role: '--c-warn', mark: 'dash' },
  { key: 'emergency', words: 'Diamond: emergency vehicle (detected); dashed line to its estimated arrival', role: '--c-accent', mark: 'diamond' },
];

function num(value) {
  if (value === null || value === undefined || value === '') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function point(value) {
  if (!Array.isArray(value) || value.length < 2) return null;
  const x = num(value[0]), z = num(value[1]);
  return x === null || z === null ? null : [x, z];
}

function text(value, fallback = '') {
  return typeof value === 'string' && value.trim() ? value.trim() : fallback;
}

function vehicle(row) {
  if (!row || typeof row !== 'object' || !text(row.vehicle_id)) return null;
  const state = STATE_WORDS[row.state] ? row.state : 'unknown';
  return {
    id: text(row.vehicle_id),
    label: text(row.label, 'vehicle'),
    state,
    stateLabel: STATE_WORDS[state],
    role: STATE_ROLES[state],
    reason: text(row.reason),
    code: text(row.code),
    lane: text(row.lane) || null,
    position: point(row.position),
    stoppedFor: num(row.stopped_for_s),
    emergency: row.emergency === 'emergency',
    emergencyStatus: text(row.emergency, 'unknown'),
  };
}

function queue(row) {
  if (!row || typeof row !== 'object' || !text(row.queue_id)) return null;
  const headFront = point(row.head_front);
  const rear = point(row.rear);
  if (!headFront || !rear) return null;
  const state = STATE_WORDS[row.head_state_shown || row.head_state] ? (row.head_state_shown || row.head_state) : 'unknown';
  return {
    id: text(row.queue_id),
    lane: text(row.lane),
    head: text(row.head),
    members: Array.isArray(row.members) ? row.members.map(String) : [],
    vehicles: num(row.length_vehicles) ?? 0,
    lengthM: num(row.length_m),
    headFront,
    rear,
    headState: state,
    headStateLabel: STATE_WORDS[state],
    reason: text(row.reason),
    isQueue: Boolean(row.is_queue),
  };
}

function forecast(row) {
  if (!row || typeof row !== 'object' || !text(row.queue_id)) return null;
  const targets = Array.isArray(row.targets) ? row.targets.map(target => ({
    id: text(target.target),
    name: text(target.name, text(target.target)),
    kind: text(target.kind),
    status: text(target.status),
    label: text(target.label),
    seconds: num(target.seconds),
  })) : [];
  return {
    queueId: text(row.queue_id),
    lane: text(row.lane),
    status: text(row.status, 'insufficient'),
    reason: text(row.reason),
    vehicles: num(row.length_vehicles) ?? 0,
    growthMps: num(row.growth_mps),
    targets,
  };
}

function band(row) {
  const from = point(row?.from), to = point(row?.to);
  if (!from || !to) return null;
  return { lane: text(row.lane), queueId: text(row.queue_id), from, to, label: text(row.label, 'Estimate') };
}

function arrival(row) {
  if (!row || typeof row !== 'object' || !text(row.vehicle_id)) return null;
  if (row.status !== 'ok') {
    return { vehicleId: text(row.vehicle_id), status: 'unknown', reason: text(row.reason, 'path unknown') };
  }
  const timing = row.arrival || {};
  const range = Array.isArray(timing.range) ? timing.range.map(num) : [null, null];
  return {
    vehicleId: text(row.vehicle_id),
    status: 'ok',
    label: text(row.label, 'vehicle'),
    zoneId: text(row.zone_id),
    zoneName: text(row.zone_name, text(row.zone_id)),
    zoneState: text(row.zone_state, 'clear'),
    seconds: num(timing.seconds),
    range,
    distance: num(row.distance_m),
    position: point(row.position),
    assumption: text(row.assumption),
  };
}

/** Normalise the queue-analysis and forecast ``/at`` replies for one time. Either may be null. */
export function normalizeLanesAt(queueBody, forecastBody) {
  const frame = queueBody?.frame || null;
  const out = {
    t: num(queueBody?.t) ?? num(forecastBody?.t),
    vehicles: [],
    queues: [],
    events: [],
    forecasts: [],
    bands: [],
    zones: [],
    arrivals: [],
    spillback: [],
    emergencyWarnings: [],
    hasQueue: Boolean(queueBody),
    hasForecast: Boolean(forecastBody),
  };
  if (frame) {
    out.vehicles = (frame.vehicles || []).map(vehicle).filter(Boolean);
    out.queues = (frame.queues || []).map(queue).filter(Boolean);
  }
  out.events = (queueBody?.events_raised || []).map(row => ({
    id: text(row.event_id), vehicleId: text(row.vehicle_id), lane: text(row.lane), raisedAt: num(row.raised_t), open: Boolean(row.open),
  })).filter(row => row.id);
  const forecastFrame = forecastBody?.frame || null;
  if (forecastFrame) {
    out.forecasts = (forecastFrame.forecasts || []).map(forecast).filter(Boolean);
    out.zones = (forecastFrame.zones || []).map(row => ({
      id: text(row.zone_id), state: ZONE_WORDS[row.state] ? row.state : 'clear',
      causes: Array.isArray(row.causes) ? row.causes.map(cause => text(cause.cause)).filter(Boolean) : [],
    })).filter(row => row.id);
    out.arrivals = (forecastFrame.arrivals || []).map(arrival).filter(Boolean);
  }
  out.bands = (forecastBody?.bands || []).map(band).filter(Boolean);
  out.spillback = (forecastBody?.spillback_warnings || []).map(row => ({
    id: text(row.warning_id), lane: text(row.lane), zoneName: text(row.zone_name, text(row.zone_id)),
    raisedAt: num(row.raised_t), endAt: num(row.end_t), open: Boolean(row.open),
    label: text(row.forecast_at_raise?.label),
  })).filter(row => row.id);
  out.emergencyWarnings = (forecastBody?.emergency_warnings || []).map(row => ({
    id: text(row.warning_id), vehicleId: text(row.vehicle_id), zoneName: text(row.zone_name, text(row.zone_id)),
    raisedAt: num(row.raised_t), open: Boolean(row.open), seconds: num(row.arrival_at_raise?.seconds),
    zoneState: text(row.zone_state_at_raise),
  })).filter(row => row.id);
  return out;
}

/** One plain sentence per queue forecast, worded as an estimate. */
export function forecastWords(item) {
  if (item.status === 'insufficient') return `Not enough evidence for a forecast: ${item.reason}.`;
  if (item.status === 'not_growing') return `Estimate: not growing (${item.reason}).`;
  const zone = item.targets.find(target => target.kind === 'protected_zone' && target.status !== 'not_growing');
  const where = zone ? `reaches ${zone.name} in ${zone.label || 'unknown'}` : 'no protected zone upstream';
  return `Estimate: growing; ${where} (${item.reason}).`;
}

/** Emergency arrival in words; the range keeps its uncertainty. */
export function arrivalWords(item) {
  if (item.status !== 'ok') return `Emergency vehicle (detected): arrival unknown, ${item.reason}.`;
  const upper = item.range[1] === null ? '?' : item.range[1].toFixed(0);
  const lower = item.range[0] === null ? '?' : item.range[0].toFixed(0);
  const state = ZONE_WORDS[item.zoneState] || item.zoneState;
  return `Estimate: reaches ${item.zoneName} in ${item.seconds === null ? '?' : item.seconds.toFixed(0)} s (${lower}–${upper} s); zone ${state.toLowerCase()}.${item.assumption ? ` ${item.assumption}.` : ''}`;
}
