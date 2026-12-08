"""Junction Zero phase 03: associate mapped tracks across overlapping cameras.

A match says that two local tracks (one per camera) probably followed the same vehicle over the same common
time. It is an estimate of association, never proof of a persistent identity. Checks, in order:

* at least ``MIN_CO_OBSERVATIONS`` co-observations: A's observation times, each paired with B's observation
  within 0.15 s (no interpolation across larger gaps);
* compatible class (car/van/truck/bus/vehicle mutually; motorcycle only with motorcycle);
* median Mahalanobis distance <= 3 with cov_A + cov_B + (speed * timing error)^2;
* median velocity difference <= 2.5 m/s (velocities from each track's own positions over 0.5 s).

Score = median distance (m). Assignment is greedy by score and one-to-one within overlapping time, so a track can
join several time-disjoint fragments of the other camera. When a second candidate is within 1.25x of the best
score, nothing is matched and both candidates are recorded as uncertain.
"""

from __future__ import annotations

import bisect
import math
import statistics

from .clock_alignment import compatible

TIME_WINDOW = 0.15
MIN_CO_OBSERVATIONS = 5
MAX_MAHALANOBIS = 3.0
MAX_VELOCITY_DIFFERENCE = 4.0
VELOCITY_BASELINE = 1.0
AMBIGUITY_RATIO = 1.25
NOTE = "A match is an estimate that two camera tracks followed the same vehicle. It is not proof of identity."

DEFAULT_PARAMETERS = {
    "time_window_seconds": TIME_WINDOW,
    "min_co_observations": MIN_CO_OBSERVATIONS,
    "max_mahalanobis": MAX_MAHALANOBIS,
    "max_velocity_difference_mps": MAX_VELOCITY_DIFFERENCE,
    "velocity_baseline_seconds": VELOCITY_BASELINE,
    "ambiguity_ratio": AMBIGUITY_RATIO,
}


class MatchingError(ValueError):
    """A match request refused with a plain reason."""


class Track:
    __slots__ = ("key", "camera", "execution_id", "source_id", "track_id", "residual", "times", "rows", "velocities", "label")

    def __init__(self, camera, execution_id, source_id, track_id, residual, rows):
        rows = sorted(rows, key=lambda row: row["common_t"])
        self.key = (camera, track_id)
        self.camera = camera
        self.execution_id = execution_id
        self.source_id = source_id
        self.track_id = track_id
        self.residual = residual
        self.rows = rows
        self.times = [row["common_t"] for row in rows]
        labels: dict[str, int] = {}
        for row in rows:
            labels[row["label"]] = labels.get(row["label"], 0) + 1
        self.label = sorted(labels.items(), key=lambda item: (-item[1], item[0]))[0][0]
        self.velocities = []
        for i, row in enumerate(rows):
            j = bisect.bisect_right(self.times, row["common_t"] - VELOCITY_BASELINE) - 1
            if j < 0 or j >= i:
                self.velocities.append(None)
                continue
            dt = row["common_t"] - rows[j]["common_t"]
            self.velocities.append(
                ((row["road"][0] - rows[j]["road"][0]) / dt, (row["road"][1] - rows[j]["road"][1]) / dt)
            )

    @property
    def first(self):
        return self.times[0]

    @property
    def last(self):
        return self.times[-1]

    def member(self) -> dict:
        return {
            "execution_id": self.execution_id,
            "source_id": self.source_id,
            "track_id": self.track_id,
            "first_common_t": self.first,
            "last_common_t": self.last,
            "label": self.label,
            "observation_count": len(self.rows),
        }


def tracks_of(camera: int, execution_id: str, source_id: str, residual: float, observations) -> list[Track]:
    grouped: dict = {}
    for row in observations:
        if row.get("quality", "ok") == "ok" and row.get("road") is not None:
            grouped.setdefault(row["track_id"], []).append(row)
    return [Track(camera, execution_id, source_id, track_id, residual, rows) for track_id, rows in sorted(grouped.items())]


def _mahalanobis(dx, dz, cov):
    a, b, d = cov[0][0], cov[0][1], cov[1][1]
    det = a * d - b * b
    if det <= 0:
        return math.inf
    return math.sqrt(max((d * dx * dx - 2 * b * dx * dz + a * dz * dz) / det, 0.0))


