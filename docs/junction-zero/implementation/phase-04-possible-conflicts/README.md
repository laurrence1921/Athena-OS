# Phase 04 — Possible vehicle conflicts

**Status:** implemented and evaluated on simulated two-camera footage (2026-12-09). Warnings raise no false alarms in the five scenarios. Both conflicts in `car-breakdown` are missed because its clock is uncertain. See [Known limits](#known-limits).
**Required inputs:** mapped observations with aligned time from phase 03 and incident review from phase 02.

Use the [Athena design requirements](../design-requirements.md).

## Result

The recorded junction view warns of a possible vehicle conflict.
It shows the supporting observations and assumptions.
The warning uses the existing operator review, response, and clearance process.

## What was delivered

### Rule

- **Trajectory estimates** (`web/projects/operations/trajectories.py`):
  - Each track's road positions from the last second are fitted to a straight line in time. Each observation is weighted by its covariance.
  - The estimate needs at least four observations over at least 0.6 s, and the last observation must be at most 0.3 s old. Otherwise the result is `insufficient`, with its reason. One position never gives a velocity.
  - A speed below 0.5 m/s, or below two standard deviations, means stopped. A stopped vehicle keeps the direction of its last clear movement.
  - Camera estimates of one matched vehicle are fused by inverse variance. Each camera's clock error adds `speed × clock error` to the position uncertainty.
- **Conflict rule** (`web/projects/operations/conflict_rules.py`, version `junction-conflict-cv-2`):
  - Both vehicles move on at constant velocity for a 3.0 s horizon, sampled every 0.1 s.
  - Each vehicle is an assumed rectangle along its direction: car 4.4 × 2.0 m, van 5.0 × 2.3 m. These sizes come from the simulated SUMO vehicle types and are not measured.
  - The pair is a possible conflict when the smallest gap between the outlines is at most 0.5 m plus one standard deviation of the combined position uncertainty, and the gap closes by at least 0.5 m.
  - When that margin exceeds 2.5 m, the result is `unknown` instead.
- **Exclusions**, in this order:
  - A missing, stale or short estimate gives `unknown`.
  - A calibration that needs review, or whose check error is over 1 m, gives `unknown`.
  - An uncertain camera match gives `unknown`.
  - Two estimates within 3 m that move within 2.5 m/s of each other may be the same vehicle seen twice. The pair is `excluded`.
  - If neither vehicle moves, the pair is `clear`.
  - Parallel or opposite paths more than 2.5 m apart sideways are separate lanes and `clear`.
  - The layout has one road level, so no pair is separated by height.
- **Warnings:**
  - A warning starts after 0.5 s of continuous conflict results.
  - It ends after 1.0 s of clear results, which is observed clearance.
  - It also ends after 2.0 s without a decision. Clearance is then **not observed**.
  - Warnings for one pair that restart within 3 s are one warning.
- **Stored evidence:** each warning stores the input interval and positions, the observed trail, the estimated path, the thresholds, the uncertainty, the assumptions, the rule version and a plain explanation.

### Records and API

- `ConflictAnalysis` stores one rule version's result for one match set. A repeated run returns the stored analysis.
- Each group of warnings becomes an `AccessIncident` of the new kind `possible_conflict`:
  - It belongs to the reference camera's execution, and its times are that recording's times.
  - Warnings that share a vehicle within 3 s are one incident with one observation each. An example is the same car seen as two markers.
  - It uses the phase 02 review, response, clearance and history process without changes. Closing needs a reviewed time at or after the observed clearance.
  - "Repeat the rule" runs the analysis again on the stored camera positions and compares the evidence digests.
- Endpoints:
  - `POST /api/junction/conflict-analyses` with `{match_set_id}` runs the rule. `GET` lists analyses, optionally with `?match_set=`.
  - `GET /api/junction/conflict-analyses/<id>` returns the warnings and their incidents.
  - `GET /api/junction/conflict-analyses/<id>/at?t=` returns, for one common time:
    - each vehicle's observed trail, which is measured;
    - its estimate and estimated path;
    - each pair's decision with its reason;
    - the warnings already raised at `t`.

    Nothing after `t` is used, and a warning is not shown before it is raised.

### Pages

- On `/junction/recorded`:
  - The isometric view shows the observed trails as solid lines and the estimated paths as dashed lines.
  - A dashed ring at the 3 s horizon shows the estimate's uncertainty there.
  - Vehicles in a conflict are red, with a dotted line across the predicted gap.
  - The legend names each line style.
  - The "Possible conflicts" list works without the canvas. It shows the warnings and estimates, the pairs the rule could not decide with their reasons, the explanation, measured and estimated values side by side, the camera footage at each camera's local time, and a link to review.
- On `/junction/incidents`:
  - A possible conflict shows its explanation, the inputs of each vehicle, the thresholds and assumptions, the detector boxes of both vehicles on the footage, and the rule references.
  - The text talks about the vehicles being clear of each other, not about a zone.

## Evaluation

`web/scripts/junction_phase04_run.py` runs the rule on the five phase 03 match sets and scores the warnings against reference intervals made from the exact labels:

- Both labelled vehicles move on at their true velocity with the same horizon, outlines, 0.5 m threshold and closing rule, but with no uncertainty margin.
- A reference interval shorter than the 0.5 s evidence time is reported as brief and not counted as missed.
- Lead time is the reference's predicted closest-approach time minus the warning time, in source time of the reference camera.

The reference uses the same motion model as the rule. So this evaluation measures what camera mapping, tracking and timing cost the rule. It does not show that the motion model predicts real conflicts.

| Scenario | Clock | Warnings (correct) | False alarms | Reference conflicts (brief) | Missed | Lead time |
| --- | --- | --- | --- | --- | --- | --- |
| `normal-traffic` | track alignment | 0 | 0 | 0 | 0 | — |
| `approaching-conflict` | track alignment, 1.86 ± 0.03 s | 2 (2), one incident | 0 | 1 | 0 | 1.2 s |
| `blocked-access` | track alignment | 0 | 0 | 0 | 0 | — |
| `permitted-stop` | track alignment | 0 | 0 | 0 | 0 | — |
| `car-breakdown` | refused; container time ± 1.0 s | 0 | 0 | 2 (+1 brief) | 2 | — |

- **`approaching-conflict`:**
  - The reference conflict between the van and car-01 lasts from 2.4 s to 4.9 s, with the predicted closest approach at 5.4 s. The van then gives way.
  - The first warning comes at 4.2 s: 1.8 s after the reference onset and 1.2 s before the closest approach.
  - A second warning, at 5.2 s, links the same van to the car's other marker. The two warnings are grouped into one incident.
  - The delay comes from the evidence time and from estimates that start only once both cameras have one second of positions.
- **`car-breakdown`:**
  - The clock of the east camera is not pinned by its tracks. The container-time fallback carries ±1.0 s, which at 7 m/s is up to 7 m.
  - Pairs that involve the east camera are therefore `unknown` (too uncertain), not warned.
  - Both reference conflicts are vehicles arriving behind the stopped car on the access road. The west camera sees them only as short tracks, which gives no velocity, so they are missed.
  - Before the clock uncertainty was added, this scenario raised a false alarm.
- **Undecided pairs:**
  - Across all scenarios, most undecided pairs are `unknown` because a track was stale, had too few recent observations or covered too short a time.
  - This comes from the short and fragmented camera-east tracks.
- **Demonstration**, on the `approaching-conflict` incident:
  - acknowledge;
  - confirm;
  - record response;
  - mark clearance pending;
  - confirm clearance at 4.4 s, which was **refused** because the vehicles were observed clear only from 5.4 s;
  - confirm clearance at 5.4 s, which closed the incident.

  Afterwards, "Repeat the rule" reproduced the same evidence.
- **After a server restart,** the incident, its evidence, the operator actions and the closure were still there on both pages.

The pages were checked in the browser:

- The warning explanation, the measured and estimated values, the footage of both cameras, and the review link all appear.
- Trails, dashed paths, horizon rings and the conflict gap are visible in the light and dark themes.
- The page has no horizontal scroll.
- Two fixes came from this check:
  - Evidence boxes showed only one vehicle. The frame sampling skipped every other row, so it is now by time, and the rule version became `-cv-2`.
  - The incident list said "stops" for warnings.

Existing checks still pass:

- The phase 01–03 tests and the role table.
- The blocked-access incidents.
- The tests of the people-counting crossings and occupancy.

## Known limits

- The results come from simulated footage only. There are three reference conflicts, and only one is found. That is too few to report a rate.
- The reference uses the same constant-velocity model as the rule. Turning, braking and yielding are not predicted, and the van in `approaching-conflict` yields. A warning is an estimate for review, not a collision prediction.
- Vehicle outlines are assumed from the simulated vehicle types. The detector's labels decide which outline is used.
- Warnings need one second of positions from each vehicle. Short or fragmented tracks give `unknown`, not a warning. This is common with the phase 01 detector. With the [two-camera detector](../two-camera-training.md), a duplicate camera-east box of the van raised one false alarm in `blocked-access`. Rule cv-4 ([phase 06 Part D](../phase-06-predictive-intelligence/README.md#part-d-results)) excludes nested duplicate boxes and removes it.
- An uncertain clock makes pairs `unknown`. A shared event must be marked to align clocks, as in phase 03.
- Duplicate markers of one vehicle are excluded by distance and speed. Two real vehicles closer than 3 m at the same speed would also be excluded.
- One road level only. Vertical separation, such as a bridge, is not modelled.
- Continuous RTSP execution and live 5G performance remain outside this phase.

## Implementation procedure

1. Define a short prediction horizon for the selected footage.
2. Select thresholds that account for calibration error.
3. Estimate road-plane velocity from a recent observation interval.
4. Require a sufficient time span and current observations.
5. Handle stationary vehicles and observation gaps explicitly.
6. Start with a constant-velocity model that can explain its estimates.
7. Estimate the closest approach within the prediction horizon.
8. Include configured vehicle envelopes and uncertainty margins.
9. Identify envelope dimensions as assumptions unless measurements are available.
10. Exclude pairs without sufficient overlapping observation times.
11. Exclude pairs with poor calibration or uncertain camera matching.
12. Exclude duplicate camera observations of the same matched vehicle.
13. Limit candidate pairs with road geometry and vertical separation.
14. Use evidence duration and hysteresis to reduce repeated warning changes.
15. Group related warning observations.
16. Store the input interval, positions, motion assumptions, thresholds, uncertainty, and rule version with each candidate.
17. Display observed trails and estimated paths with different line styles.
18. Show the prediction horizon in the isometric view.
19. Provide a text explanation and source footage.
20. Distinguish measurements from estimates.
21. Use the existing incident review and response APIs.
22. Keep unknown states and operator review of clearance.
23. Evaluate the complete planned demonstration.
24. Record the demonstrated functions and any remaining example-only elements.

A short motion estimate does not guarantee a collision or predict driver intent.
One position is insufficient for a reliable velocity estimate.
An operator can confirm or dismiss a warning after review.
The end of a predicted conflict does not prove physical safety.

The complete demonstration includes the blocking van, approaching vehicle, review, response, changed observations, possible clearance, and operator-confirmed closure.

## Code structure

Add separate modules for trajectory estimates and conflict rules.
Use the mapped observations from phase 03 as inputs.
Reuse phase 02 incident and action records.
Supply display data through the phase 00 and phase 03 scene interface.
Keep rule calculations outside rendering code.
Display frame rate and camera angle cannot change incident results.

## Completion checks

- Tests cover approaching, diverging, parallel, and stationary vehicle pairs.
- Tests cover vehicles that reach the same crossing at different times.
- Tests cover stopping, turning, occlusion, duplicate observations, stale tracks, and calibration uncertainty.
- Evaluation uses reference labels for conflict and non-conflict intervals.
- Results report false alarms, missed conflicts, and source-time warning lead time.
- Results state the calibration and timing limits.
- Insufficient evidence produces unknown or unavailable status instead of a confident safe result.
- Estimated paths remain distinct from observed positions in both themes.
- The explanation and source interval remain accessible without the canvas.
- The actual recorded demonstration retains evidence, operator actions, and closure after restart.
- Existing blocked-access and people-counting checks still pass.

## Outside this phase

Simulations of alternative responses, autonomous traffic control, and validated live 5G performance remain outside this phase.
A separate demonstration now supplies SUMO replays.
Those replays do not complete the recorded-camera conflict phase.
Continuous RTSP execution needs a separate implementation and validation phase.
