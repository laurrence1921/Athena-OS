import assert from 'node:assert/strict';
import test from 'node:test';
import {
  createSnapshotScheduler, footageTime, incidentsForSource, normalizeDetail, normalizeMatchSetList, normalizeSnapshot,
} from './junction-recorded-model.js';

function fakeClock() {
  let time = 0;
  const timers = [];
  return {
    now: () => time,
    setTimer(fn, wait) { const timer = { at: time + wait, fn }; timers.push(timer); return timer; },
    clearTimer(timer) { const index = timers.indexOf(timer); if (index >= 0) timers.splice(index, 1); },
    async advance(ms) {
      const end = time + ms;
      for (;;) {
        timers.sort((a, b) => a.at - b.at);
        const next = timers[0];
        if (!next || next.at > end) break;
        timers.shift();
        time = next.at;
        next.fn();
        await new Promise(resolve => setImmediate(resolve));
      }
      time = end;
      await new Promise(resolve => setImmediate(resolve));
    },
  };
}

test('snapshot requests are limited to five per second and the newest time wins', async () => {
  const clock = fakeClock();
  const started = [];
  const shown = [];
  const scheduler = createSnapshotScheduler({
    load: request => { started.push(request.time); return { t: request.time }; },
    onResult: result => shown.push(result.t),
    now: clock.now, setTimer: clock.setTimer, clearTimer: clock.clearTimer,
  });
  for (let frame = 0; frame < 60; frame += 1) {
    scheduler.request({ time: frame / 60 });
    await clock.advance(1000 / 60);
  }
  await clock.advance(400);
  assert.ok(started.length <= 6, `started ${started.length} requests in one second`);
  assert.equal(shown.at(-1), 59 / 60);
});

test('a seek aborts the request in flight and late replies are ignored', async () => {
  const clock = fakeClock();
  const resolvers = [];
  const shown = [];
  const aborted = [];
  const scheduler = createSnapshotScheduler({
    load: (request, signal) => new Promise(resolve => {
      signal.addEventListener('abort', () => aborted.push(request.time));
      resolvers.push(() => resolve({ t: request.time }));
    }),
    onResult: result => shown.push(result.t),
    now: clock.now, setTimer: clock.setTimer, clearTimer: clock.clearTimer,
  });
  scheduler.request({ time: 1, replace: true });
  await clock.advance(250);
  scheduler.request({ time: 9, replace: true });
  await clock.advance(10);
  assert.deepEqual(aborted, [1]);
  resolvers[1]();
  resolvers[0]();
  await clock.advance(10);
  assert.deepEqual(shown, [9]);
});

test('playback requests wait for a slow reply instead of aborting it', async () => {
  const clock = fakeClock();
  const resolvers = [];
  const shown = [];
  const scheduler = createSnapshotScheduler({
    load: request => new Promise(resolve => resolvers.push(() => resolve({ t: request.time }))),
    onResult: result => shown.push(result.t),
    now: clock.now, setTimer: clock.setTimer, clearTimer: clock.clearTimer,
  });
  scheduler.request({ time: 1 });
  await clock.advance(300);
  scheduler.request({ time: 1.3 });
  scheduler.request({ time: 1.4 });
  await clock.advance(300);
  assert.equal(resolvers.length, 1);
  resolvers[0]();
  await clock.advance(10);
  assert.deepEqual(shown, [1]);
  assert.equal(resolvers.length, 2);
  resolvers[1]();
  await clock.advance(10);
  assert.deepEqual(shown, [1, 1.4]);
});

test('cancel drops queued and in-flight work', async () => {
  const clock = fakeClock();
  const shown = [];
  let resolve;
  const scheduler = createSnapshotScheduler({
    load: request => new Promise(done => { resolve = () => done({ t: request.time }); }),
    onResult: result => shown.push(result.t),
    now: clock.now, setTimer: clock.setTimer, clearTimer: clock.clearTimer,
  });
  scheduler.request({ time: 2 });
  await clock.advance(1);
  scheduler.cancel();
  resolve();
  await clock.advance(500);
  assert.deepEqual(shown, []);
});

