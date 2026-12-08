# Phase 00 — Isometric visual foundation

Status: planned. Dependencies: the local console. This phase establishes the display before real camera mapping and follows the [shared design requirements](../design-requirements.md).

## Outcome

A prepared hospital-access junction scene opens inside Athena with an isometric default. Operators can understand the road, protected access area, camera locations, and vehicle/incident symbols. Initial example vehicles are explicitly illustrative.

## Implementation tasks

1. Inspect the existing operations page, Three.js viewer source and bundled asset pipeline. Add a Junction Zero template/route using Athena's base shell; keep the existing generic model preview available.
2. Build a small prepared junction from simple road, kerb, entrance and zone geometry. Define ground-plane axes and units explicitly; use a fixture layout until a real site layout is available.
3. Use an orthographic camera at the agreed isometric orientation. Implement aspect-aware resize, zoom, useful pan, and a deterministic Reset view.
4. Define a scene input structure for layout, time, source state, vehicle markers, zones, incidents and optional projected paths. Include schema version and data origin. Begin with a clearly labelled fixture provider.
5. Add selection and a linked text panel for vehicles, zones and incident examples. Give the same information without relying on colour or canvas interaction.
6. Apply Athena tokens to the scene and controls, respond to theme changes, and show unavailable/loading/empty states. Add WebGL failure handling.
7. Build the viewer through the existing local npm/esbuild toolchain. Keep source modules maintainable; do not hand-edit a generated bundle.

## Likely integration points

- `web/scripts/twin-viewer/viewer.js` and its package/build configuration: existing Three.js and bundling pattern.
- `web/projects/templates/projects/app_base.html`, `operations.html` and `_sidebar.html`: shell and navigation patterns.
- `web/projects/urls.py`: route registration; a small feature view module may be introduced.
- `web/projects/static/projects/tokens.css` and `app.css`: existing visual baseline.

Paths above are existing reference points, not an instruction to put all new behavior in those files. Keep the junction renderer separate from the generic local-model preview where that reduces coupling.

## Verification and completion gate

- Initial load and Reset view use orthographic isometric projection; equal-size markers at different depths render at equal scale.
- Resize preserves geometry proportions and usable framing. Zoom/pan/reset work with accessible controls.
- The real page renders in both themes at desktop and narrow widths without horizontal page overflow or JavaScript errors.
- Selection works through the text list; WebGL failure leaves useful fallback content.
- The page identifies the fixture as illustrative and makes no connected-camera claim.

Capture the resulting interface for review. This gate validates the display, not vehicle inference or calibration.

## Next handoff

Phase 01 supplies real image-coordinate observations and evidence. Phase 03 supplies calibrated road-coordinate positions. The scene data boundary should accommodate both without presenting unmapped detections as calibrated positions.
