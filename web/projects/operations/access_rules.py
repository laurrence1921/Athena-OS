"""Blocked-access rule over tracked vehicle detections (Junction Zero phase 01).

Input: the T21 per-frame detections of one recorded execution, the T22 tracks
built from them, the pinned protected-zone geometry (four normalized corners in
image coordinates), and the pinned ``vehicle_access`` recipe configuration.
Output: blocked-access *candidates* for operator review. This module decides
nothing about incidents; it only states what the analysed frames support.

Contracts:

* **In zone.** A detection is in a zone when its ground anchor (bottom centre
  of the box) lies inside the zone polygon, or when its bottom-third footprint
  overlaps the zone by at least ``min_zone_overlap``. Image coordinates only:
  no road mapping, no metres, no speed.
* **Stopped is measured, never assumed.** A vehicle is stopped at an
  observation when every anchor of the same vehicle within the preceding
  ``stop_window_seconds`` stays within ``max_motion_ratio`` box heights of the
  window's first anchor, and the window really spans at least
  ``stop_window_seconds`` of analysed frames. A single occupied frame never
  establishes a stop.
* **Chains bridge identity gaps honestly.** The tracker ends a track at an
  observation gap. When a later track starts in the same zone at the same
  place (within the motion threshold), the two are chained, and the gap is
  recorded. A stop that spans a gap longer than ``max_gap_seconds`` is
  reported with ``evidence_status = "insufficient"``: the frames cannot show
  the vehicle stayed. The same applies to sampled analysis.
* **Candidate.** A chain becomes a candidate once it has been stopped in the
  zone for ``obstruction_seconds``. Shorter stops (passing traffic, brief
  permitted stops) never become candidates. The rule cannot tell an
  authorized vehicle from any other: that decision stays with the operator.
* **Clearance is observed, never inferred.** ``observed_clear_from_pts`` is set
  only when analysed frames show the zone with no vehicle for
  ``clearance_seconds`` without an inter-frame gap above ``max_gap_seconds``.
  Lost frames, a lost track, or the end of the recording never set it.

The rule is deterministic: the same inputs always yield the same candidates
and identities.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field

from .parking import _footprint_overlap_fraction, _ground_anchor, _point_in_polygon

RECIPE_KEY = "vehicle_access"
VEHICLE_LABELS = ("car", "van", "truck", "bus", "motorcycle", "ambulance", "vehicle")
MAX_EVIDENCE_FRAMES = 20

#: The recipe fields, their defaults, and their closed bounds. Validation and
#: defaults live together so the API and the worker can never disagree.
CONFIG_FIELDS = {
    "obstruction_seconds": (10.0, 1.0, 3600.0),
    "stop_window_seconds": (2.0, 0.2, 60.0),
    "max_motion_ratio": (0.25, 0.0, 5.0),
    "max_gap_seconds": (1.5, 0.05, 60.0),
    "clearance_seconds": (3.0, 0.5, 600.0),
    "min_zone_overlap": (0.3, 0.0, 1.0),
    "min_score": (0.5, 0.0, 1.0),
}
DEFAULT_CONFIGURATION = {key: spec[0] for key, spec in CONFIG_FIELDS.items()}
#: A chain may bridge an identity gap only up to this many seconds; beyond it a
#: vehicle reappearing at the same place is a separate observation.
MAX_CHAIN_GAP_SECONDS = 60.0


class AccessRuleError(ValueError):
    """Invalid zone geometry, configuration, or detection stream."""


def validate_configuration(value) -> dict:
    """The exact recipe configuration, or a plain-language ValueError."""
    if not isinstance(value, dict) or value.keys() != CONFIG_FIELDS.keys():
        raise ValueError(
            "Provide the obstruction duration, stop window, motion limit, maximum gap, clearance duration, "
            "zone overlap, and minimum detection score."
        )
    result = {}
    for key, (_default, low, high) in CONFIG_FIELDS.items():
        item = value[key]
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            raise ValueError(f"The recipe {key.replace('_', ' ')} must be a number.")
        if not low <= item <= high:
            raise ValueError(f"The recipe {key.replace('_', ' ')} must be from {low:g} to {high:g}.")
        result[key] = float(item)
    if result["stop_window_seconds"] > result["obstruction_seconds"]:
        raise ValueError("The stop window cannot be longer than the obstruction duration.")
    return result


def validate_zones(value) -> list[dict]:
    """Protected access zones: unique ids, names, and four finite normalized corners."""
    if not isinstance(value, list) or not 1 <= len(value) <= 20:
        raise ValueError("Provide from 1 to 20 protected access zones.")
    zones, seen = [], set()
    for item in value:
        if not isinstance(item, dict) or item.keys() != {"id", "name", "corners"}:
            raise ValueError("Each protected zone needs an id, a name, and four corners.")
        zone_id, name, corners = item["id"], item["name"], item["corners"]
        if not isinstance(zone_id, str) or not zone_id.strip() or len(zone_id) > 64:
            raise ValueError("Each protected zone needs an id of up to 64 characters.")
        if zone_id in seen:
            raise ValueError("Each protected zone needs its own id; two zones share one.")
        seen.add(zone_id)
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
            raise ValueError("Name each protected zone using up to 80 characters.")
        if not isinstance(corners, list) or len(corners) != 4:
            raise ValueError("Each protected zone needs exactly four corners.")
        points = []
        for point in corners:
            if (
                not isinstance(point, list)
                or len(point) != 2
                or any(
                    isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(c) or not 0 <= c <= 1
                    for c in point
                )
            ):
                raise ValueError("Zone corners must be finite numbers between 0 and 1.")
            points.append([float(point[0]), float(point[1])])
        if _area(points) < 1e-5:
            raise ValueError("A protected zone is too small or its corners are in a line.")
        zones.append({"id": zone_id, "name": name.strip(), "corners": points})
    return zones


def _area(points) -> float:
    return 0.5 * abs(
        sum(points[i][0] * points[(i + 1) % 4][1] - points[(i + 1) % 4][0] * points[i][1] for i in range(4))
    )


def _get(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _box_dict(box) -> dict:
    if isinstance(box, dict):
        return box
    x, y, w, h = box
    return {"x": x, "y": y, "width": w, "height": h}


def in_zone(box, zone: dict, min_overlap: float) -> bool:
    box = _box_dict(box)
    polygon = [tuple(point) for point in zone["corners"]]
    if _point_in_polygon(_ground_anchor(box), polygon):
        return True
    return min_overlap > 0 and _footprint_overlap_fraction(polygon, box) >= min_overlap


@dataclass
class _Obs:
    pts: float
    frame_index: int
    box: dict
    score: float
    label: str
    track_id: int

    @property
    def anchor(self):
        return _ground_anchor(self.box)


@dataclass
class _Chain:
    track_ids: list[int] = field(default_factory=list)
    observations: list[_Obs] = field(default_factory=list)


def _round(value) -> float:
    return round(float(value), 6)


def _moved(first: _Obs, other: _Obs, ratio: float) -> bool:
    height = max(1e-6, (first.box["height"] + other.box["height"]) / 2)
    (ax, ay), (bx, by) = first.anchor, other.anchor
    return math.hypot(ax - bx, ay - by) / height > ratio


def _zone_chains(tracks, zone, config) -> list[_Chain]:
    """In-zone observation runs per track, chained across identity gaps at the same place."""
    runs: list[_Chain] = []
    for track in tracks:
        current = None
        for obs in _get(track, "observations", ()):
            score = float(_get(obs, "score"))
            box = _box_dict(_get(obs, "box"))
            label = str(_get(obs, "label"))
            if label not in VEHICLE_LABELS or score < config["min_score"] or not in_zone(
                box, zone, config["min_zone_overlap"]
            ):
                current = None
                continue
            if current is None:
                current = _Chain(track_ids=[int(_get(track, "track_id"))])
                runs.append(current)
            current.observations.append(
                _Obs(
                    pts=float(_get(obs, "pts")),
                    frame_index=int(_get(obs, "frame_index")),
                    box=box,
                    score=score,
                    label=label,
                    track_id=int(_get(track, "track_id")),
                )
            )
    runs.sort(key=lambda chain: (chain.observations[0].pts, chain.track_ids[0]))
    chains: list[_Chain] = []
    for run in runs:
        start = run.observations[0]
        best = None
        for chain in chains:
            last = chain.observations[-1]
            gap = start.pts - last.pts
            if gap <= 0 or gap > MAX_CHAIN_GAP_SECONDS:
                continue
            if _moved(last, start, config["max_motion_ratio"]):
                continue
            if best is None or last.pts > best.observations[-1].pts:
                best = chain
        if best is None:
            chains.append(run)
        else:
            best.track_ids.extend(t for t in run.track_ids if t not in best.track_ids)
            best.observations.extend(run.observations)
    return chains


def _stopped_runs(chain: _Chain, config) -> list[list[_Obs]]:
    """Maximal runs of observations where the vehicle is measured as stopped."""
    obs = chain.observations
    window = config["stop_window_seconds"]
    ratio = config["max_motion_ratio"]
    runs: list[list[_Obs]] = []
    current: list[_Obs] = []
    anchor_obs = None
    for i, item in enumerate(obs):
        # The stop window reaches back to the latest observation at least `window` seconds
        # earlier. Across an observation gap that may be a single step; the evidence check
        # in evaluate() reports such a gap as insufficient.
        start = i - 1
        while start >= 0 and item.pts - obs[start].pts < window - 1e-9:
            start -= 1
        still = start >= 0 and not any(_moved(obs[start], other, ratio) for other in obs[start : i + 1])
        if still:
            if not current:
                anchor_obs = obs[start]
                current = [o for o in obs[start : i + 1]]
            else:
                if _moved(anchor_obs, item, ratio):
                    runs.append(current)
                    anchor_obs = obs[start]
                    current = [o for o in obs[start : i + 1]]
                else:
                    current.append(item)
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return runs


def _analysed_frames(frames) -> list[dict]:
    result = []
    for frame in frames:
        result.append(
            {
                "frame_index": int(_get(frame, "frame_index")),
                "pts": float(_get(frame, "pts")),
                "detections": [dict(d) for d in _get(frame, "detections", ())],
            }
        )
    result.sort(key=lambda f: (f["pts"], f["frame_index"]))
    return result


def _zone_occupied(frame: dict, zone: dict, config) -> bool:
    return any(
        d.get("label") in VEHICLE_LABELS
        and float(d.get("score") or 0) >= config["min_score"]
        and in_zone(d, zone, config["min_zone_overlap"])
        for d in frame["detections"]
    )


def _clearance(frames: list[dict], zone: dict, after_pts: float, config) -> dict:
    """The first analysed time the zone was observed empty for the required seconds, or why not."""
    need, max_gap = config["clearance_seconds"], config["max_gap_seconds"]
    later = [f for f in frames if f["pts"] > after_pts + 1e-9]
    observed_until = frames[-1]["pts"] if frames else None
    if not later:
        return {
            "observed_clear_from_pts": None,
            "clear_seconds_required": need,
            "zone_observed_until_pts": observed_until,
            "reason": "The recording ended before the zone could be observed clear.",
        }
    clear_start = None
    previous = None
    reason = "A vehicle remained in the zone until the end of the analysed frames."
    for frame in later:
        if previous is not None and frame["pts"] - previous["pts"] > max_gap + 1e-9:
            clear_start = None
            reason = "Frames are missing after the stop, so clearance was not observed."
        if _zone_occupied(frame, zone, config):
            clear_start = None
        elif clear_start is None:
            clear_start = frame["pts"]
        if clear_start is not None and frame["pts"] - clear_start >= need - 1e-9:
            return {
                "observed_clear_from_pts": _round(clear_start),
                "clear_seconds_required": need,
                "zone_observed_until_pts": observed_until,
                "reason": f"Analysed frames show the zone empty for {need:g} seconds.",
            }
        previous = frame
    if clear_start is not None:
        reason = f"The zone was empty at the end, but for less than {need:g} seconds of analysed frames."
    return {
        "observed_clear_from_pts": None,
        "clear_seconds_required": need,
        "zone_observed_until_pts": observed_until,
        "reason": reason,
    }


def _evidence_frames(run: list[_Obs], candidate_pts: float) -> list[dict]:
    if len(run) <= MAX_EVIDENCE_FRAMES:
        chosen = run
    else:
        step = (len(run) - 1) / (MAX_EVIDENCE_FRAMES - 1)
        chosen = [run[round(i * step)] for i in range(MAX_EVIDENCE_FRAMES)]
        at_rule = min(run, key=lambda o: abs(o.pts - candidate_pts))
        if at_rule not in chosen:
            chosen[MAX_EVIDENCE_FRAMES // 2] = at_rule
        chosen = sorted({id(o): o for o in chosen}.values(), key=lambda o: o.pts)
    return [
        {
            "frame_index": o.frame_index,
            "pts": _round(o.pts),
            "box": {
                "x": _round(o.box["x"]),
                "y": _round(o.box["y"]),
                "width": _round(o.box["width"]),
                "height": _round(o.box["height"]),
                "score": _round(o.score),
            },
        }
        for o in chosen
    ]


def identity(execution_id: str, zone_id: str, stopped_since_pts: float) -> str:
    """Stable across retries and worker recovery: tracker ids are bookkeeping and may change
    when a recovery starts a new tracking session, so they are not part of the identity."""
    payload = json.dumps(
        {
            "execution_id": str(execution_id),
            "zone_id": zone_id,
            "stopped_since_pts": round(float(stopped_since_pts), 3),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def evaluate(
    *,
    frames,
    tracks,
    zones: list[dict],
    configuration: dict,
    execution_id: str,
    sampled_analysis: bool,
    refs: dict,
) -> list[dict]:
    """Blocked-access candidates for one execution, in source-time order."""
    config = validate_configuration(configuration)
    zones = validate_zones(zones)
    analysed = _analysed_frames(frames)
    for earlier, later in zip(analysed, analysed[1:]):
        if later["pts"] < earlier["pts"]:
            raise AccessRuleError("Analysed frames must be in source-time order.")
    frame_gaps = [b["pts"] - a["pts"] for a, b in zip(analysed, analysed[1:])]
    candidates = []
    for zone in zones:
        for chain in _zone_chains(tracks, zone, config):
            for run in _stopped_runs(chain, config):
                stopped_since = run[0].pts
                reached = [o for o in run if o.pts - stopped_since >= config["obstruction_seconds"] - 1e-9]
                if not reached:
                    continue
                candidate_pts = reached[0].pts
                last = run[-1]
                obs_gaps = [b.pts - a.pts for a, b in zip(run, run[1:])]
                max_gap = max(obs_gaps, default=0.0)
                reasons = []
                if sampled_analysis:
                    reasons.append(
                        "Only sampled frames were analysed, so they cannot show the vehicle stayed between them."
                    )
                if max_gap > config["max_gap_seconds"] + 1e-9:
                    reasons.append(
                        f"The vehicle was not observed for {max_gap:.1f} seconds during the stop, more than the "
                        f"{config['max_gap_seconds']:g}-second limit."
                    )
                window_gaps = [
                    g
                    for g, a in zip(frame_gaps, analysed)
                    if stopped_since - 1e-9 <= a["pts"] < last.pts
                ]
                if window_gaps and max(window_gaps) > config["max_gap_seconds"] + 1e-9 and not any(
                    "not observed" in r for r in reasons
                ):
                    reasons.append("Frames are missing from the recording during the stop.")
                track_ids = list(dict.fromkeys(o.track_id for o in run))
                first_seen = chain.observations[0].pts
                candidates.append(
                    {
                        "identity_sha256": identity(execution_id, zone["id"], stopped_since),
                        "kind": "blocked_access",
                        "evidence_status": "insufficient" if reasons else "sufficient",
                        "insufficient_reasons": reasons,
                        "zone": {"id": zone["id"], "name": zone["name"], "corners": zone["corners"]},
                        "track_id": "+".join(f"t{t}" for t in track_ids),
                        "label": max(
                            sorted({o.label for o in run}), key=lambda lab: sum(1 for o in run if o.label == lab)
                        ),
                        "first_seen_pts": _round(min(first_seen, stopped_since)),
                        "stopped_since_pts": _round(stopped_since),
                        "candidate_pts": _round(candidate_pts),
                        "last_observed_in_zone_pts": _round(last.pts),
                        "stop_duration_seconds": _round(last.pts - stopped_since),
                        "motion": {
                            "max_displacement": _round(
                                max(
                                    math.hypot(o.anchor[0] - run[0].anchor[0], o.anchor[1] - run[0].anchor[1])
                                    / max(1e-6, (o.box["height"] + run[0].box["height"]) / 2)
                                    for o in run
                                )
                            ),
                            "threshold": config["max_motion_ratio"],
                            "window_seconds": config["stop_window_seconds"],
                        },
                        "observation": {
                            "frames_in_episode": len(run),
                            "max_gap_seconds": _round(max_gap),
                            "visible_frames": len(run),
                        },
                        "clearance": _clearance(analysed, zone, last.pts, config),
                        "evidence_frames": _evidence_frames(run, candidate_pts),
                        "refs": dict(refs, origin="detector"),
                    }
                )
    candidates.sort(key=lambda c: (c["candidate_pts"], c["zone"]["id"], c["track_id"]))
    return candidates
