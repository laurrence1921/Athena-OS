/* Scripted paths or SUMO telemetry replay. No camera or detector is connected. */
export const DURATION = 48;
const STEP = 0.1;
const ROUTES = {
  'van-01': [[0, 0, -26], [6, 0, -12], [26, 0, -12], [42, 0, -44], [48, 0, -44]],
  'car-01': [[0, -33, 3.5], [12, -10, 3.5], [16, -2, 1.5], [20, 0, -3], [36, 0, -3], [48, 0, -36]],
  'car-02': [[0, 11, -3.5], [12, 40, -3.5], [48, 127, -3.5]],
};

function position(route, time) {
  for (let index = 0; index < route.length - 1; index += 1) {
    const a = route[index], b = route[index + 1];
    if (time < b[0]) {
      const span = b[0] - a[0];
      const factor = Math.max(0, (time - a[0]) / span);
      return { x: a[1] + (b[1] - a[1]) * factor, z: a[2] + (b[2] - a[2]) * factor,
        vx: (b[1] - a[1]) / span, vz: (b[2] - a[2]) / span };
    }
  }
  const last = route.at(-1);
  return { x: last[1], z: last[2], vx: 0, vz: 0 };
}

export function simulationDuration(base) {
  const duration = base.simulation?.duration_seconds;
  return Number.isFinite(duration) && duration > 0 ? duration : DURATION;
}

function replayPosition(frames, time, step, holdFinal = false) {
  if (!Array.isArray(frames) || !frames.length || time < frames[0].time || (!holdFinal && time >= frames.at(-1).time + step - 1e-7)) return null;
  if (time >= frames.at(-1).time) return { ...frames.at(-1) };
  let low = 0, high = frames.length - 1;
  while (low + 1 < high) {
    const middle = Math.floor((low + high) / 2);
    if (frames[middle].time <= time) low = middle;
    else high = middle;
  }
  const a = frames[low], b = frames[high];
  const span = b.time - a.time;
  const factor = span > 0 ? Math.max(0, Math.min(1, (time - a.time) / span)) : 0;
  const interpolate = key => a[key] + (b[key] - a[key]) * factor;
  const turn = Math.atan2(Math.sin(b.heading - a.heading), Math.cos(b.heading - a.heading));
  const vx = interpolate('vx'), vz = interpolate('vz');
  return { x: interpolate('x'), z: interpolate('z'), heading: a.heading + turn * factor,
    speed: Number.isFinite(a.speed) && Number.isFinite(b.speed) ? interpolate('speed') : Math.hypot(vx, vz), vx, vz };
}

export function vehiclesAt(base, time) {
  if (base.replay?.tracks) {
    const configuredStep = base.replay.step_seconds;
    const step = Number.isFinite(configuredStep) && configuredStep > 0 ? configuredStep : 0.2;
    return base.vehicles.flatMap(vehicle => {
      const holdFinal = (base.replay.active_at_end_ids || []).includes(vehicle.id) && time <= simulationDuration(base);
      const point = replayPosition(base.replay.tracks[vehicle.id], time, step, holdFinal);
      return point ? [{ ...vehicle, ...point }] : [];
    });
  }
  return base.vehicles.map(vehicle => {
    const point = position(ROUTES[vehicle.id] || [[0, vehicle.x, vehicle.z], [simulationDuration(base), vehicle.x, vehicle.z]], time);
    const speed = Math.hypot(point.vx, point.vz);
    // The van reverses away while keeping the same orientation.
    const heading = vehicle.id === 'van-01' ? Math.PI
      : speed > 0.01 ? Math.atan2(-point.vx, -point.vz)
        : vehicle.id === 'car-01' ? Math.atan2(-0.5, 1.125) : vehicle.heading;
    return { ...vehicle, ...point, heading, speed };
  });
}

export function overlapsZone(vehicle, zone) {
  const c = Math.abs(Math.cos(vehicle.heading)), s = Math.abs(Math.sin(vehicle.heading));
  const halfX = (c * vehicle.width + s * vehicle.length) / 2;
  const halfZ = (s * vehicle.width + c * vehicle.length) / 2;
  return Math.abs(vehicle.x - zone.x) <= zone.width / 2 + halfX
    && Math.abs(vehicle.z - zone.z) <= zone.depth / 2 + halfZ;
}

