#!/usr/bin/env python
"""Junction Zero phase 03 on simulated two-camera footage: calibrate, map, align clocks, match, evaluate.

Drives the phase 03 JSON APIs with the run's operator account, like the phase 01 script, then scores
the stored results against the exact simulated labels:

* calibration: error in metres at reference points held out of the fit;
* mapping: distance from each mapped detection to its labelled vehicle (detector box to label box, IoU);
* clocks: the estimated camera-east offset against the known cut (manifest true offset);
* matching: false matches, duplicate vehicles and unmatched cross-camera observations in snapshots;
* time rules: a snapshot never shows an observation newer than its time.

Inputs: the camera-west executions of phase 01 (report.json) and the camera-east executions of
junction_phase03_east_detection.py, all in the same data home and on the same site.

Usage (from web/)::

    DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_phase03_run.py \
        --data-home ../../.athena-data-junction-phase01 \
        --footage ../examples/junction-zero/simulated-footage-two-camera \
        --phase01-report ../../artifacts/junction-zero-phase01/report.json \
        --east-report ../../artifacts/junction-zero-phase03/east-detection.json \
        --report ../../artifacts/junction-zero-phase03/report.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WEB))


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-home", required=True)
    parser.add_argument("--footage", required=True, type=Path)
    parser.add_argument("--phase01-report", required=True, type=Path)
    parser.add_argument("--east-report", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--snapshot-step", type=float, default=0.5)
    return parser.parse_args()


ARGS = parse_args()
if Path(ARGS.data_home).resolve().name == ".athena-data":
    sys.exit("Refusing to use the everyday console data folder.")
os.environ["ATHENA_DATA_HOME"] = str(Path(ARGS.data_home).resolve())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "athena_web.settings")
os.environ.setdefault("DJANGO_DEBUG", "1")

import django  # noqa: E402

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from django.test import Client  # noqa: E402

from projects.models import OperationExecution  # noqa: E402

OPERATOR = "junction-phase01-operator"
SCENARIOS = ("normal-traffic", "approaching-conflict", "blocked-access", "permitted-stop", "car-breakdown")
REPLAY = WEB / "projects" / "static" / "projects" / "sumo-replays" / "blocked-access.json"
LOG = ARGS.report.with_name("run.log")


def log(message: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {message}"
    print(line, flush=True)
    with open(LOG, "a") as handle:
        handle.write(line + "\n")


class Failure(RuntimeError):
    pass


def call(client, method, url, payload=None, status=(200, 201), what=""):
    if method == "GET":
        response = client.get(url)
    else:
        response = client.post(url, data=json.dumps(payload), content_type="application/json")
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


def pct(values, q):
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))], 3)


def label_lookup(labels):
    return {frame["index"]: frame for frame in labels["frames"]}


def gt_for(observation, frames):
    """The labelled vehicle the detector box belongs to (IoU >= 0.3), or None."""
    frame = frames.get(observation["frame_index"])
    if frame is None:
        return None
    box = observation["box"]
    det = [box["x"], box["y"], box["width"], box["height"]]
    best, best_iou = None, 0.3
    for vehicle in frame["vehicles"]:
        if not vehicle.get("bbox"):
            continue
        score = iou(det, vehicle["bbox"])
        if score >= best_iou:
            best, best_iou = vehicle, score
    return best


def main() -> int:
    ARGS.report.parent.mkdir(parents=True, exist_ok=True)
    phase01 = json.loads(ARGS.phase01_report.read_text())
    east = json.loads(ARGS.east_report.read_text())
    manifest = json.loads((ARGS.footage / "manifest.json").read_text())
    user = get_user_model().objects.get(username=OPERATOR)
    client = Client()
    client.force_login(user)
    report = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "origin": "simulated renders", "per_scenario": {}}
    t0 = time.monotonic()

    cameras = {
        "camera-west": {
            "source_id": phase01["operation"]["source_id"],
            "view_id": phase01["operation"]["source_view_version_id"],
            "executions": {s: v["execution_id"] for s, v in phase01["evaluation"]["per_scenario"].items()},
        },
        "camera-east": {
            "source_id": east["operation"]["source_id"],
            "view_id": east["operation"]["source_view_version_id"],
            "executions": east["executions"],
        },
    }
    replay_layout = json.loads(REPLAY.read_text())["layout"]
    layout_payload = {
        "site_id": phase01["operation"]["site_id"],
        "coordinate_system": {
            "unit": "m",
            "axes": "X: east-west · Z: north-south · Y: height",
            "origin": "Junction centre, on the road surface",
        },
        "layout": {**replay_layout, "data_source": "Simulated footage"},
        "landmarks": manifest["landmarks"],
    }
    layout = call(client, "POST", "/api/junction/layouts", layout_payload, 201, "layout")["layout_version"]
    log(f"Layout version {layout['version']} with {len(manifest['landmarks'])} landmarks.")

    calibrations = {}
    for camera, info in cameras.items():
        refs = json.loads((ARGS.footage / f"reference-points.{camera}.json").read_text())
        body = {
            "source_id": info["source_id"],
            "source_view_version_id": info["view_id"],
            "layout_version_id": layout["id"],
            "reference_points": [{k: p[k] for k in ("landmark_id", "image", "use")} for p in refs["points"]],
        }
        calibration = call(client, "POST", "/api/junction/calibrations", body, 201, f"calibration {camera}")["calibration"]
        calibrations[camera] = calibration
        log(
            f"{camera}: calibration v{calibration['version']} {calibration['status']}, fit rms {calibration['rms_fit_m']} m, "
            f"check rms {calibration['rms_check_m']} m (max {calibration['max_check_m']} m), leave-one-out {calibration['leave_one_out_rms_m']} m"
        )
    report["layout_version_id"] = layout["id"]
    report["calibration"] = {
        camera: {k: c.get(k) for k in ("id", "version", "status", "review_reason", "rms_fit_m", "rms_check_m", "max_check_m", "leave_one_out_rms_m")}
        | {"check_points": c.get("check"), "fit_points": sum(1 for p in c["reference_points"] if p["use"] == "fit")}
        for camera, c in calibrations.items()
    }
    for camera, c in calibrations.items():
        if c["status"] != "valid":
            raise Failure(f"{camera} calibration needs review: {c.get('review_reason')}")

    for scenario in SCENARIOS:
        log(f"Scenario {scenario}")
        row = {}
        west_exec = OperationExecution.objects.get(id=cameras["camera-west"]["executions"][scenario])
        east_exec = OperationExecution.objects.get(id=cameras["camera-east"]["executions"][scenario])
        clock = "Junction common time"
        west_align = call(
            client, "POST", "/api/junction/alignments",
            {"recording_id": str(west_exec.recording_id), "clock_label": clock, "method": "reference"}, 201, "reference clock",
        )["alignment"]
        west_set = call(
            client, "POST", "/api/junction/mappings",
            {"execution_id": str(west_exec.id), "calibration_id": calibrations["camera-west"]["id"], "alignment_id": west_align["id"]},
            (200, 201), "map west",
        )["mapped_set"]
        east_align = call(
            client, "POST", "/api/junction/alignments",
            {
                "recording_id": str(east_exec.recording_id), "clock_label": clock, "method": "track_alignment",
                "reference_mapped_set_id": west_set["id"], "execution_id": str(east_exec.id),
                "calibration_id": calibrations["camera-east"]["id"],
            },
            (201, 400), "align east",
        )
        if "error" in east_align:
            # Not enough shared movement (no vehicle seen by both cameras): fall back to the container
            # creation times. Equal tags do not prove alignment; the report shows the method and its error.
            log(f"  track alignment refused: {east_align['error']}")
            row["clock_refusal"] = east_align["error"]
            east_align = call(
                client, "POST", "/api/junction/alignments",
                {"recording_id": str(east_exec.recording_id), "clock_label": clock, "method": "container_creation_time",
                 "reference_recording_id": str(west_exec.recording_id)},
                201, "container clock",
            )
        east_align = east_align["alignment"]
        true_offset = manifest["true_offsets_seconds"][scenario]["camera-east"]
        row["clock"] = {
            "method": east_align["method"],
            "estimated_offset_seconds": east_align["offset_seconds"],
            "true_offset_seconds": true_offset,
            "error_seconds": round(east_align["offset_seconds"] - true_offset, 3),
            "residual_error_seconds": east_align["residual_error_seconds"],
        }
        log(f"  east clock offset {east_align['offset_seconds']} s (true {true_offset}) ± {east_align['residual_error_seconds']} s via {east_align['method']}")
        east_set = call(
            client, "POST", "/api/junction/mappings",
            {"execution_id": str(east_exec.id), "calibration_id": calibrations["camera-east"]["id"], "alignment_id": east_align["id"]},
            (200, 201), "map east",
        )["mapped_set"]
        match_set = call(
            client, "POST", "/api/junction/match-sets",
            {"mapped_set_ids": [west_set["id"], east_set["id"]], "name": f"{scenario} · west + east (simulated)"},
            201, "match set",
        )["match_set"]

        # -- mapping error and track -> labelled vehicle -------------------------------------------------
        track_gt = {}
        mapping = {}
        for camera, mapped in (("camera-west", west_set), ("camera-east", east_set)):
            detail = call(client, "GET", f"/api/junction/mappings/{mapped['id']}", what="mapping detail")["mapped_set"]
            labels = json.loads((ARGS.footage / f"{scenario}.{camera}.v0.labels.json").read_text())
            frames = label_lookup(labels)
            errors, votes = [], {}
            for obs in detail["observations"]:
                gt = gt_for(obs, frames)
                if gt is None:
                    continue
                errors.append(math.dist(obs["road"], [gt["world"]["x"], gt["world"]["z"]]))
                votes.setdefault(obs["track_id"], {}).setdefault(gt["id"], 0)
                votes[obs["track_id"]][gt["id"] ] += 1
            for track, counts in votes.items():
                track_gt[(mapped["source_id"], track)] = max(counts, key=counts.get)
            mapping[camera] = {
                "observations": len(detail["observations"]),
                "rejected": len(detail["rejected"]),
                "rejected_by_reason": detail["stats"].get("rejected_by_reason"),
                "matched_to_labels": len(errors),
                "error_m": {"median": pct(errors, 0.5), "p90": pct(errors, 0.9), "max": pct(errors, 1.0)},
            }
            log(f"  {camera}: {len(detail['observations'])} mapped, {len(detail['rejected'])} rejected, error median {pct(errors, 0.5)} m p90 {pct(errors, 0.9)} m")
        row["mapping"] = mapping

        # -- matching quality ---------------------------------------------------------------------------
        false_matches, correct_matches = 0, 0
        for group in match_set["groups"]:
            ids = {track_gt.get((m["source_id"], m["track_id"])) for m in group["members"]}
            ids.discard(None)
            if len(ids) > 1:
                false_matches += 1
            elif len(ids) == 1:
                correct_matches += 1
        start, end = match_set["time_range"]["start"], match_set["time_range"]["end"]
        steps = duplicates = unmatched = snapshots = future = 0
        vehicle_presence = 0
        t = start
        while t <= end + 1e-9:
            snap = call(client, "GET", f"/api/junction/match-sets/{match_set['id']}/snapshot?t={t:.3f}", what="snapshot")
            snapshots += 1
            seen = {}
            for vehicle in snap["vehicles"]:
                for source in vehicle["sources"]:
                    if source["common_t"] > t + 1e-6:
                        future += 1
                gt_ids = {track_gt.get((s["source_id"], s["track_id"])) for s in vehicle["sources"]} - {None}
                for gt_id in gt_ids:
                    seen.setdefault(gt_id, []).append(vehicle)
            for gt_id, vehicles in seen.items():
                vehicle_presence += 1
                if len(vehicles) > 1:
                    duplicates += 1
                    if all(v["status"] != "matched" for v in vehicles):
                        unmatched += 1
            steps += 1
            t += ARGS.snapshot_step
        row["matching"] = {
            "match_set_id": match_set["id"],
            "groups": len(match_set["groups"]),
            "correct_groups": correct_matches,
            "false_matches": false_matches,
            "uncertain": len(match_set.get("uncertain") or []),
            "unmatched_tracks": len(match_set.get("unmatched") or []),
            "snapshots": snapshots,
            "vehicle_presences": vehicle_presence,
            "duplicate_vehicle_presences": duplicates,
            "unmatched_cross_camera_presences": unmatched,
            "future_observations_in_snapshots": future,
        }
        log(
            f"  match: {len(match_set['groups'])} groups ({false_matches} false), {row['matching']['uncertain']} uncertain, "
            f"duplicates {duplicates}/{vehicle_presence} presences, future obs {future}"
        )
        cams = call(client, "GET", f"/api/junction/match-sets/{match_set['id']}", what="match set detail")["cameras"]
        row["cameras"] = [{"name": c["name"], "time_range": c.get("time_range"), "rejected_by_reason": c.get("rejected_by_reason")} for c in cams]
        report["per_scenario"][scenario] = row

    report["runtime_seconds"] = round(time.monotonic() - t0, 1)
    ARGS.report.write_text(json.dumps(report, indent=2, default=str))
    write_markdown(report, ARGS.report.with_name("report.md"))
    log(f"Report written to {ARGS.report}")
    return 0


def write_markdown(report, path: Path) -> None:
    lines = ["# Junction Zero phase 03: two simulated cameras on one road plane", "", f"Generated {report['generated_at']}. Simulated renders only.", "", "## Calibration", ""]
    lines += ["| Camera | Status | Fit points | Fit RMS (m) | Check RMS (m) | Check max (m) | Leave-one-out RMS (m) |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for camera, c in report["calibration"].items():
        lines.append(f"| {camera} | {c['status']} | {c['fit_points']} | {c['rms_fit_m']} | {c['rms_check_m']} | {c['max_check_m']} | {c['leave_one_out_rms_m']} |")
    lines += ["", "## Per scenario", ""]
    lines += [
        "| Scenario | East offset est. / true (s) | ± residual (s) | West error median / p90 (m) | East error median / p90 (m) | Groups (false) | Uncertain | Duplicate presences | Future obs |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for scenario, row in report["per_scenario"].items():
        c, m, w, e = row["clock"], row["matching"], row["mapping"]["camera-west"]["error_m"], row["mapping"]["camera-east"]["error_m"]
        lines.append(
            f"| {scenario} | {c['estimated_offset_seconds']} / {c['true_offset_seconds']} ({c['method']}) | {c['residual_error_seconds']} | "
            f"{w['median']} / {w['p90']} | {e['median']} / {e['p90']} | {m['groups']} ({m['false_matches']}) | {m['uncertain']} | "
            f"{m['duplicate_vehicle_presences']} / {m['vehicle_presences']} | {m['future_observations_in_snapshots']} |"
        )
    path.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Failure as error:
        log(f"FAILED: {error}")
        raise SystemExit(1)
