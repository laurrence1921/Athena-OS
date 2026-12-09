/* Junction Zero phase 04: pure helpers for possible-conflict data on the recorded junction page.
   No DOM, no three.js; tested with node --test. Observed positions and estimates stay separate. */

export const PAIR_STATUS_WORDS = {
  conflict: 'Possible conflict',
  unknown: 'Unknown',
  excluded: 'Not compared',
  clear: 'No conflict estimated',
};

export const REASON_WORDS = {
  not_observed: 'a vehicle is not observed now',
  stale: 'a vehicle’s last observation is too old',
  few_observations: 'too few recent observations for a speed',
  short_span: 'recent observations cover too short a time',
  poor_calibration: 'a camera calibration is poor',
  uncertain_match: 'a camera match is uncertain',
  too_uncertain: 'positions are too uncertain to decide',
  possible_duplicate: 'may be the same vehicle seen twice',
  beyond_calibrated_range: 'an unmatched track is beyond the calibrated range',
};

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

function vehicle(item) {
  if (!item || typeof item !== 'object' || !text(item.vehicle_id)) return null;
  const ok = item.status === 'ok';
  const trail = (Array.isArray(item.observed_trail) ? item.observed_trail : [])
    .map(row => ({ t: num(row?.common_t), road: point(row?.road), sourceId: text(row?.source_id) }))
    .filter(row => row.t !== null && row.road);
  const path = ok && Array.isArray(item.estimated_path)
    ? item.estimated_path.map(row => ({ dt: num(row?.dt_s), road: point(row?.road), sigma: num(row?.sigma_m) }))
      .filter(row => row.dt !== null && row.road)
    : [];
  return {
    id: text(item.vehicle_id),
    label: text(item.label, 'vehicle'),
    matchStatus: text(item.match_status, 'single_camera'),
    ok,
    reason: ok ? '' : text(item.reason, 'no estimate'),
    position: ok ? point(item.position) : null,
    speed: ok ? num(item.speed_mps) : null,
    moving: ok && item.moving === true,
    sigma: ok ? num(item.sigma_position_m) : null,
    sigmaVelocity: ok ? num(item.sigma_velocity_mps) : null,
    interval: Array.isArray(item.input_interval) ? item.input_interval.map(num) : null,
    observations: num(item.observations),
    trail,
    path,
    sources: Array.isArray(item.sources) ? item.sources : [],
  };
}

function warning(item) {
  if (!item || typeof item !== 'object' || !text(item.warning_id)) return null;
  const incident = item.incident && typeof item.incident === 'object' && text(item.incident.id)
    ? { id: text(item.incident.id), state: text(item.incident.state), stateLabel: text(item.incident.state_label, text(item.incident.state)), url: text(item.incident.url) }
    : null;
  const closest = item.closest && typeof item.closest === 'object'
    ? { gap: num(item.closest.predicted_gap_m), at: num(item.closest.predicted_at_t), points: (item.closest.closest_points || []).map(point).filter(Boolean) }
    : null;
  return {
    id: text(item.warning_id),
    pair: text(item.pair),
    vehicleIds: Array.isArray(item.vehicle_ids) ? item.vehicle_ids.map(String) : [],
    labels: Array.isArray(item.labels) ? item.labels.map(String) : [],
    firstConflict: num(item.first_conflict_t),
    raisedAt: num(item.warning_t),
    endAt: num(item.end_t),
    clearance: item.clearance && typeof item.clearance === 'object' ? {
      clearFrom: num(item.clearance.observed_clear_from_t),
      reason: text(item.clearance.reason),
    } : { clearFrom: null, reason: '' },
    explanation: text(item.explanation),
    closest,
    incident,
  };
}

/** Normalize one ``/conflict-analyses/<id>/at`` reply. Invalid rows are dropped, never guessed. */
export function normalizeConflictsAt(body) {
  if (!body || typeof body !== 'object' || num(body.t) === null) throw new Error('The conflict estimates could not be read.');
  const vehicles = (Array.isArray(body.vehicles) ? body.vehicles : []).map(vehicle).filter(Boolean);
  const known = new Set(vehicles.map(item => item.id));
  const pairs = (Array.isArray(body.pairs) ? body.pairs : [])
    .filter(item => item && known.has(String(item.a)) && known.has(String(item.b)) && PAIR_STATUS_WORDS[item.status])
    .map(item => ({
      key: text(item.pair),
      a: String(item.a),
      b: String(item.b),
      status: item.status,
      code: text(item.code),
      reason: text(item.reason),
      gap: num(item.predicted_gap_m),
      timeToClosest: num(item.time_to_closest_s),
      margin: num(item.margin_m),
      closest: Array.isArray(item.closest_points) ? item.closest_points.map(point).filter(Boolean) : [],
      explanation: text(item.explanation),
    }));
  return {
    t: num(body.t),
    horizon: num(body.horizon_seconds) ?? 3,
    ruleVersion: text(body.rule_version),
    vehicles,
    pairs,
    warnings: (Array.isArray(body.warnings) ? body.warnings : []).map(warning).filter(Boolean),
    note: text(body.note),
  };
}

/** Vehicles that take part in a raised warning or a conflict estimate at this time. */
export function conflictVehicleIds(conflicts) {
  const ids = new Set();
  if (!conflicts) return ids;
  for (const item of conflicts.warnings) for (const id of item.vehicleIds) ids.add(id);
  for (const pair of conflicts.pairs) if (pair.status === 'conflict') { ids.add(pair.a); ids.add(pair.b); }
  return ids;
}

/** Counts of undecided pairs by plain reason, largest first. */
export function undecidedSummary(conflicts) {
  const counts = new Map();
  for (const pair of conflicts?.pairs || []) {
    if (pair.status !== 'unknown' && pair.status !== 'excluded') continue;
    const words = REASON_WORDS[pair.code] || pair.reason || 'no reason given';
    const key = `${PAIR_STATUS_WORDS[pair.status]}: ${words}`;
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([words, count]) => ({ words, count }));
}
