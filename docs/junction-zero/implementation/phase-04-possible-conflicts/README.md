# Phase 04 — Possible vehicle conflicts

**Status:** planned.
**Required inputs:** mapped observations with aligned time from phase 03 and incident review from phase 02.

Use the [Athena design requirements](../design-requirements.md).

## Result

The recorded junction view warns of a possible vehicle conflict.
It shows the supporting observations and assumptions.
The warning uses the existing operator review, response, and clearance process.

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
