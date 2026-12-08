"""Junction Zero phase 03: align recording clocks to one common time origin.

``common_t = source pts + offset_seconds``. Every alignment records where its offset came from
(``source_records``) and its remaining timing error (``residual_error_seconds``):

* ``reference``: one recording defines the common clock (offset 0).
* ``manual_sync_event``: the operator names the source time of the same visible event in both recordings.
* ``container_creation_time``: both files carry a creation time; equal timestamps do not prove the same event.
* ``track_alignment``: search the offset at which the other camera's road positions best meet the reference
  camera's mapped positions (same-class vehicles within 0.15 s of common time).
"""

from __future__ import annotations

import bisect
import math
import statistics

from django.db import IntegrityError, transaction

from .road_observations import canonical_sha256

SEARCH_RANGE = (-15.0, 15.0)
COARSE_STEP = 0.1
REFINE_HALF_WIDTH = 0.2
REFINE_STEP = 0.01
TIME_WINDOW = 0.15
MIN_PAIRS = 30
RESIDUAL_COST_RATIO = 1.10
MAX_COARSE_OBSERVATIONS = 600
DEFAULT_MANUAL_RESIDUAL = 0.1
DEFAULT_CONTAINER_RESIDUAL = 1.0
MAX_RESIDUAL = 60.0
# Only moving vehicles carry timing information: a parked car matches itself at any offset.
MIN_ALIGNMENT_SPEED = 1.0  # m/s, measured over MOTION_WINDOW on the vehicle's own track
MOTION_WINDOW = 0.5
# A track alignment whose offset is not pinned down better than this is refused, not stored.
MAX_TRACK_RESIDUAL = 1.0
NOT_PINNED = (
    "The shared movement does not fix the clock offset well enough (about ±{residual:.1f} s). "
    "Mark a shared event in both recordings instead."
)
CONTAINER_NOTE = (
    "Offset from the files' own creation times. Equal timestamps alone do not prove that two cameras observed the "
    "same event; the residual allows for clock drift between the devices."
)
NOT_ENOUGH = "Not enough shared movement to align the clocks."

MOTORCYCLE_LABELS = frozenset({"motorcycle"})


class AlignmentError(ValueError):
    """An alignment refused with a plain reason."""


def compatible(first: str, second: str) -> bool:
    """car/van/truck/bus/vehicle are mutually compatible; a motorcycle only with a motorcycle."""
    return (first in MOTORCYCLE_LABELS) == (second in MOTORCYCLE_LABELS)


def active_alignment(recording):
    from ..models import SourceClockAlignment

    return SourceClockAlignment.objects.filter(recording=recording).order_by("-version", "-created_at").first()


def _create(recording, *, user, clock_label, offset, method, source_records, residual):
    from ..models import SourceClockAlignment

    if not math.isfinite(offset) or not math.isfinite(residual) or residual < 0:
        raise AlignmentError("The clock offset and its error must be finite numbers.")
    payload = {
        "recording_id": str(recording.id),
        "clock_label": clock_label,
        "offset_seconds": offset,
        "method": method,
        "source_records": source_records,
        "residual_error_seconds": residual,
    }
    digest = canonical_sha256(payload)
    for _attempt in range(3):
        version = (
            SourceClockAlignment.objects.filter(recording=recording).order_by("-version").values_list("version", flat=True).first()
            or 0
        ) + 1
        try:
            with transaction.atomic():
                return SourceClockAlignment.objects.create(
                    recording=recording,
                    version=version,
                    clock_label=clock_label,
                    offset_seconds=offset,
                    method=method,
                    source_records=source_records,
                    residual_error_seconds=residual,
                    alignment_sha256=digest,
                    created_by=user,
                )
        except IntegrityError:
            continue
    raise AlignmentError("Another alignment of this recording was saved at the same moment. Try again.")


def _reference_of(reference_recording, clock_label):
    alignment = active_alignment(reference_recording)
    if alignment is None:
        raise AlignmentError("Align the reference recording to the common clock first.")
    if alignment.clock_label != clock_label:
        raise AlignmentError(
            f"The reference recording is aligned to “{alignment.clock_label}”, not “{clock_label}”."
        )
    return alignment


