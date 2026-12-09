# Phase 06 — Predictive intelligence

**Status:** implemented on simulated two-camera footage (2026-12-09). See [Evaluation results](#evaluation-results) and [Known limits](#known-limits).
**Required inputs:** queue states and emergency vehicles from phase 05, conflict warnings from phase 04, and mapped observations from phase 03.

Use the [Athena design requirements](../design-requirements.md).

## Result

The recorded junction view warns before an emergency access is blocked.
It estimates queue growth and the time until a queue reaches a protected zone or the junction.
It warns when an approaching emergency vehicle will meet a blocked or at-risk access.
The conflict warnings from phase 04 become more reliable.
Each estimate shows its uncertainty, or `unknown` when the evidence is too short.

## What was delivered

All forecasts are estimates for review. They never change a measured state, and they never close or dismiss an incident.

### Queue growth and spillback (`operations/queue_forecast.py`, rule `junction-queue-forecast-1`)

- Each phase 05 queue is followed across frames by lane and shared members, so it survives a change of head.
- Arrivals and departures are counted. Their rates are estimated over the last 30 s.
- A forecast needs 10 s of continuous observation and 2 events, otherwise it is `insufficient`.
- Net growth in vehicles per second is converted to metres per second with the mean vehicle length plus the mean gap.
- The forecast gives the time until the queue rear reaches each protected zone and the junction box, with a range from the Poisson count error of the two rates.
  Zero or negative growth is "not growing". A time over 120 s is "over 120 s".
- A spillback warning starts when the time to a protected zone stays under 30 s for 2 s. It ends when the time stays over 45 s, or the queue shortens, for 3 s.

### Zones at risk and emergency arrival (`operations/access_risk.py`)

- Rule `junction-access-risk-1`: a protected zone is **at risk** when:
  - a decelerating vehicle's stopping point lies in the zone (constant-acceleration fit over the last 1 s; a stopping point with more than 5 m uncertainty is `unknown`);
  - a spillback forecast reaches the zone within 30 s; or
  - an obstruction queue upstream is growing toward it.
- The state starts after 1 s with a cause and ends after 2 s without one. A zone with a `blocked_access` vehicle in it is `blocked`, not at risk.
- Rule `junction-emergency-arrival-1`: each moving emergency vehicle gets an arrival time at each protected zone on its path, from the phase 04 estimate and its uncertainty.
  Beyond a junction, the next lane is known only from the configuration's declared emergency destination. Otherwise the path is `unknown`.
- An `emergency_access_conflict` warning starts when the zone is blocked or at risk and the arrival is within 30 s.

### Conflict warnings (Part D, rule `junction-conflict-cv-4`)

- cv-3: an unmatched track more than 2 m outside its camera's calibrated road region has no estimate (`beyond_calibrated_range`).
- cv-3: fragments of one vehicle in one camera are chained when the gap is at most 1.5 s, the label is the same, and the new fragment starts within 2.5 m (plus 1 m per second of gap) of the constant-velocity prediction. Two fragments that phase 03 already matched are never chained.
- cv-4: two tracks in one camera with the same label are a possible duplicate when the smaller box is at least 80 % inside the larger one in at least 60 % of their shared frames over the last second (at least 3 frames). The detector reported one vehicle twice.
- A camera whose clock cannot be fixed by track alignment can be aligned with a marked shared event (`manual_sync_event`, phase 03).

### Records and API

- `ForecastAnalysis` stores the forecast timeline, spillback warnings, zones at risk, and emergency warnings, with the inputs and their checksums.
- Spillback warnings become `queue_spillback_risk` incidents. Emergency warnings become `emergency_access_conflict` incidents.

| Method | Path | Purpose |
| --- | --- | --- |
| GET, POST | `/api/junction/forecast-analyses` | List, or run on a queue analysis with a junction configuration |
| GET | `/api/junction/forecast-analyses/<id>` | The stored analysis |
| GET | `/api/junction/forecast-analyses/<id>/at?t=` | Forecasts, zone states, and arrivals at one time, with a 30 s band per queue |

### Pages

- `/junction/recorded` draws each forecast as a dashed band along the lane, at-risk and blocked zones as outlines, and arrivals as dashed lines from the emergency vehicle.
- The lane section lists each forecast in words, marked "Estimate", with its range or the reason it is not available. It also lists each zone state with its causes, and each arrival.
- `/junction/incidents` shows the forecast or arrival behind each rule incident.

## Plan as written

### Starting point

- Phase 04 warns of possible vehicle conflicts over a 3.0 s horizon.
  - It finds 1 of 3 reference conflicts.
  - With the two-camera detector, it raises false alarms in `blocked-access` and `permitted-stop` from a far, unmatched camera-east track.
  - `car-breakdown` is `unknown` because the east camera clock is not aligned.
- The blocked-access rule warns only after a vehicle has stopped for 5 s. Nothing warns before that.
- No rule estimates queue growth.

## Part A — Queue growth

### Implementation procedure

1. Add a module `web/projects/operations/queue_forecast.py`, version `junction-queue-forecast-1`.
2. For each queue from phase 05, count arrivals (vehicles that join) and departures (vehicles that leave the head).
3. Estimate the arrival rate and the departure rate over the last 30 s.
4. Require at least 10 s of continuous observation and at least two events. Otherwise the result is `insufficient`.
5. Net growth is the arrival rate minus the departure rate, in vehicles per second.
6. Convert to metres with the mean queued vehicle length plus the gap.
7. Estimate the time until the queue rear reaches each protected zone and the junction box.
8. Give the uncertainty from the rate estimates (Poisson count error). Show it as a time range.
9. When growth is zero or negative, the result is "not growing", not a time.
10. A forecast over 120 s is shown as "over 120 s".

### Spillback warning

- A spillback warning starts when the estimated time to a protected zone is under 30 s for 2.0 s.
- It ends when the estimate is over 45 s, or the queue shortens, for 3.0 s.
- It becomes an `AccessIncident` of the new kind `queue_spillback_risk`.

## Part B — Access obstruction before it occurs

### Implementation procedure

1. Add an "at risk" state for each protected zone, version `junction-access-risk-1`.
2. A zone is at risk in these cases:
   - A vehicle is decelerating. Its stopping point, from phase 04 velocity and deceleration, lies in the zone.
   - A spillback forecast reaches the zone within 30 s.
   - A `lane_obstruction` from phase 05 is upstream, and its queue is growing toward the zone.
3. Estimate deceleration from the last 1.0 s of positions. Use a constant-acceleration fit. Require the same evidence limits as phase 04.
4. A stopping point with uncertainty over 5 m is `unknown`.
5. The at-risk state starts after 1.0 s and ends after 2.0 s without a cause.
6. When the phase 01 rule raises blocked access, link it to the earlier at-risk state.
7. Report the lead time: blocked-access time minus at-risk start time.

## Part C — Emergency vehicle arrival

### Implementation procedure

1. For each moving `emergency` vehicle from phase 05, estimate the time it reaches each protected zone on its lane.
2. Use the phase 04 constant-velocity estimate with its uncertainty.
3. Compare the arrival time with the zone state: blocked, at risk, or clear.
4. Raise an `emergency_access_conflict` warning when the zone is blocked or at risk, and the arrival is within 30 s.
5. Show the arrival time range and the zone state side by side.
6. Use `unknown` when the emergency vehicle's path is ambiguous at a junction.

## Part D — Conflict warning reliability

1. Exclude, or mark `unknown`, a track that phase 03 did not match and that is farther than the calibrated range.
2. Add a shared clock event to `car-breakdown` so the east camera clock can be aligned, as in phase 03.
3. Merge camera-east track fragments with the phase 01 chain rule, in road coordinates.
4. Run the phase 04 evaluation again. Report false alarms, missed conflicts, and lead time before and after.

## Pages

- On `/junction/recorded`:
  - Show the forecast queue extent as a dashed band past the current queue rear.
  - Label the time until the protected zone, with its range.
  - Show at-risk zones with a distinct outline and the label "At risk".
  - Show the emergency vehicle arrival time next to the zone it reaches.
- The forecast list works without the canvas. It shows each forecast, its inputs, its range, and its reason.
- Measured values and estimates stay visually distinct, as in phase 04.

## Code structure

Keep forecasts separate from state rules.
Use phase 04 trajectories and phase 05 queues as inputs.
Store input intervals, rates, thresholds, uncertainty, and rule versions with each warning.
A forecast never changes a measured state.

## Evaluation

1. Add a SUMO scenario `growing-queue`: arrivals exceed departures behind a breakdown until the queue reaches the access zone.
2. Add a scenario `ambulance-blocked`: a van stops in the access zone while an ambulance approaches.
3. Score spillback times against the SUMO reference time when the queue reaches the zone.
4. Score at-risk lead time against the phase 01 blocked-access time.
5. Score emergency access warnings against the reference arrival time.
6. Report false alarms, missed events, lead time, and forecast error in seconds.

## Completion checks

- Tests cover a growing, stable, and shrinking queue; too few events; and a forecast over 120 s.
- Tests cover a vehicle braking into a zone, a vehicle braking before a zone, and a vehicle passing through.
- Tests cover an ambulance with a clear, blocked, and at-risk zone, and an ambiguous path.
- Phase 04 false alarms from unmatched far tracks are gone, or the remaining cause is stated.
- `car-breakdown` conflicts are evaluated with an aligned clock.
- Insufficient evidence gives `unknown` or `insufficient`, never a confident time.
- Forecasts are visually distinct from measurements in both themes.
- Existing phase 01–05 and people-counting checks still pass.

## Outside this phase

Learned traffic models, real signal timing, and city-wide routing remain outside this phase.
A forecast is an estimate for review. It does not predict driver intent.
