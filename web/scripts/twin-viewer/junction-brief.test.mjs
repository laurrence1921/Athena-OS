import assert from 'node:assert/strict';
import test from 'node:test';
import { BRIEF_SCENARIOS, briefMatchSets, normalizeTimeline, scenarioIdOf, timelineAt } from './junction-brief.js';

const set = (name, createdAt = '2026-01-01') => ({ id: `${name}@${createdAt}`, name: `${name} · west + east (simulated)`, createdAt });

test('only the five brief scenarios are offered, in storyboard order, newest set each', () => {
  const sets = [
    set('signal-queue'), set('junction-zero-full-failed'), set('car-breakdown'), set('permitted-stop'), set('approaching-conflict'),
    set('junction-zero-full', '2026-01-01'), set('junction-zero-full', '2026-02-01'), set('normal-traffic'), set('blocked-access'),
    set('ambulance-blocked'), set('growing-queue'),
  ];
  const chosen = briefMatchSets(sets);
  assert.deepEqual(chosen.map(item => item.label), [
    '01 Normal conditions', '02 Emerging congestion', '03 Vehicle stalled', '04 Ambulance approaching', '05 Coordinated response',
  ]);
  assert.equal(chosen[4].createdAt, '2026-02-01');
  assert.equal(BRIEF_SCENARIOS.length, 5);
});

test('a scenario id is the whole first word of the set name', () => {
  assert.equal(scenarioIdOf('junction-zero-full-failed · a + b'), 'junction-zero-full-failed');
  assert.equal(scenarioIdOf('Match set 3'), null);
});

test('timeline entries are Ongoing until their resolution time, then show the resolution name', () => {
  const entries = normalizeTimeline({ entries: [
    { id: 'b', t: 12, stage: 'respond', stage_label: 'Respond', text: 'Recommended: ask the driver to move', resolved_t: 55, resolution: 'cleared after removal' },
    { id: 'a', t: 10, stage: 'detect', stage_label: 'Detect', text: 'Van stopped', resolved_t: 55, resolution: 'cleared after removal' },
    { id: 'c', t: 20, stage: 'predict', text: 'Queue growth flagged', resolved_t: null, resolution: null },
    { text: 'no time' },
  ] });
  assert.deepEqual(entries.map(item => item.id), ['a', 'b', 'c']);
  assert.deepEqual(timelineAt(entries, 5), []);
  assert.deepEqual(timelineAt(entries, 11).map(item => item.status), ['Ongoing']);
  assert.deepEqual(timelineAt(entries, 30).map(item => item.status), ['Ongoing', 'Ongoing', 'Ongoing']);
  assert.deepEqual(timelineAt(entries, 55).map(item => item.status),
    ['Resolved — cleared after removal', 'Resolved — cleared after removal', 'Ongoing']);
});