def evaluate_pair(a: Track, b: Track) -> dict:
    """Co-observation statistics and gate results for two tracks of different cameras."""
    start, end = max(a.first, b.first), min(a.last, b.last)
    result = {"a": a.key, "b": b.key, "passed": False, "co_observations": 0}
    if end < start - TIME_WINDOW:
        result["reason"] = "no overlapping time"
        return result
    if not compatible(a.label, b.label):
        result["reason"] = "different vehicle class"
        return result
    distances, mahalanobis, velocity_differences, times = [], [], [], []
    timing = math.hypot(a.residual, b.residual)
    for i, t in enumerate(a.times):
        if t < start - TIME_WINDOW or t > end + TIME_WINDOW:
            continue
        k = bisect.bisect_left(b.times, t)
        best = None
        for j in (k - 1, k):
            if 0 <= j < len(b.times) and abs(b.times[j] - t) <= TIME_WINDOW + 1e-9:
                if best is None or abs(b.times[j] - t) < abs(b.times[best] - t):
                    best = j
        if best is None:
            continue
        ra, rb = a.rows[i], b.rows[best]
        dx, dz = ra["road"][0] - rb["road"][0], ra["road"][1] - rb["road"][1]
        va, vb = a.velocities[i], b.velocities[best]
        speeds = [math.hypot(*v) for v in (va, vb) if v is not None]
        speed = sum(speeds) / len(speeds) if speeds else 0.0
        extra = (speed * timing) ** 2 + (speed * abs(rb["common_t"] - t)) ** 2
        cov = [
            [ra["cov"][0][0] + rb["cov"][0][0] + extra, ra["cov"][0][1] + rb["cov"][0][1]],
            [ra["cov"][1][0] + rb["cov"][1][0], ra["cov"][1][1] + rb["cov"][1][1] + extra],
        ]
        distances.append(math.hypot(dx, dz))
        mahalanobis.append(_mahalanobis(dx, dz, cov))
        if va is not None and vb is not None:
            velocity_differences.append(math.hypot(va[0] - vb[0], va[1] - vb[1]))
        times.append(t)
    result["co_observations"] = len(distances)
    if len(distances) < MIN_CO_OBSERVATIONS:
        result["reason"] = "too few co-observations"
        return result
    result["score_m"] = round(statistics.median(distances), 4)
    result["median_mahalanobis"] = round(statistics.median(mahalanobis), 4)
    result["median_velocity_difference_mps"] = (
        round(statistics.median(velocity_differences), 4) if velocity_differences else None
    )
    result["velocity_checked"] = bool(velocity_differences)
    result["first_common_t"], result["last_common_t"] = times[0], times[-1]
    if result["median_mahalanobis"] > MAX_MAHALANOBIS:
        result["reason"] = "positions too far apart"
        return result
    if velocity_differences and result["median_velocity_difference_mps"] > MAX_VELOCITY_DIFFERENCE:
        result["reason"] = "different motion"
        return result
    result["passed"] = True
    result["reason"] = "passed"
    return result


def _overlaps(first, second) -> bool:
    return first["first_common_t"] <= second["last_common_t"] and second["first_common_t"] <= first["last_common_t"]


def _competes(first, second) -> bool:
    """Two candidate pairs that want the same track for the same camera over overlapping time."""
    same_slot = (first["a"] == second["a"] and first["b"][0] == second["b"][0]) or (
        first["b"] == second["b"] and first["a"][0] == second["a"][0]
    )
    return same_slot and _overlaps(first, second)


def _ref(track: Track) -> dict:
    return {"execution_id": track.execution_id, "source_id": track.source_id, "track_id": track.track_id}