def align_reference(recording, *, user, clock_label):
    return _create(
        recording,
        user=user,
        clock_label=clock_label,
        offset=0.0,
        method="reference",
        source_records={"note": "This recording defines the common clock: common time equals its source time."},
        residual=0.0,
    )


def align_manual_event(recording, *, user, clock_label, reference_recording, reference_event_pts, event_pts, residual=None, description=""):
    if reference_recording.pk == recording.pk:
        raise AlignmentError("Choose a different recording as the reference.")
    for value, duration in ((reference_event_pts, reference_recording.duration_seconds), (event_pts, recording.duration_seconds)):
        if not math.isfinite(value) or value < 0 or value > duration + 1e-6:
            raise AlignmentError("Each event time must lie within its recording.")
    reference = _reference_of(reference_recording, clock_label)
    residual = DEFAULT_MANUAL_RESIDUAL if residual is None else residual
    offset = reference.offset_seconds + reference_event_pts - event_pts
    return _create(
        recording,
        user=user,
        clock_label=clock_label,
        offset=round(offset, 6),
        method="manual_sync_event",
        source_records={
            "reference_recording_id": str(reference_recording.id),
            "reference_alignment_id": str(reference.id),
            "reference_offset_seconds": reference.offset_seconds,
            "reference_event_pts": reference_event_pts,
            "event_pts": event_pts,
            "description": description,
        },
        residual=float(residual) + reference.residual_error_seconds,
    )


def align_container_times(recording, *, user, clock_label, reference_recording, residual=None):
    if reference_recording.pk == recording.pk:
        raise AlignmentError("Choose a different recording as the reference.")
    if recording.captured_at is None or reference_recording.captured_at is None:
        raise AlignmentError("Both recordings need a stored creation time to align by container time.")
    reference = _reference_of(reference_recording, clock_label)
    residual = DEFAULT_CONTAINER_RESIDUAL if residual is None else residual
    delta = (recording.captured_at - reference_recording.captured_at).total_seconds()
    offset = reference.offset_seconds + delta
    return _create(
        recording,
        user=user,
        clock_label=clock_label,
        offset=round(offset, 6),
        method="container_creation_time",
        source_records={
            "reference_recording_id": str(reference_recording.id),
            "reference_alignment_id": str(reference.id),
            "reference_offset_seconds": reference.offset_seconds,
            "captured_at": recording.captured_at.isoformat(),
            "reference_captured_at": reference_recording.captured_at.isoformat(),
            "note": CONTAINER_NOTE,
        },
        residual=float(residual) + reference.residual_error_seconds,
    )


# --- track alignment (pure) ----------------------------------------------------------------------------------------


class _ReferenceIndex:
    """Reference observations by track, with a 1-second bucket index of the tracks alive at a time."""

    def __init__(self, observations):
        tracks: dict = {}
        for obs in observations:
            if obs.get("quality", "ok") != "ok":
                continue
            tracks.setdefault(obs["track_id"], []).append(obs)
        self.tracks = []
        self.buckets: dict[int, list[int]] = {}
        for index, (track_id, rows) in enumerate(sorted(tracks.items())):
            rows.sort(key=lambda row: row["common_t"])
            times = [row["common_t"] for row in rows]
            self.tracks.append((track_id, times, rows))
            for bucket in range(math.floor(times[0] - TIME_WINDOW), math.floor(times[-1] + TIME_WINDOW) + 1):
                self.buckets.setdefault(bucket, []).append(index)

    def nearest_distance(self, t, x, z, label):
        """Distance to the closest compatible reference track position at common time ``t`` (or None)."""
        best = None
        for index in self.buckets.get(math.floor(t), ()):
            _track_id, times, rows = self.tracks[index]
            position = bisect.bisect_left(times, t)
            before = rows[position - 1] if position > 0 else None
            after = rows[position] if position < len(rows) else None
            before_ok = before is not None and t - before["common_t"] <= TIME_WINDOW
            after_ok = after is not None and after["common_t"] - t <= TIME_WINDOW
            if before_ok and after_ok and after["common_t"] > before["common_t"]:
                if not compatible(label, before["label"]):
                    continue
                share = (t - before["common_t"]) / (after["common_t"] - before["common_t"])
                rx = before["road"][0] + share * (after["road"][0] - before["road"][0])
                rz = before["road"][1] + share * (after["road"][1] - before["road"][1])
            elif before_ok or after_ok:
                row = after if after_ok and (not before_ok or after["common_t"] - t < t - before["common_t"]) else before
                if not compatible(label, row["label"]):
                    continue
                rx, rz = row["road"]
            else:
                continue
            distance = math.hypot(rx - x, rz - z)
            if best is None or distance < best:
                best = distance
        return best


