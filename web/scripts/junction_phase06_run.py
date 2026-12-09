#!/usr/bin/env python
"""Junction Zero phase 06 on simulated two-camera footage: queue forecasts, zones at risk, emergency arrival.

Runs the forecast analysis on each phase 05 queue analysis (with the phase 05 junction configuration) and scores it:

* spillback: the reference time is when the queue rear, run through the same queue rule on the exact labelled
  positions, first reaches the protected zone. Forecast error = predicted reach time at the warning minus the
  reference time; lead time = reference time minus the warning time. A warning with no reference reach is a false
  alarm; a reference reach with no warning before it is missed;
* zones at risk: lead time of each at-risk episode before the phase 01 blocked-access incident of that zone;
* emergency access: arrival error against the reference time the ambulance enters the zone (the render's event).

Part D: with ``--phase03-report`` it also aligns the phase 03 ``car-breakdown`` east clock with a marked shared
event and writes a phase 03 style report with that match set, so junction_phase04_run.py can score the conflict
rule with an aligned clock.

Usage (from web/)::

    DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_phase06_run.py \\
        --data-home ../../.athena-data-junction-phase01 --footage ../../sample-media/phase05-two-camera \\
        --phase05-report ../../artifacts/junction-zero-phase05/report.json \\
        --report ../../artifacts/junction-zero-phase06/report.json
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import junction_context_common as common


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-home", required=True)
    parser.add_argument("--footage", required=True, type=Path)
    parser.add_argument("--phase05-report", type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--phase03-report", type=Path, help="Two-camera phase 03 report (Part D clock).")
    parser.add_argument("--phase03-footage", type=Path)
    parser.add_argument("--part-d-only", action="store_true", help="Only align the car-breakdown clock (Part D).")
    parser.add_argument("--phase03-east-report", type=Path)
    parser.add_argument("--aligned-phase03-report", type=Path)
    return parser.parse_args()


ARGS = parse_args()
CLIENT, USER = common.bootstrap(ARGS.data_home, ARGS.report)

from projects.models import AccessIncident, ForecastAnalysis, OperationExecution, QueueAnalysis  # noqa: E402
from projects.operations import forecast_analysis, queue_rules  # noqa: E402
from projects.operations.lanes import LaneGeometry  # noqa: E402

call, log, Failure = common.call, common.log, common.Failure


def in_rect(point, zone) -> bool:
    return queue_rules.in_rect(point, zone)


def reference(labels, geometry, zones, signals, configuration):
    entities = common.reference_entities(labels)
    emergency = {entity.id: {"status": "emergency" if entity.label == "ambulance" else "not_emergency"} for entity in entities}
    start = min(entity.start for entity in entities)
    end = max(entity.end for entity in entities)
    queue = queue_rules.analyse(entities, start, end, LaneGeometry(geometry), zones, signals, None, emergency)
    forecast = forecast_analysis.analyse(queue["frames"], entities, LaneGeometry(geometry), zones, configuration)
    return queue, forecast


def reach_times(frames, zones) -> dict:
    """First time a queue's rear (two or more vehicles) is inside each protected zone: {zone_id: (t, lane)}."""
    out = {}
    for frame in frames:
        for item in frame["queues"]:
            if not item["is_queue"]:
                continue
            for zone in zones:
                if zone["id"] not in out and in_rect(item["rear"], zone):
                    out[zone["id"]] = (frame["t"], item["lane"])
    return out


