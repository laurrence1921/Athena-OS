import assert from 'node:assert/strict';
import test from 'node:test';
import {
  BRIEF_SCENARIOS, accessStatus, briefMatchSets, calledAt, incidentLabels, normalizeTimeline, respondersAt, scenarioIdOf, stageProgress, timelineAt,
} from './junction-brief.js';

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

const step = (state, t, source = 'recorded') => ({ state, label: state, t, source });
const fixture = () => normalizeTimeline({ entries: [
  { id: 'd', t: 12.5, stage: 'detect', text: 'Van stopped in the emergency lane — incident candidate', incident_id: 'abc', resolved_t: 55.6, resolution: 'cleared after removal', responders: [] },
  { id: 'a', t: 25.4, stage: 'assess', text: 'Ambulance detected, ETA 2 s', resolved_t: 32.6, resolution: 'ambulance reached the entrance' },
  { id: 'r', t: 12.5, stage: 'respond', text: 'Recommended: ask the driver to move', incident_id: 'abc', resolved_t: 55.6, resolution: 'cleared after removal', responders: [
    { role_id: 'security', role: 'Security (ground staff)', channel: '5G push to handheld', task: 'Ask the driver to move', steps: [
      step('notified', 12.5), step('acknowledged', 15, 'estimate'), step('on_scene', 40, 'estimate'), step('cleared', 55.6, 'observed')] },
    { role_id: 'traffic', role: 'Traffic control', channel: 'Signal override', task: 'Hold the green', steps: [step('notified', 13), step('acknowledged', null, null)] },
  ] },
  { id: 'v', t: 55.6, stage: 'verify', text: 'Clearance confirmed', incident_id: 'abc', resolved_t: 55.6, resolution: 'cleared after removal' },
] });

test('responders are normalised to the four steps; missing or empty responders are fine', () => {
  const entries = fixture();
  const respond = entries.find(item => item.id === 'r');
  assert.equal(respond.responders.length, 2);
  assert.deepEqual(respond.responders[1].steps.map(item => item.t), [13, null, null, null]);
  assert.deepEqual(entries.find(item => item.id === 'd').responders, []);
  assert.deepEqual(entries.find(item => item.id === 'a').responders, []);
  assert.deepEqual(normalizeTimeline({ entries: [{ t: 1, text: 'x', stage: 'respond', responders: 'nope' }] })[0].responders, []);
  assert.deepEqual(respondersAt({ responders: [] }, 5), []);
});

test('a responder step is the last one reached; estimates stay marked', () => {
  const respond = fixture().find(item => item.id === 'r');
  const at = time => respondersAt(respond, time)[0];
  assert.equal(at(10).called, false);
  assert.equal(at(14).current, 0);
  assert.equal(at(16).steps[1].current, true);
  assert.equal(at(16).steps[1].source, 'estimate');
  assert.equal(at(41).current, 2);
  assert.equal(at(60).cleared, true);
});

test('who is called: notified and not cleared; cleared roles are listed apart', () => {
  const entries = fixture();
  assert.deepEqual(calledAt(entries, 5), { active: [], cleared: [], respondShown: false });
  const mid = calledAt(entries, 20);
  assert.deepEqual(mid.active.map(item => item.role), ['Security (ground staff)', 'Traffic control']);
  assert.equal(mid.active[0].step, 'Acknowledged');
  assert.equal(mid.active[0].estimated, true);
  assert.deepEqual(calledAt(entries, 60).cleared, ['Security (ground staff)']);
});

test('stage progress follows the brief order: the furthest stage reached is current', () => {
  const entries = fixture();
  const at = time => stageProgress(entries, time, 0).map(item => `${item.id}${item.reached ? '+' : '-'}${item.current ? '*' : ''}`).join(' ');
  assert.equal(at(5), 'observe+* predict- detect- assess- respond-');
  assert.equal(at(13), 'observe+ predict- detect+ assess- respond+*');
  // The ambulance is assessed after the response started: the stepper stays at Respond & verify.
  assert.equal(at(26), 'observe+ predict- detect+ assess+ respond+*');
  assert.equal(stageProgress(entries, 26)[4].verifiedT, null);
  assert.equal(stageProgress(entries, 60)[4].verified, true);
  assert.equal(typeof stageProgress(entries, 60)[4].verifiedT, 'number');
  assert.equal(stageProgress(entries, 60)[1].available, false);
  assert.equal(stageProgress(entries, 60)[3].t, 25.4);
});

test('incidents are named by order and what happened, never by raw id', () => {
  const labels = incidentLabels(fixture());
  assert.equal(labels.get('abc'), 'Incident 1 · van, emergency lane');
});

test('the headline reflects the zone state, the blocker and the resolution', () => {
  const entries = fixture();
  const lanes = (zoneState, extra = {}) => ({ zones: [{ id: 'z', state: zoneState, causes: [] }], arrivals: [], vehicles: [], ...extra });
  assert.equal(accessStatus({ lanes: null, entries, t: 5 }).level, 'unknown');
  assert.equal(accessStatus({ lanes: lanes('clear'), entries, t: 5 }).text, 'Hospital access CLEAR');
  assert.equal(accessStatus({ lanes: lanes('at_risk'), entries, t: 5 }).phrase, 'AT RISK — queue growing');
  const van = { vehicles: [{ state: 'blocked_access', label: 'van', stoppedFor: 8.2 }] };
  assert.equal(accessStatus({ lanes: lanes('blocked', van), entries, t: 20 }).phrase, 'BLOCKED — van stopped 8 s');
  const ambulance = { ...van, arrivals: [{ status: 'ok', seconds: 1.8 }] };
  assert.equal(accessStatus({ lanes: lanes('blocked', ambulance), entries, t: 26 }).phrase, 'BLOCKED — ambulance in 2 s');
  const openOnly = normalizeTimeline({ entries: [{ id: 'x', t: 12, stage: 'detect', text: 'Van stopped in the emergency lane — incident candidate', incident_id: 'i', resolved_t: null, resolution: null }] });
  assert.equal(accessStatus({ lanes: lanes('clear'), entries: openOnly, t: 20 }).phrase, 'BLOCKED — van stopped in emergency lane');
  assert.equal(accessStatus({ lanes: lanes('clear'), entries: openOnly, t: 5 }).phrase, 'CLEAR');
  const done = accessStatus({ lanes: lanes('clear'), entries, t: 60 });
  assert.equal(done.level, 'resolved');
  assert.equal(done.phrase, 'RESOLVED — cleared after removal');
});

test('a responder step the clearance made unnecessary keeps its not_needed source', () => {
  const [entry] = normalizeTimeline({ entries: [{ id: 'r', t: 1, stage: 'respond', text: 'x', responders: [{
    role_id: 'security', role: 'Security', steps: [
      { state: 'notified', label: 'Notified', t: 1, source: 'recorded' },
      { state: 'acknowledged', label: 'Acknowledged', t: 5, source: 'estimate' },
      { state: 'on_scene', label: 'On scene', t: null, source: 'not_needed' },
      { state: 'cleared', label: 'Cleared', t: 9, source: 'observed' },
    ] }] }] });
  const steps = entry.responders[0].steps;
  assert.equal(steps[2].source, 'not_needed');
  assert.equal(respondersAt(entry, 10)[0].current, 3);
});
