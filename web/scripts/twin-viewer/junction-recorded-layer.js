/* Junction Zero phase 03: recorded positions drawn on the phase 00 road plane.
   Status uses colour plus shape and line pattern:
   matched = accent puck with a solid ring, single camera = neutral puck with a solid ring,
   uncertain = warning diamond with a dashed ring, stale = faded. The ring is the uncertainty
   radius (about 95 %). Camera coverage is a flat outline; stale coverage is dashed. */

const STATUS_ROLE = { matched: '--c-accent', single_camera: '--c-text-2', uncertain: '--c-warn' };

export function attachRecordedLayer(renderer) {
  return renderer.attachLayer(({ THREE, group, cssToken, render }) => {
    const coverageGroup = new THREE.Group();
    const markerGroup = new THREE.Group();
    const incidentGroup = new THREE.Group();
    const selectionGroup = new THREE.Group();
    group.add(coverageGroup, markerGroup, incidentGroup, selectionGroup);
    const owned = [];          // { material, role, opacity } recoloured on theme change
    const textures = [];       // { texture, paint } repainted on theme change
    let selectedId = null;
    let positions = new Map(); // id → [x, z, radius]
    let zones = [];

    const color = role => cssToken(role) || '#838fa1';

    function track(material, role) {
      owned.push({ material, role });
      return material;
    }

    function disposeChildren(parent) {
      for (const child of [...parent.children]) {
        child.traverse(object => {
          object.geometry?.dispose();
          const surfaces = Array.isArray(object.material) ? object.material : object.material ? [object.material] : [];
          for (const surface of surfaces) {
            surface.map?.dispose();
            surface.dispose();
            const index = owned.findIndex(entry => entry.material === surface);
            if (index >= 0) owned.splice(index, 1);
            const textureIndex = textures.findIndex(entry => entry.texture === surface.map);
            if (textureIndex >= 0) textures.splice(textureIndex, 1);
          }
        });
        parent.remove(child);
      }
    }

    function ring(radius, role, { dashed = false, opacity = 1, y = 0.3, segments = 48 } = {}) {
      const points = [];
      for (let index = 0; index < segments; index += 1) {
        const angle = index / segments * Math.PI * 2;
        points.push(new THREE.Vector3(Math.cos(angle) * radius, y, Math.sin(angle) * radius));
      }
      const geometry = new THREE.BufferGeometry().setFromPoints(points);
      const material = track(dashed
        ? new THREE.LineDashedMaterial({ color: color(role), dashSize: 0.6, gapSize: 0.45, transparent: true, opacity })
        : new THREE.LineBasicMaterial({ color: color(role), transparent: true, opacity }), role);
      const line = new THREE.LineLoop(geometry, material);
      if (dashed) line.computeLineDistances();
      line.renderOrder = 2;
      return line;
    }

    function disc(radius, role, opacity, y = 0.24) {
      const geometry = new THREE.CircleGeometry(Math.max(radius, 0.05), 40);
      geometry.rotateX(-Math.PI / 2);
      const material = track(new THREE.MeshBasicMaterial({ color: color(role), transparent: true, opacity, depthWrite: false }), role);
      const mesh = new THREE.Mesh(geometry, material);
      mesh.position.y = y;
      return mesh;
    }

    function sprite(paint, scale) {
      const source = document.createElement('canvas');
      source.width = 256; source.height = 96;
      const context = source.getContext('2d');
      if (!context) return null;
      const texture = new THREE.CanvasTexture(source);
      texture.colorSpace = THREE.SRGBColorSpace;
      const entry = { texture, paint: () => { context.clearRect(0, 0, source.width, source.height); paint(context, source); texture.needsUpdate = true; } };
      entry.paint();
      textures.push(entry);
      const material = new THREE.SpriteMaterial({ map: texture, depthTest: false, transparent: true });
      const object = new THREE.Sprite(material);
      object.scale.set(scale, scale * source.height / source.width, 1);
      object.renderOrder = 6;
      return object;
    }

    function tag(text, role, faded) {
      return sprite((context, source) => {
        const font = getComputedStyle(document.body).fontFamily || 'sans-serif';
        context.globalAlpha = faded ? 0.6 : 1;
        context.fillStyle = color('--c-surface');
        context.fillRect(4, 14, source.width - 8, 68);
        context.strokeStyle = color(role);
        context.lineWidth = 5;
        if (role === '--c-warn') context.setLineDash([12, 8]);
        context.strokeRect(4, 14, source.width - 8, 68);
        context.setLineDash([]);
        context.fillStyle = color('--c-text');
        context.font = `650 38px ${font}`;
        context.textAlign = 'center';
        context.textBaseline = 'middle';
        context.fillText(text, source.width / 2, 49, source.width - 24);
      }, 5.2);
    }

    function marker(vehicle, shortName) {
      const role = STATUS_ROLE[vehicle.status] || '--c-warn';
      const faded = vehicle.stale;
      const fill = faded ? 0.06 : 0.14;
      const item = new THREE.Group();
      item.position.set(vehicle.road[0], 0, vehicle.road[1]);
      item.userData.selectableId = vehicle.id;
      const radius = Math.max(vehicle.radius, 0.5);
      item.add(disc(radius, role, fill));
      item.add(ring(radius, role, { dashed: vehicle.status === 'uncertain' || faded, opacity: faded ? 0.45 : 1 }));
      if (vehicle.status === 'matched') item.add(ring(Math.max(radius * 0.55, 0.3), role, { opacity: faded ? 0.45 : 0.9, y: 0.32 }));
      const bodyMaterial = track(new THREE.MeshLambertMaterial({ color: color(role), transparent: faded, opacity: faded ? 0.4 : 1 }), role);
      const body = vehicle.status === 'uncertain'
        ? new THREE.Mesh(new THREE.OctahedronGeometry(0.6), bodyMaterial)
        : new THREE.Mesh(new THREE.CylinderGeometry(0.45, 0.45, 0.9, 20), bodyMaterial);
      body.position.y = vehicle.status === 'uncertain' ? 1 : 0.6;
      item.add(body);
      if (vehicle.heading !== null) {
        // Heading follows the phase 00 convention: zero points along negative Z.
        const arrow = new THREE.Mesh(new THREE.ConeGeometry(0.35, 1.1, 12), bodyMaterial);
        arrow.rotation.x = -Math.PI / 2;
        arrow.position.set(0, 0.6, -1.1);
        const pivot = new THREE.Group();
        pivot.rotation.y = vehicle.heading;
        pivot.add(arrow);
        item.add(pivot);
      }
      const label = tag(shortName, role, faded);
      if (label) { label.position.set(0, 3, 0); item.add(label); }
      return item;
    }

    function coverage(camera) {
      if (camera.coverage.length < 3 || camera.status === 'no_data') return null;
      const role = camera.status === 'stale' ? '--c-text-3' : '--c-accent';
      const shape = new THREE.Shape(camera.coverage.map(([x, z]) => new THREE.Vector2(x, -z)));
      const geometry = new THREE.ShapeGeometry(shape);
      geometry.rotateX(-Math.PI / 2);
      const area = new THREE.Mesh(geometry, track(new THREE.MeshBasicMaterial({
        color: color(role), transparent: true, opacity: camera.status === 'stale' ? 0.03 : 0.06, depthWrite: false, side: THREE.DoubleSide,
      }), role));
      area.position.y = 0.13;
      const points = camera.coverage.map(([x, z]) => new THREE.Vector3(x, 0.17, z));
      const outlineGeometry = new THREE.BufferGeometry().setFromPoints(points);
      const dashed = camera.status === 'stale';
      const outline = new THREE.LineLoop(outlineGeometry, track(dashed
        ? new THREE.LineDashedMaterial({ color: color(role), dashSize: 1.2, gapSize: 0.8 })
        : new THREE.LineBasicMaterial({ color: color(role), transparent: true, opacity: 0.7 }), role));
      if (dashed) outline.computeLineDistances();
      const item = new THREE.Group();
      item.add(area, outline);
      return item;
    }

    function badge(incident) {
      const object = sprite((context, source) => {
        const middle = source.height / 2;
        context.beginPath();
        context.arc(source.width / 2, middle, middle - 6, 0, Math.PI * 2);
        context.fillStyle = color('--c-surface');
        context.fill();
        context.strokeStyle = color('--c-bad');
        context.lineWidth = 6;
        context.stroke();
        context.fillStyle = color('--c-bad');
        context.font = `800 56px ${getComputedStyle(document.body).fontFamily || 'sans-serif'}`;
        context.textAlign = 'center';
        context.textBaseline = 'middle';
        context.fillText('!', source.width / 2, middle + 2);
      }, 5.4);
      if (!object) return null;
      const item = new THREE.Group();
      item.userData.selectableId = incident.id;
      item.add(object);
      return item;
    }

    function drawSelection() {
      disposeChildren(selectionGroup);
      const position = positions.get(selectedId);
      if (!position) return;
      const highlight = ring(position[2] + 0.7, '--c-accent', { y: 0.36 });
      const inner = ring(position[2] + 0.9, '--c-accent', { y: 0.36 });
      highlight.position.set(position[0], 0, position[1]);
      inner.position.set(position[0], 0, position[1]);
      selectionGroup.add(highlight, inner);
    }

    return {
      setZones(value) { zones = Array.isArray(value) ? value : []; },
      /** Remove every recorded marker, coverage area and incident badge. */
      clear() {
        disposeChildren(coverageGroup);
        disposeChildren(markerGroup);
        disposeChildren(incidentGroup);
        disposeChildren(selectionGroup);
        positions = new Map();
        render();
      },
      /** Replace the scene contents with one snapshot. Old objects are removed first. */
      show(snapshot, names) {
        disposeChildren(coverageGroup);
        disposeChildren(markerGroup);
        disposeChildren(incidentGroup);
        positions = new Map();
        for (const camera of snapshot.cameras) {
          const item = coverage(camera);
          if (item) coverageGroup.add(item);
        }
        for (const vehicle of snapshot.vehicles) {
          markerGroup.add(marker(vehicle, names.get(vehicle.id) || vehicle.id));
          positions.set(vehicle.id, [vehicle.road[0], vehicle.road[1], Math.max(vehicle.radius, 0.5)]);
        }
        const perZone = new Map();
        for (const incident of snapshot.incidents) {
          const zone = zones.find(item => item.id === incident.zoneId);
          if (!zone || !Number.isFinite(Number(zone.x)) || !Number.isFinite(Number(zone.z))) continue;
          const count = perZone.get(zone.id) || 0;
          perZone.set(zone.id, count + 1);
          const item = badge(incident);
          if (!item) continue;
          item.position.set(Number(zone.x) + count * 2.4, 4.5, Number(zone.z));
          incidentGroup.add(item);
          positions.set(incident.id, [Number(zone.x) + count * 2.4, Number(zone.z), 1.6]);
        }
        drawSelection();
        render();
      },
      select(id) {
        selectedId = id || null;
        drawSelection();
        render();
      },
      updateTheme() {
        for (const entry of owned) entry.material.color.set(color(entry.role));
        for (const entry of textures) entry.paint();
      },
      dispose() {
        for (const part of [coverageGroup, markerGroup, incidentGroup, selectionGroup]) disposeChildren(part);
      },
    };
  });
}
