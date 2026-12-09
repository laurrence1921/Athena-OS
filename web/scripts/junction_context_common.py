"""Shared steps of the Junction Zero phase 05-07 evaluation scripts (simulated renders only).

* :func:`bootstrap` sets up Django on the run's data home (never the everyday ``.athena-data``).
* :func:`two_camera_set` calibrates, aligns, maps and matches one scenario's two executions through the phase 03
  APIs. When track alignment is refused, the east clock is set from a marked shared event
  (``manual_sync_event``): the simulation's labels stand in for the operator marking the same moment in both videos.
* :func:`track_truth` and :func:`entity_truth` link detector tracks and phase 04 entities to labelled vehicles.
* :func:`reference_entities` builds rule inputs from the exact labelled positions, so a rule can be run on the
  truth and its result used as the reference.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WEB))
OPERATOR = "junction-phase01-operator"
REPLAYS = WEB / "projects" / "static" / "projects" / "sumo-replays"
LOG_PATH = None


def bootstrap(data_home: str, report: Path):
    global LOG_PATH
    if Path(data_home).resolve().name == ".athena-data":
        sys.exit("Refusing to use the everyday console data folder.")
    os.environ["ATHENA_DATA_HOME"] = str(Path(data_home).resolve())
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "athena_web.settings")
    os.environ.setdefault("DJANGO_DEBUG", "1")
    import django

    django.setup()
    report.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH = report.with_name(report.stem + ".log")
    from django.contrib.auth import get_user_model
    from django.test import Client

    user = get_user_model().objects.get(username=OPERATOR)
    client = Client()
    client.force_login(user)
    return client, user


def log(message: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {message}"
    print(line, flush=True)
    if LOG_PATH is not None:
        with open(LOG_PATH, "a") as handle:
            handle.write(line + "\n")


class Failure(RuntimeError):
    pass


def call(client, method, url, payload=None, status=(200, 201), what=""):
    if method == "GET":
        response = client.get(url)
    else:
        response = client.post(url, data=json.dumps(payload if payload is not None else {}), content_type="application/json")
    statuses = status if isinstance(status, tuple) else (status,)
    if response.status_code not in statuses:
        raise Failure(f"{what}: expected HTTP {statuses}, got {response.status_code}: {response.content[:600]!r}")
    return response.json()


def iou(a, b) -> float:
    ax1, ay1, bx1, by1 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw, ih = max(0.0, min(ax1, bx1) - max(a[0], b[0])), max(0.0, min(ay1, by1) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def labels_for(footage: Path, scenario: str, camera: str) -> dict:
    return json.loads((footage / f"{scenario}.{camera}.v0.labels.json").read_text())


def replay(scenario: str) -> dict:
    return json.loads((REPLAYS / f"{scenario}.json").read_text())


def lanes_record() -> dict:
    return json.loads((REPLAYS / "lanes.json").read_text())


def pct(values, q):
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))], 3)


# --- phase 03 steps -----------------------------------------------------------------------------------------------


def layout_and_calibrations(client, site_id: str, footage: Path, cameras: dict) -> tuple[dict, dict]:
    manifest = json.loads((footage / "manifest.json").read_text())
    base = json.loads((REPLAYS / "blocked-access.json").read_text())["layout"]
    layout = call(client, "POST", "/api/junction/layouts", {
        "site_id": site_id,
        "coordinate_system": {"unit": "m", "axes": "X: east-west · Z: north-south · Y: height", "origin": "Junction centre, on the road surface"},
        "layout": {**base, "data_source": "Simulated footage"},
        "landmarks": manifest["landmarks"],
    }, 201, "layout")["layout_version"]
    calibrations = {}
    for camera, info in cameras.items():
        refs = json.loads((footage / f"reference-points.{camera}.json").read_text())
        calibrations[camera] = call(client, "POST", "/api/junction/calibrations", {
            "source_id": info["source_id"], "source_view_version_id": info["view_id"], "layout_version_id": layout["id"],
            "reference_points": [{k: p[k] for k in ("landmark_id", "image", "use")} for p in refs["points"]],
        }, 201, f"calibration {camera}")["calibration"]
        if calibrations[camera]["status"] != "valid":
            raise Failure(f"{camera} calibration needs review: {calibrations[camera].get('review_reason')}")
    return layout, calibrations


def shared_event(west_labels: dict, east_labels: dict, offset: float):
    """A moment both cameras show the same vehicle clearly: (west source time, east source time, vehicle id).
    The simulation's labels stand in for an operator marking it in both videos."""
    east_by_time = {round(frame["time_seconds"] + offset, 3): frame for frame in east_labels["frames"]}
    for frame in west_labels["frames"]:
        other = east_by_time.get(round(frame["time_seconds"], 3))
        if other is None:
            continue
        west_ids = {v["id"] for v in frame["vehicles"] if v.get("in_frame") and v.get("visible_fraction", 0) >= 0.8}
        east_ids = {v["id"] for v in other["vehicles"] if v.get("in_frame") and v.get("visible_fraction", 0) >= 0.8}
        both = sorted(west_ids & east_ids)
        if both:
            return frame["time_seconds"], other["time_seconds"], both[0]
    return None


