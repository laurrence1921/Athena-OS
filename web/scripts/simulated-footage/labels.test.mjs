// node --test web/scripts/simulated-footage/labels.test.mjs
import assert from 'node:assert/strict';
import test from 'node:test';
import * as THREE from '../twin-viewer/node_modules/three/build/three.module.js';
import { computeLabels, frameCount, labelsDigest, loadScenario, projectPoint, SCENARIO_IDS } from './labels.mjs';
import { cameraPose, makeCamera } from './world.js';

const FPS = 10;

test('projection of a known ground point matches three Vector3.project', () => {
  const scene = loadScenario('blocked-access');
  for (const [cameraId, variant] of [['camera-west', 0], ['camera-east', 0], ['camera-west', 2]]) {
    const pose = cameraPose(scene.layout, cameraId, variant);
    const camera = makeCamera(THREE, pose, 1280, 720);
    const point = { x: 0, y: 0, z: -12 }; // access-zone centre
    const ndc = new THREE.Vector3(point.x, point.y, point.z).project(camera);
    const [x, y] = projectPoint(camera, point);
    assert.ok(Math.abs(x - (ndc.x + 1) / 2) < 1e-12);
    assert.ok(Math.abs(y - (1 - ndc.y) / 2) < 1e-12);
    // Independent pinhole check from the reported intrinsics.
    const { labels } = computeLabels({ scenarioId: 'normal-traffic', cameraId, variant, fps: 1 });
    const view = new THREE.Matrix4().fromArray(labels.camera.view_matrix);
    const p = new THREE.Vector3(point.x, point.y, point.z).applyMatrix4(view);
    const k = labels.camera.intrinsics;
    const u = (k.fx * (p.x / -p.z) + k.cx) / 1280, v = (k.cy - k.fy * (p.y / -p.z)) / 720;
    assert.ok(Math.abs(u - x) < 1e-5 && Math.abs(v - y) < 1e-5, `${cameraId} v${variant}: ${u},${v} vs ${x},${y}`);
    assert.ok(x > 0 && x < 1 && y > 0 && y < 1, 'zone centre is in frame');
  }
});

test('frame count, bbox bounds and visible fractions for every scenario', () => {
  for (const id of SCENARIO_IDS) {
    const { labels, scene } = computeLabels({ scenarioId: id, fps: FPS });
    assert.equal(labels.frame_count, Math.round(scene.simulation.duration_seconds * FPS));
    assert.equal(labels.frames.length, labels.frame_count);
    assert.equal(labels.frame_count, frameCount(scene, FPS));
    assert.equal(labels.zone.corners.length, 4);
    let seen = 0;
    for (const frame of labels.frames) for (const vehicle of frame.vehicles) {
      assert.ok(vehicle.visible_fraction >= 0 && vehicle.visible_fraction <= 1);
      if (!vehicle.bbox) { assert.equal(vehicle.visible_fraction, 0); continue; }
      seen += 1;
      const [x, y, w, h] = vehicle.bbox;
      for (const value of [x, y, w, h, x + w, y + h]) assert.ok(value >= 0 && value <= 1 + 1e-9, `${id} ${vehicle.id} ${vehicle.bbox}`);
      assert.ok(w > 0 && h > 0);
    }
    assert.ok(seen > 0, `${id} has visible vehicles`);
  }
});

test('label computation is deterministic', () => {
  for (const options of [{ scenarioId: 'blocked-access' }, { scenarioId: 'approaching-conflict', variant: 3 }]) {
    const first = computeLabels({ fps: FPS, ...options }).labels;
    const second = computeLabels({ fps: FPS, ...options }).labels;
    assert.equal(labelsDigest(first), labelsDigest(second));
  }
});

test('variants change the camera, variant 0 is the canonical pose', () => {
  const scene = loadScenario('normal-traffic');
  const canonical = cameraPose(scene.layout, 'camera-west', 0);
  assert.deepEqual(canonical.position, { x: -33, y: 7, z: -10 });
  assert.equal(canonical.fov_vertical_deg, 60);
  assert.notDeepEqual(cameraPose(scene.layout, 'camera-west', 1), canonical);
});

test('blocked-access has a stopped-in-zone interval for the van; normal traffic has none', () => {
  const blocked = computeLabels({ scenarioId: 'blocked-access', fps: FPS }).labels;
  const stops = blocked.events.filter(event => event.type === 'stopped_in_zone' && event.vehicle_id === 'van-01');
  assert.equal(stops.length, 1);
  assert.equal(stops[0].permitted, false);
  assert.ok(stops[0].duration_seconds >= 15, `van stop lasts ${stops[0].duration_seconds} s`);
  const normal = computeLabels({ scenarioId: 'normal-traffic', fps: FPS }).labels;
  assert.equal(normal.events.filter(event => event.type === 'stopped_in_zone').length, 0);
  const permitted = computeLabels({ scenarioId: 'permitted-stop', fps: FPS }).labels;
  assert.ok(permitted.events.some(event => event.type === 'stopped_in_zone' && event.permitted));
});
