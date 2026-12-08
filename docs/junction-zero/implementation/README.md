# Junction Zero implementation plans

All phases are **planned, not implemented**. Work stays local on the dedicated documentation branch until the user asks otherwise. Each phase has its own folder. The agreed isometric view and Athena design requirements apply throughout.

## Phases

| Phase | Goal | Depends on | Completion evidence |
| --- | --- | --- | --- |
| [00 — Isometric foundation](phase-00-isometric-foundation/README.md) | Establish the junction display inside Athena | Existing local console | Orthographic isometric scene, usable controls, theme and browser checks |
| [01 — Recorded blocked access](phase-01-recorded-blocked-access/README.md) | Produce an actual vehicle obstruction candidate from one recording | Selected footage and compatible vehicle model; phase 00 can proceed independently | Detection-backed evidence and a minimal review/clearance loop |
| [02 — Incident operations](phase-02-incident-operations/README.md) | Make review, response, grouping, and history coherent | Phase 01 | Validated transitions, scoped access, durable evidence and replay evaluation |
| [03 — Shared junction](phase-03-shared-junction/README.md) | Populate the isometric scene from calibrated camera observations | Phases 00–02 and calibration references | Measured mapping error, aligned clocks, overlap reconciliation, linked footage |
| [04 — Possible conflicts](phase-04-possible-conflicts/README.md) | Add uncertain projected-path warnings to the same incident flow | Phase 03 | Evaluated conflict estimates, visible uncertainty and operator review |

```mermaid
flowchart LR
    A[00: Isometric foundation] --> D[03: Shared junction]
    B[01: Recorded blocked access] --> C[02: Incident operations]
    C --> D
    D --> E[04: Possible conflicts]
```

Phase 00 provides an early visual deliverable. It does not depend on vehicle detection and does not claim mapped telemetry. The useful first operational slice is phase 01: a recorded obstruction with evidence, review, and clearance. Later phases complete the intended multi-camera story.

## Shared implementation rules

- Follow [Athena design requirements](design-requirements.md) and the existing Django shell. Use the checked-in Three.js build path for the view; a new frontend framework is not a prerequisite.
- Reuse Athena components where their contracts fit. Extend the people-counting recipe, model binding, and crossing-specific ledger deliberately rather than assuming they already accept traffic incidents.
- Freeze recording, model, geometry, rule, and calibration versions with each run. Keep source time separate from processing time and operator action time.
- Keep illustrative fixtures, manual reference labels, detector output, mapped estimates, and operator decisions distinguishable.
- Define small versioned data interfaces at the observation, rule, incident, and scene boundaries. Persist evidence needed for replay; the canvas is not the source of truth.
- For recorded playback, begin with ordinary authenticated JSON endpoints and seekable snapshots. Add streaming transport only when a measured UI need justifies it.
- Verify new behavior with targeted rule/API/worker tests and real browser interaction. Preserve the existing people-counting behavior with focused regression checks.
- Use the isolated [uv setup](../local-development.md) for management commands and workers. Optional model packages are a later installation step.

## Delivery checklist for every phase

1. Inspect the affected source and existing tests; resolve the phase's inputs and open decisions.
2. Implement a small vertical slice, including the applicable error and unknown states.
3. Run the phase's targeted checks and record what data and environment they used.
4. Exercise changed UI in both Athena themes, at desktop and narrow widths, with keyboard controls.
5. Update these plans with observed results and remaining gaps. A plan or fixture demonstration does not make the phase complete.

See the [full architecture](../architecture.md) for the complete flow. Timing estimates are deferred until the footage, model, and calibration inputs are known.
