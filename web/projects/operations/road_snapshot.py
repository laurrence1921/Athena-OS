"""Junction Zero phase 03: the road scene at one common time, from a stored match set (pure functions).

Rules: only observations at or before ``t`` are used (never a future one); an observation is shown while
``t - common_t <= HOLD_SECONDS`` with its age (no interpolation, no extrapolation); a matched group's position
is the inverse-covariance weighted mean of its members' latest shown observations; a camera is ``stale`` when its
newest analysed frame is more than ``HOLD_SECONDS`` old and ``no_data`` outside its recording.
"""

from __future__ import annotations

import bisect
import math

HOLD_SECONDS = 1.0
STALE_SECONDS = 0.5
HEADING_MIN_METRES = 0.5
HEADING_LOOKBACK_SECONDS = 3.0
CONFIDENCE_SCALE = 2.0


def _r(value, digits=4):
    if value is None:
        return None
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


class TrackIndex:
    __slots__ = ("track_id", "times", "rows", "any_times", "any_rows")

    def __init__(self, track_id, rows, rejected):
        self.track_id = track_id
        self.rows = sorted(rows, key=lambda row: row["common_t"])
        self.times = [row["common_t"] for row in self.rows]
        merged = sorted([*self.rows, *rejected], key=lambda row: (row["common_t"], row.get("quality") != "ok"))
        self.any_rows = merged
        self.any_times = [row["common_t"] for row in merged]

    def latest(self, t):
        index = bisect.bisect_right(self.times, t + 1e-9) - 1
        return (index, self.rows[index]) if index >= 0 else (None, None)

    def latest_any(self, t):
        index = bisect.bisect_right(self.any_times, t + 1e-9) - 1
        return self.any_rows[index] if index >= 0 else None

    def heading(self, index):
        """Radians, zero along -Z (the phase 00 renderer's convention), from the track's own past motion."""
        current = self.rows[index]
        for back in range(index - 1, -1, -1):
            past = self.rows[back]
            if current["common_t"] - past["common_t"] > HEADING_LOOKBACK_SECONDS:
                break
            dx = current["road"][0] - past["road"][0]
            dz = current["road"][1] - past["road"][1]
            if math.hypot(dx, dz) >= HEADING_MIN_METRES:
                return _r(math.atan2(-dx, -dz), 4)
        return None


class CameraIndex:
    def __init__(self, camera: dict):
        self.info = camera
        self.offset = float(camera["offset_seconds"])
        self.start = self.offset
        self.end = self.offset + float(camera["duration_seconds"])
        self.frames = sorted(float(pts) + self.offset for pts in camera.get("frame_pts") or [])
        self.max_gap = float(camera.get("max_gap_seconds") or HOLD_SECONDS)
        rows: dict = {}
        rejected: dict = {}
        for row in camera["observations"]:
            rows.setdefault(row["track_id"], []).append(row)
        for row in camera.get("rejected") or []:
            rejected.setdefault(row["track_id"], []).append(row)
        self.tracks = {
            track_id: TrackIndex(track_id, rows.get(track_id, []), rejected.get(track_id, []))
            for track_id in sorted(set(rows) | set(rejected))
        }

    def status(self, t):
        index = bisect.bisect_right(self.frames, t + 1e-9) - 1
        last = self.frames[index] if index >= 0 else None
        if t < self.start or t > self.end:
            return "no_data", last
        if last is None or t - last > HOLD_SECONDS:
            return "stale", last
        return "active", last


def build_index(cameras: list[dict], groups: list[dict], uncertain: list[dict], unmatched: list[dict]) -> dict:
    """``cameras``: [{source_id, name, execution_id, recording_id, content_url, offset_seconds, duration_seconds,
    frame_pts, max_gap_seconds, coverage_road, observations, rejected}]."""
    by_execution = {}
    indexed = []
    for camera in cameras:
        index = CameraIndex(camera)
        indexed.append(index)
        by_execution[str(camera["execution_id"])] = index
    return {
        "cameras": indexed,
        "by_execution": by_execution,
        "groups": groups,
        "uncertain": uncertain,
        "unmatched": unmatched,
        "start": min(camera.start for camera in indexed),
        "end": max(camera.end for camera in indexed),
    }


def _source(camera: CameraIndex, track: TrackIndex, row, t, incidents) -> dict:
    info = camera.info
    links = [
        incident["id"]
        for incident in incidents
        if incident["execution_id"] == str(info["execution_id"]) and track.track_id in incident["track_numbers"]
    ]
    return {
        "source_id": str(info["source_id"]),
        "camera_name": info["name"],
        "execution_id": str(info["execution_id"]),
        "recording_id": str(info["recording_id"]),
        "track_id": track.track_id,
        "pts": row["pts"],
        "common_t": row["common_t"],
        "age_s": _r(t - row["common_t"], 3),
        "content_url": info["content_url"],
        "road": row["road"],
        "radius_m": row["radius_m"],
        "label": row["label"],
        "score": row.get("score"),
        "incident_ids": links,
    }


def _fuse(rows):
    """Inverse-covariance weighted mean of road positions; returns (position, covariance)."""
    info = [[0.0, 0.0], [0.0, 0.0]]
    vector = [0.0, 0.0]
    for row in rows:
        (a, b), (_, d) = row["cov"]
        det = a * d - b * b
        if det <= 0:
            continue
        inv = [[d / det, -b / det], [-b / det, a / det]]
        for i in range(2):
            for j in range(2):
                info[i][j] += inv[i][j]
            vector[i] += inv[i][0] * row["road"][0] + inv[i][1] * row["road"][1]
    det = info[0][0] * info[1][1] - info[0][1] * info[1][0]
    if det <= 0:
        row = rows[0]
        return list(row["road"]), row["cov"]
    cov = [[info[1][1] / det, -info[0][1] / det], [-info[1][0] / det, info[0][0] / det]]
    return [cov[0][0] * vector[0] + cov[0][1] * vector[1], cov[1][0] * vector[0] + cov[1][1] * vector[1]], cov


