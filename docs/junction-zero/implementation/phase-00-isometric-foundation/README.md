# Phase 00 — Isometric visual foundation

**Status:** implemented with example data.
**Required input:** the local console.

This phase creates the display before camera mapping is available.
Use the [shared Athena design requirements](../design-requirements.md).

## Result

A prepared hospital-access junction opens inside Athena with an isometric default.
The view shows roads, protected access, camera locations, vehicle markers, and incident markers.
The first vehicle positions use identified example data.

## Implementation procedure

1. Inspect the operations page, Three.js viewer, and asset build process.
2. Add a Junction Zero page with Athena's existing layout.
3. Keep the generic local-model preview available.
4. Build the prepared scene from road, curb, entrance, and zone geometry.
5. Define the ground-plane axes and units.
6. Use an identified example layout until the site layout is available.
7. Configure the orthographic camera with the agreed isometric orientation.
8. Add resize handling that preserves the aspect ratio.
9. Add zoom, useful pan, and repeatable **Reset view** controls.
10. Define the scene input structure.
11. Include layout, time, source state, vehicles, zones, incidents, and optional estimated paths.
12. Include the schema version and data origin.
13. Connect an example-data provider with a visible label.
14. Add object selection through the scene and a linked text list.
15. Provide the same information without color or canvas interaction.
16. Apply Athena tokens to the scene and controls.
17. Add theme updates and unavailable, loading, and empty states.
18. Add a usable response to WebGL failure.
19. Build the viewer with the existing npm/esbuild process.

Edit the source modules rather than the generated bundle.
Keep the junction renderer separate from the generic model preview where this reduces shared dependencies.

## Existing code references

| File | Existing function |
| --- | --- |
| `web/scripts/twin-viewer/viewer.js` | Three.js viewer and related build configuration |
| `web/projects/templates/projects/app_base.html` | Page layout |
| `web/projects/templates/projects/operations.html` | Operations page patterns |
| `web/projects/templates/projects/_sidebar.html` | Navigation |
| `web/projects/urls.py` | Route registration |
| `web/projects/static/projects/tokens.css` | Design tokens |
| `web/projects/static/projects/app.css` | Shared styles |

New feature modules can use separate files.
These references do not require all new code to enter existing files.

## Completion checks

- Initial load and reset use orthographic isometric projection.
- Equal-size markers at different depths have the same projected scale.
- Resize preserves object proportions and useful framing.
- Zoom, pan, and reset have accessible controls.
- The page works in both themes at desktop and narrow widths.
- The page has no horizontal overflow or JavaScript errors.
- The text list supports selection.
- WebGL failure leaves useful text and evidence content.
- The view identifies example data without a connected-camera claim.

Capture the interface for review.
These checks validate the display, not detection or calibration.

## Output for later phases

Phase 01 supplies observations in image coordinates and their evidence.
Phase 03 supplies calibrated positions in road coordinates.
The scene interface must keep these coordinate types distinct.
It must not present an unmapped detection as a calibrated position.

## Implementation record

The signed-in page is available at `/junction`.
The Athena sidebar has a **Junction Zero** link.
The page uses a prepared hospital junction with example vehicles, a protected zone, cameras, and an incident marker.
The initial and reset views use orthographic isometric projection.
The text list supports selection when WebGL is unavailable.

The implementation adds no incident records, camera connections, or detection jobs.
The example snapshot uses its own versioned data structure.
The existing generic model preview remains available on the People counting page.

### Verification

Twelve targeted Django page and route-access checks passed on 8 December 2026.
The browser checks use disposable data and a temporary read-only test account.
They do not use the local user's database.

The browser checks cover actual rendered zoom and reset, pan, pointer selection, keyboard selection, and synchronized details.
They also cover both themes at widths of 1440, 1024, 820, 390, and 320 pixels.
Additional checks cover unavailable WebGL, empty data, invalid data, and the existing generic preview.

See [local development](../../local-development.md#junction-view-development) for build and verification commands.
