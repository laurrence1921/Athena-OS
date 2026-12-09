"""Run the Junction Zero rules against repeatable, simulated road observations."""

from __future__ import annotations

from functools import lru_cache

from .operations import access_rules, forecast_analysis, queue_rules, recommendations, verification
from .operations.conflict_rules import Entity
from .operations.lanes import LaneGeometry
from .operations.trajectories import TrackRows

STEP = 0.2
DURATION = 56
STOP_MIN, STOP_MAX, STOP_DEFAULT = 3, 8, 5
CLEAR_MIN, CLEAR_MAX, CLEAR_DEFAULT = 2, 8, 5
CORRIDOR = {"id": "emergency-lane", "name": "Emergency lane", "x": 52.0, "z": 2.0, "width": 12.0, "depth": 3.6}
TURN_IN = {"id": "hospital-turn-in", "name": "Hospital turn-in", "x": 52.0, "z": -2.0, "width": 12.0, "depth": 3.6}

# Road-plane x positions at source time, in metres. Both lanes run toward the hospital (right).
PATHS = (
    ("car-01", "car", -2.0, ((0, 8), (7, 87), (42, 87), (45, 100))),
    ("car-02", "car", -2.0, ((2, 3), (11, 80), (43, 80), (47, 100))),
    ("car-03", "car", -2.0, ((6, 1), (15, 73), (44, 73), (49, 100))),
    ("car-04", "car", -2.0, ((10, 1), (19, 66), (45, 66), (51, 100))),
    ("car-05", "car", -2.0, ((14, 1), (24, 60), (46, 60), (54, 100))),
    ("van-01", "van", 2.0, ((17, 1), (27, 52), (40, 52), (49, 100))),
    ("ambulance-01", "ambulance", 2.0, ((35, 1), (42, 36), (50, 36), (56, 100))),
)
SIGNALS = {"lanes": {"traffic": [{"from": 0, "to": 42, "state": "red"}, {"from": 42, "to": 57, "state": "green"}]}}


def _vehicle_samples(points):
    samples = []
    for t in queue_rules.steps(points[0][0], points[-1][0], STEP):
        for (start, x0), (end, x1) in zip(points, points[1:]):
            if t < end or end == points[-1][0]:
                speed = (x1 - x0) / (end - start)
                samples.append((t, round(x0 + speed * (t - start), 3), round(speed, 2)))
                break
    return samples


def _box(label, x, lane):
    # Synthetic, normalized footprints for the same top-down positions drawn in the demo.
    width = {"car": 0.044, "van": 0.05, "ambulance": 0.06}[label]
    return {"label": label, "score": 1.0, "x": x / 100 - width / 2, "y": 0.62 if lane > 0 else 0.22,
            "width": width, "height": 0.14}


@lru_cache(maxsize=1)
def _observations():
    geometry = LaneGeometry({"lanes": [
        {"id": "traffic", "start": [0, -2], "end": [91, -2], "stop_line_at_end": True, "signal_group": "traffic"},
        {"id": "emergency", "start": [0, 2], "end": [100, 2]},
    ]})
    tracks, entities, rendered = [], [], []
    frames = [{"pts": t, "frame_index": index, "detections": []}
              for index, t in enumerate(queue_rules.steps(0, DURATION, STEP))]
    emergency = {}
    for index, (identifier, label, lane, points) in enumerate(PATHS, start=1):
        samples = _vehicle_samples(points)
        rows, observations = [], []
        for t, x, _speed in samples:
            frame_index = round(t / STEP)
            box = _box(label, x, lane)
            frames[frame_index]["detections"].append(box)
            observations.append({"pts": t, "frame_index": frame_index, "label": label, "score": 1.0, "box": box})
            rows.append({"common_t": t, "road": [x, lane], "cov": [[0.02, 0], [0, 0.02]]})
        tracks.append({"track_id": index, "observations": observations})
        source = {"name": "Simulated road observations", "rms_check_m": 0.0}
        entities.append(Entity(identifier, "single_camera", label, [(source, TrackRows(identifier, rows))], []))
        emergency[identifier] = {"status": "emergency" if label == "ambulance" else "not_emergency"}
        rendered.append({"id": identifier, "track": f"t{index}", "kind": label, "lane": "emergency" if lane > 0 else "traffic",
                         "samples": samples})

    zones = [TURN_IN, CORRIDOR]
    queue = queue_rules.analyse(entities, 0, DURATION, geometry, zones, SIGNALS, emergency=emergency)
    config = recommendations.default_configuration()
    forecast = forecast_analysis.analyse(queue["frames"], entities, geometry, zones, config)
    return frames, tracks, rendered, queue, forecast, config