def _radius(cov):
    a, b, d = cov[0][0], cov[0][1], cov[1][1]
    largest = (a + d) / 2.0 + math.sqrt(max(((a - d) / 2.0) ** 2 + b * b, 0.0))
    return CONFIDENCE_SCALE * math.sqrt(max(largest, 0.0))


def snapshot(index: dict, t: float, incidents: list[dict]) -> dict:
    """The scene at common time ``t``. ``incidents`` are already converted to common time."""
    cameras = index["cameras"]
    by_execution = index["by_execution"]
    used: set = set()
    vehicles = []

    def visible(execution_id, track_id):
        camera = by_execution.get(str(execution_id))
        track = camera.tracks.get(track_id) if camera else None
        if track is None:
            return None
        position, row = track.latest(t)
        if row is None or t - row["common_t"] > HOLD_SECONDS:
            return None
        return camera, track, position, row

    for group in index["groups"]:
        shown = []
        for member in group["members"]:
            used.add((str(member["execution_id"]), member["track_id"]))
            found = visible(member["execution_id"], member["track_id"])
            if found:
                shown.append(found)
        if not shown:
            continue
        road, cov = _fuse([row for _, _, _, row in shown])
        freshest = min(shown, key=lambda item: t - item[3]["common_t"])
        age = t - freshest[3]["common_t"]
        vehicles.append(
            {
                "id": group["group_id"],
                "status": "matched",
                "label": group["label"],
                "road": [_r(road[0]), _r(road[1])],
                "radius_m": _r(_radius(cov), 3),
                "heading": freshest[1].heading(freshest[2]),
                "age_s": _r(age, 3),
                "stale": age > STALE_SECONDS,
                "sources": [_source(camera, track, row, t, incidents) for camera, track, _, row in shown],
                "members": len(group["members"]),
                "score_m": group.get("score_m"),
            }
        )

    def single(execution_id, track_id, status, extra=None):
        used.add((str(execution_id), track_id))
        found = visible(execution_id, track_id)
        if not found:
            return
        camera, track, position, row = found
        age = t - row["common_t"]
        vehicles.append(
            {
                "id": f"cam:{camera.info['source_id']}:track:{track_id}",
                "status": status,
                "label": row["label"],
                "road": list(row["road"]),
                "radius_m": row["radius_m"],
                "heading": track.heading(position),
                "age_s": _r(age, 3),
                "stale": age > STALE_SECONDS,
                "sources": [_source(camera, track, row, t, incidents)],
                **(extra or {}),
            }
        )

    for case in index["uncertain"]:
        for ref in case["tracks"]:
            if (str(ref["execution_id"]), ref["track_id"]) in used:
                continue
            others = [
                f"cam:{other['source_id']}:track:{other['track_id']}"
                for other in case["tracks"]
                if (other["execution_id"], other["track_id"]) != (ref["execution_id"], ref["track_id"])
            ]
            single(ref["execution_id"], ref["track_id"], "uncertain", {"uncertain_with": others, "reason": case["reason"]})
    for camera in cameras:
        for track_id in camera.tracks:
            if (str(camera.info["execution_id"]), track_id) not in used:
                single(camera.info["execution_id"], track_id, "single_camera")

    gaps = []
    for camera in cameras:
        for track_id, track in camera.tracks.items():
            if visible(camera.info["execution_id"], track_id):
                continue
            last_any = track.latest_any(t)
            if last_any is None or t - last_any["common_t"] > max(camera.max_gap, HOLD_SECONDS):
                continue
            _, last_ok = track.latest(t)
            gaps.append(
                {
                    "source_id": str(camera.info["source_id"]),
                    "execution_id": str(camera.info["execution_id"]),
                    "track_id": track_id,
                    "since_common_t": (last_ok or last_any)["common_t"],
                    "reason": last_any.get("reason") if last_any.get("quality") != "ok" else "not observed",
                }
            )

    camera_rows = []
    for camera in cameras:
        status, last = camera.status(t)
        camera_rows.append(
            {
                "source_id": str(camera.info["source_id"]),
                "name": camera.info["name"],
                "execution_id": str(camera.info["execution_id"]),
                "recording_id": str(camera.info["recording_id"]),
                "coverage_road": camera.info["coverage_road"],
                "status": status,
                "last_common_t": _r(last, 6),
                "pts": _r(t - camera.offset, 6) if status != "no_data" else None,
            }
        )

    incident_rows = [
        {key: value for key, value in incident.items() if key != "track_numbers"}
        for incident in incidents
    ]
    vehicles.sort(key=lambda item: ({"matched": 0, "uncertain": 1, "single_camera": 2}[item["status"]], item["id"]))
    gaps.sort(key=lambda item: (item["source_id"], item["track_id"]))
    return {
        "t": t,
        "vehicles": vehicles,
        "cameras": camera_rows,
        "incidents": incident_rows,
        "gaps": gaps,
        "rules": {
            "hold_seconds": HOLD_SECONDS,
            "stale_after_seconds": STALE_SECONDS,
            "future_observations_used": False,
            "interpolation": "none",
        },
    }


def track_numbers(track_id: str) -> set[int]:
    """The local track numbers an incident names (``"t7"`` or ``"t7+t9"``)."""
    numbers = set()
    for part in str(track_id or "").split("+"):
        part = part.strip()
        if part.startswith("t") and part[1:].isdigit():
            numbers.add(int(part[1:]))
    return numbers