def two_camera_set(client, scenario: str, west_exec, east_exec, calibrations: dict, footage: Path, true_offset: float,
                   *, force_manual: bool = False) -> dict:
    clock = "Junction common time"
    west_align = call(client, "POST", "/api/junction/alignments",
                      {"recording_id": str(west_exec.recording_id), "clock_label": clock, "method": "reference"}, 201,
                      "reference clock")["alignment"]
    west_set = call(client, "POST", "/api/junction/mappings",
                    {"execution_id": str(west_exec.id), "calibration_id": calibrations["camera-west"]["id"],
                     "alignment_id": west_align["id"]}, (200, 201), "map west")["mapped_set"]
    refusal = None
    east_align = None
    if not force_manual:
        east_align = call(client, "POST", "/api/junction/alignments", {
            "recording_id": str(east_exec.recording_id), "clock_label": clock, "method": "track_alignment",
            "reference_mapped_set_id": west_set["id"], "execution_id": str(east_exec.id),
            "calibration_id": calibrations["camera-east"]["id"],
        }, (201, 400), "align east")
        if "error" in east_align:
            refusal = east_align["error"]
            east_align = None
    method_note = "track alignment"
    if east_align is None:
        event = shared_event(labels_for(footage, scenario, "camera-west"), labels_for(footage, scenario, "camera-east"), true_offset)
        if event is None:
            raise Failure(f"{scenario}: no moment where both cameras show the same vehicle; no shared clock event.")
        west_t, east_t, vehicle = event
        east_align = call(client, "POST", "/api/junction/alignments", {
            "recording_id": str(east_exec.recording_id), "clock_label": clock, "method": "manual_sync_event",
            "reference_recording_id": str(west_exec.recording_id), "reference_event_pts": west_t, "event_pts": east_t,
        }, 201, "manual clock")
        method_note = f"shared event ({vehicle} at {west_t:.1f} s west, {east_t:.1f} s east; marked from the labels)"
    east_align = east_align["alignment"]
    east_set = call(client, "POST", "/api/junction/mappings",
                    {"execution_id": str(east_exec.id), "calibration_id": calibrations["camera-east"]["id"],
                     "alignment_id": east_align["id"]}, (200, 201), "map east")["mapped_set"]
    match_set = call(client, "POST", "/api/junction/match-sets",
                     {"mapped_set_ids": [west_set["id"], east_set["id"]], "name": f"{scenario} · west + east (simulated)"},
                     201, "match set")["match_set"]
    return {
        "match_set": match_set, "west_set": west_set, "east_set": east_set,
        "clock": {"method": east_align["method"], "how": method_note, "refusal": refusal,
                  "estimated_offset_seconds": east_align["offset_seconds"], "true_offset_seconds": true_offset,
                  "error_seconds": round(east_align["offset_seconds"] - true_offset, 3),
                  "residual_error_seconds": east_align["residual_error_seconds"]},
    }


# --- truth --------------------------------------------------------------------------------------------------------


def track_truth(client, mapped_sets: dict, footage: Path, scenario: str) -> dict:
    """{(execution_id, track_id): labelled vehicle id} by majority of IoU >= 0.3 matches."""
    out = {}
    for camera, mapped in mapped_sets.items():
        detail = call(client, "GET", f"/api/junction/mappings/{mapped['id']}", what="mapping detail")["mapped_set"]
        frames = {frame["index"]: frame for frame in labels_for(footage, scenario, camera)["frames"]}
        votes: dict = {}
        for obs in detail["observations"]:
            frame = frames.get(obs["frame_index"])
            if frame is None:
                continue
            box = obs["box"]
            det = [box["x"], box["y"], box["width"], box["height"]]
            best, best_iou = None, 0.3
            for vehicle in frame["vehicles"]:
                if vehicle.get("bbox"):
                    value = iou(det, vehicle["bbox"])
                    if value >= best_iou:
                        best, best_iou = vehicle["id"], value
            if best is not None:
                votes.setdefault(obs["track_id"], {}).setdefault(best, 0)
                votes[obs["track_id"]][best] += 1
        execution_id = str(detail.get("execution_id") or mapped.get("execution_id"))
        for track_id, counts in votes.items():
            out[(execution_id, track_id)] = max(counts, key=counts.get)
    return out


