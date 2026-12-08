# Phase 01 — Recorded blocked access

**Status:** complete on simulated footage (2026-12-08).
Real camera footage is not yet evaluated. See [Known limits](#known-limits).
**Required inputs:** selected footage with reference labels, a compatible vehicle model, and its runtime packages.

Phase 00 can proceed separately.
Use the [Athena design requirements](../design-requirements.md).

## Result

One recorded camera produces a blocked-access candidate with source evidence.
An operator can confirm or dismiss the candidate after review.
The operator can close the incident after visible clearance.
This is the first working detection process.

## What was delivered

### Footage

No openly licensed real footage of a blocked access was available.
The phase uses simulated fixed-camera video instead.
[Simulation](../../simulation.md#simulated-footage) describes the renderer in `web/scripts/simulated-footage/`.

- Each clip is 60 s, 1280 × 720, 10 fps, H.264.
- Every frame shows a `SIMULATED` tag.
- Each clip has exact labels: vehicle boxes, visibility, speed, and stopped intervals.
- The clips, labels, `index.json`, and preview frames are in `examples/junction-zero/simulated-footage/`.
- Pass that folder to the phase script with `--footage`.

| Scenario | Content | Use |
| --- | --- | --- |
| `normal-traffic` | Passing traffic, no long stop | Training (variants 1–3), evaluation (variant 0) |
| `approaching-conflict` | A vehicle yields for 0.9 s | Training (variants 1–3), evaluation (variant 0) |
| `blocked-access` | A van stops in the access for about 20 s, then leaves | Evaluation only |
| `permitted-stop` | The same van, marked as permitted in the labels | Evaluation only |
| `car-breakdown` | A car stops in the access and stays to the end | Evaluation only |

`permitted-stop` variant 0 is byte-identical to `blocked-access` variant 0.
The permit is metadata that the camera cannot see.

### Model

- Backend: torchvision Faster R-CNN, MobileNetV3 320 FPN, COCO pretrained weights.
- Fine-tuned inside Athena for 8 epochs on 278 images with 332 boxes (car 218, van 114).
- Training used only `normal-traffic` and `approaching-conflict`, so no evaluation stop leaks into training.
- Model v1 is approved and bound. Labels: `car`, `van`.
- Athena held-out report: precision 0.586, recall 0.756, mAP50 0.83.
- Training worker time: 347 s on an 8-core Apple arm64 CPU.

The COCO download needs `ATHENA_TRAINING_ALLOW_DOWNLOAD=1`.
The phase script sets it only for its own training worker.

### Rule

The `vehicle_access` recipe adds these parts:

- Protected `access_zones` geometry: one to 20 zones with four normalized corners and no counting line.
- A stop exists only when the ground anchor moves no more than `max_motion_ratio` box heights over `stop_window_seconds`.
- A candidate starts when a stop lasts `obstruction_seconds`.
- A track can be lost and found again at the same place. The rule joins those runs into one stop.
- A short detector dropout or a box that jitters out of the zone does not split a stop.
- A gap longer than `max_gap_seconds`, missing frames, or sampled analysis marks the evidence as insufficient.
- Clearance counts only after the zone is observed empty for `clearance_seconds`.
- Lost visibility and the end of a recording never count as clearance.
- The incident identity uses the execution, zone, and stop start. A worker recovery does not make a second incident.

Defaults: obstruction 10 s, stop window 2 s, motion 0.25 box heights, gap 1.5 s, clearance 3 s, zone overlap 0.3, score 0.5.
The server rejects unknown keys, values out of range, and a stop window longer than the obstruction time.

Code: `web/projects/operations/access_rules.py`, `access_incidents.py`, and `executions.py`.

### Review

`/junction/incidents` (**Incident review** in the sidebar) lists the candidates.
For each candidate, the operator sees these items:

- The recording with the zone and the detector box drawn on it.
- Jump buttons: first seen, stopped since, rule met, and observed clear.
- Source times, observation coverage, movement, and clearance.
- The action history.

The incident states are `needs_review`, `confirmed`, `dismissed`, and `closed`.
A dismissal needs a reason.
A closure needs a time at or after the observed clearance, within the observed part of the recording.
Phase 02 adds the monitoring and clearance-pending states between confirmation and closure.

API: `api/access-incidents`, `api/access-incidents/<id>`, and `api/access-incidents/<id>/actions`.

## Evaluation

Run the phase script from `web/`:

```bash
DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_phase01_run.py --data-home ../../.athena-data-junction-phase01 --footage ../examples/junction-zero/simulated-footage --report ../../artifacts/junction-zero-phase01/report.json --train --evaluate
```

The script requires its own data home and refuses the everyday console data.
It writes `report.json`, `report.md`, and `run.log` to `artifacts/junction-zero-phase01/`.

Results on held-out variant 0, with the full recording analysed (`recorded_full`):

| Scenario | Expected | Candidates | Result | Stop start / rule met (s) | Clearance (s) |
| --- | --- | --- | --- | --- | --- |
| `normal-traffic` | No alert | 0 | Correct | – | – |
| `approaching-conflict` | No alert | 0 | Correct | – | – |
| `blocked-access` | One alert | 1 | Correct, confirmed, then closed | 3.0 / 13.0 | Observed clear from 27.1 |
| `permitted-stop` | Operator dismissal | 1 | Dismissed with a reason | 3.0 / 13.0 | Observed clear from 27.1 |
| `car-breakdown` | One alert, never clear | 1 | Correct, one alert. The first run gave 3; see [Known limits](#known-limits) | 3.0 / 13.0 | Not observed; the car stays |

- Missed stops: 0. False alarms: 0. Insufficient-evidence candidates: 0.
- Ground truth starts the van stop at 3.6 s. The detector anchor settles earlier, so the alert comes 0.6 s before the ground-truth threshold.
- Detector recall / precision at IoU 0.5: 0.61 / 0.83 overall; 0.48 / 0.82 on `car-breakdown`.
- Each execution took 200–260 s of worker time for 60 s of video.
- The API checks passed: list, evidence, confirm, early-clearance refusal, closure, dismissal rules, and no clearance without observation.
- A replay of the `blocked-access` execution as a crash takeover kept 1 incident with the same identity.
- A new process saw the same incidents and states.

The page was checked with this run's footage in light and dark themes, at 1024 px and 375 px widths.
Keyboard focus is visible on the jump buttons, and seeking updates the detector box.

## Known limits

- The results come from simulated renders. They do not measure accuracy on real cameras.
- The camera cannot see a permit. A permitted stop becomes a candidate, and the operator dismisses it.
- The protected zone is far from the camera, about 31 px high. Recall on the small `car-breakdown` car is 0.48.
- The detector sometimes labels the `car-breakdown` car as `van`. The rule accepts any vehicle label, so this does not change the alert.
- Athena's held-out split takes neighbouring frames from the same clips. Its precision and recall are optimistic.
- Only one camera and one zone were evaluated. Zone remapping for `access_zones` is refused until phase 03.
- The first run split the `car-breakdown` stop into three candidates after short detector dropouts. The rule now joins them. A full re-run with the fix gave one `car-breakdown` candidate and the same results for the other scenarios.
- Times are source times in the recording. The phase does not report physical speed.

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
