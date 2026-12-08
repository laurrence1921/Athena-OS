/* Junction Zero phase 04: observed trails and estimated paths on the recorded junction scene.
   Observed trail = solid line (measurements). Estimated path = dashed line to the prediction horizon,
   ending in a dashed ring whose radius is the estimate's one-sigma uncertainty there.
   Vehicles in a possible conflict use the --c-bad role; the gap at the closest approach is a dotted line. */

export function attachConflictLayer(renderer) {
  return renderer.attachLayer(({ THREE, group, cssToken, render }) => {
    const owned = [];
    const color = role => cssToken(role) || '#838fa1';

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

    function line(points, role, { dashed = false, dash = 0.8, gap = 0.6, opacity = 1, y = 0.45 } = {}) {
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

    function ring([x, z], radius, role, { dashed = true, y = 0.45 } = {}) {
      const points = [];
      for (let index = 0; index <= 40; index += 1) {
        const angle = index / 40 * Math.PI * 2;
        points.push([x + Math.cos(angle) * radius, z + Math.sin(angle) * radius]);
      }
      return line(points, role, { dashed, dash: 0.5, gap: 0.4, y });
    }

    function dot([x, z], role, radius = 0.35) {
      const geometry = new THREE.CircleGeometry(radius, 20);
      geometry.rotateX(-Math.PI / 2);
      const mesh = new THREE.Mesh(geometry, track(new THREE.MeshBasicMaterial({ color: color(role), depthWrite: false }), role));
      mesh.position.set(x, 0.5, z);
      mesh.renderOrder = 4;
      return mesh;
    }

    return {
      clear() {
        dispose();
        render();
      },
      /** Draw one time's trails and estimates. ``highlight`` holds the ids in a conflict. */
      show(conflicts, highlight) {
        dispose();
        if (!conflicts) return render();
        for (const vehicle of conflicts.vehicles) {
          const hot = highlight.has(vehicle.id);
          const role = hot ? '--c-bad' : '--c-text-2';
          const trail = line(vehicle.trail.map(row => row.road), role, { opacity: hot ? 0.95 : 0.55, y: 0.4 });
          if (trail) group.add(trail);
          if (!vehicle.ok || !vehicle.moving || vehicle.path.length < 2) continue;
          const path = line(vehicle.path.map(row => row.road), hot ? '--c-bad' : '--c-warn', { dashed: true, opacity: hot ? 1 : 0.7 });
          if (path) group.add(path);
          const end = vehicle.path[vehicle.path.length - 1];
          const horizon = ring(end.road, Math.max(end.sigma ?? 0.5, 0.3), hot ? '--c-bad' : '--c-warn');
          if (horizon) group.add(horizon);
        }
        for (const pair of conflicts.pairs) {
          if (pair.status !== 'conflict' || pair.closest.length !== 2) continue;
          const link = line(pair.closest, '--c-bad', { dashed: true, dash: 0.25, gap: 0.25, y: 0.55 });
          if (link) group.add(link);
          group.add(dot(pair.closest[0], '--c-bad'), dot(pair.closest[1], '--c-bad'));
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
