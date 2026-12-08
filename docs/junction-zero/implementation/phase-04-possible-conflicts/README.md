# Phase 04 — Possible vehicle conflicts

Status: planned. Dependencies: phase 03 mapped, time-aligned observations and phase 02 incident review. Follow [Athena design requirements](../design-requirements.md).

## Outcome

The recorded junction view can warn of a possible vehicle conflict, explain the supporting observations and assumptions, and route it through the same operator review/response/clearance workflow as blocked access.

## Implementation tasks

1. Define the claim narrowly: a short-horizon geometric conflict estimate from recent movement, not a guaranteed collision or driver-intent prediction. Choose the horizon and thresholds against the footage and calibration error.
2. Estimate road-plane velocity from a recent time window of qualified observations. Require adequate time span and freshness. Handle stationary objects and gaps explicitly; do not infer a reliable velocity from one point.
3. Start with an explainable constant-velocity baseline. Estimate closest approach within the horizon, using configured vehicle envelopes and uncertainty margins. Label envelope dimensions as assumptions unless measured.
4. Exclude pairs with insufficient temporal overlap or poor calibration/association quality. Avoid comparing a reconciled vehicle with its duplicate camera observation. Road geometry and vertical separation must limit candidate pairs.
5. Stabilize warnings with evidence duration and hysteresis, and group related detections. Store the input interval, positions, assumed motion, thresholds, uncertainty and rule version with each candidate.
6. Render observed trails and predicted paths with different line styles and a visible projection horizon in the isometric view. Provide a textual explanation and source footage; distinguish measured quantities from estimates.
7. Reuse incident review and response APIs. A warning can be dismissed or confirmed by an operator. Disappearance of a prediction is not proof of physical safety; keep clearance review and unknown-state handling.
8. Evaluate the full scenario: obstructing van, approaching vehicle, review and response, changed observations, candidate clearance and operator-confirmed closure. Record the demo's actual scope and any remaining fixture-only elements.

## Likely integration points

Introduce feature-local trajectory and conflict rule modules consuming phase 03 mapped observations. Reuse phase 02 incident/action records and phase 00/03 scene snapshots. Keep policy calculations outside rendering code so visual frame rate and camera angle cannot change incident output.

## Verification and completion gate

- Test approaching, diverging, parallel and stationary pairs; different arrival times at a crossing; stopping/turning; occlusion; duplicate camera observations; stale tracks; and calibration uncertainty.
- Evaluate against labelled conflict/non-conflict intervals. Report false alarms, misses and source-time warning lead time, plus calibration and timing limitations.
- Warnings require enough qualified evidence; poor-quality input yields unknown/unavailable rather than a confident safe result.
- Predictions are visually distinct from observations in both themes, and the source interval and explanation are accessible without the canvas.
- The real end-to-end recorded demo preserves evidence, operator actions and closure after restart. Existing blocked-access and people-counting checks still pass.

## Out of scope

SUMO, hypothetical response comparisons, autonomous traffic control, and validated live 5G performance remain outside this prototype. Live RTSP execution would require a separate implementation and validation phase beyond the recorded-video architecture.
