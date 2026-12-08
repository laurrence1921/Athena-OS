# Phase 03 — Shared junction and connected isometric view

**Status:** planned.
**Required inputs:** phases 00–02, prepared site geometry, camera reference points, and overlapping camera recordings.

Use fixed cameras for calibration.
Use the [Athena design requirements](../design-requirements.md).

## Result

The isometric scene shows vehicle position estimates from actual recordings in one road coordinate system.
A selected vehicle or incident opens the supporting camera evidence.
Overlapping cameras can contribute to one matched vehicle while uncertainty remains visible.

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
