import assert from 'node:assert/strict';
import test from 'node:test';
import { assessSimulation, createSimulationReview, DURATION, possibleConflict, simulationSnapshot } from './junction-simulation.js';

function scene() {
  return {
    origin: 'simulation',
    simulation: { stop_seconds: 5, clear_seconds: 3, prediction_seconds: 5 },
    layout: { bounds: { min_x: -40, max_x: 40, min_z: -30, max_z: 30 },
      zones: [{ id: 'access-zone', x: 0, z: -12, width: 10, depth: 13 }] },
    vehicles: [
      { id: 'van-01', width: 2.3, length: 5, height: 2.6, x: 0, z: -12, heading: 0 },
      { id: 'car-01', width: 2, length: 4.4, height: 1.5, x: -17, z: 3.5, heading: 0 },
      { id: 'car-02', width: 2, length: 4.4, height: 1.5, x: 19, z: -3.5, heading: 0 },
    ],
    incidents: [{ id: 'example-access', vehicle_id: 'van-01', zone_id: 'access-zone' }],
  };
}

test('a sustained in-zone stop raises a candidate after the configured duration', () => {
  const data = scene();
  assert.equal(assessSimulation(data, 5).candidate, null);
  assert.equal(assessSimulation(data, 10.9).candidate, null);
  const world = assessSimulation(data, 11);
  assert.equal(world.candidate.vehicle_id, 'van-01');
  assert.equal(world.candidate.stopped_since, 6);
  assert.equal(world.candidate.raised_at, 11);
  assert.equal(assessSimulation({ ...data, simulation: { ...data.simulation, stop_seconds: 8 } }, 13.9).candidate, null);
  assert.equal(assessSimulation({ ...data, simulation: { ...data.simulation, stop_seconds: 8 } }, 14).candidate.raised_at, 14);
});

test('alerts follow geometry and stop rules rather than a hard-coded event clock', () => {
  const data = scene();
  data.layout.zones[0].x = 200;
  assert.equal(assessSimulation(data, 48).candidate, null);
  const tooLong = scene();
  tooLong.simulation.stop_seconds = 25;
  assert.equal(assessSimulation(tooLong, 48).candidate, null);
});

test('waiting outside the zone does not create another blocked-access candidate', () => {
  const data = scene();
  for (const time of [20, 24, 30, 34, 40, 48]) {
    assert.equal(assessSimulation(data, time).candidate.vehicle_id, 'van-01');
  }
  assert.equal(assessSimulation(data, 30).clearanceReady, false);
  assert.equal(assessSimulation(data, 34).clearanceReady, true);
  assert.equal(assessSimulation(data, 39).clearanceReady, false, 'Passing traffic still occupies the zone.');
  assert.equal(assessSimulation(data, 48).clearanceReady, true);
});

test('a moving approach can warn but a stopped or off-scene vehicle cannot generate the same warning', () => {
  const data = scene();
  const approach = assessSimulation(data, 19);
  assert.ok(approach.conflict);
  assert.ok(approach.conflict.vehicle_ids.includes('van-01'));
  assert.equal(assessSimulation(data, 22).conflict, null);
  assert.equal(assessSimulation(data, 48).conflict, null);
  const moving = { x: 0, z: 0, vx: 1, vz: 0, width: 2, length: 4 };
  assert.equal(possibleConflict([{ ...moving, id: 'a' }, { ...moving, id: 'b', z: 10 }]), null);
  assert.equal(possibleConflict([{ ...moving, id: 'a' }, { ...moving, id: 'b', x: 10, vx: 2 }]), null);
});

test('snapshots expose simulated projections without changing the source fixture', () => {
  const data = scene();
  const original = structuredClone(data);
  const snapshot = simulationSnapshot(data, assessSimulation(data, 19));
  assert.equal(snapshot.origin, 'simulation');
  assert.equal(snapshot.incidents[0].active, true);
  assert.ok(snapshot.projected_paths.length);
  assert.equal(simulationSnapshot(data, assessSimulation(data, 0)).incidents[0].active, false);
  assert.deepEqual(data, original);
});

test('review requires confirmation, response, fresh clearance, and an explicit close action', () => {
  const data = scene(), review = createSimulationReview();
  assert.equal(review.dispatch('confirm', assessSimulation(data, 0)), false);
  const blocked = assessSimulation(data, 12);
  assert.equal(review.state(blocked), 'Needs review');
  assert.equal(review.dispatch('close', blocked), false);
  assert.equal(review.dispatch('confirm', blocked), true);
  assert.equal(review.dispatch('confirm', blocked), false);
  assert.equal(review.state(blocked), 'Confirmed');
  assert.equal(review.dispatch('respond', blocked), true);
  assert.equal(review.state(blocked), 'Monitoring');
  assert.equal(review.dispatch('close', assessSimulation(data, 30)), false);
  const clear = assessSimulation(data, 34);
  assert.equal(review.state(clear), 'Clearance pending');
  assert.equal(review.dispatch('close', clear), true);
  assert.equal(review.state(clear), 'Closed');
  assert.deepEqual(review.history().map(row => row.type), ['confirm', 'respond', 'close']);
  review.reset();
  assert.equal(review.state(blocked), 'Needs review');
});

test('dismissal is a separate result and reset clears local decisions', () => {
  const review = createSimulationReview(), world = assessSimulation(scene(), 12);
  assert.equal(review.dispatch('dismiss', world), true);
  assert.equal(review.state(world), 'Dismissed');
  assert.equal(review.dispatch('respond', world), false);
  assert.equal(review.dispatch('close', assessSimulation(scene(), 34)), false);
  review.reset();
  assert.deepEqual(review.history(), []);
});

test('time is bounded and replay produces the same facts', () => {
  const data = scene();
  assert.equal(assessSimulation(data, -10).time, 0);
  assert.equal(assessSimulation(data, 100).time, DURATION);
  assert.throws(() => assessSimulation(data, NaN));
  const first = assessSimulation(data, 19);
  assessSimulation(data, 48);
  assert.deepEqual(assessSimulation(data, 19), first);
});