def score_spillback(forecast: ForecastAnalysis, reaches: dict) -> dict:
    rows, used = [], set()
    for warning in forecast.spillback_warnings:
        reach = reaches.get(warning["zone_id"])
        predicted = warning["forecast_at_raise"].get("predicted_reach_t")
        row = {"warning_id": warning["warning_id"], "lane": warning["lane"], "zone": warning["zone_id"],
               "raised_t": warning["raised_t"], "end_t": warning["end_t"], "end_reason": warning["end_reason"],
               "forecast_at_raise": warning["forecast_at_raise"].get("label"), "predicted_reach_t": predicted}
        if reach is not None and warning["raised_t"] <= reach[0] + 1e-9:
            used.add(warning["zone_id"])
            row.update({"verdict": "correct", "reference_reach_t": reach[0], "lead_time_s": round(reach[0] - warning["raised_t"], 2),
                        "forecast_error_s": None if predicted is None else round(predicted - reach[0], 2)})
        elif reach is not None:
            row.update({"verdict": "late", "reference_reach_t": reach[0]})
        else:
            row.update({"verdict": "false_alarm"})
        rows.append(row)
    missed = [{"zone": zone_id, "reference_reach_t": value[0], "lane": value[1]} for zone_id, value in reaches.items() if zone_id not in used]
    return {"warnings": rows, "reference_reaches": {k: v[0] for k, v in reaches.items()}, "missed": missed,
            "false_alarms": sum(1 for row in rows if row["verdict"] == "false_alarm"),
            "correct": sum(1 for row in rows if row["verdict"] == "correct")}


def blocked_access_times(executions, offsets) -> list:
    out = []
    for incident in AccessIncident.objects.filter(execution_id__in=executions, kind=AccessIncident.KIND_BLOCKED_ACCESS):
        offset = offsets.get(str(incident.execution_id), 0.0)
        out.append({"incident_id": str(incident.id), "zone_id": incident.zone_id, "track": incident.track_id,
                    "stopped_since_t": round(incident.stopped_since_pts + offset, 2), "candidate_t": round(incident.candidate_pts + offset, 2)})
    return sorted(out, key=lambda row: row["candidate_t"])


def score_risks(forecast: ForecastAnalysis, blocked: list) -> dict:
    rows = []
    for risk in forecast.risks:
        before = [item for item in blocked if item["stopped_since_t"] >= risk["start_t"] - 1e-9]
        first = before[0] if before else None
        rows.append({"risk_id": risk["risk_id"], "zone": risk["zone_id"], "start_t": risk["start_t"], "end_t": risk.get("end_t"),
                     "causes": [cause["cause"] for cause in risk["causes"]], "measured_blocked_t": risk.get("blocked_t"),
                     "lead_before_measured_block_s": risk.get("lead_time_s"),
                     "phase01_incident_stopped_t": first["stopped_since_t"] if first else None,
                     "lead_before_phase01_incident_s": round(first["candidate_t"] - risk["start_t"], 2) if first else None})
    return {"episodes": rows, "phase01_blocked_access": blocked}


def score_emergency(forecast: ForecastAnalysis, labels: dict) -> dict:
    entries = {}
    for event in labels.get("events") or []:
        if event["type"] == "in_zone" and event["kind"] == "ambulance":
            entries.setdefault(event["vehicle_id"], event["start_seconds"])
    rows = []
    for warning in forecast.emergency_warnings:
        predicted = warning.get("predicted_arrival_t")
        actual = min(entries.values()) if entries else None
        rows.append({"warning_id": warning["warning_id"], "raised_t": warning["raised_t"], "zone_state": warning["zone_state_at_raise"],
                     "arrival_at_raise": warning["arrival_at_raise"], "predicted_arrival_t": predicted, "reference_entry_t": actual,
                     "arrival_error_s": None if predicted is None or actual is None else round(predicted - actual, 2),
                     "lead_time_s": None if actual is None else round(actual - warning["raised_t"], 2),
                     "assumption": warning.get("assumption")})
    unknown_paths = forecast.stats.get("unknown_paths")
    return {"warnings": rows, "reference_entries": entries, "unknown_path_evaluations": unknown_paths,
            "missed": [vid for vid, t in entries.items() if not any(row["raised_t"] <= t for row in rows)]}


