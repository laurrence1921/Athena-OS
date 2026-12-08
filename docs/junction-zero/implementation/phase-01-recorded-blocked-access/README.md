# Phase 01 — Recorded blocked access

**Status:** planned.
**Required inputs:** selected footage with reference labels, a compatible vehicle model, and its runtime packages.

Phase 00 can proceed separately.
Use the [Athena design requirements](../design-requirements.md).

## Result

One recorded camera produces a blocked-access candidate with source evidence.
An operator can confirm or dismiss the candidate after review.
The operator can close the incident after visible clearance.
This is the first working detection process.

## Implementation procedure

1. Select a clip with an obstruction and suitable negative examples.
2. Include passing traffic, permitted stopping, or occlusion in the evaluation data.
3. Record expected event intervals and visibility.
4. Check that the view supports the protected-access rule.
5. Select a vehicle detector and its required labels.
6. Set a processing budget for the demonstration machine.
7. Install optional packages in the isolated environment.
8. Record the model artifact, checksum, label definitions, and evaluation data.
9. Add the vehicle-access recipe to creation, validation, binding, configuration, and execution.
10. Preserve the existing people-counting recipe.
11. Remove any unnecessary counting-line requirement from the obstruction process.
12. Define protected-zone geometry with stored versions.
13. Define duration, visibility, and stopping rules.
14. Check whether four-corner geometry is sufficient for the selected clip.
15. Validate the configuration on the server.
16. Run actual recorded inference with an explicit frame policy.
17. Reuse suitable tracking and occupancy functions.
18. Mark evidence as insufficient when frame sampling or missing frames cannot support the claimed duration or stop.
19. Emit candidates with execution, source, time, zone, model, rule, and geometry references.
20. Measure motion over an interval before you describe a vehicle as stopped.
21. Add incident records and controls for review, confirmation, dismissal, and clearance.
22. Show source time, observation coverage, and supporting footage in the Athena interface.

A single occupied frame does not establish a stop.
Phase 02 extends the initial incident records and controls.
The camera panel can retain image-coordinate evidence until phase 03 supplies road mapping.
Connect evidence to the phase 00 scene only when its coordinate source is clear.

## Existing code references

| Files | Function |
| --- | --- |
| `web/projects/models.py`, `operation_views.py`, `execution_views.py` | Recipes, geometry, bindings, and execution |
| `web/projects/operations/inference.py`, `executions.py`, `tracking.py`, `parking.py` | Detection, job processing, tracking, and occupancy |
| `web/projects/source_time.py` and the replay component | Frame timing and evidence playback |
| `tests_t21_inference.py`, `tests_t22_tracking.py`, `tests_t29_t30_t31_parking.py` | Existing tests for related functions |

## Completion checks

- A missing or incompatible model produces an explicit error or unavailable result.
- Reference replay never appears as actual detection.
- Tests cover sustained obstruction, passing traffic, permitted stops, duration limits, occlusion, and stale or missing observations.
- Evidence opens the correct recording and time range after reload.
- The operator can confirm or dismiss a candidate and record a reason.
- Closure requires review of clearance evidence.
- Lost visibility does not automatically clear an incident.
- Evaluation reports missed incidents, false alarms, source-time alert delay, observation gaps, and dataset size.
- The actual upload, replay, and review process works in both themes.
- Focused checks show that existing people-counting functions still work.

Quality targets need a measured initial result.
The plan does not assume a numeric accuracy target before that measurement.

## Decisions before dependent work

Select the footage, model, zone, duration thresholds, and permitted-stop rules against the actual scene.
These inputs do not block phase 00.
Do not report physical speed from pixels without calibration.
