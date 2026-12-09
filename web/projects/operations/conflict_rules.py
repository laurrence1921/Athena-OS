"""Junction Zero phase 04: possible vehicle conflicts from mapped, clock-aligned observations (pure functions).

The rule, at each evaluation time ``t`` on the common clock, for each pair of vehicles in the scene:

1. Estimate each vehicle's position and velocity from its last second of observations
   (:mod:`projects.operations.trajectories`). Observations after ``t`` are never used.
2. Move both vehicles forward at constant velocity for up to ``horizon_seconds``. Each vehicle is drawn as an
   assumed rectangle (``ENVELOPES``, from the simulated vehicle types, not measured) along its direction of
   travel; a stopped vehicle keeps its last direction, or becomes a disc when none is known.
3. The predicted gap is the smallest distance between the two envelopes over the horizon.
4. The pair is a possible conflict when that gap is at most ``gap_threshold_m`` plus an uncertainty margin
   (``margin_sigmas`` times the combined position uncertainty at that moment) and the gap is closing.
   When that margin is larger than ``max_margin_m``, the result is ``unknown`` instead.

Pairs are excluded, never warned about, when an estimate is missing (unknown), a camera match is uncertain
(unknown), a calibration is poor (unknown), the two may be the same vehicle seen twice (excluded), or the two
move along parallel paths in separate lanes (clear, by geometry). Clock uncertainty is added to the position
uncertainty as ``speed x clock error``.

A warning starts after ``start_seconds`` of continuous conflict results and ends after ``end_seconds`` of
clear results (observed clearance) or ``lost_seconds`` without a decision (clearance not observed). Warnings
for one pair that restart within ``merge_seconds`` are one warning.

A short motion estimate does not guarantee a collision or predict driver intent. The end of a predicted
conflict does not prove physical safety.
"""

from __future__ import annotations

import math

from . import trajectories

RULE_VERSION = "junction-conflict-cv-4"
HORIZON_SECONDS = 3.0
HORIZON_STEP = 0.1
GAP_THRESHOLD = 0.5
MARGIN_SIGMAS = 1.0
MAX_MARGIN = 2.5
CLOSING_METRES = 0.5
EVALUATION_STEP = 0.1
START_SECONDS = 0.5
END_SECONDS = 1.0
LOST_SECONDS = 2.0
MERGE_SECONDS = 3.0
DUPLICATE_DISTANCE = 3.0
DUPLICATE_VELOCITY = 2.5
PARALLEL_DEGREES = 20.0
LANE_SEPARATION = 2.5
MAX_CALIBRATION_RMS = 1.0
TRAIL_SECONDS = 3.0
# cv-3: a track that phase 03 did not match is only trusted inside its camera's calibrated road region (plus this
# margin); farther out a homography extrapolates and a few pixels are metres.
FAR_MARGIN_M = 2.0
# cv-3: fragments of one vehicle in one camera are chained, as the phase 01 rule chains identity gaps, but in road
# coordinates: a later track that starts where the earlier one was heading, soon after it ended.
CHAIN_MAX_GAP_SECONDS = 1.5
CHAIN_MAX_DISTANCE_M = 2.5
# cv-4: two tracks of one camera with the same label whose boxes are nested (the smaller box mostly inside the
# larger one) in most frames of the last second are the detector reporting one vehicle twice.
NESTED_CONTAINMENT = 0.8
NESTED_MIN_FRAMES = 3
NESTED_FRACTION = 0.6
NESTED_WINDOW_SECONDS = 1.0

# Length and width in metres. Assumed from the simulated SUMO vehicle types; not measured from the footage.
ENVELOPES = {
    "car": (4.4, 2.0),
    "van": (5.0, 2.3),
    "ambulance": (6.0, 2.3),
    "truck": (9.0, 2.5),
    "bus": (12.0, 2.55),
    "motorcycle": (2.2, 0.9),
    "bicycle": (1.8, 0.7),
}
DEFAULT_ENVELOPE = (5.0, 2.3)

NOTE = (
    "A possible conflict is a short constant-velocity estimate from camera positions. It does not mean a "
    "collision will happen and does not predict what drivers will do. The end of a warning does not prove the "
    "junction is safe."
)