def _cost(index, observations, offset):
    distances = []
    for obs in observations:
        distance = index.nearest_distance(obs["pts"] + offset, obs["road"][0], obs["road"][1], obs["label"])
        if distance is not None:
            distances.append(distance)
    if len(distances) < MIN_PAIRS:
        return None, len(distances)
    return statistics.median(distances), len(distances)


def _grid(start, stop, step):
    count = int(round((stop - start) / step))
    return [round(start + i * step, 6) for i in range(count + 1)]


def moving_only(observations, *, time_key, min_speed=MIN_ALIGNMENT_SPEED, window=MOTION_WINDOW):
    """Observations whose own track moves at ``min_speed`` or more around them (pure)."""
    tracks: dict = {}
    for obs in observations:
        if obs.get("quality", "ok") == "ok":
            tracks.setdefault(obs["track_id"], []).append(obs)
    kept = []
    for rows in tracks.values():
        rows.sort(key=lambda row: row[time_key])
        times = [row[time_key] for row in rows]
        for i, row in enumerate(rows):
            lo = bisect.bisect_left(times, times[i] - window)
            hi = bisect.bisect_right(times, times[i] + window) - 1
            span = times[hi] - times[lo]
            if span < window * 0.8:
                continue
            a, b = rows[lo]["road"], rows[hi]["road"]
            if math.hypot(b[0] - a[0], b[1] - a[1]) / span >= min_speed:
                kept.append(row)
    return kept


