/* Junction Zero phases 05 and 06: lane states, queue outlines, forecast bands, zones at risk and emergency
   arrival on the recorded junction scene. Measured states are solid; estimates are dashed. Every mark has a
   text equivalent in the page's lists, so nothing depends on colour or on the canvas. */

import { STATE_ROLES } from './junction-lane-model.js';

export function attachLaneLayer(renderer) {
  return renderer.attachLayer(({ THREE, group, cssToken, render }) => {
    const owned = [];
    const color = role => cssToken(role) || '#838fa1';
    let zones = [];

    function track(material, role) {
      owned.push({ material, role });
      return material;
    }

    function dispose() {
      for (const child of [...group.children]) {
        child.traverse(object => {
          object.geometry?.dispose();
          if (object.material) {
            object.material.dispose();
            const index = owned.findIndex(entry => entry.material === object.material);
            if (index >= 0) owned.splice(index, 1);
          }
        });
        group.remove(child);
      }
    }

    function line(points, role, { dashed = false, dash = 0.8, gap = 0.6, opacity = 1, y = 0.35 } = {}) {
      if (points.length < 2) return null;
      const geometry = new THREE.BufferGeometry().setFromPoints(points.map(([x, z]) => new THREE.Vector3(x, y, z)));
      const material = track(dashed
        ? new THREE.LineDashedMaterial({ color: color(role), dashSize: dash, gapSize: gap, transparent: true, opacity })
        : new THREE.LineBasicMaterial({ color: color(role), transparent: true, opacity }), role);
      const object = new THREE.Line(geometry, material);
      if (dashed) object.computeLineDistances();
      object.renderOrder = 3;
      return object;
    }

    /* A rectangle along a lane between two centre-line points, ``width`` metres wide. */
    function strip(from, to, width, role, options) {
      const dx = to[0] - from[0], dz = to[1] - from[1];
      const length = Math.hypot(dx, dz);
      if (length < 0.1) return null;
      const nx = -dz / length * width / 2, nz = dx / length * width / 2;
      return line([
        [from[0] + nx, from[1] + nz], [to[0] + nx, to[1] + nz], [to[0] - nx, to[1] - nz],
        [from[0] - nx, from[1] - nz], [from[0] + nx, from[1] + nz],
      ], role, options);
    }

    function ring([x, z], radius, role, { dashed = false, y = 0.3 } = {}) {
      const points = [];
      for (let index = 0; index <= 32; index += 1) {
        const angle = index / 32 * Math.PI * 2;
        points.push([x + Math.cos(angle) * radius, z + Math.sin(angle) * radius]);
      }
      return line(points, role, { dashed, dash: 0.5, gap: 0.4, y });
    }

    function diamond([x, z], role) {
      const size = 1.1;
      const shape = new THREE.Shape();
      shape.moveTo(0, size);
      shape.lineTo(size * 0.7, 0);
      shape.lineTo(0, -size);
      shape.lineTo(-size * 0.7, 0);
      shape.closePath();
      const geometry = new THREE.ShapeGeometry(shape);
      geometry.rotateX(-Math.PI / 2);
      const mesh = new THREE.Mesh(geometry, track(new THREE.MeshBasicMaterial({ color: color(role), side: THREE.DoubleSide, depthWrite: false }), role));
      mesh.position.set(x, 3.4, z);
      mesh.renderOrder = 5;
      return mesh;
    }

    function zoneRect(zone, role, dashed) {
      const hw = zone.width / 2, hd = zone.depth / 2;
      return line([
        [zone.x - hw, zone.z - hd], [zone.x + hw, zone.z - hd], [zone.x + hw, zone.z + hd],
        [zone.x - hw, zone.z + hd], [zone.x - hw, zone.z - hd],
      ], role, { dashed, dash: 0.9, gap: 0.6, y: 0.5 });
    }

    function add(object) {
      if (object) group.add(object);
    }

    return {
      setZones(list) {
        zones = Array.isArray(list) ? list : [];
      },
      clear() {
        dispose();
        render();
      },
      /** Draw one time's lane states and estimates (see normalizeLanesAt). */
      show(lanes) {
        dispose();
        if (!lanes) return render();
        for (const item of lanes.queues) {
          if (!item.isQueue && item.headState !== 'obstruction' && item.headState !== 'blocked_access') continue;
          const role = STATE_ROLES[item.headState] || '--c-text-2';
          add(strip(item.rear, item.headFront, 3.0, role, { dashed: item.headState === 'unknown', opacity: 0.9 }));
        }
        for (const vehicle of lanes.vehicles) {
          if (!vehicle.position || vehicle.state === 'moving') continue;
          add(ring(vehicle.position, 2.0, vehicle.role, { dashed: vehicle.state === 'unknown' }));
        }
        for (const item of lanes.bands) add(strip(item.from, item.to, 3.4, '--c-warn', { dashed: true, opacity: 0.85, y: 0.4 }));
        const byId = new Map(zones.map(zone => [zone.id, zone]));
        for (const state of lanes.zones) {
          const zone = byId.get(state.id);
          if (!zone || state.state === 'clear') continue;
          add(zoneRect(zone, state.state === 'blocked' ? '--c-bad' : '--c-warn', state.state !== 'blocked'));
        }
        for (const vehicle of lanes.vehicles) {
          if (vehicle.emergency && vehicle.position) add(diamond(vehicle.position, '--c-accent'));
        }
        for (const item of lanes.arrivals) {
          if (item.status !== 'ok' || !item.position) continue;
          const zone = byId.get(item.zoneId);
          if (!zone) continue;
          add(line([item.position, [zone.x, zone.z]], '--c-accent', { dashed: true, dash: 0.6, gap: 0.5, y: 0.6 }));
        }
        render();
      },
      updateTheme() {
        for (const entry of owned) entry.material.color.set(color(entry.role));
      },
      dispose,
    };
  });
}