def parameters() -> dict:
    return {
        "rule_version": RULE_VERSION,
        "horizon_seconds": HORIZON_SECONDS,
        "horizon_step_seconds": HORIZON_STEP,
        "gap_threshold_m": GAP_THRESHOLD,
        "margin_sigmas": MARGIN_SIGMAS,
        "max_margin_m": MAX_MARGIN,
        "closing_m": CLOSING_METRES,
        "evaluation_step_seconds": EVALUATION_STEP,
        "start_seconds": START_SECONDS,
        "end_seconds": END_SECONDS,
        "lost_seconds": LOST_SECONDS,
        "merge_seconds": MERGE_SECONDS,
        "duplicate_distance_m": DUPLICATE_DISTANCE,
        "duplicate_velocity_mps": DUPLICATE_VELOCITY,
        "parallel_degrees": PARALLEL_DEGREES,
        "lane_separation_m": LANE_SEPARATION,
        "max_calibration_rms_m": MAX_CALIBRATION_RMS,
        "far_margin_m": FAR_MARGIN_M,
        "chain_max_gap_seconds": CHAIN_MAX_GAP_SECONDS,
        "chain_max_distance_m": CHAIN_MAX_DISTANCE_M,
        "nested_containment": NESTED_CONTAINMENT,
        "nested_min_frames": NESTED_MIN_FRAMES,
        "nested_fraction": NESTED_FRACTION,
        "nested_window_seconds": NESTED_WINDOW_SECONDS,
        "envelopes_m": {label: {"length": size[0], "width": size[1]} for label, size in ENVELOPES.items()},
        "default_envelope_m": {"length": DEFAULT_ENVELOPE[0], "width": DEFAULT_ENVELOPE[1]},
        "envelopes_are": "assumed from the simulated vehicle types, not measured",
        "motion": trajectories.PARAMETERS,
        "vertical_separation": "one road level in this layout; no pair is separated by height",
    }


def _r(value, digits=3):
    if value is None:
        return None
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


# --- envelope geometry ------------------------------------------------------------------------------------------


def envelope(label: str) -> tuple[float, float]:
    return ENVELOPES.get(str(label or "").lower(), DEFAULT_ENVELOPE)


def shape(centre, heading, label):
    """("rect", corners) along ``heading`` (radians from +X toward +Z), or ("disc", centre, radius)."""
    length, width = envelope(label)
    if heading is None:
        return ("disc", (centre[0], centre[1]), length / 2.0)
    c, s = math.cos(heading), math.sin(heading)
    hl, hw = length / 2.0, width / 2.0
    corners = []
    for along, across in ((hl, hw), (hl, -hw), (-hl, -hw), (-hl, hw)):
        corners.append((centre[0] + along * c - across * s, centre[1] + along * s + across * c))
    return ("rect", corners)


def _point_segment(p, a, b) -> float:
    ax, az = b[0] - a[0], b[1] - a[1]
    length = ax * ax + az * az
    u = 0.0 if length <= 0 else max(0.0, min(1.0, ((p[0] - a[0]) * ax + (p[1] - a[1]) * az) / length))
    return math.hypot(p[0] - (a[0] + u * ax), p[1] - (a[1] + u * az))


def _inside(p, corners) -> bool:
    sign = 0
    for i in range(4):
        a, b = corners[i], corners[(i + 1) % 4]
        cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
        if abs(cross) < 1e-12:
            continue
        if sign == 0:
            sign = 1 if cross > 0 else -1
        elif (cross > 0) != (sign > 0):
            return False
    return True


def _edges(corners):
    return [(corners[i], corners[(i + 1) % 4]) for i in range(4)]


def _rect_rect(a, b) -> float:
    # Separating axis test for overlap; otherwise the smallest corner-to-edge distance.
    for corners in (a, b):
        for p, q in _edges(corners):
            axis = (-(q[1] - p[1]), q[0] - p[0])
            pa = [axis[0] * x + axis[1] * z for x, z in a]
            pb = [axis[0] * x + axis[1] * z for x, z in b]
            if max(pa) < min(pb) or max(pb) < min(pa):
                break
        else:
            continue
        break
    else:
        return 0.0
    best = math.inf
    for point in a:
        for p, q in _edges(b):
            best = min(best, _point_segment(point, p, q))
    for point in b:
        for p, q in _edges(a):
            best = min(best, _point_segment(point, p, q))
    return best


def _disc_rect(centre, radius, corners) -> float:
    if _inside(centre, corners):
        return 0.0
    return max(0.0, min(_point_segment(centre, p, q) for p, q in _edges(corners)) - radius)


