#!/usr/bin/env python
"""Junction Zero phase 05 on simulated two-camera footage: emergency vehicles and lane states.

For each phase 05 scenario this script drives the APIs with the run's operator account:

1. phase 03: calibrate both cameras, align the east clock (track alignment, or a marked shared event), map, match;
2. phase 05: the versioned lane geometry and junction configuration, then the queue analysis (emergency
   classification with the light-bar check, lane states, obstruction incidents, "likely permitted" suggestions).

It scores the stored results against the simulation:

* emergency classification: ambulance precision and recall per entity, and vans classified as emergency;
* lane states: the same queue rule run on the exact labelled positions is the reference. Detected obstruction
  episodes are matched to reference episodes by vehicle; states are compared each second for vehicles linked to a
  labelled vehicle;
* the scenario expectations: ``signal-queue`` gives normal queues and no obstruction incident.

``--phase03-report`` also runs the queue rule on the phase 03 match sets (``car-breakdown`` should give one
obstruction with vehicles queued behind it; ``normal-traffic`` none).

Usage (from web/)::

    DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_phase05_run.py \\
        --data-home ../../.athena-data-junction-phase01 --footage ../../sample-media/phase05-two-camera \\
        --west-report ../../artifacts/junction-zero-phase05/detection-west.json \\
        --east-report ../../artifacts/junction-zero-phase05/detection-east.json \\
        --phase03-report ../../artifacts/junction-zero-two-camera/phase03/report.json \\
        --report ../../artifacts/junction-zero-phase05/report.json
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import junction_context_common as common

STATE_STEP = 1.0


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-home", required=True)
    parser.add_argument("--footage", required=True, type=Path)
    parser.add_argument("--west-report", required=True, type=Path)
    parser.add_argument("--east-report", required=True, type=Path)
    parser.add_argument("--phase03-report", type=Path)
    parser.add_argument("--phase03-footage", type=Path, help="The phase 03 two-camera folder (labels of the old scenarios).")
    parser.add_argument("--report", required=True, type=Path)
    return parser.parse_args()


ARGS = parse_args()
CLIENT, USER = common.bootstrap(ARGS.data_home, ARGS.report)

from projects.models import AccessIncident, CameraMatchSet, IncidentSuggestion, OperationExecution, QueueAnalysis  # noqa: E402
from projects.operations import queue_rules  # noqa: E402
from projects.operations.lanes import LaneGeometry  # noqa: E402

call, log, Failure = common.call, common.log, common.Failure


def reference_run(labels: dict, geometry: dict, zones: list, signals) -> dict:
    entities = common.reference_entities(labels)
    emergency = {entity.id: {"status": "emergency" if entity.label == "ambulance" else "not_emergency"} for entity in entities}
    start = min(entity.start for entity in entities)
    end = max(entity.end for entity in entities)
    return queue_rules.analyse(entities, start, end, LaneGeometry(geometry), zones, signals, None, emergency)


def by_time(frames: list[dict]) -> dict:
    return {round(frame["t"], 1): frame for frame in frames}


def score_states(analysis: QueueAnalysis, reference: dict, truth: dict) -> dict:
    sources = {vehicle_id: item.get("sources") or [] for vehicle_id, item in analysis.emergency.items()}
    links = {vehicle_id: common.entity_truth(items, truth) for vehicle_id, items in sources.items()}
    reference_frames = by_time(reference["frames"])
    confusion: dict = {}
    agree = total = 0
    next_t = None
    for frame in analysis.frames:
        if next_t is not None and frame["t"] < next_t - 1e-9:
            continue
        next_t = frame["t"] + STATE_STEP
        ref = reference_frames.get(round(frame["t"], 1))
        if ref is None:
            continue
        ref_state = {row["vehicle_id"]: row["state"] for row in ref["vehicles"]}
        for row in frame["vehicles"]:
            gt = links.get(row["vehicle_id"])
            if gt is None or gt not in ref_state:
                continue
            expected = ref_state[gt]
            if expected == "moving" and row["state"] == "moving":
                continue
            confusion.setdefault(expected, {}).setdefault(row["state"], 0)
            confusion[expected][row["state"]] += 1
            total += 1
            agree += expected == row["state"]
    return {"compared": total, "agree": agree, "agreement": round(agree / total, 3) if total else None, "confusion": confusion,
            "linked_entities": sum(1 for value in links.values() if value)}


def score_events(analysis: QueueAnalysis, reference: dict, truth: dict) -> dict:
    sources = {vehicle_id: item.get("sources") or [] for vehicle_id, item in analysis.emergency.items()}
    detected = [{**event, "truth": common.entity_truth(sources.get(event["vehicle_id"], []), truth)} for event in analysis.events]
    expected = reference["events"]
    matched, used = [], set()
    for event in expected:
        hit = next((item for item in detected if item["truth"] == event["vehicle_id"] and id(item) not in used
                    and item["start_t"] <= event["end_t"] + 2.0 and item["end_t"] >= event["start_t"] - 2.0), None)
        if hit is not None:
            used.add(id(hit))
            matched.append({"vehicle": event["vehicle_id"], "reference_raised_t": event["raised_t"], "raised_t": hit["raised_t"],
                            "delay_s": round(hit["raised_t"] - event["raised_t"], 2)})
    false = [item for item in detected if id(item) not in used]
    return {
        "reference": [{"vehicle": e["vehicle_id"], "lane": e["lane"], "raised_t": e["raised_t"], "end_t": e["end_t"],
                       "queue_behind": len(e["queue_behind"])} for e in expected],
        "detected": [{"event_id": e["event_id"], "vehicle": e["truth"], "lane": e["lane"], "raised_t": e["raised_t"],
                      "end_t": e["end_t"], "queue_behind": len(e["queue_behind"])} for e in detected],
        "found": len(matched), "missed": len(expected) - len(matched), "false_alarms": len(false),
        "matches": matched,
    }


def score_emergency(analysis: QueueAnalysis, truth: dict, kinds: dict) -> dict:
    rows = []
    for vehicle_id, item in analysis.emergency.items():
        gt = common.entity_truth(item.get("sources") or [], truth)
        rows.append({"vehicle_id": vehicle_id, "truth": gt, "truth_kind": kinds.get(gt), "status": item["status"],
                     "code": item.get("code"), "reason": item.get("reason"), "light_bar": item.get("evidence", {}).get("light_bar")})
    ambulances = {row["truth"] for row in rows if row["truth_kind"] == "ambulance"}
    flagged = [row for row in rows if row["status"] == "emergency"]
    true_flags = [row for row in flagged if row["truth_kind"] == "ambulance"]
    found = {row["truth"] for row in true_flags}
    return {
        "entities": len(rows),
        "ambulances_in_view": sorted(ambulances),
        "classified_emergency": len(flagged),
        "correct": len(true_flags),
        "precision": round(len(true_flags) / len(flagged), 3) if flagged else None,
        "recall": round(len(found) / len(ambulances), 3) if ambulances else None,
        "vans_classified_emergency": sum(1 for row in flagged if row["truth_kind"] == "van"),
        "unknown": [row for row in rows if row["status"] == "unknown" and row["truth_kind"] in ("ambulance", "van")],
        "ambulance_rows": [row for row in rows if row["truth_kind"] == "ambulance"],
    }


def analyse(match_set_id: str, geometry_row: dict, signals, *, light_bar=True) -> QueueAnalysis:
    body = call(CLIENT, "POST", "/api/junction/queue-analyses",
                {"match_set_id": match_set_id, "lane_geometry_id": geometry_row["id"], "signals": signals, "light_bar": light_bar},
                (200, 201), "queue analysis")
    return QueueAnalysis.objects.get(id=body["analysis"]["id"])


def incidents_for(executions) -> dict:
    rows = AccessIncident.objects.filter(execution_id__in=executions)
    suggestions = IncidentSuggestion.objects.filter(incident__execution_id__in=executions)
    return {
        "lane_obstruction": rows.filter(kind=AccessIncident.KIND_LANE_OBSTRUCTION).count(),
        "blocked_access": rows.filter(kind=AccessIncident.KIND_BLOCKED_ACCESS).count(),
        "likely_permitted_suggestions": [{"incident_id": str(item.incident_id), "track": item.incident.track_id,
                                          "vehicle": item.evidence.get("vehicle_id")} for item in suggestions],
    }


def main() -> int:
    t0 = time.monotonic()
    west = json.loads(ARGS.west_report.read_text())
    east = json.loads(ARGS.east_report.read_text())
    manifest = json.loads((ARGS.footage / "manifest.json").read_text())
    site_id = west["site_id"]
    cameras = {
        "camera-west": {"source_id": west["operation"]["source_id"], "view_id": west["operation"]["source_view_version_id"]},
        "camera-east": {"source_id": east["operation"]["source_id"], "view_id": east["operation"]["source_view_version_id"]},
    }
    report = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "origin": "simulated renders",
              "rule": queue_rules.parameters(), "per_scenario": {}, "phase03_scenarios": {}}
    layout, calibrations = common.layout_and_calibrations(CLIENT, site_id, ARGS.footage, cameras)
    report["calibration"] = {camera: {k: c.get(k) for k in ("id", "status", "rms_fit_m", "rms_check_m")} for camera, c in calibrations.items()}
    geometry_row = call(CLIENT, "POST", "/api/junction/lane-geometries", {"site_id": site_id, "geometry": common.geometry_payload()},
                        201, "lane geometry")["lane_geometry"]
    configuration = call(CLIENT, "GET", "/api/junction/configurations", what="configurations")["default"]
    config_row = call(CLIENT, "POST", "/api/junction/configurations", {"site_id": site_id, "configuration": configuration},
                      201, "configuration")["configuration"]
    report["lane_geometry"] = {"id": geometry_row["id"], "version": geometry_row["version"], "sha256": geometry_row["sha256"]}
    report["configuration"] = {"id": config_row["id"], "version": config_row["version"], "configuration": config_row["configuration"]}
    zones = [zone for zone in layout["layout"]["zones"] if zone.get("state", "protected") == "protected"]
    geometry = common.geometry_payload()

    for scenario, west_exec_id in west["executions"].items():
        log(f"Scenario {scenario}")
        west_exec = OperationExecution.objects.get(id=west_exec_id)
        east_exec = OperationExecution.objects.get(id=east["executions"][scenario])
        true_offset = manifest["true_offsets_seconds"][scenario]["camera-east"]
        made = common.two_camera_set(CLIENT, scenario, west_exec, east_exec, calibrations, ARGS.footage, true_offset)
        log(f"  clock: {made['clock']['how']}, offset {made['clock']['estimated_offset_seconds']} (true {true_offset})")
        truth = common.track_truth(CLIENT, {"camera-west": made["west_set"], "camera-east": made["east_set"]}, ARGS.footage, scenario)
        signals = common.replay(scenario).get("signals")
        analysis = analyse(made["match_set"]["id"], geometry_row, signals)
        west_labels = common.labels_for(ARGS.footage, scenario, "camera-west")
        reference = reference_run(west_labels, geometry, zones, signals)
        row = {
            "match_set_id": made["match_set"]["id"], "analysis_id": str(analysis.id), "clock": made["clock"],
            "stats": analysis.stats, "signals": signals.get("source") if signals else None,
            "emergency": score_emergency(analysis, truth, common.kinds(west_labels)),
            "detection": common.detection_scores(CLIENT, {"camera-west": made["west_set"], "camera-east": made["east_set"]}, ARGS.footage, scenario),
            "events": score_events(analysis, reference, truth),
            "states": score_states(analysis, reference, truth),
            "reference_stats": reference["stats"],
            "incidents": incidents_for([west_exec.id, east_exec.id]),
        }
        report["per_scenario"][scenario] = row
        log(f"  emergency: {row['emergency']['correct']}/{row['emergency']['classified_emergency']} correct, recall {row['emergency']['recall']}; "
            f"obstructions found {row['events']['found']}, missed {row['events']['missed']}, false {row['events']['false_alarms']}; "
            f"state agreement {row['states']['agreement']} over {row['states']['compared']}")

    if ARGS.phase03_report and ARGS.phase03_footage:
        phase03 = json.loads(ARGS.phase03_report.read_text())
        for scenario, item in phase03["per_scenario"].items():
            match_set_id = item["matching"]["match_set_id"]
            match_set = CameraMatchSet.objects.get(id=match_set_id)
            analysis = analyse(str(match_set.id), geometry_row, None)
            west_labels = common.labels_for(ARGS.phase03_footage, scenario, "camera-west")
            reference = reference_run(west_labels, geometry, zones, None)
            mapped = {f"camera-{'west' if index == 0 else 'east'}": {"id": mapped_id}
                      for index, mapped_id in enumerate(match_set.mapped_set_ids)}
            truth = common.track_truth(CLIENT, mapped, ARGS.phase03_footage, scenario)
            report["phase03_scenarios"][scenario] = {
                "match_set_id": match_set_id, "analysis_id": str(analysis.id), "stats": analysis.stats,
                "events": score_events(analysis, reference, truth), "states": score_states(analysis, reference, truth),
                "reference_stats": reference["stats"],
            }
            log(f"Phase 03 {scenario}: {len(analysis.events)} obstruction(s), reference {len(reference['events'])}")
    report["runtime_seconds"] = round(time.monotonic() - t0, 1)
    ARGS.report.write_text(json.dumps(report, indent=2, default=str))
    write_markdown(report, ARGS.report.with_suffix(".md"))
    log(f"Report written to {ARGS.report}")
    return 0


def write_markdown(report: dict, path: Path) -> None:
    lines = ["# Junction Zero phase 05: emergency vehicles and lane states", "",
             f"Generated {report['generated_at']}. Simulated renders only. Rule {report['rule']['rule_version']}.", "",
             "## Emergency vehicles", "",
             "| Scenario | Ambulances in view | Classified emergency (correct) | Precision | Recall | Vans as emergency |",
             "| --- | --- | --- | --- | --- | --- |"]
    for scenario, row in report["per_scenario"].items():
        e = row["emergency"]
        lines.append(f"| `{scenario}` | {len(e['ambulances_in_view'])} | {e['classified_emergency']} ({e['correct']}) | {e['precision']} | {e['recall']} | {e['vans_classified_emergency']} |")
    lines += ["", "Ambulance boxes per camera (IoU 0.5, mapped observations):", "",
              "| Scenario | Camera | Correct | False | Missed | Precision | Recall | Ambulance as van | Van as ambulance |",
              "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for scenario, row in report["per_scenario"].items():
        for camera, d in row["detection"].items():
            lines.append(f"| `{scenario}` | {camera} | {d['ambulance_boxes_correct']} | {d['false_ambulance_boxes']} | {d['missed_ambulance_boxes']} | {d['precision']} | {d['recall']} | {d['ambulance_labelled_van']} | {d['van_labelled_ambulance']} |")
    lines += ["", "## Lane states", "",
              "| Scenario | Clock | Obstructions: reference / found / missed / false | State agreement (compared) | Lane obstruction incidents | Suggestions |",
              "| --- | --- | --- | --- | --- | --- |"]
    for scenario, row in {**report["per_scenario"], **report["phase03_scenarios"]}.items():
        ev, st = row["events"], row["states"]
        clock = row.get("clock", {}).get("method", "phase 03 set")
        incidents = row.get("incidents", {})
        lines.append(f"| `{scenario}` | {clock} | {len(ev['reference'])} / {ev['found']} / {ev['missed']} / {ev['false_alarms']} | "
                     f"{st['agreement']} ({st['compared']}) | {incidents.get('lane_obstruction', '—')} | {len(incidents.get('likely_permitted_suggestions', [])) if incidents else '—'} |")
    lines += ["", "State confusion (reference state → detected state counts), per scenario:", ""]
    for scenario, row in {**report["per_scenario"], **report["phase03_scenarios"]}.items():
        lines.append(f"- `{scenario}`: {json.dumps(row['states']['confusion'])}")
    path.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