def pitch_run(stop_seconds: int, clear_seconds: int) -> dict:
    frames, tracks, rendered, queue, forecast, config = _observations()
    zone = {"id": CORRIDOR["id"], "name": CORRIDOR["name"], "corners": [[.46, .53], [.58, .53], [.58, .94], [.46, .94]]}
    rules = dict(access_rules.DEFAULT_CONFIGURATION, obstruction_seconds=stop_seconds, clearance_seconds=clear_seconds)
    candidates = access_rules.evaluate(frames=frames, tracks=tracks, zones=[zone], configuration=rules,
                                       execution_id="hospital-pitch", sampled_analysis=False, refs={})
    incident = next(item for item in candidates if item["label"] == "van")
    warning = next(item for item in forecast["spillback_warnings"] if item["zone_id"] == TURN_IN["id"])
    emergency = next(item for item in forecast["emergency_warnings"] if item["zone_id"] == CORRIDOR["id"])
    response_t = max(incident["candidate_pts"], emergency["raised_t"])
    options = recommendations.recommend(incident["kind"], {"emergency_approaching": True}, recommendations.load_playbook(), config)
    option = next(item for item in options["recommendations"] if item["status"] == recommendations.RECOMMENDED)
    outcome = {**option["expected_outcome"], "hold_seconds": clear_seconds}
    series = [(frame["pts"], not any(access_rules.in_zone(box, zone, rules["min_zone_overlap"])
                                    for box in frame["detections"])) for frame in frames]
    result = verification.verify(outcome, response_t, DURATION, series)

    queues = queue_rules.frame_at(queue["frames"], warning["raised_t"])["queues"]
    warning_queue = next(item for item in queues if item["lane"] == warning["lane"])
    priority_track = next(item["track"] for item in rendered if item["id"] == emergency["vehicle_id"])
    return {
        "duration": DURATION, "step": STEP, "tracks": rendered, "response_time": response_t,
        "protected": [CORRIDOR["x"] - CORRIDOR["width"] / 2, CORRIDOR["width"]],
        "turn_in_end": TURN_IN["x"] + TURN_IN["width"] / 2,
        "stages": [
            {"id": "observe", "name": "Observe", "time": 0},
            {"id": "predict", "name": "Predict", "time": warning["raised_t"]},
            {"id": "detect", "name": "Detect", "time": incident["candidate_pts"]},
            {"id": "assess", "name": "Assess", "time": response_t},
            {"id": "respond", "name": "Respond & verify", "time": result["achieved_t"]},
        ],
        "forecast": {"time": warning["raised_t"], "target": warning["zone_name"], "estimate": warning["forecast_at_raise"],
                     "queue": warning_queue, "queue_state": queue_rules.STATE_LABELS[warning_queue["head_state"]]},
        "incident": {"track": incident["track_id"], "time": incident["candidate_pts"], "stopped_since": incident["stopped_since_pts"],
                     "threshold": stop_seconds, "evidence": incident["evidence_status"], "zone": zone["name"]},
        "arrival": {"track": priority_track, "time": emergency["raised_t"], "estimate": emergency["arrival_at_raise"],
                    "zone_state": emergency["zone_state_at_raise"]},
        "recommendation": {"action": option["intervention"], "deadline": option["deadline_seconds"],
                           "capabilities": option["required_capabilities"]},
        "clearance": {"hold": clear_seconds, "from": result["observed_from_t"], "time": result["achieved_t"],
                      "status": result["status"], "rule": result["rule_version"]},
    }