def gap(first, second) -> float:
    """Smallest distance between two envelopes in metres (0 when they overlap)."""
    if first[0] == "rect" and second[0] == "rect":
        return _rect_rect(first[1], second[1])
    if first[0] == "disc" and second[0] == "disc":
        return max(0.0, math.dist(first[1], second[1]) - first[2] - second[2])
    disc, rect = (first, second) if first[0] == "disc" else (second, first)
    return _disc_rect(disc[1], disc[2], rect[1])


# --- vehicles in the scene --------------------------------------------------------------------------------------


class Entity:
    """One vehicle in the scene: a cross-camera group, an uncertain track, or a single-camera track."""

    __slots__ = ("id", "status", "label", "tracks", "sources", "start", "end")

    def __init__(self, entity_id, status, label, tracks, sources):
        self.id = entity_id
        self.status = status
        self.label = label
        self.tracks = tracks  # [(camera dict, TrackRows)]
        self.sources = sources
        self.start = min(track.times[0] for _, track in tracks if track.times) if any(t.times for _, t in tracks) else None
        self.end = max(track.times[-1] for _, track in tracks if track.times) if any(t.times for _, t in tracks) else None


def chain_fragments(tracks: dict, claimed: set) -> dict:
    """Chains of one camera's track fragments: {track_id: tuple of chained track ids in time order}.

    A later track joins an earlier one when it starts at most ``CHAIN_MAX_GAP_SECONDS`` after the earlier one's
    last observation, has the same label, and starts within ``CHAIN_MAX_DISTANCE_M`` (plus 1 m per second of gap)
    of where the earlier one was heading at constant velocity. Two tracks that phase 03 already placed in a match
    or an uncertain case (``claimed``) are never chained to each other."""
    order = sorted((track for track in tracks.values() if track.times), key=lambda track: (track.times[0], str(track.key[1])))
    chains: list[list] = []
    for track in order:
        start = track.rows[0]
        label = start["label"]
        best = None
        for chain in chains:
            last_track = chain[-1]
            last = last_track.rows[-1]
            gap_s = start["common_t"] - last["common_t"]
            if gap_s <= 0 or gap_s > CHAIN_MAX_GAP_SECONDS or last["label"] != label:
                continue
            if track.key[1] in claimed and any(item.key[1] in claimed for item in chain):
                continue
            fit = trajectories.estimate(last_track, last["common_t"])
            vx, vz = fit.get("velocity", (0.0, 0.0)) if fit.get("status") == "ok" and fit.get("moving") else (0.0, 0.0)
            predicted = (last["road"][0] + vx * gap_s, last["road"][1] + vz * gap_s)
            distance = math.hypot(start["road"][0] - predicted[0], start["road"][1] - predicted[1])
            if distance > CHAIN_MAX_DISTANCE_M + gap_s:
                continue
            if best is None or distance < best[1]:
                best = (chain, distance)
        if best is None:
            chains.append([track])
        else:
            best[0].append(track)
    out = {}
    for chain in chains:
        ids = tuple(item.key[1] for item in chain)
        for track_id in ids:
            out[track_id] = ids
    return out


