#!/usr/bin/env python
"""Junction Zero phase 04 on simulated two-camera footage: run the conflict rule and score it.

For each phase 03 match set this script runs the possible-conflict rule through the JSON API, then scores the
warnings against reference conflict intervals made from the exact simulated labels:

* reference: at each labelled time, both vehicles move on at their true velocity (from the labels) for the
  same horizon with the same assumed outlines; a reference conflict is a predicted gap at or below the gap
  threshold while the gap closes, with no uncertainty margin. Intervals shorter than the warning's evidence
  time are reported as brief and are not counted as missed;
* a warning is correct when its two vehicles are the two labelled vehicles of a reference interval that
  overlaps it (1 s tolerance); otherwise it is a false alarm;
* lead time: the reference's predicted closest-approach time minus the warning time (source time of the
  reference camera, which is the common clock).

It then runs the operator demonstration on the first approaching-conflict warning: acknowledge, confirm, record a
response, mark clearance pending and confirm clearance at the observed clear time.

Usage (from web/)::

    DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_phase04_run.py \
        --data-home ../../.athena-data-junction-phase01 \
        --footage ../examples/junction-zero/simulated-footage \
        --phase03-report ../../artifacts/junction-zero-phase03/report.json \
        --report ../../artifacts/junction-zero-phase04/report.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WEB))


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-home", required=True)
    parser.add_argument("--footage", required=True, type=Path)
    parser.add_argument("--phase03-report", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--skip-demonstration", action="store_true")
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

from projects.models import AccessIncident  # noqa: E402
from projects.operations import conflict_rules as rules  # noqa: E402

OPERATOR = "junction-phase01-operator"
SCENARIOS = ("normal-traffic", "approaching-conflict", "blocked-access", "permitted-stop", "car-breakdown")
LOG = ARGS.report.with_name("run.log")
MATCH_TOLERANCE = 1.0
IDENTIFY_DISTANCE = 4.0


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


# --- reference from the exact labels ------------------------------------------------------------------------------


def label_series(labels):
    series = {}
    kinds = {}
    for frame in labels["frames"]:
        t = round(frame["time_seconds"], 1)
        for vehicle in frame["vehicles"]:
            series.setdefault(vehicle["id"], {})[t] = (vehicle["world"]["x"], vehicle["world"]["z"])
            kinds[vehicle["id"]] = vehicle["kind"]
    return series, kinds


def _velocity(track, t):
    earlier = round(t - 0.5, 1)
    if earlier not in track:
        return None
    return ((track[t][0] - track[earlier][0]) / 0.5, (track[t][1] - track[earlier][1]) / 0.5)


def _heading(track, t, velocity):
    if math.hypot(*velocity) >= rules.trajectories.STATIONARY_SPEED:
        return math.atan2(velocity[1], velocity[0])
    for back in range(1, 600):
        earlier = round(t - back * 0.1, 1)
        if earlier not in track:
            return None
        dx, dz = track[t][0] - track[earlier][0], track[t][1] - track[earlier][1]
        if math.hypot(dx, dz) >= 0.5:
            return math.atan2(dz, dx)
    return None


def reference_intervals(labels):
    """{(id_a, id_b): [{"from", "to", "closest_at"}]} from exact positions and velocities."""
    series, kinds = label_series(labels)
    times = sorted({t for track in series.values() for t in track})
    hits = {}
    steps = int(round(rules.HORIZON_SECONDS / rules.HORIZON_STEP))
    for t in times:
        present = sorted(key for key, track in series.items() if t in track)
        for i, a in enumerate(present):
            for b in present[i + 1 :]:
                va, vb = _velocity(series[a], t), _velocity(series[b], t)
                if va is None or vb is None:
                    continue
                if math.hypot(*va) < rules.trajectories.STATIONARY_SPEED and math.hypot(*vb) < rules.trajectories.STATIONARY_SPEED:
                    continue
                ha, hb = _heading(series[a], t, va), _heading(series[b], t, vb)
                pa, pb = series[a][t], series[b][t]
                gaps = []
                for index in range(steps + 1):
                    tau = index * rules.HORIZON_STEP
                    sa = rules.shape((pa[0] + va[0] * tau, pa[1] + va[1] * tau), ha, kinds[a])
                    sb = rules.shape((pb[0] + vb[0] * tau, pb[1] + vb[1] * tau), hb, kinds[b])
                    gaps.append(rules.gap(sa, sb))
                best = min(range(len(gaps)), key=lambda index: gaps[index])
                if gaps[best] <= rules.GAP_THRESHOLD and gaps[0] - gaps[best] >= rules.CLOSING_METRES:
                    hits.setdefault((a, b), []).append((t, t + best * rules.HORIZON_STEP))
    intervals = {}
    for pair, rows in hits.items():
        merged = []
        for t, closest in rows:
            if merged and t - merged[-1]["to"] <= 0.15:
                merged[-1]["to"] = t
                merged[-1]["closest_at"] = min(merged[-1]["closest_at"], closest)
            else:
                merged.append({"from": t, "to": t, "closest_at": closest})
        for row in merged:
            row["duration"] = round(row["to"] - row["from"] + 0.1, 2)
            row["warnable"] = row["duration"] >= rules.START_SECONDS - 1e-9
            row["closest_at"] = round(row["closest_at"], 2)
        intervals[pair] = merged
    return intervals, series


def identify(position, t, series):
    t = round(t, 1)
    best, distance = None, IDENTIFY_DISTANCE
    for key, track in series.items():
        if t not in track:
            continue
        value = math.dist(position, track[t])
        if value < distance:
            best, distance = key, value
    return best, (round(distance, 2) if best else None)


def score(analysis, intervals, series):
    warnings = []
    used = set()
    for warning in analysis["warnings"]:
        detail = None
        vehicles = []
        # The stored decision evidence holds each vehicle's estimated position at the warning time.
        stored = warning.get("_decision_vehicles") or []
        for vehicle in stored:
            if vehicle.get("status") == "ok":
                vehicles.append(identify(vehicle["position"], warning["warning_t"], series))
            else:
                vehicles.append((None, None))
        ids = tuple(sorted(item[0] for item in vehicles if item[0]))
        verdict = "false_alarm"
        reason = "the vehicles could not be identified in the labels"
        if len(ids) == 2 and ids[0] == ids[1]:
            reason = "both estimates are the same labelled vehicle"
        elif len(ids) == 2:
            reason = "the labelled vehicles have no reference conflict then"
            for index, row in enumerate(intervals.get(ids, [])):
                if warning["first_conflict_t"] - MATCH_TOLERANCE <= row["to"] and row["from"] <= warning["end_t"] + MATCH_TOLERANCE:
                    verdict = "correct"
                    reason = ""
                    used.add((ids, index))
                    detail = {
                        "reference": row,
                        "delay_after_reference_onset_s": round(warning["warning_t"] - row["from"], 2),
                        "lead_time_s": round(row["closest_at"] - warning["warning_t"], 2),
                    }
                    break
        warnings.append(
            {
                "warning_id": warning["warning_id"],
                "labels": warning["labels"],
                "identified_as": [item[0] for item in vehicles],
                "identify_distance_m": [item[1] for item in vehicles],
                "first_conflict_t": warning["first_conflict_t"],
                "warning_t": warning["warning_t"],
                "end_t": warning["end_t"],
                "observed_clear_from_t": warning["clearance"]["observed_clear_from_t"],
                "incident_id": (warning.get("incident") or {}).get("id"),
                "verdict": verdict,
                "reason": reason,
                **(detail or {}),
            }
        )
    reference_rows = []
    for pair, rows in sorted(intervals.items()):
        for index, row in enumerate(rows):
            reference_rows.append(
                {"pair": list(pair), **row, "found": (pair, index) in used}
            )
    warnable = [row for row in reference_rows if row["warnable"]]
    return {
        "warnings": warnings,
        "reference": reference_rows,
        "reference_conflicts": len(warnable),
        "brief_reference_conflicts": len(reference_rows) - len(warnable),
        "found": sum(1 for row in warnable if row["found"]),
        "missed": sum(1 for row in warnable if not row["found"]),
        "false_alarms": sum(1 for row in warnings if row["verdict"] == "false_alarm"),
        "correct_warnings": sum(1 for row in warnings if row["verdict"] == "correct"),
        "incidents": len({row["incident_id"] for row in warnings if row["incident_id"]}),
    }


def demonstrate(client, incident_id):
    steps = []

    def act(action, **extra):
        incident = AccessIncident.objects.get(pk=incident_id)
        response = client.post(
            f"/api/access-incidents/{incident_id}/actions",
            data=json.dumps({"action": action, "expected_revision": incident.revision, **extra}),
            content_type="application/json",
        )
        steps.append({"action": action, "status": response.status_code, "error": (response.json() or {}).get("error")})
        return response

    incident = AccessIncident.objects.get(pk=incident_id)
    if incident.state == AccessIncident.CLOSED:
        return {"skipped": "already closed by an earlier run", "steps": []}
    clear = incident.current_clearance().get("observed_clear_from_pts")
    act("acknowledge")
    act("confirm")
    act("record_response", reason="Simulated response: site team told the van driver to give way.")
    act("mark_clearance_pending")
    if clear is not None:
        early = act("confirm_clearance", source_pts=round(clear - 1.0, 1))
        steps[-1]["expected"] = "refused before the observed clear time"
        steps[-1]["refused"] = early.status_code == 409
        act("confirm_clearance", source_pts=round(clear, 1))
    return {"steps": steps, "observed_clear_from_pts": clear}


def main() -> int:
    ARGS.report.parent.mkdir(parents=True, exist_ok=True)
    LOG.write_text("")
    started = time.time()
    phase03 = json.loads(ARGS.phase03_report.read_text())
    user = get_user_model().objects.get(username=OPERATOR)
    client = Client()
    client.force_login(user)
    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "origin": "simulated renders",
        "rule": rules.parameters(),
        "per_scenario": {},
    }
    demo_incident = None
    for scenario in SCENARIOS:
        match_id = phase03["per_scenario"][scenario]["matching"]["match_set_id"]
        log(f"{scenario}: running the conflict rule on match set {match_id}")
        data = call(client, "POST", "/api/junction/conflict-analyses", {"match_set_id": match_id}, what=f"{scenario} analysis")
        analysis = data["analysis"]
        from projects.models import ConflictAnalysis

        stored = ConflictAnalysis.objects.get(pk=analysis["id"])
        by_id = {warning["warning_id"]: warning for warning in stored.warnings}
        for warning in analysis["warnings"]:
            warning["_decision_vehicles"] = by_id[warning["warning_id"]]["decision_evidence"]["vehicles"]
        labels = json.loads((ARGS.footage / f"{scenario}.camera-west.v0.labels.json").read_text())
        intervals, series = reference_intervals(labels)
        scored = score(analysis, intervals, series)
        clock = phase03["per_scenario"][scenario].get("clock") or {}
        report["per_scenario"][scenario] = {
            "analysis_id": analysis["id"],
            "match_set_id": match_id,
            "created": data["created"],
            "clock": clock,
            "clock_refusal": phase03["per_scenario"][scenario].get("clock_refusal"),
            "pair_evaluations": analysis["stats"]["pair_evaluations"],
            "unknown_reasons": analysis["stats"]["unknown_reasons"],
            "excluded_reasons": analysis["stats"]["excluded_reasons"],
            **scored,
        }
        log(
            f"{scenario}: {len(analysis['warnings'])} warnings, {scored['correct_warnings']} correct, "
            f"{scored['false_alarms']} false alarms; reference {scored['reference_conflicts']} "
            f"(+{scored['brief_reference_conflicts']} brief), missed {scored['missed']}"
        )
        if scenario == "approaching-conflict":
            correct = [row for row in scored["warnings"] if row["verdict"] == "correct" and row["incident_id"]]
            if correct:
                demo_incident = correct[0]["incident_id"]
    if demo_incident and not ARGS.skip_demonstration:
        log(f"demonstration on incident {demo_incident}")
        report["demonstration"] = {"incident_id": demo_incident, **demonstrate(client, demo_incident)}
        fresh = Client()
        fresh.force_login(user)
        detail = call(fresh, "GET", f"/api/access-incidents/{demo_incident}", what="demonstration incident")["incident"]
        report["demonstration"]["final_state"] = detail["state"]
        report["demonstration"]["history"] = [row["action"] for row in detail["actions"]]
        reproduced = call(fresh, "GET", f"/api/access-incidents/{demo_incident}/reproduce", what="reproduce")
        report["demonstration"]["reproduced"] = reproduced["reproduced"]
    totals = {"reference_conflicts": 0, "found": 0, "missed": 0, "false_alarms": 0, "correct_warnings": 0}
    for row in report["per_scenario"].values():
        for key in totals:
            totals[key] += row[key]
    report["totals"] = totals
    report["runtime_seconds"] = round(time.time() - started, 1)
    ARGS.report.write_text(json.dumps(report, indent=2))
    write_markdown(report, ARGS.report.with_suffix(".md"))
    log(f"done in {report['runtime_seconds']} s: {totals}")
    return 0


def write_markdown(report, path: Path) -> None:
    lines = ["# Junction Zero phase 04 evaluation (simulated footage)", ""]
    lines.append("| Scenario | Clock | Warnings (correct) | False alarms | Reference conflicts (brief) | Missed | Lead time |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for scenario, row in report["per_scenario"].items():
        clock = "refused, container time" if row.get("clock_refusal") else "track alignment"
        leads = [str(item["lead_time_s"]) for item in row["warnings"] if item.get("lead_time_s") is not None]
        lines.append(
            f"| {scenario} | {clock} | {len(row['warnings'])} ({row['correct_warnings']}) | {row['false_alarms']} | "
            f"{row['reference_conflicts']} ({row['brief_reference_conflicts']}) | {row['missed']} | {', '.join(leads) or '—'} s |"
        )
    lines += ["", "## Warnings", ""]
    for scenario, row in report["per_scenario"].items():
        for item in row["warnings"]:
            lines.append(
                f"- {scenario} {item['warning_id']}: {' × '.join(item['labels'])} raised {item['warning_t']} s, ended {item['end_t']} s, "
                f"{item['verdict']}{' (' + item['reason'] + ')' if item['reason'] else ''}"
                + (f", lead {item['lead_time_s']} s, delay {item['delay_after_reference_onset_s']} s" if item.get("lead_time_s") is not None else "")
            )
    lines += ["", "## Reference conflicts", ""]
    for scenario, row in report["per_scenario"].items():
        for item in row["reference"]:
            lines.append(
                f"- {scenario} {' × '.join(item['pair'])}: {item['from']}–{item['to']} s ({item['duration']} s), "
                f"closest {item['closest_at']} s, {'found' if item['found'] else ('brief' if not item['warnable'] else 'missed')}"
            )
    if report.get("demonstration"):
        demo = report["demonstration"]
        lines += ["", "## Demonstration", "", f"Incident {demo['incident_id']}: final state {demo.get('final_state')}.", ""]
        for step in demo.get("steps", []):
            lines.append(f"- {step['action']}: HTTP {step['status']}{' — ' + step['error'] if step.get('error') else ''}")
        lines.append(f"- history: {', '.join(demo.get('history', []))}")
        lines.append(f"- reproduced: {demo.get('reproduced')}")
    path.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Failure as error:
        log(f"FAILED: {error}")
        sys.exit(1)
