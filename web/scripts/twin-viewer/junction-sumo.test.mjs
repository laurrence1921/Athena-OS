import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { assessSimulation, createSimulationReview, simulationDuration, simulationSnapshot, vehiclesAt } from './junction-simulation.js';

const scenarioIds = ['normal-traffic', 'blocked-access', 'permitted-stop', 'approaching-conflict', 'car-breakdown'];
const directory = new URL('../../projects/static/projects/sumo-replays/', import.meta.url);
const scenes = Object.fromEntries(scenarioIds.map(id => [id, JSON.parse(readFileSync(new URL(id + '.json', directory), 'utf8'))]));
const manifest = JSON.parse(readFileSync(new URL('manifest.json', directory), 'utf8'));

function close(actual, expected, message, tolerance = 1e-5) {
  assert.ok(Math.abs(actual - expected) <= tolerance, `${message}: ${actual} != ${expected}`);
}

test('actual SUMO exports have finite ordered centre telemetry and reproducible source references', () => {
  assert.equal(manifest.seed, 42);
  for (const id of scenarioIds) {
    const scene = scenes[id];
    assert.equal(scene.origin, 'simulation');
    assert.equal(scene.coordinate_system.type, 'sumo-road-plane');
    assert.equal(scene.simulation.scenario_id, id);
    assert.equal(scene.simulation.source, 'sumo');
    assert.equal(simulationDuration(scene), 60);
    assert.equal(scene.replay.position_reference, 'vehicle-centre');
    assert.match(scene.replay.source_sha256, /^[0-9a-f]{64}$/);
    const record = manifest.scenarios.find(item => item.id === id);
    assert.equal(record.source_sha256, scene.replay.source_sha256);
    assert.equal(record.completed_trips + record.active_at_end, scene.vehicles.length);
    assert.equal(record.active_at_end, scene.replay.active_at_end_ids.length);
    assert.equal(record.collisions, 0);
    assert.deepEqual(Object.keys(scene.replay.tracks).sort(), scene.vehicles.map(vehicle => vehicle.id).sort());
    for (const [vehicleId, frames] of Object.entries(scene.replay.tracks)) {
      assert.equal(frames.length, record.frames[vehicleId]);
      assert.ok(frames.length > 1);
      let previous = -Infinity;
      for (const frame of frames) {
        for (const field of ['time', 'x', 'z', 'heading', 'speed', 'vx', 'vz']) assert.ok(Number.isFinite(frame[field]), `${id}/${vehicleId}/${field}`);
        assert.ok(frame.time > previous, `${id}/${vehicleId} timestamps must increase`);
        assert.ok(frame.time >= 0 && frame.time <= simulationDuration(scene));
        assert.ok(frame.speed >= 0);
        close(Math.hypot(frame.vx, frame.vz), frame.speed, 'Velocity magnitude matches SUMO speed', 2e-5);
        previous = frame.time;
      }
    }
  }
});

test('normal traffic never accumulates a blocked-access candidate', () => {
  const scene = scenes['normal-traffic'];
  assert.ok(Array.from({ length: 60 }, (_, i) => assessSimulation(scene, i)).some(world => world.occupied));
  assert.equal(assessSimulation(scene, 60).candidate, null, 'Passing through the zone must not count as a sustained stop.');
  for (let step = 0; step <= 300; step += 1) {
    assert.equal(assessSimulation(scene, step * 0.2).conflict, null, 'Separated normal traffic must not produce conflict warnings.');
  }
});

test('the blocked trace raises from an actual stop and later permits explicit operator clearance', () => {
  const scene = scenes['blocked-access'];
  const blocked = assessSimulation(scene, 12);
  assert.equal(blocked.candidate.vehicle_id, 'van-01');
  assert.equal(blocked.candidate.zone_id, 'access-zone');
  assert.equal(blocked.occupied, true);
  assert.equal(blocked.stopped, true);
  close(blocked.candidate.raised_at - blocked.candidate.stopped_since, scene.simulation.stop_seconds, 'Candidate stop threshold');
  assert.equal(assessSimulation(scene, blocked.candidate.raised_at - 0.1).candidate, null);
  assert.equal(assessSimulation(scene, 25).clearanceReady, false);
  const cleared = assessSimulation(scene, 40);
  assert.equal(cleared.occupied, false);
  assert.equal(cleared.clearanceReady, true);
  const review = createSimulationReview();
  assert.equal(review.dispatch('close', blocked), false);
  assert.equal(review.dispatch('confirm', blocked), true);
  assert.equal(review.dispatch('respond', blocked), true);
  assert.equal(review.state(cleared), 'Clearance pending');
  assert.equal(review.dispatch('close', cleared), true);
  assert.equal(review.state(cleared), 'Closed');
});