def _containment(a: dict, b: dict) -> float:
    """Share of the smaller image box that lies inside the larger one."""
    iw = max(0.0, min(a["x"] + a["width"], b["x"] + b["width"]) - max(a["x"], b["x"]))
    ih = max(0.0, min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"]))
    smaller = min(a["width"] * a["height"], b["width"] * b["height"])
    return iw * ih / smaller if smaller > 0 else 0.0


def nested_in_camera(first: Entity, second: Entity, t: float) -> str | None:
    """The camera name when, in one camera's frames of the last ``NESTED_WINDOW_SECONDS``, one vehicle's box sits
    inside the other's (same label, the smaller box at least ``NESTED_CONTAINMENT`` inside) in most shared frames:
    a detector reporting the same vehicle twice."""
    if first.label != second.label:
        return None
    for camera_a, track_a in first.tracks:
        for camera_b, track_b in second.tracks:
            if str(camera_a["execution_id"]) != str(camera_b["execution_id"]):
                continue
            rows_b = {row.get("frame_index"): row for row in track_b.rows
                      if t - NESTED_WINDOW_SECONDS - 1e-9 <= row["common_t"] <= t + 1e-9 and row.get("box")}
            shared = nested = 0
            for row in track_a.rows:
                if not (t - NESTED_WINDOW_SECONDS - 1e-9 <= row["common_t"] <= t + 1e-9) or not row.get("box"):
                    continue
                other = rows_b.get(row.get("frame_index"))
                if other is None:
                    continue
                shared += 1
                nested += _containment(row["box"], other["box"]) >= NESTED_CONTAINMENT
            if shared >= NESTED_MIN_FRAMES and nested >= NESTED_FRACTION * shared:
                return camera_a.get("name") or str(camera_a["source_id"])
    return None


def _point_region_distance(point, polygon) -> float:
    """0 inside ``polygon``, else the distance to its nearest edge (metres)."""
    x, z = point
    inside = False
    count = len(polygon)
    for index in range(count):
        x1, z1 = polygon[index]
        x2, z2 = polygon[(index + 1) % count]
        if (z1 > z) != (z2 > z) and x < (x2 - x1) * (z - z1) / ((z2 - z1) or 1e-12) + x1:
            inside = not inside
    if inside:
        return 0.0
    best = math.inf
    for index in range(count):
        x1, z1 = polygon[index]
        x2, z2 = polygon[(index + 1) % count]
        dx, dz = x2 - x1, z2 - z1
        length = dx * dx + dz * dz
        u = 0.0 if length == 0 else max(0.0, min(1.0, ((x - x1) * dx + (z - z1) * dz) / length))
        best = min(best, math.hypot(x - (x1 + u * dx), z - (z1 + u * dz)))
    return best


def build_entities(cameras: list[dict], groups: list[dict], uncertain: list[dict]) -> list[Entity]:
    """``cameras``: [{source_id, name, execution_id, offset_seconds, residual_error_seconds, rms_check_m,
    observations}] with phase 03 mapped observations (``common_t``, ``road``, ``cov``, ``label``,
    ``track_id``, ``pts``). Fragments of one vehicle in one camera are chained first (``chain_fragments``)."""
    claimed_by_execution: dict = {}
    for group in groups:
        for member in group["members"]:
            claimed_by_execution.setdefault(str(member["execution_id"]), set()).add(member["track_id"])
    for case in uncertain:
        for member in case["tracks"]:
            claimed_by_execution.setdefault(str(member["execution_id"]), set()).add(member["track_id"])
    by_execution = {}
    chains_by_execution = {}
    for camera in cameras:
        execution_id = str(camera["execution_id"])
        rows: dict = {}
        for row in camera["observations"]:
            rows.setdefault(row["track_id"], []).append(row)
        fragments = {track_id: trajectories.TrackRows((execution_id, track_id), items) for track_id, items in rows.items()}
        claimed = claimed_by_execution.get(execution_id, set())
        chains = chain_fragments(fragments, claimed)
        merged = {}
        for track_id, ids in chains.items():
            if len(ids) == 1:
                merged[track_id] = fragments[track_id]
                continue
            root = next((item for item in ids if item in claimed), ids[0])
            if root not in merged:
                combined = trajectories.TrackRows((execution_id, root), [row for item in ids for row in rows[item]])
                for item in ids:
                    merged[item] = combined
        by_execution[execution_id] = (camera, merged)
        chains_by_execution[execution_id] = chains
    used = set()
    entities = []

    def ref(camera, track_id):
        return {
            "source_id": str(camera["source_id"]),
            "camera_name": camera.get("name"),
            "execution_id": str(camera["execution_id"]),
            "track_id": track_id,
        }

    def refs(camera, track_id):
        ids = chains_by_execution.get(str(camera["execution_id"]), {}).get(track_id, (track_id,))
        return [ref(camera, item) for item in ids]

    def mark_used(execution_id, track_id):
        for item in chains_by_execution.get(execution_id, {}).get(track_id, (track_id,)):
            used.add((execution_id, item))

    def label_of(tracks):
        counts: dict = {}
        for _, track in tracks:
            for row in track.rows:
                counts[row["label"]] = counts.get(row["label"], 0) + 1
        return max(sorted(counts), key=lambda key: counts[key]) if counts else "vehicle"

    for group in groups:
        tracks = []
        sources = []
        for member in group["members"]:
            camera, rows = by_execution.get(str(member["execution_id"]), (None, {}))
            mark_used(str(member["execution_id"]), member["track_id"])
            if camera and member["track_id"] in rows and all(rows[member["track_id"]] is not item for _, item in tracks):
                tracks.append((camera, rows[member["track_id"]]))
                sources.extend(refs(camera, member["track_id"]))
        if tracks:
            entities.append(Entity(group["group_id"], "matched", group.get("label") or label_of(tracks), tracks, sources))
    for case in uncertain:
        for member in case["tracks"]:
            key = (str(member["execution_id"]), member["track_id"])
            if key in used:
                continue
            mark_used(*key)
            camera, rows = by_execution.get(key[0], (None, {}))
            if camera and member["track_id"] in rows:
                tracks = [(camera, rows[member["track_id"]])]
                entities.append(
                    Entity(f"cam:{camera['source_id']}:track:{member['track_id']}", "uncertain", label_of(tracks),
                           tracks, refs(camera, member["track_id"]))
                )
    for execution_id, (camera, rows) in by_execution.items():
        for track_id in sorted(rows, key=str):
            if (execution_id, track_id) in used:
                continue
            mark_used(execution_id, track_id)
            root = rows[track_id].key[1]
            tracks = [(camera, rows[track_id])]
            entities.append(
                Entity(f"cam:{camera['source_id']}:track:{root}", "single_camera", label_of(tracks), tracks,
                       refs(camera, track_id))
            )
    return entities


def vehicle_estimate(entity: Entity, t: float) -> dict:
    """The fused motion estimate of one vehicle at ``t``, with clock uncertainty added and calibration checked."""
    parts = []
    poor = []
    far = []
    for camera, track in entity.tracks:
        item = trajectories.estimate(track, t)
        region = camera.get("valid_region_road")
        if (item["status"] == "ok" and entity.status != "matched" and isinstance(region, list) and len(region) >= 3
                and _point_region_distance(item["position"], region) > FAR_MARGIN_M):
            far.append(camera.get("name") or str(camera["source_id"]))
            continue
        if item["status"] == "ok":
            rms = camera.get("rms_check_m")
            if camera.get("calibration_status", "valid") != "valid" or rms is None or rms > MAX_CALIBRATION_RMS:
                poor.append(camera.get("name") or str(camera["source_id"]))
                continue
            residual = float(camera.get("residual_error_seconds") or 0.0)
            if residual > 0:
                item = dict(item)
                item["sigma_position_m"] = _r(math.hypot(item["sigma_position_m"], residual * item["speed_mps"]))
                item["clock_error_s"] = residual
        parts.append(item)
    if poor and not any(item["status"] == "ok" for item in parts):
        return {"status": "insufficient", "code": "poor_calibration", "reason": f"poor calibration ({', '.join(poor)})"}
    if far and not any(item["status"] == "ok" for item in parts):
        return {"status": "insufficient", "code": "beyond_calibrated_range",
                "reason": f"an unmatched track beyond the calibrated range of {', '.join(far)}"}
    result = trajectories.fuse(parts) if parts else {"status": "insufficient", "code": "not_observed", "reason": "not observed"}
    if result["status"] == "ok":
        result = dict(result, label=entity.label)
    return result


# --- one pair at one time ---------------------------------------------------------------------------------------


def _angle_between(a, b) -> float:
    diff = abs((a - b + math.pi) % (2 * math.pi) - math.pi)
    return math.degrees(diff)


def closest_approach(first: dict, second: dict, first_label: str, second_label: str) -> dict:
    steps = int(round(HORIZON_SECONDS / HORIZON_STEP))
    best = None
    gaps = []
    for index in range(steps + 1):
        tau = index * HORIZON_STEP
        pa, sa = trajectories.predict(first, tau)
        pb, sb = trajectories.predict(second, tau)
        value = gap(shape(pa, first["heading"], first_label), shape(pb, second["heading"], second_label))
        gaps.append(value)
        if best is None or value < best["gap_m"] - 1e-9:
            best = {"tau_s": tau, "gap_m": value, "sigma_m": math.hypot(sa, sb), "first": pa, "second": pb}
    best["current_gap_m"] = gaps[0]
    return best


def evaluate_pair(first: Entity, second: Entity, a: dict, b: dict, t: float | None = None) -> dict:
    """The decision for one pair: status conflict / clear / unknown / excluded, with its reason and numbers."""
    if a["status"] != "ok" or b["status"] != "ok":
        missing = first if a["status"] != "ok" else second
        bad = a if a["status"] != "ok" else b
        return {
            "status": "unknown",
            "code": bad.get("code", "not_observed"),
            "reason": f"{missing.label}: {bad.get('reason', 'no estimate')}",
        }
    if first.status == "uncertain" or second.status == "uncertain":
        return {"status": "unknown", "code": "uncertain_match", "reason": "a camera match is uncertain"}
    distance = math.dist(a["position"], b["position"])
    dv = math.dist(a["measured_velocity"], b["measured_velocity"])
    nested = None if t is None else nested_in_camera(first, second, t)
    if nested is not None:
        return {
            "status": "excluded",
            "code": "possible_duplicate",
            "reason": f"may be the same vehicle seen twice: one box sits inside the other in {nested}",
            "distance_m": _r(distance),
            "camera": nested,
        }
    if distance <= DUPLICATE_DISTANCE and dv <= DUPLICATE_VELOCITY:
        return {
            "status": "excluded",
            "code": "possible_duplicate",
            "reason": "may be the same vehicle seen twice",
            "distance_m": _r(distance),
            "velocity_difference_mps": _r(dv),
        }
    if not a["moving"] and not b["moving"]:
        return {"status": "clear", "code": "not_moving", "reason": "neither vehicle is moving"}
    if a["moving"] and b["moving"]:
        angle = _angle_between(a["heading"], b["heading"])
        if angle <= PARALLEL_DEGREES or angle >= 180.0 - PARALLEL_DEGREES:
            dx = b["position"][0] - a["position"][0]
            dz = b["position"][1] - a["position"][1]
            lateral = abs(-math.sin(a["heading"]) * dx + math.cos(a["heading"]) * dz)
            if lateral >= LANE_SEPARATION:
                return {"status": "clear", "code": "separate_lanes", "reason": "parallel paths in separate lanes", "lateral_m": _r(lateral)}
    approach = closest_approach(a, b, first.label, second.label)
    margin = MARGIN_SIGMAS * approach["sigma_m"]
    closing = approach["current_gap_m"] - approach["gap_m"] >= CLOSING_METRES
    within = approach["gap_m"] <= GAP_THRESHOLD + margin
    details = {
        "predicted_gap_m": _r(approach["gap_m"]),
        "current_gap_m": _r(approach["current_gap_m"]),
        "time_to_closest_s": _r(approach["tau_s"], 2),
        "uncertainty_m": _r(approach["sigma_m"]),
        "margin_m": _r(margin),
        "closest_points": [
            [_r(approach["first"][0]), _r(approach["first"][1])],
            [_r(approach["second"][0]), _r(approach["second"][1])],
        ],
    }
    if not closing:
        return {"status": "clear", "code": "not_closing", "reason": "the gap is not closing", **details}
    if not within:
        return {"status": "clear", "code": "gap_above_threshold", "reason": "the predicted gap stays above the threshold", **details}
    if margin > MAX_MARGIN:
        return {"status": "unknown", "code": "too_uncertain", "reason": "positions are too uncertain to decide", **details}
    return {"status": "conflict", "code": "conflict", "reason": "the predicted envelopes come within the threshold", **details}


def evaluate(entities: list[Entity], t: float) -> dict:
    """Every vehicle's estimate and every pair's decision at ``t``. Only entities observed within the last
    second take part."""
    present = [entity for entity in entities if entity.start is not None and entity.start <= t + 1e-9 and t - entity.end <= 1.0]
    estimates = {entity.id: vehicle_estimate(entity, t) for entity in present}
    pairs = []
    for i, first in enumerate(present):
        for second in present[i + 1 :]:
            result = evaluate_pair(first, second, estimates[first.id], estimates[second.id], t)
            pairs.append({"pair": pair_key(first.id, second.id), "a": first.id, "b": second.id, **result})
    return {"t": t, "estimates": estimates, "pairs": pairs, "present": present}


def pair_key(a: str, b: str) -> str:
    return " × ".join(sorted((a, b)))


# --- warnings over a recording ----------------------------------------------------------------------------------


def _steps(start: float, end: float):
    count = int(math.floor((end - start) / EVALUATION_STEP + 1e-9))
    for index in range(count + 1):
        yield round(start + index * EVALUATION_STEP, 6)


def _estimate_record(entity: Entity, estimate: dict, t: float) -> dict:
    record = {
        "vehicle_id": entity.id,
        "match_status": entity.status,
        "label": entity.label,
        "envelope_m": dict(zip(("length", "width"), envelope(entity.label))),
        "sources": entity.sources,
    }
    if estimate["status"] != "ok":
        return {**record, "status": "insufficient", "reason": estimate.get("reason")}
    path = []
    for index in range(int(round(HORIZON_SECONDS / 0.5)) + 1):
        point, sigma = trajectories.predict(estimate, index * 0.5)
        path.append({"dt_s": index * 0.5, "road": [_r(point[0]), _r(point[1])], "sigma_m": _r(sigma)})
    trail = []
    for camera, track in entity.tracks:
        for row in track.window(t, TRAIL_SECONDS):
            trail.append({"common_t": row["common_t"], "road": row["road"], "source_id": str(camera["source_id"])})
    trail.sort(key=lambda item: item["common_t"])
    return {
        **record,
        "status": "ok",
        "position": estimate["position"],
        "velocity": estimate["velocity"],
        "speed_mps": estimate["speed_mps"],
        "moving": estimate["moving"],
        "heading": estimate["heading"],
        "sigma_position_m": estimate["sigma_position_m"],
        "sigma_velocity_mps": estimate["sigma_velocity_mps"],
        "input_interval": estimate["interval"],
        "observations": estimate["observations"],
        "cameras": estimate.get("cameras", 1),
        "estimated_path": path,
        "observed_trail": trail,
    }


def explain(pair: dict, first: dict, second: dict) -> str:
    """One plain-text sentence set for an operator. Measurements and estimates are named as such."""
    if pair["status"] != "conflict":
        return f"No warning: {pair['reason']}."
    def who(item):
        motion = f"moving at about {item['speed_mps']:.1f} m/s" if item.get("moving") else "stopped"
        return f"the {item['label']} ({motion})"
    return (
        f"Estimate: if {who(first)} and {who(second)} keep their current speed and direction, their assumed "
        f"outlines come within {pair['predicted_gap_m']:.1f} m of each other in about {pair['time_to_closest_s']:.1f} s. "
        f"The warning threshold is {GAP_THRESHOLD:.1f} m plus {pair['margin_m']:.1f} m for position uncertainty. "
        f"Speeds come from the last second of camera positions."
    )


def analyse(entities: list[Entity], start: float, end: float) -> dict:
    """Evaluate every pair over [start, end] and build warnings with evidence duration and hysteresis."""
    by_id = {entity.id: entity for entity in entities}
    state: dict = {}
    warnings = []
    counts = {"conflict": 0, "clear": 0, "unknown": 0, "excluded": 0}
    unknown_reasons: dict = {}
    excluded_reasons: dict = {}
    timeline: dict = {}

    def note_interval(key, status, t):
        rows = timeline.setdefault(key, [])
        if rows and rows[-1]["status"] == status and t - rows[-1]["to"] <= EVALUATION_STEP * 1.5:
            rows[-1]["to"] = t
        else:
            rows.append({"status": status, "from": t, "to": t})

    def close(item, t, *, observed: bool, reason: str):
        warning = item["warning"]
        warning["end_t"] = _r(t, 3)
        warning["clearance"] = {
            "observed_clear_from_t": _r(item["clear_since"], 3) if observed else None,
            "clear_seconds_required": END_SECONDS,
            "observed_until_t": _r(item["last_seen"], 3),
            "reason": reason,
        }
        item["warning"] = None
        item["closed"] = warning

    for t in _steps(start, end):
        result = evaluate(entities, t)
        estimates = result["estimates"]
        seen = set()
        for pair in result["pairs"]:
            key = pair["pair"]
            seen.add(key)
            status = pair["status"]
            counts[status] += 1
            if status == "unknown":
                unknown_reasons[pair["code"]] = unknown_reasons.get(pair["code"], 0) + 1
            if status == "excluded":
                excluded_reasons[pair["code"]] = excluded_reasons.get(pair["code"], 0) + 1
            note_interval(key, status, t)
            item = state.setdefault(
                key,
                {"run": 0.0, "run_from": None, "clear_run": 0.0, "clear_since": None, "lost": 0.0, "warning": None,
                 "closed": None, "last_seen": None, "pending": None},
            )
            first, second = by_id[pair["a"]], by_id[pair["b"]]
            if status in ("conflict", "clear"):
                item["last_seen"] = t
            warning = item["warning"]
            if warning is None:
                if status == "conflict":
                    if item["run"] == 0.0:
                        item["run_from"] = t
                        item["pending"] = (pair, _estimate_record(first, estimates[first.id], t),
                                           _estimate_record(second, estimates[second.id], t))
                    item["run"] += EVALUATION_STEP
                    if item["run"] >= START_SECONDS - 1e-9:
                        evidence_pair, rec_a, rec_b = item["pending"]
                        decision = (pair, _estimate_record(first, estimates[first.id], t),
                                    _estimate_record(second, estimates[second.id], t))
                        previous = item["closed"]
                        if previous is not None and item["run_from"] - previous["end_t"] <= MERGE_SECONDS:
                            warning = previous
                            warning["episodes"].append({"first_conflict_t": _r(item["run_from"], 3), "warning_t": _r(t, 3)})
                            warnings.remove(previous)
                        else:
                            warning = {
                                "pair": key,
                                "vehicle_ids": [first.id, second.id],
                                "labels": [first.label, second.label],
                                "sources": [first.sources, second.sources],
                                "first_conflict_t": _r(item["run_from"], 3),
                                "warning_t": _r(t, 3),
                                "episodes": [{"first_conflict_t": _r(item["run_from"], 3), "warning_t": _r(t, 3)}],
                                "first_evidence": {"t": _r(item["run_from"], 3), "pair": evidence_pair, "vehicles": [rec_a, rec_b]},
                                "decision_evidence": {"t": _r(t, 3), "pair": decision[0], "vehicles": [decision[1], decision[2]],
                                                      "explanation": explain(decision[0], decision[1], decision[2])},
                                "closest": None,
                                "evaluations": 0,
                            }
                        warnings.append(warning)
                        item["warning"] = warning
                        item["closed"] = None
                        item["clear_run"] = 0.0
                        item["lost"] = 0.0
                        item["run"] = 0.0
                elif status in ("clear", "excluded"):
                    item["run"] = 0.0
            if warning is not None:
                warning["evaluations"] += 1
                if status == "conflict":
                    item["clear_run"] = 0.0
                    item["lost"] = 0.0
                    warning["last_conflict_t"] = _r(t, 3)
                    if warning["closest"] is None or pair["predicted_gap_m"] < warning["closest"]["predicted_gap_m"]:
                        warning["closest"] = {
                            "t": _r(t, 3),
                            "predicted_gap_m": pair["predicted_gap_m"],
                            "time_to_closest_s": pair["time_to_closest_s"],
                            "predicted_at_t": _r(t + pair["time_to_closest_s"], 3),
                            "closest_points": pair["closest_points"],
                        }
                elif status == "clear":
                    if item["clear_run"] == 0.0:
                        item["clear_since"] = t
                    item["clear_run"] += EVALUATION_STEP
                    item["lost"] = 0.0
                    if item["clear_run"] >= END_SECONDS - 1e-9:
                        close(item, t, observed=True, reason=pair["reason"])
                else:
                    item["lost"] += EVALUATION_STEP
                    if item["lost"] >= LOST_SECONDS - 1e-9:
                        close(item, t, observed=False, reason=pair["reason"])
        for key, item in state.items():
            if key in seen:
                continue
            item["run"] = 0.0
            if item["warning"] is not None:
                item["lost"] += EVALUATION_STEP
                if item["lost"] >= LOST_SECONDS - 1e-9:
                    close(item, t, observed=False, reason="a vehicle is no longer observed")
    for item in state.values():
        if item["warning"] is not None:
            close(item, end, observed=False, reason="the recording ended during the warning")
    warnings.sort(key=lambda warning: (warning["warning_t"], warning["pair"]))
    for number, warning in enumerate(warnings, start=1):
        warning["warning_id"] = f"w{number}"
    return {
        "warnings": warnings,
        "timeline": {key: [{"status": row["status"], "from": _r(row["from"], 3), "to": _r(row["to"], 3)} for row in rows]
                     for key, rows in sorted(timeline.items())},
        "stats": {
            "evaluation_step_seconds": EVALUATION_STEP,
            "pair_evaluations": counts,
            "unknown_reasons": dict(sorted(unknown_reasons.items(), key=lambda kv: -kv[1])),
            "excluded_reasons": dict(sorted(excluded_reasons.items(), key=lambda kv: -kv[1])),
            "warnings": len(warnings),
            "vehicles": len(entities),
        },
    }
