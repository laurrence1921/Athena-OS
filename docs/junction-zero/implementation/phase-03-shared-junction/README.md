# Phase 03 — Shared junction and connected isometric view

**Status:** implemented and evaluated on simulated two-camera footage (2026-12-09). Cross-camera matching works but does not pass the duplicate-vehicle check yet. See [Known limits](#known-limits).
**Required inputs:** phases 00–02, prepared site geometry, camera reference points, and overlapping camera recordings.

Use fixed cameras for calibration.
Use the [Athena design requirements](../design-requirements.md).

## Result

The isometric scene shows vehicle position estimates from actual recordings in one road coordinate system.
A selected vehicle or incident opens the supporting camera evidence.
Overlapping cameras can contribute to one matched vehicle while uncertainty remains visible.

## What was delivered

### Road plane and records

The road plane uses the SUMO replay frame: metres, X east–west, Z north–south, origin at the junction centre.
Five stored, immutable records hold the work. Owner scoping follows the site.

| Record | Content |
| --- | --- |
| `RoadLayoutVersion` | Roads, zones, buildings, camera masts, and named ground landmarks. The display camera is not part of it. |
| `CameraCalibrationVersion` | Reference points for one exact source view, the image-to-road homography, fit and check errors, valid region, and horizon |
| `SourceClockAlignment` | The offset from source time to common time, its method, its source records, and its remaining error |
| `MappedObservationSet` | Road positions with covariance for one execution, plus rejected observations with reasons |
| `CameraMatchSet` | Cross-camera groups, uncertain cases, and unmatched tracks |

### Calibration (`web/projects/road_mapping.py`)

- A normalized DLT fit needs at least four reference points.
- It refuses duplicate points, points on one line, three of four points in a line, singular results, and points beyond the horizon.
- Check points stay out of the fit. Their error is reported in metres. A calibration without check points, or with a check RMS over 1 m, needs review and cannot be used.
- A run on a different source view, or a recording with materially changed dimensions, is refused: "The camera view changed; review the calibration before mapping."

### Mapping (`web/projects/operations/road_observations.py`)

- The anchor is the box bottom-centre. It shows the near edge of the vehicle.
- The mapper moves the anchor 1.5 m away from the camera, toward the vehicle centre. This distance is an assumption, not a measurement. The covariance grows along the line of sight to cover it.
- An anchor outside the calibrated region, beyond the horizon, or on the frame edge is rejected with its reason. Nothing is placed at the origin.
- Each observation keeps its image box, calibration version, source time, common time, and covariance.

### Clock alignment (`web/projects/operations/clock_alignment.py`)

- One recording is the reference. Other recordings align by moving vehicles that both cameras map onto the road.
- Parked vehicles are excluded. They match at every offset.
- An offset that is not pinned to ±1 s is refused. The operator must then mark a shared event, or use the container creation times with a stated error.

### Matching (`web/projects/operations/camera_matching.py`)

- Two tracks match only when:
  - they share at least five observations within 0.15 s;
  - they have compatible classes;
  - their median Mahalanobis distance is 3 or less;
  - their speeds differ by 4 m/s or less over 1 s.
- When two candidates are close in score, neither match is made. The case is stored as uncertain.
- A match is an estimate of association, not proof of identity. The API and the page say this.

### Snapshots and page

- `GET /api/junction/match-sets/<id>/snapshot?t=` uses only observations at or before `t`. It holds the last position for at most 1 s, with no interpolation or extrapolation.
- A matched vehicle uses the inverse-covariance mean of its camera positions.
- The snapshot reports a camera as active, stale, or without data. It also lists track gaps and the phase 02 incidents that cover `t`.
- `/junction/recorded` shows the isometric scene with these items:
  - Uncertainty rings and status coding.
  - Camera coverage.
  - A common-time slider that keeps each camera video at its own local time.
  - A text list with the same selection as the scene.
- A selected vehicle opens each source camera at its local time, plus any linked incident.

## Evaluation

Footage: the five phase 01 scenarios from two simulated cameras.

- The `camera-east` renders start 2.0 s later than `camera-west`, which gives unequal starts.
- In `car-breakdown`, `camera-east` stops 15 s early, which gives a stale camera.
- `web/scripts/junction_phase03_prepare.py` makes this set in `examples/junction-zero/simulated-footage-two-camera/`.
- It projects 19 ground landmarks with the exact simulated camera and adds 1 px of seeded click noise. Four landmarks per camera are check points.

The camera-west runs are the phase 01 executions.
`web/scripts/junction_phase03_east_detection.py` ran the phase 01 model on the camera-east clips. That model was trained on camera-west footage only.
`web/scripts/junction_phase03_run.py` calibrates, maps, aligns, matches, and scores the results against the labels.

| Camera | Fit RMS | Check RMS | Check max | Leave-one-out RMS |
| --- | --- | --- | --- | --- |
| West | 0.19 m | 0.29 m | 0.41 m | 0.31 m |
| East | 0.19 m | 0.19 m | 0.33 m | 0.25 m |

| Scenario | East offset (true 2.0 s) | Mapping error median / p90, west · east | Groups (false) | Uncertain | Duplicate vehicle presences |
| --- | --- | --- | --- | --- | --- |
| `normal-traffic` | 1.80 ± 0.09 s | 1.7 / 4.9 m · 1.5 / 3.7 m | 3 (0) | 1 | 30 of 43 |
| `approaching-conflict` | 1.86 ± 0.03 s | 1.6 / 4.9 m · 1.5 / 4.7 m | 2 (0) | 1 | 30 of 49 |
| `blocked-access` | 1.92 ± 0.09 s | 0.5 / 2.8 m · 1.5 / 2.8 m | 3 (0) | 1 | 32 of 84 |
| `permitted-stop` | 1.92 ± 0.09 s | 0.5 / 2.8 m · 1.5 / 2.8 m | 3 (0) | 1 | 32 of 84 |
| `car-breakdown` | Refused; container time 0.0 ± 1.0 s | 0.5 / 2.2 m · 1.9 / 3.3 m | 6 (3) | 2 | 188 of 375 |

- No snapshot used an observation from after its time.
- With a track-based clock, no match joined two different vehicles.
- The parked van in `blocked-access` maps to (1.7, −17.6) m. Its true position is (1.6, −17.5) m.
- The track alignment ends about 0.1 s early. The remaining anchor bias along the direction of travel accounts for part of this.
- In `car-breakdown` the parked car dominates. The track alignment is refused there.
  - The container times are equal, so the fallback offset is 0 s. The true offset is 2 s.
  - With that wrong offset, 3 of the 6 matches are false.
  - This is the expected failure when the timing source is wrong.
- "Duplicate vehicle presences" counts snapshot times where one labelled vehicle appears as more than one marker.
  - Most come from short camera-east tracks and tracker fragments.
  - The camera-east detector was not trained on that view.

The page was checked with this data:

- The van matched across both cameras, and the videos sat at the correct local times.
- The detail panel listed each camera source and its incident link.
- Light and dark themes were checked, and 375 px width had no horizontal scroll.
- One fix came from this check: the incident link label was too wide for the detail panel.

## Known limits

- The results come from simulated footage only. The landmark image positions are exact projections plus noise, not clicks by an operator.
- Cross-camera matching does not pass the duplicate-vehicle check. The [two-camera detector](../two-camera-training.md) lowers the mapping error but not the duplicate rate. Better track continuity and range-aware mapping uncertainty are the next steps. Do not report working camera matching until the duplicate rate falls.
- The 1.5 m footprint shift is one value for all vehicles and headings. The p90 mapping error is still 2–5 m.
- Clock alignment needs moving vehicles that both cameras see. Otherwise, the operator must mark a shared event.
- Calibration points are entered through the API. The page has no point-picking tool yet.
- Each match set covers one pair of recordings. Live sources and continuous alignment are outside this phase.

## Implementation procedure

1. Define the road-plane origin, axes, and units.
2. Store the layout version separately from the display camera position.
3. Add a calibration record with a version for each exact source view.
4. Fit an image-to-road homography from at least four suitable ground-plane point pairs.
5. Reject a reference configuration that cannot determine a valid homography.
6. Use additional reference points to assess the fit.
7. Measure error with reference points excluded from fitting.
8. Mark areas outside valid calibration or camera visibility.
9. Map vehicle ground-contact anchors to the road plane.
10. Keep the original image box and calibration reference.
11. Record position uncertainty.
12. Align the recording clocks to a common time origin.
13. Store each source offset, its source records, and the remaining timing error.
14. Define the mapped observation structure.
15. Reject invalid mapped positions.
16. Keep known track gaps visible.
17. Match overlapping camera observations with time, position, motion, and class checks.
18. Keep uncertain matches separate or unknown.
19. Retain all source observations for each match.
20. Serve snapshots for selected times through authenticated JSON APIs.
21. Connect the scene and footage playback to the same recorded time.
22. Clear old display state when the operator changes time or recording.
23. Limit interpolation to short intervals with sufficient evidence.
24. Replace example markers where mapped observations are available.
25. Show uncertainty, observation age, camera coverage, and linked evidence.
26. Provide the same selection through a text list.

Camera-to-road mapping assumes an approximately planar road and fixed cameras.
Calibration points must have a suitable two-dimensional arrangement.
Points on one line cannot determine the required mapping.
Rotating the display does not change physical coordinates.
Equal local recording timestamps alone do not prove that two cameras observed the same event.

A mapped observation contains source, execution, local track, source time, common time, position, label, confidence, calibration version, quality, and age.
A match between cameras is an estimate of vehicle association.
It is not proof of persistent identity.

## Existing code references

| File | Existing function and required extension |
| --- | --- |
| `web/projects/calibration.py` | Local linear scale; add perspective road mapping separately |
| `web/projects/source_time.py` | Source timestamps; add common-clock alignment |
| `web/projects/operations/tracking.py` | Tracks within one camera session |
| Phase 00 renderer | Display snapshots from the new mapping modules |

Use separate modules and stored records for calibration, mapping, and camera matching where appropriate.

## Completion checks

- Tests cover known transforms, invalid reference arrangements, and mapping in both directions.
- Evaluation measures error at independent reference points in road units.
- Results include camera clock offsets and synchronization error.
- Tests cover unequal recording starts, gaps, and a stale camera.
- Evaluation counts false matches, duplicate vehicles, and unmatched observations.
- A moved or materially changed camera needs calibration review.
- Invalid positions do not silently appear at the coordinate origin.
- Selecting a marker opens the correct source and time range.
- Time selection updates the scene and footage together.
- An earlier frame does not use future observations.
- Initial load and reset retain the isometric view.
- Zoom and pan cannot change mapping, matching, or incident results.
- Both themes and the text alternative remain usable.
- Remaining example geometry and dimensions have clear labels.

## Output for later phases

Phase 04 uses road positions with aligned time and sufficient data quality.
If only one calibrated camera is ready, identify that limit.
Do not report working camera matching before the overlapping-view checks pass.
