import { test } from 'node:test';
import assert from 'node:assert/strict';
import { normalizeLanesAt, forecastWords, arrivalWords, STATE_WORDS } from './junction-lane-model.js';

const queueBody = {
  t: 12,
  frame: {
    t: 12,
    vehicles: [
      { vehicle_id: 'g1', label: 'car', state: 'obstruction', reason: 'stopped 6.0 s with 20 m of clear lane ahead', lane: 'west-in', position: [-20, -1.6], emergency: 'not_emergency' },
      { vehicle_id: 'g2', label: 'car', state: 'queued_behind_obstruction', reason: 'queued behind car', lane: 'west-in', position: [-27, -1.6] },
      { vehicle_id: 'g3', label: 'ambulance', state: 'moving', lane: 'east-in', position: [30, 1.6], emergency: 'emergency' },
      { vehicle_id: 'g4', label: 'car', state: 'weird', position: 'bad' },
      { label: 'no id' },
    ],
    queues: [{ queue_id: 'west-in:g1', lane: 'west-in', head: 'g1', members: ['g1', 'g2'], length_vehicles: 2, length_m: 11.3,
      head_front: [-17.8, -1.6], rear: [-29.2, -1.6], head_state: 'obstruction', reason: 'clear lane ahead', is_queue: true }],
  },
  events_raised: [{ event_id: 'o1', vehicle_id: 'g1', lane: 'west-in', raised_t: 9, start_t: 9, open: true }],
};

const forecastBody = {
  t: 12,
  frame: {
    forecasts: [{ queue_id: 'q1', lane: 'west-in', status: 'growing', reason: '3 joined and 0 left in the last 20 s', length_vehicles: 2,
      growth_mps: 0.5, targets: [{ target: 'access-zone', name: 'Keep access clear', kind: 'protected_zone', status: 'forecast', label: '24 s (18–40 s)', seconds: 24 }] }],
    zones: [{ zone_id: 'access-zone', state: 'at_risk', causes: [{ cause: 'spillback_forecast' }] }],
    arrivals: [{ vehicle_id: 'g3', label: 'ambulance', status: 'ok', zone_id: 'access-zone', zone_name: 'Keep access clear', zone_state: 'at_risk',
      arrival: { seconds: 9.5, range: [7.1, null] }, distance_m: 40, position: [30, 1.6], assumption: 'assumes it turns towards the hospital' },
    { vehicle_id: 'g9', status: 'unknown', reason: 'the path is ambiguous' }],
  },
  bands: [{ lane: 'west-in', queue_id: 'q1', from: [-29.2, -1.6], to: [-40, -1.6], label: 'Estimate: queue rear in 30 s' }],
  spillback_warnings: [{ warning_id: 's1', lane: 'west-in', zone_id: 'access-zone', zone_name: 'Keep access clear', raised_t: 10, end_t: 20, open: true, forecast_at_raise: { label: '24 s' } }],
  emergency_warnings: [],
};

test('lane states are normalised and invalid rows dropped', () => {
  const lanes = normalizeLanesAt(queueBody, forecastBody);
  assert.equal(lanes.t, 12);
  assert.equal(lanes.vehicles.length, 4);
  assert.equal(lanes.vehicles[0].stateLabel, STATE_WORDS.obstruction);
  assert.equal(lanes.vehicles[2].emergency, true);
  assert.equal(lanes.vehicles[3].state, 'unknown', 'an unknown state name is shown as unknown');
  assert.equal(lanes.vehicles[3].position, null);
  assert.equal(lanes.queues[0].vehicles, 2);
  assert.deepEqual(lanes.queues[0].rear, [-29.2, -1.6]);
  assert.equal(lanes.events[0].id, 'o1');
  assert.equal(lanes.zones[0].state, 'at_risk');
  assert.equal(lanes.bands.length, 1);
  assert.equal(lanes.spillback[0].label, '24 s');
});

test('forecasts and arrivals are worded as estimates with their range', () => {
  const lanes = normalizeLanesAt(queueBody, forecastBody);
  assert.match(forecastWords(lanes.forecasts[0]), /^Estimate: growing; reaches Keep access clear in 24 s/);
  assert.match(forecastWords({ status: 'insufficient', reason: 'observed for only 4 s', targets: [] }), /^Not enough evidence/);
  const words = arrivalWords(lanes.arrivals[0]);
  assert.match(words, /^Estimate: reaches Keep access clear in 10 s \(7–\? s\)/);
  assert.match(words, /assumes it turns/);
  assert.match(arrivalWords(lanes.arrivals[1]), /arrival unknown, the path is ambiguous/);
});

test('a missing forecast leaves the measured states alone', () => {
  const lanes = normalizeLanesAt(queueBody, null);
  assert.equal(lanes.hasForecast, false);
  assert.equal(lanes.vehicles.length, 4);
  assert.deepEqual(lanes.bands, []);
});
