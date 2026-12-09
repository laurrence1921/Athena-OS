# Junction Zero phase plans

Phase 00 is **implemented with example data**.
Phases 01 and 02 are **complete on simulated footage**. Phases 03 and 04 are **implemented on simulated footage**. Phase 03 cross-camera matching does not pass the duplicate check yet. Phase 04 finds the approaching-conflict warning, but misses the `car-breakdown` conflicts.
[Two-camera detector training](two-camera-training.md) improves camera-east detection. Its phase 04 false alarms are removed by conflict rule cv-4 (phase 06 Part D).
Phases 05–07 are **implemented on simulated footage**: emergency vehicles and lane states, queue and arrival forecasts, and recommendations with outcome checks. Each phase page lists its results and known limits.
The current demonstration uses [scripted paths or SUMO replays](../simulation.md) instead of recorded footage.
It does not complete the real-camera implementation phases.
Each phase has its own folder.
Work stays local on the current documentation branch until the user requests otherwise.
The isometric default and Athena design apply to every phase.

## Phases

| Phase | Goal | Required inputs | Completion evidence |
| --- | --- | --- | --- |
| [00 — Isometric foundation](phase-00-isometric-foundation/README.md) | Implemented: junction display inside Athena | Local console | Isometric scene, usable controls, theme and browser checks |
| [01 — Recorded blocked access](phase-01-recorded-blocked-access/README.md) | Detect an obstruction in one recording | Selected footage and compatible vehicle model | Actual detections, source evidence, review, and clearance |
| [02 — Incident operations](phase-02-incident-operations/README.md) | Add grouping, responses, and history | Phase 01 | Valid state changes, access checks, stored evidence, and replay evaluation |
| [03 — Shared junction](phase-03-shared-junction/README.md) | Display mapped observations from cameras | Phases 00–02 and calibration references | Position measurements, aligned clocks, camera matching, and linked footage |
| [04 — Possible conflicts](phase-04-possible-conflicts/README.md) | Add estimated-path warnings | Phase 03 | Evaluated estimates, visible uncertainty, and operator review |
| [05 — Contextual intelligence](phase-05-contextual-intelligence/README.md) | Implemented: identify emergency vehicles; separate queues, movement, and obstruction | Phases 01–04 | Ambulance precision and recall, scored queue states, and permitted-stop suggestions |
| [06 — Predictive intelligence](phase-06-predictive-intelligence/README.md) | Implemented: forecast queue growth, at-risk access, and emergency arrival | Phases 04 and 05 | Forecast error, warning lead time, and fewer phase 04 false alarms |
| [07 — Decision intelligence](phase-07-decision-intelligence/README.md) | Implemented: recommend safe, feasible interventions and verify the outcome | Phases 02–06 | Full demonstration with recommendation, decision, verification, escalation, and closure |

```mermaid
flowchart LR
    A[00: Isometric foundation] --> D[03: Shared junction]
    B[01: Recorded blocked access] --> C[02: Incident operations]
    C --> D
    D --> E[04: Possible conflicts]
    E --> F[05: Contextual intelligence]
    F --> G[06: Predictive intelligence]
    G --> H[07: Decision intelligence]
```

Phase 00 can start before vehicle detection is available.
It uses identified example data until camera mapping is ready.
Phase 01 supplies the first working detection process: obstruction, evidence, review, and clearance.
Later phases complete the shared-camera system.

## Common implementation requirements

- Use the [Athena design requirements](design-requirements.md) and existing Django page layout.
- Use the existing Three.js build process for the view.
- Reuse components only where their contracts support the new function.
- Extend the people-counting recipe, model binding, and crossing ledger explicitly.
- Store exact recording, model, geometry, rule, and calibration versions with each run.
- Keep source time, processing time, and operator action time separate.
- Distinguish examples, reference labels, detector results, mapped estimates, and operator decisions.
- Define versioned data interfaces between observations, rules, incidents, and scene data.
- Store the evidence needed for replay outside the canvas.
- Start recorded playback with authenticated JSON APIs and snapshots that support time selection.
- Add a streaming connection only when the interface needs it.
- Verify changed rules, APIs, and workers with focused tests.
- Check the actual page in a browser.
- Check existing people-counting functions for unintended changes.
- Use the isolated [uv environment](../local-development.md) for management commands and workers.

Optional model packages need installation before model execution.
A new frontend framework is not required for the initial extension.

## Procedure for each phase

1. Inspect the affected source and existing tests.
2. Resolve the required inputs and open decisions.
3. Implement a small process that works from input to result.
4. Include the applicable error and unknown states.
5. Run the phase checks.
6. Record the test data and environment.
7. Check the changed interface in both themes and at desktop and narrow widths.
8. Check keyboard controls.
9. Update the plan with results and remaining gaps.

A plan or example display does not prove phase completion.
The [architecture diagram](../architecture.md) shows the complete proposed flow.
Time estimates depend on the selected footage, model, and calibration inputs.
