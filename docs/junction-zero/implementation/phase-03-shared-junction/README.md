# Phase 03 — Shared junction and connected isometric view

Status: planned. Dependencies: phases 00–02, prepared site geometry, fixed-camera reference correspondences, and overlapping recordings for a multi-camera demonstration. Follow [Athena design requirements](../design-requirements.md).

## Outcome

The isometric scene displays vehicle position estimates derived from real recordings in one shared road coordinate system. Selecting a vehicle or incident opens its supporting camera evidence. Overlapping views can contribute to one reconciled object without hiding ambiguity.

## Implementation tasks

1. Fix road-plane origin, axes and units for the prepared junction. Store the scene/layout revision separately from the view camera pose. A display rotation does not change physical coordinates.
2. Add a versioned camera calibration record tied to the exact source view. Fit an image-to-road homography from at least four suitable, non-collinear ground-plane correspondences; use additional references and held-out points to assess fit. Mark unobservable/out-of-calibration areas.
3. Map vehicle ground-contact anchors to the plane and preserve the original image box and calibration reference. Represent uncertainty; the method assumes a suitable approximately planar road and fixed cameras.
4. Align recording clocks with an explicit common time origin and per-source offset. Store alignment provenance and residual error. Do not merge tracks based only on equal local recording timestamps.
5. Define mapped observation records containing source/run, local track, source and common time, position, label, confidence, calibration version and quality/freshness. Reject invalid mappings and avoid carrying tracks across known gaps as though continuously observed.
6. Add conservative association across overlapping cameras using time, spatial gates and compatible motion/class evidence. Keep ambiguous matches separate/unknown; retain every source observation. Vehicle identity is a local reconciliation hypothesis, not proof of identity.
7. Supply time-indexed scene snapshots through authenticated JSON APIs. Couple the scene cursor and footage cursor to recorded time. Clear superseded state on seek/replay changes; constrain any interpolation to short supported intervals.
8. Replace illustrative markers with mapped observations where available. Add uncertainty/freshness indicators, visible camera coverage, linked evidence, and a text list with equivalent selection.

## Likely integration points

`web/projects/calibration.py` currently offers a local linear scale only; add the perspective mapping path explicitly. `source_time.py` supplies source timing. `operations/tracking.py` remains per-camera/session. New calibration/mapping/reconciliation modules and persisted records should sit beside these existing boundaries. Phase 00's scene renderer consumes the resulting snapshots.

## Verification and completion gate

- Validate synthetic known transforms, degenerate calibration rejection and round-trip behaviour, then measure real held-out reference-point error in road units.
- Record clock offsets and synchronization error. Test unequal starts, gaps and a stale camera.
- Evaluate overlap association on annotated examples: count false merges, duplicate representations and unassociated observations.
- Moving or materially changing a camera invalidates its calibration until reviewed; invalid points are not silently placed at the origin.
- A selected mapped marker opens the correct source/time evidence. Seeking updates both scene and footage without future observations leaking into an earlier frame.
- Initial/reset view remains isometric; changing zoom/pan does not change road coordinates, association or incident results.
- Both themes and fallback text remain usable. Label any remaining illustrative geometry/dimensions honestly.

## Handoff

Phase 04 consumes time-aligned, quality-qualified road positions. If only one calibrated camera is ready, label that scope and defer claims of multi-camera reconciliation until its gate passes.