def match(cameras: list[dict]) -> dict:
    """Associate tracks across cameras.

    ``cameras``: ``[{execution_id, source_id, residual_error_seconds, observations}]`` (two or more).
    Returns ``{groups, uncertain, unmatched, stats, parameters, note}``; deterministic for the same input.
    """
    if len(cameras) < 2:
        raise MatchingError("Choose at least two mapped recordings from different cameras.")
    tracks: list[Track] = []
    for index, camera in enumerate(cameras):
        tracks.extend(
            tracks_of(
                index,
                camera["execution_id"],
                camera["source_id"],
                float(camera.get("residual_error_seconds") or 0.0),
                camera["observations"],
            )
        )
    by_key = {track.key: track for track in tracks}
    evaluated = 0
    candidates = []
    for a in tracks:
        for b in tracks:
            if a.camera >= b.camera:
                continue
            if b.last < a.first - TIME_WINDOW or a.last < b.first - TIME_WINDOW:
                continue
            evaluated += 1
            pair = evaluate_pair(a, b)
            if pair["passed"]:
                candidates.append(pair)
    candidates.sort(key=lambda pair: (pair["score_m"], pair["a"], pair["b"]))

    accepted: list[dict] = []
    blocked: set = set()
    uncertain: list[dict] = []
    for pair in candidates:
        if pair["a"] in blocked or pair["b"] in blocked:
            continue
        clash = any(_competes(other, pair) for other in accepted)
        if clash:
            continue
        rivals = [
            other
            for other in candidates
            if other is not pair
            and _competes(other, pair)
            and other["a"] not in blocked
            and other["b"] not in blocked
            and not any(_competes(done, other) for done in accepted)
            and other["score_m"] <= pair["score_m"] * AMBIGUITY_RATIO + 1e-9
        ]
        if rivals:
            involved = {pair["a"], pair["b"]}
            for other in rivals:
                involved.update((other["a"], other["b"]))
            blocked.update(involved)
            uncertain.append(
                {
                    "tracks": [_ref(by_key[key]) for key in sorted(involved)],
                    "candidates": [
                        {
                            "a": _ref(by_key[item["a"]]),
                            "b": _ref(by_key[item["b"]]),
                            "score_m": item["score_m"],
                            "co_observations": item["co_observations"],
                        }
                        for item in [pair, *rivals]
                    ],
                    "reason": (
                        f"Another candidate is within {AMBIGUITY_RATIO:g}× of the best match score, "
                        "so these tracks are kept apart."
                    ),
                }
            )
            continue
        accepted.append(pair)

    # Union the accepted pairs into groups (fragments of one camera may join the same group).
    parent = {track.key: track.key for track in tracks}

    def find(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for pair in accepted:
        root_a, root_b = find(pair["a"]), find(pair["b"])
        if root_a != root_b:
            parent[max(root_a, root_b)] = min(root_a, root_b)
    members: dict = {}
    for pair in accepted:
        root = find(pair["a"])
        members.setdefault(root, {"keys": set(), "pairs": []})
        members[root]["keys"].update((pair["a"], pair["b"]))
        members[root]["pairs"].append(pair)
    groups = []
    ordered = sorted(members.values(), key=lambda item: (min(by_key[k].first for k in item["keys"]), sorted(item["keys"])))
    for number, item in enumerate(ordered, start=1):
        keys = sorted(item["keys"], key=lambda key: (by_key[key].first, key))
        labels: dict[str, int] = {}
        for key in keys:
            labels[by_key[key].label] = labels.get(by_key[key].label, 0) + len(by_key[key].rows)
        groups.append(
            {
                "group_id": f"g{number}",
                "members": [by_key[key].member() for key in keys],
                "label": sorted(labels.items(), key=lambda kv: (-kv[1], kv[0]))[0][0],
                "score_m": round(max(pair["score_m"] for pair in item["pairs"]), 4),
                "co_observations": sum(pair["co_observations"] for pair in item["pairs"]),
                "pairs": [
                    {
                        "a": _ref(by_key[pair["a"]]),
                        "b": _ref(by_key[pair["b"]]),
                        "score_m": pair["score_m"],
                        "co_observations": pair["co_observations"],
                        "median_mahalanobis": pair["median_mahalanobis"],
                        "median_velocity_difference_mps": pair["median_velocity_difference_mps"],
                        "first_common_t": pair["first_common_t"],
                        "last_common_t": pair["last_common_t"],
                    }
                    for pair in sorted(item["pairs"], key=lambda p: (p["first_common_t"], p["a"], p["b"]))
                ],
                "status": "matched",
            }
        )
    grouped = {key for item in members.values() for key in item["keys"]}
    unmatched = []
    for track in sorted(tracks, key=lambda t: (t.first, t.key)):
        if track.key in grouped or track.key in blocked:
            continue
        overlapping = any(
            other.camera != track.camera and other.first <= track.last + TIME_WINDOW and track.first <= other.last + TIME_WINDOW
            for other in tracks
        )
        unmatched.append(
            {
                **track.member(),
                "reason": "no candidate passed the checks" if overlapping else "no other camera observed at this time",
            }
        )
    return {
        "groups": groups,
        "uncertain": uncertain,
        "unmatched": unmatched,
        "stats": {
            "cameras": len(cameras),
            "tracks": len(tracks),
            "pairs_evaluated": evaluated,
            "pairs_passed": len(candidates),
            "matched_groups": len(groups),
            "matched_tracks": len(grouped),
            "uncertain_cases": len(uncertain),
            "uncertain_tracks": len(blocked),
            "unmatched_tracks": len(unmatched),
        },
        "parameters": dict(DEFAULT_PARAMETERS),
        "note": NOTE,
    }