def estimate_offset(reference_observations, other_observations, *, search=SEARCH_RANGE):
    """Search the offset (seconds) that brings ``other`` onto ``reference`` (pure; raises AlignmentError).

    ``reference_observations`` carry ``common_t``; ``other_observations`` carry local ``pts``.
    Returns ``{offset_seconds, residual_error_seconds, cost_m, pairs, candidates}``.
    """
    index = _ReferenceIndex(moving_only(reference_observations, time_key="common_t"))
    others = moving_only(other_observations, time_key="pts")
    others.sort(key=lambda obs: (obs["pts"], obs["track_id"]))
    if len(others) < MIN_PAIRS or not index.tracks:
        raise AlignmentError(NOT_ENOUGH)
    stride = max(1, math.ceil(len(others) / MAX_COARSE_OBSERVATIONS))
    coarse_set = others[::stride]
    evaluated: dict[float, tuple] = {}
    for offset in _grid(search[0], search[1], COARSE_STEP):
        cost, pairs = _cost(index, coarse_set, offset)
        evaluated[offset] = (cost, pairs * stride)
    usable = {offset: value for offset, value in evaluated.items() if value[0] is not None}
    if not usable:
        raise AlignmentError(NOT_ENOUGH)
    coarse_best = min(usable, key=lambda offset: (usable[offset][0], abs(offset)))
    fine: dict[float, tuple] = {}
    for offset in _grid(coarse_best - REFINE_HALF_WIDTH, coarse_best + REFINE_HALF_WIDTH, REFINE_STEP):
        fine[offset] = _cost(index, others, offset)
    fine_usable = {offset: value for offset, value in fine.items() if value[0] is not None}
    if not fine_usable:
        raise AlignmentError(NOT_ENOUGH)
    best = min(fine_usable, key=lambda offset: (fine_usable[offset][0], abs(offset - coarse_best)))
    best_cost, best_pairs = fine_usable[best]
    if best_pairs < MIN_PAIRS:
        raise AlignmentError(NOT_ENOUGH)
    # Residual: half-width of the contiguous offset interval whose cost stays within 10 % of the minimum.
    limit = best_cost * RESIDUAL_COST_RATIO + 1e-9
    offsets = sorted(fine)
    position = offsets.index(best)
    low = high = position
    while low - 1 >= 0 and fine[offsets[low - 1]][0] is not None and fine[offsets[low - 1]][0] <= limit:
        low -= 1
    while high + 1 < len(offsets) and fine[offsets[high + 1]][0] is not None and fine[offsets[high + 1]][0] <= limit:
        high += 1
    residual = max((offsets[high] - offsets[low]) / 2.0, REFINE_STEP / 2.0)
    at_edge = low == 0 or high == len(offsets) - 1
    if at_edge:  # the flat stretch runs past the refine window: widen with the coarse grid
        coarse_offsets = sorted(usable)
        c_low = [o for o in coarse_offsets if o <= best and usable[o][0] <= limit]
        c_high = [o for o in coarse_offsets if o >= best and usable[o][0] <= limit]
        span_low = min([offsets[low], *c_low]) if c_low else offsets[low]
        span_high = max([offsets[high], *c_high]) if c_high else offsets[high]
        residual = max(residual, (span_high - span_low) / 2.0)
    if residual > MAX_TRACK_RESIDUAL:
        raise AlignmentError(NOT_PINNED.format(residual=residual))
    candidates = [
        {"offset_seconds": offset, "cost_m": None if value[0] is None else round(value[0], 4), "pairs": value[1]}
        for offset, value in sorted(evaluated.items())
    ][::5]
    refine = [
        {"offset_seconds": offset, "cost_m": None if value[0] is None else round(value[0], 4), "pairs": value[1]}
        for offset, value in sorted(fine.items())
    ]
    return {
        "offset_seconds": round(best, 6),
        "residual_error_seconds": round(residual, 6),
        "cost_m": round(best_cost, 4),
        "pairs": best_pairs,
        "coarse_best_offset_seconds": coarse_best,
        "candidates": candidates,
        "refine": refine,
    }


def align_by_tracks(recording, *, user, clock_label, reference_set, other_observations, other_meta: dict):
    """Store a track alignment of ``recording`` against the mapped observations of ``reference_set``."""
    reference_recording = reference_set.execution.recording
    if reference_recording.pk == recording.pk:
        raise AlignmentError("Choose a different recording as the reference.")
    if reference_set.alignment.clock_label != clock_label:
        raise AlignmentError(
            f"The reference mapping uses the clock “{reference_set.alignment.clock_label}”, not “{clock_label}”."
        )
    result = estimate_offset(reference_set.observations, other_observations)
    reference_offset = reference_set.alignment.offset_seconds
    return _create(
        recording,
        user=user,
        clock_label=clock_label,
        offset=result["offset_seconds"],
        method="track_alignment",
        source_records={
            "reference_recording_id": str(reference_recording.id),
            "reference_mapped_set_id": str(reference_set.id),
            "reference_alignment_id": str(reference_set.alignment_id),
            "reference_offset_seconds": reference_offset,
            **other_meta,
            "search": {
                "range_seconds": list(SEARCH_RANGE),
                "coarse_step_seconds": COARSE_STEP,
                "refine_step_seconds": REFINE_STEP,
                "time_window_seconds": TIME_WINDOW,
                "min_pairs": MIN_PAIRS,
            },
            "cost_m": result["cost_m"],
            "pairs": result["pairs"],
            "candidates": result["candidates"],
            "refine": result["refine"],
            "note": "Offset where this camera's road positions best meet the reference camera's mapped positions.",
        },
        residual=result["residual_error_seconds"] + float(reference_set.alignment.residual_error_seconds),
    )