export function possibleConflict(vehicles, horizon = 5) {
  let nearest = null;
  for (let a = 0; a < vehicles.length; a += 1) for (let b = a + 1; b < vehicles.length; b += 1) {
    const first = vehicles[a], second = vehicles[b];
    const dx = second.x - first.x, dz = second.z - first.z;
    const vx = second.vx - first.vx, vz = second.vz - first.vz;
    const speedSquared = vx * vx + vz * vz;
    if (speedSquared < 0.01) continue;
    const unconstrainedTime = -(dx * vx + dz * vz) / speedSquared;
    if (unconstrainedTime <= 0) continue;
    const closestTime = Math.min(unconstrainedTime, horizon);
    const distance = Math.hypot(dx + vx * closestTime, dz + vz * closestTime);
    const axesFor = vehicle => {
      const heading = Number.isFinite(vehicle.heading) ? vehicle.heading : Math.atan2(-vehicle.vx, -vehicle.vz);
      return [[Math.cos(heading), -Math.sin(heading)], [Math.sin(heading), Math.cos(heading)]];
    };
    const firstAxes = axesFor(first), secondAxes = axesFor(second);
    const radius = (vehicle, axes, axis) => vehicle.width / 2 * Math.abs(axes[0][0] * axis[0] + axes[0][1] * axis[1])
      + vehicle.length / 2 * Math.abs(axes[1][0] * axis[0] + axes[1][1] * axis[1]);
    // Continuous separating-axis check for fixed-heading rectangular envelopes.
    // A total 0.6 m allowance avoids circle-based warnings in adjacent lanes.
    let entry = 0, exit = horizon;
    for (const axis of [...firstAxes, ...secondAxes]) {
      const separation = dx * axis[0] + dz * axis[1];
      const motion = vx * axis[0] + vz * axis[1];
      const limit = radius(first, firstAxes, axis) + radius(second, secondAxes, axis) + 0.6;
      if (Math.abs(motion) < 1e-9) {
        if (Math.abs(separation) > limit) { exit = -1; break; }
      } else {
        const start = (-limit - separation) / motion, end = (limit - separation) / motion;
        entry = Math.max(entry, Math.min(start, end));
        exit = Math.min(exit, Math.max(start, end));
        if (entry > exit) break;
      }
    }
    if (entry <= exit && exit >= 0 && (!nearest || entry < nearest.seconds)) {
      nearest = { vehicle_ids: [first.id, second.id], seconds: entry, distance,
        margin: (first.width + second.width) / 2 + 0.6, horizon };
    }
  }
  return nearest;
}