test('snapshots drop invalid positions instead of drawing them at the origin', () => {
  const snapshot = normalizeSnapshot({
    t: 4,
    vehicles: [
      { id: 'g1', status: 'matched', label: 'car', road: [1.5, -12], radius_m: 0.8, heading: null, age_s: 0.1, stale: false, sources: [{ source_id: 3, pts: 2.5, common_t: 3.9, track_id: 4 }] },
      { id: 'g2', status: 'matched', road: [null, 2] },
      { id: 'g3', status: 'single_camera', road: 'bad' },
      { id: 'cam:5:track:2', status: 'weird', road: { x: 0, z: 0 }, age_s: 0.8 },
    ],
    cameras: [{ source_id: 3, coverage_road: [[0, 0], [1, 0], [1, 1]], status: 'stale', last_common_t: 2.5 }],
    incidents: [{ id: 7, state: 'confirmed', zone_id: 'access-zone', url: '/junction/incidents?incident=7&t=2', source_pts: 2 }],
    gaps: [{ source_id: 3, track_id: 4, since_common_t: 3.1 }],
  });
  assert.deepEqual(snapshot.vehicles.map(item => item.id), ['g1', 'cam:5:track:2']);
  assert.equal(snapshot.dropped, 2);
  assert.equal(snapshot.vehicles[1].status, 'uncertain');
  assert.equal(snapshot.vehicles[1].stale, true);
  assert.equal(snapshot.vehicles[0].sources[0].sourceId, '3');
  assert.equal(snapshot.cameras[0].status, 'stale');
  assert.equal(snapshot.incidents[0].url, '/junction/incidents?incident=7&t=2');
  assert.throws(() => normalizeSnapshot({ vehicles: [] }));
});

test('incident links must stay on this site', () => {
  const snapshot = normalizeSnapshot({ t: 1, incidents: [{ id: 1, url: 'https://elsewhere.example/x' }] });
  assert.equal(snapshot.incidents[0].url, '');
});

test('footage time is common time minus the offset and empty outside the recording', () => {
  assert.equal(footageTime(10, 2.5, 20), 7.5);
  assert.equal(footageTime(1, 2.5, 20), null);
  assert.equal(footageTime(30, 2.5, 20), null);
  assert.equal(footageTime(30, -2, null), 32);
});

test('match set detail keeps calibration quality and the clock offset with its error', () => {
  const detail = normalizeDetail({
    id: 4, name: 'Two cameras', time_range: { start: 0, end: 42 },
    layout: { version: 1, layout: { roads: [{ id: 'r', x: 0, z: 0, width: 80, depth: 6.4 }], zones: [], buildings: [], cameras: [] } },
    data_source: { kind: 'simulated', label: 'Simulated footage' },
    cameras: [{ source_id: 9, name: 'East camera', recording: { id: 3, content_url: '/m/3', duration_seconds: 40 },
      calibration: { version: 2, rms_check_m: 0.31, status: 'valid' }, alignment: { offset_seconds: 1.2, residual_error_seconds: 0.04, method: 'track_alignment' } }],
  });
  assert.equal(detail.id, '4');
  assert.deepEqual(detail.range, { start: 0, end: 42 });
  assert.equal(detail.source.simulated, true);
  assert.equal(detail.cameras[0].rmsCheck, 0.31);
  assert.equal(detail.cameras[0].offset, 1.2);
  assert.equal(detail.cameras[0].residual, 0.04);
  assert.equal(detail.cameras[0].contentUrl, '/m/3');
  assert.ok(detail.layout.bounds.min_x < 0 && detail.layout.bounds.max_x > 0);
  assert.throws(() => normalizeDetail({ id: 1 }));
});

test('match set lists accept a plain array or an object with match_sets', () => {
  assert.equal(normalizeMatchSetList([{ id: 1 }]).length, 1);
  assert.equal(normalizeMatchSetList({ match_sets: [{ id: 1, name: 'A' }, { name: 'no id' }] }).length, 1);
  assert.deepEqual(normalizeMatchSetList({}), []);
});

test('incident links attach to sources of the same recording', () => {
  const incidents = [{ id: '1', recordingId: 3, executionId: null, sourceId: '' }, { id: '2', recordingId: 4, executionId: null, sourceId: '' }];
  assert.deepEqual(incidentsForSource(incidents, { recordingId: 3, executionId: 8, sourceId: '9' }).map(item => item.id), ['1']);
});
