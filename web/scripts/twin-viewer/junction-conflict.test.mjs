import assert from 'node:assert/strict';
import test from 'node:test';
import { conflictVehicleIds, normalizeConflictsAt, undecidedSummary } from './junction-conflict-model.js';

const body = {
  t: 4.5,
  horizon_seconds: 3,
  rule_version: 'junction-conflict-cv-2',
  vehicles: [
    { vehicle_id: 'g1', label: 'van', status: 'ok', position: [1.5, -11], speed_mps: 5, moving: true, sigma_position_m: 0.4,
      sigma_velocity_mps: 0.5, input_interval: [3.5, 4.5], observations: 10,
      observed_trail: [{ common_t: 4.4, road: [1.5, -11.2], source_id: 's1' }, { common_t: 'bad', road: [0, 0] }],
      estimated_path: [{ dt_s: 0, road: [1.5, -11], sigma_m: 0.4 }, { dt_s: 3, road: [1.5, 4], sigma_m: 1.6 }] },
    { vehicle_id: 'cam:s1:track:1', label: 'car', status: 'ok', position: [-9, -1.8], speed_mps: 7, moving: true,
      sigma_position_m: 0.5, sigma_velocity_mps: 0.5, observed_trail: [], estimated_path: [{ dt_s: 0, road: [-9, -1.8] }] },
    { vehicle_id: 'cam:s2:track:3', label: 'car', status: 'insufficient', reason: 'last observed 0.6 s ago',
      position: [1, 1], estimated_path: [{ dt_s: 0, road: [1, 1] }] },
    { label: 'no id' },
  ],
  pairs: [
    { pair: 'cam:s1:track:1 × g1', a: 'g1', b: 'cam:s1:track:1', status: 'conflict', code: 'conflict', predicted_gap_m: 0, time_to_closest_s: 1.2,
      margin_m: 1.6, closest_points: [[1.5, -5], [-1, -1.8]] },
    { pair: 'x', a: 'g1', b: 'cam:s2:track:3', status: 'unknown', code: 'stale', reason: 'car: last observed 0.6 s ago' },
    { pair: 'y', a: 'cam:s1:track:1', b: 'cam:s2:track:3', status: 'unknown', code: 'stale' },
    { pair: 'z', a: 'g1', b: 'missing', status: 'conflict' },
    { pair: 'w', a: 'g1', b: 'cam:s1:track:1', status: 'made-up' },
  ],
  warnings: [{ warning_id: 'w1', pair: 'cam:s1:track:1 × g1', vehicle_ids: ['g1', 'cam:s1:track:1'], labels: ['van', 'car'],
    first_conflict_t: 3.8, warning_t: 4.2, end_t: 6.7, clearance: { observed_clear_from_t: null, reason: 'gone' },
    closest: { predicted_gap_m: 0, predicted_at_t: 5.4, closest_points: [[1, 2], [3, 4]] },
    incident: { id: 'abc', state: 'needs_review', state_label: 'Needs review', url: '/junction/incidents?incident=abc' } }],
};

test('conflict estimates keep measurements and estimates apart and drop invalid rows', () => {
  const value = normalizeConflictsAt(body);
  assert.equal(value.vehicles.length, 3);
  const van = value.vehicles[0];
  assert.deepEqual(van.trail, [{ t: 4.4, road: [1.5, -11.2], sourceId: 's1' }]);
  assert.equal(van.path.length, 2);
  const stale = value.vehicles[2];
  assert.equal(stale.ok, false);
  assert.equal(stale.position, null, 'an insufficient estimate has no position');
  assert.deepEqual(stale.path, [], 'an insufficient estimate has no path');
  assert.equal(value.pairs.length, 3, 'pairs with unknown vehicles or statuses are dropped');
  assert.equal(value.warnings[0].incident.stateLabel, 'Needs review');
  assert.equal(value.warnings[0].clearance.clearFrom, null);
});

test('conflict vehicles and the undecided summary', () => {
  const value = normalizeConflictsAt(body);
  assert.deepEqual([...conflictVehicleIds(value)].sort(), ['cam:s1:track:1', 'g1']);
  assert.deepEqual(undecidedSummary(value), [{ words: 'Unknown: a vehicle’s last observation is too old', count: 2 }]);
  assert.deepEqual([...conflictVehicleIds(null)], []);
});

test('a reply without a time is refused', () => {
  assert.throws(() => normalizeConflictsAt({ vehicles: [] }), /could not be read/);
});