export function assessSimulation(base, requestedTime) {
  if (!Number.isFinite(requestedTime)) throw new Error('Simulation time must be finite.');
  const duration = simulationDuration(base);
  const time = Math.max(0, Math.min(duration, requestedTime));
  const stopSeconds = base.simulation?.stop_seconds ?? 5;
  const clearSeconds = base.simulation?.clear_seconds ?? 3;
  const horizon = base.simulation?.prediction_seconds ?? 5;
  const zone = base.layout.zones[0];
  if (!zone) throw new Error('The scenario needs a protected zone.');
  const stoppedSince = new Map();
  const permitted = new Set(base.simulation?.permitted_vehicle_ids || base.permitted_vehicle_ids || []);
  let candidate = null, clearSince = null, occupied = false, stopped = false;
  const times = Array.from({ length: Math.floor(time / STEP) + 1 }, (_, index) => Number((index * STEP).toFixed(6)));
  if (times.at(-1) < time - 1e-7) times.push(time);
  for (const at of times) {
    const vehicles = vehiclesAt(base, at);
    occupied = vehicles.some(vehicle => overlapsZone(vehicle, zone));
    if (occupied) clearSince = null;
    else if (clearSince === null) clearSince = at;
    stopped = false;
    const present = new Set(vehicles.map(vehicle => vehicle.id));
    for (const id of stoppedSince.keys()) if (!present.has(id)) stoppedSince.delete(id);
    for (const vehicle of vehicles) {
      const qualifies = !permitted.has(vehicle.id) && overlapsZone(vehicle, zone) && vehicle.speed < 0.1;
      if (!qualifies) { stoppedSince.delete(vehicle.id); continue; }
      stopped = true;
      if (!stoppedSince.has(vehicle.id)) stoppedSince.set(vehicle.id, at);
      const since = stoppedSince.get(vehicle.id);
      if (!candidate && at - since >= stopSeconds - 1e-7) {
        candidate = { id: base.incidents?.[0]?.id || 'example-access', vehicle_id: vehicle.id, zone_id: zone.id,
          stopped_since: since, raised_at: at, threshold_seconds: stopSeconds };
      }
    }
  }
  const vehicles = vehiclesAt(base, time);
  const bounds = base.layout.bounds;
  const visible = vehicles.filter(vehicle => vehicle.x >= bounds.min_x && vehicle.x <= bounds.max_x
    && vehicle.z >= bounds.min_z && vehicle.z <= bounds.max_z);
  const conflict = possibleConflict(visible, horizon);
  const permittedStop = vehicles.some(vehicle => permitted.has(vehicle.id) && vehicle.speed < 0.1 && overlapsZone(vehicle, zone));
  const clearanceReady = Boolean(candidate && clearSince !== null && time - clearSince >= clearSeconds - 1e-7);
  const phase = clearanceReady ? 'Clearance ready'
    : conflict ? 'Possible conflict'
      : candidate && !stopped ? occupied ? 'Access clearing' : 'Checking clearance'
        : candidate ? 'Blocked access'
          : stopped ? 'Stop timer running'
            : permittedStop ? 'Permitted stop'
              : time >= duration ? 'Replay complete' : vehicles.length ? 'Vehicles arriving' : 'No vehicles present';
  return { time, duration, vehicles, candidate, conflict, occupied, stopped,
    clearSince, clearanceReady, phase, stopSeconds, clearSeconds };
}

export function simulationSnapshot(base, world) {
  return {
    ...base,
    vehicles: world.vehicles,
    incidents: base.incidents.map(incident => ({ ...incident, vehicle_id: world.candidate?.vehicle_id || incident.vehicle_id,
      active: Boolean(world.candidate) && !world.clearanceReady,
      status: world.clearanceReady ? 'Clearance ready' : world.candidate ? 'Needs review' : 'Not raised' })),
    projected_paths: world.conflict ? world.vehicles
      .filter(vehicle => world.conflict.vehicle_ids.includes(vehicle.id) && vehicle.speed > 0.1)
      .map(vehicle => ({ id: 'projection-' + vehicle.id, vehicle_id: vehicle.id,
        points: [[vehicle.x, 0.4, vehicle.z], [vehicle.x + vehicle.vx * world.conflict.horizon, 0.4, vehicle.z + vehicle.vz * world.conflict.horizon]] })) : [],
  };
}

export function createSimulationReview() {
  const actions = [];
  function state(world) {
    const last = actions.at(-1)?.type;
    if (last === 'close') return 'Closed';
    if (last === 'dismiss') return 'Dismissed';
    if (!world.candidate) return 'No alert';
    if (!last) return 'Needs review';
    if (world.clearanceReady) return 'Clearance pending';
    return last === 'respond' ? 'Monitoring' : 'Confirmed';
  }
  function allowed(type, world) {
    const current = state(world);
    return type === 'confirm' ? current === 'Needs review'
      : type === 'dismiss' ? current === 'Needs review'
        : type === 'respond' ? current === 'Confirmed' || (current === 'Clearance pending' && actions.at(-1)?.type === 'confirm')
          : type === 'close' ? current === 'Clearance pending' && actions.at(-1)?.type === 'respond'
            : false;
  }
  return {
    state,
    allowed,
    dispatch(type, world) {
      if (!allowed(type, world)) return false;
      actions.push({ type, time: world.time });
      return true;
    },
    reset() { actions.length = 0; },
    history() { return actions.map(action => ({ ...action })); },
  };
}