def part_d(report: dict) -> None:
    """Align the car-breakdown east clock from a marked shared event and write a phase 03 style report."""
    phase03 = json.loads(ARGS.phase03_report.read_text())
    east = json.loads(ARGS.phase03_east_report.read_text())
    scenario = "car-breakdown"
    from projects.models import CameraMatchSet

    old = CameraMatchSet.objects.get(id=phase03["per_scenario"][scenario]["matching"]["match_set_id"])
    east_exec = OperationExecution.objects.get(id=east["executions"][scenario])
    west_exec = next(m.execution for m in old.mapped_sets.select_related("execution") if m.execution_id != east_exec.id)
    calibrations = {camera: {"id": value["id"]} for camera, value in phase03["calibration"].items()}
    manifest = json.loads((ARGS.phase03_footage / "manifest.json").read_text())
    made = common.two_camera_set(CLIENT, scenario, west_exec, east_exec, calibrations, ARGS.phase03_footage,
                                 manifest["true_offsets_seconds"][scenario]["camera-east"], force_manual=True)
    aligned = json.loads(json.dumps(phase03))
    aligned["per_scenario"][scenario]["matching"]["match_set_id"] = made["match_set"]["id"]
    aligned["per_scenario"][scenario]["clock"] = made["clock"]
    aligned["per_scenario"][scenario]["clock_refusal"] = None
    aligned["note"] = "car-breakdown: east clock from a marked shared event (phase 06 Part D); other scenarios as phase 03."
    ARGS.aligned_phase03_report.write_text(json.dumps(aligned, indent=2))
    report["part_d"] = {"car_breakdown_match_set_id": made["match_set"]["id"], "clock": made["clock"],
                        "aligned_phase03_report": str(ARGS.aligned_phase03_report)}
    log(f"Part D: car-breakdown east clock {made['clock']['estimated_offset_seconds']} s (true "
        f"{made['clock']['true_offset_seconds']}) ± {made['clock']['residual_error_seconds']} via {made['clock']['how']}")


def main() -> int:
    t0 = time.monotonic()
    report = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "origin": "simulated renders", "per_scenario": {}}
    if ARGS.part_d_only:
        part_d(report)
        ARGS.report.write_text(json.dumps(report, indent=2, default=str))
        return 0
    phase05 = json.loads(ARGS.phase05_report.read_text())
    configuration_id = phase05["configuration"]["id"]
    configuration = phase05["configuration"]["configuration"]
    geometry = common.geometry_payload()
    for scenario, row in phase05["per_scenario"].items():
        queue = QueueAnalysis.objects.select_related("match_set").get(id=row["analysis_id"])
        body = call(CLIENT, "POST", "/api/junction/forecast-analyses",
                    {"queue_analysis_id": str(queue.id), "configuration_id": configuration_id}, (200, 201), "forecast")
        forecast = ForecastAnalysis.objects.get(id=body["analysis"]["id"])
        report.setdefault("rule_version", forecast.rule_version)
        report.setdefault("parameters", forecast.parameters)
        zones = queue.inputs["zones"]
        labels = common.labels_for(ARGS.footage, scenario, "camera-west")
        ref_queue, ref_forecast = reference(labels, geometry, zones, queue.inputs.get("signals"), configuration)
        members = list(queue.match_set.mapped_sets.select_related("alignment"))
        offsets = {str(m.execution_id): float(m.alignment.offset_seconds) for m in members}
        result = {
            "forecast_id": str(forecast.id), "stats": forecast.stats,
            "spillback": score_spillback(forecast, reach_times(ref_queue["frames"], zones)),
            "reference_rule_on_truth": {"spillback_warnings": [{k: w[k] for k in ("warning_id", "lane", "zone_id", "raised_t", "end_t")}
                                                               for w in ref_forecast["spillback_warnings"]],
                                        "emergency_warnings": [{k: w[k] for k in ("warning_id", "vehicle_id", "zone_id", "raised_t")}
                                                               for w in ref_forecast["emergency_warnings"]],
                                        "risks": [{k: r.get(k) for k in ("risk_id", "zone_id", "start_t", "blocked_t", "lead_time_s")}
                                                  for r in ref_forecast["risks"]]},
            "risks": score_risks(forecast, blocked_access_times(list(offsets), offsets)),
            "emergency": score_emergency(forecast, labels),
            "incidents": {
                "queue_spillback_risk": AccessIncident.objects.filter(execution_id__in=list(offsets), kind=AccessIncident.KIND_QUEUE_SPILLBACK_RISK).count(),
                "emergency_access_conflict": AccessIncident.objects.filter(execution_id__in=list(offsets), kind=AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT).count(),
            },
        }
        report["per_scenario"][scenario] = result
        log(f"{scenario}: spillback {result['spillback']['correct']} correct, {result['spillback']['false_alarms']} false, "
            f"{len(result['spillback']['missed'])} missed; risks {len(result['risks']['episodes'])}; "
            f"emergency warnings {len(result['emergency']['warnings'])}")
    if ARGS.phase03_report and ARGS.aligned_phase03_report:
        part_d(report)
    report["runtime_seconds"] = round(time.monotonic() - t0, 1)
    ARGS.report.write_text(json.dumps(report, indent=2, default=str))
    write_markdown(report, ARGS.report.with_suffix(".md"))
    log(f"Report written to {ARGS.report}")
    return 0


