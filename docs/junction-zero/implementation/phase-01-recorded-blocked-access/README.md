# Phase 01 — Recorded blocked access

Status: planned. Dependencies: selected labelled footage, a compatible vehicle model and its runtime dependencies. Phase 00 may proceed independently. Follow [Athena design requirements](../design-requirements.md).

## Outcome

One recorded camera produces an evidence-backed blocked-access candidate. An operator can review the source footage, dismiss or confirm the candidate, and confirm closure after visible clearance. This is the first working operational slice.

## Implementation tasks

1. Select a clip with an obstruction and useful negatives such as passing traffic, permitted stopping, or occlusion. Record expected intervals and visibility. Confirm that the camera view can support the access-zone claim.
2. Choose a vehicle detector, required labels and execution budget on the demo machine. Install optional packages only in the isolated environment. Record the model artifact, checksum, label taxonomy and evaluation input.
3. Add a vehicle-access operation recipe across recipe validation, model binding, configuration and execution. Preserve the people-counting recipe. Remove any accidental dependency on a counting line for the new obstruction path.
4. Define versioned protected-zone geometry and configurable duration, visibility and stopping rules. Decide whether the existing four-corner geometry is sufficient for this clip; validate inputs server-side.
5. Run actual recorded inference with an explicit frame policy. Reuse per-camera tracking and suitable occupancy primitives. Reject or mark insufficient evidence when sampling or missing frames cannot support duration/stopping claims.
6. Emit obstruction candidates with run/source/time/zone references and rule/model/geometry provenance. If claiming stopped motion, measure it over an appropriate interval rather than treating one occupied frame as a stop.
7. Add the minimal incident/evidence record and review controls needed for confirmation, dismissal and operator-confirmed clearance. Phase 02 will extend this working path.
8. Show recorded source time, coverage and supporting frames/clip in Athena's UI. Connect selection to the phase 00 view only where coordinate provenance is explicit; image-space evidence may remain in the camera panel until phase 03.

## Existing code to inspect and extend

- `web/projects/models.py`, `operation_views.py`, `execution_views.py`: recipe, geometry, binding and execution boundaries.
- `web/projects/operations/inference.py`, `executions.py`, `tracking.py`, `parking.py`: inference, orchestration, association and occupancy.
- `web/projects/source_time.py` and the existing replay surface: frame timing and evidence playback.
- `tests_t21_inference.py`, `tests_t22_tracking.py`, `tests_t29_t30_t31_parking.py`: established backend checks to extend where relevant.

## Verification and completion gate

- A missing/incompatible model produces an explicit unavailable/error result, never a reference replay presented as a detection.
- Test a sustained obstruction, passing traffic, a permitted stop, the duration boundary, occlusion and stale/missing observations.
- Candidate evidence resolves to the correct recording and time range after reload.
- The operator can confirm or dismiss, record a reason, and close only after reviewing candidate clearance; lost visibility does not automatically clear the incident.
- Measure misses, false alarms, source-time alert delay and coverage gaps on the selected labelled clips. Report results and dataset size; no numeric quality target is assumed before a baseline exists.
- Exercise the real upload/replay/review path in both themes and preserve existing people-counting behavior with focused checks.

## Decisions needed before implementation reaches the dependent step

Footage, model choice, protected-zone definition, stop/occupancy durations and permitted-stop rules must be fixed against the actual scene. Their absence does not block phase 00. Do not invent physical speed from uncalibrated pixels.