def detection_scores(client, mapped_sets: dict, footage: Path, scenario: str, iou_min: float = 0.5) -> dict:
    """Per camera: ambulance box precision and recall (IoU >= ``iou_min`` with a labelled vehicle that is at least
    half visible), and how often an ambulance box is labelled van and the reverse."""
    out = {}
    for camera, mapped in mapped_sets.items():
        detail = call(client, "GET", f"/api/junction/mappings/{mapped['id']}", what="mapping detail")["mapped_set"]
        frames = {frame["index"]: frame for frame in labels_for(footage, scenario, camera)["frames"]}
        by_frame: dict = {}
        for obs in detail["observations"]:
            by_frame.setdefault(obs["frame_index"], []).append(obs)
        tp = fp = fn = amb_as_van = van_as_amb = 0
        for index, frame in frames.items():
            truth = [v for v in frame["vehicles"] if v.get("bbox") and v.get("in_frame") and v.get("visible_fraction", 0) >= 0.5]
            dets = by_frame.get(index, [])
            used = set()
            for vehicle in truth:
                best, best_iou = None, iou_min
                for k, obs in enumerate(dets):
                    if k in used:
                        continue
                    box = obs["box"]
                    value = iou([box["x"], box["y"], box["width"], box["height"]], vehicle["bbox"])
                    if value >= best_iou:
                        best, best_iou = k, value
                if best is None:
                    fn += vehicle["kind"] == "ambulance"
                    continue
                used.add(best)
                label = dets[best].get("label")
                if vehicle["kind"] == "ambulance":
                    if label == "ambulance":
                        tp += 1
                    else:
                        fn += 1
                        amb_as_van += label == "van"
                elif label == "ambulance":
                    fp += 1
                    van_as_amb += vehicle["kind"] == "van"
            fp += sum(1 for k, obs in enumerate(dets) if k not in used and obs.get("label") == "ambulance")
        out[camera] = {"ambulance_boxes_correct": tp, "false_ambulance_boxes": fp, "missed_ambulance_boxes": fn,
                       "precision": round(tp / (tp + fp), 3) if tp + fp else None,
                       "recall": round(tp / (tp + fn), 3) if tp + fn else None,
                       "ambulance_labelled_van": amb_as_van, "van_labelled_ambulance": van_as_amb,
                       "note": "Mapped observations only: boxes rejected by the mapping (frame edge, outside the calibrated area) are not counted."}
    return out


def entity_truth(sources: list, truth: dict) -> str | None:
    ids = [truth.get((str(source["execution_id"]), source["track_id"])) for source in sources]
    ids = [item for item in ids if item]
    return max(set(ids), key=ids.count) if ids else None


def kinds(labels: dict) -> dict:
    out = {}
    for frame in labels["frames"]:
        for vehicle in frame["vehicles"]:
            out[vehicle["id"]] = vehicle["kind"]
    return out


def reference_entities(labels: dict, *, time_offset: float = 0.0):
    """Phase 04 entities from the exact labelled positions (every frame, every vehicle in the scene)."""
    from projects.operations import conflict_rules, trajectories

    rows: dict = {}
    for frame in labels["frames"]:
        t = round(frame["time_seconds"] + time_offset, 6)
        for vehicle in frame["vehicles"]:
            world = vehicle.get("world")
            if not world:
                continue
            rows.setdefault(vehicle["id"], []).append({
                "track_id": vehicle["id"], "common_t": t, "pts": t, "frame_index": frame["index"], "label": vehicle["kind"],
                "road": [world["x"], world["z"]], "cov": [[0.01, 0.0], [0.0, 0.01]],
            })
    camera = {"source_id": "truth", "name": "SUMO reference", "execution_id": "truth", "offset_seconds": 0.0,
              "residual_error_seconds": 0.0, "rms_check_m": 0.0, "calibration_status": "valid"}
    entities = []
    for vehicle_id, items in rows.items():
        track = trajectories.TrackRows(("truth", vehicle_id), items)
        entities.append(conflict_rules.Entity(vehicle_id, "matched", items[0]["label"], [(camera, track)],
                                              [{"source_id": "truth", "execution_id": "truth", "track_id": vehicle_id}]))
    return entities


def geometry_payload() -> dict:
    record = lanes_record()
    return {"version": record["version"], "lanes": record["lanes"], "junction_box": record.get("junction_box"),
            "source": record.get("source")}