test('a permit suppresses an alert for the same physical stopping trace', () => {
  const permitted = scenes['permitted-stop'];
  assert.deepEqual(permitted.replay.tracks, scenes['blocked-access'].replay.tracks);
  assert.ok(permitted.simulation.permitted_vehicle_ids.includes('van-01'));
  const waiting = assessSimulation(permitted, 12);
  assert.equal(waiting.occupied, true, 'A permit must not erase physical occupancy.');
  assert.equal(waiting.candidate, null);
  assert.equal(assessSimulation(permitted, 60).candidate, null);
  const withoutPermit = structuredClone(permitted);
  withoutPermit.simulation.permitted_vehicle_ids = [];
  assert.equal(assessSimulation(withoutPermit, 12).candidate.vehicle_id, 'van-01');
});

test('actual approaching telemetry raises a projected conflict before SUMO yields', () => {
  const scene = scenes['approaching-conflict'];
  const warnings = [];
  for (let step = 0; step <= 300; step += 1) {
    const world = assessSimulation(scene, step * 0.2);
    if (world.conflict) warnings.push(world);
  }
  assert.ok(warnings.length > 0, 'The prepared approaching scenario must exercise the conflict rule.');
  const first = warnings[0];
  assert.deepEqual([...first.conflict.vehicle_ids].sort(), ['car-01', 'van-01']);
  assert.ok(first.time < 5, 'The warning must occur during approach, not after the vehicles have left.');
  assert.ok(first.conflict.seconds >= 0 && first.conflict.seconds <= scene.simulation.prediction_seconds);
  assert.equal(assessSimulation(scene, 60).conflict, null);
  const snapshot = simulationSnapshot(scene, first);
  assert.ok(snapshot.projected_paths.length > 0);
  assert.equal(snapshot.origin, 'simulation');
});

test('replay interpolates samples and removes vehicles before departure and after arrival', () => {
  const scene = scenes['normal-traffic'];
  assert.deepEqual(vehiclesAt(scene, 0).map(vehicle => vehicle.id), ['van-01']);
  const frames = scene.replay.tracks['car-01'];
  assert.ok(!vehiclesAt(scene, frames[0].time - 0.1).some(vehicle => vehicle.id === 'car-01'));
  assert.ok(!vehiclesAt(scene, frames.at(-1).time + scene.replay.step_seconds + 0.1).some(vehicle => vehicle.id === 'car-01'));
  const a = frames[5], b = frames[6];
  const vehicle = vehiclesAt(scene, (a.time + b.time) / 2).find(item => item.id === 'car-01');
  close(vehicle.x, (a.x + b.x) / 2, 'Interpolated X');
  close(vehicle.z, (a.z + b.z) / 2, 'Interpolated Z');
  close(vehicle.speed, (a.speed + b.speed) / 2, 'Interpolated speed');
  assert.equal(assessSimulation(scene, 100).time, 60);
  assert.deepEqual(vehiclesAt(scene, 60), [], 'Completed vehicles must not remain parked at their last sample.');
});

test('seeking and snapshots do not mutate prepared SUMO data', () => {
  for (const scene of Object.values(scenes)) {
    const original = structuredClone(scene);
    const first = assessSimulation(scene, 12);
    simulationSnapshot(scene, first);
    assessSimulation(scene, 60);
    assert.deepEqual(assessSimulation(scene, 12), first);
    assert.deepEqual(scene, original);
  }
});


test('a broken-down car keeps access blocked while twenty passing cars and two followers use the network', () => {
  const scene = scenes['car-breakdown'];
  assert.equal(scene.vehicles.length, 23);
  assert.equal(scene.vehicles.find(vehicle => vehicle.id === 'breakdown-car').kind, 'car');
  const busy = assessSimulation(scene, 22);
  assert.ok(busy.vehicles.length >= 8, 'The busy chapter should show several vehicles at once.');
  assert.equal(busy.candidate.vehicle_id, 'breakdown-car');
  assert.equal(busy.occupied, true);
  assert.ok(busy.vehicles.filter(vehicle => vehicle.id.startsWith('access-')).every(vehicle => vehicle.speed < 0.1));
  assert.ok(busy.vehicles.some(vehicle => vehicle.id.startsWith('traffic-') && vehicle.speed > 1));
  const final = assessSimulation(scene, 60);
  assert.equal(final.occupied, true, 'Ending a replay must not erase an unresolved breakdown.');
  assert.equal(final.clearanceReady, false);
  assert.deepEqual(final.vehicles.map(vehicle => vehicle.id).sort(), ['access-01', 'access-02', 'breakdown-car']);
  assert.equal(manifest.scenarios.find(record => record.id === 'car-breakdown').completed_trips, 20);
  const review = createSimulationReview();
  assert.equal(review.dispatch('confirm', busy), true);
  assert.equal(review.dispatch('respond', busy), true);
  assert.equal(review.state(final), 'Monitoring');
  assert.equal(review.dispatch('close', final), false, 'Recording a response does not remove a broken-down car.');
  assert.equal(assessSimulation(scene, 8.7).candidate, null);
  assert.equal(assessSimulation(scene, 9).candidate.vehicle_id, 'breakdown-car');
});