def write_markdown(report: dict, path: Path) -> None:
    lines = ["# Junction Zero phase 06: queue forecasts, zones at risk and emergency arrival", "",
             f"Generated {report['generated_at']}. Simulated renders only. Rules {report.get('rule_version')}.", "",
             "## Spillback warnings", "",
             "| Scenario | Warnings (correct) | False alarms | Missed | Lead time (s) | Forecast error (s) |", "| --- | --- | --- | --- | --- | --- |"]
    for scenario, row in report["per_scenario"].items():
        s = row["spillback"]
        leads = [str(w.get("lead_time_s")) for w in s["warnings"] if w["verdict"] == "correct"]
        errors = [str(w.get("forecast_error_s")) for w in s["warnings"] if w["verdict"] == "correct"]
        lines.append(f"| `{scenario}` | {len(s['warnings'])} ({s['correct']}) | {s['false_alarms']} | {len(s['missed'])} | {', '.join(leads) or '—'} | {', '.join(errors) or '—'} |")
    lines += ["", "## Zones at risk", "", "| Scenario | Episode | Causes | Start (s) | Lead before measured block (s) | Lead before phase 01 incident (s) |",
              "| --- | --- | --- | --- | --- | --- |"]
    for scenario, row in report["per_scenario"].items():
        for item in row["risks"]["episodes"]:
            lines.append(f"| `{scenario}` | {item['risk_id']} | {', '.join(item['causes'])} | {item['start_t']} | {item['lead_before_measured_block_s']} | {item['lead_before_phase01_incident_s']} |")
    lines += ["", "## Emergency access warnings", "", "| Scenario | Warning | Raised (s) | Zone | Predicted arrival (s) | Reference entry (s) | Error (s) | Lead (s) |",
              "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for scenario, row in report["per_scenario"].items():
        for item in row["emergency"]["warnings"]:
            lines.append(f"| `{scenario}` | {item['warning_id']} | {item['raised_t']} | {item['zone_state']} | {item['predicted_arrival_t']} | {item['reference_entry_t']} | {item['arrival_error_s']} | {item['lead_time_s']} |")
        if row["emergency"]["missed"]:
            lines.append(f"| `{scenario}` | missed: {', '.join(row['emergency']['missed'])} | | | | | | |")
    if "part_d" in report:
        clock = report["part_d"]["clock"]
        lines += ["", "## Part D: car-breakdown clock", "",
                  f"East clock {clock['estimated_offset_seconds']} s (true {clock['true_offset_seconds']} s) ± {clock['residual_error_seconds']} s via {clock['how']}."]
    path.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
