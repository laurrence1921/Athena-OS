#!/usr/bin/env python
"""Junction Zero phase 07 on simulated footage: recommendations, operator decisions and outcome verification.

Uses the phase 05 and 06 results of ``junction-zero-full`` (the driver moves) and ``junction-zero-full-failed``
(the driver never moves). For each, through the APIs with the run's operator account:

1. the blocked-access incident of the van, evaluated when the emergency warning is raised: ask for
   recommendations, accept the top one at that recording time;
2. verify the expected outcome on the recording: ``junction-zero-full`` should be achieved; ``-failed`` not
   achieved, which shows the playbook's next step; the operator then asks again and accepts the escalation;
3. a capability check: with a configuration without signal priority, the signal option is unavailable;
4. closure stays with the operator: after an achieved outcome, clearance is marked pending and confirmed at the
   observed clear time (phase 02), which is refused before it;
5. rule incidents can be repeated (reproduce).

Usage (from web/)::

    DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_phase07_run.py \\
        --data-home ../../.athena-data-junction-phase01 \\
        --phase05-report ../../artifacts/junction-zero-phase05/report.json \\
        --phase06-report ../../artifacts/junction-zero-phase06/report.json \\
        --report ../../artifacts/junction-zero-phase07/report.json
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
    parser.add_argument("--phase05-report", required=True, type=Path)
    parser.add_argument("--phase06-report", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    return parser.parse_args()


ARGS = parse_args()
CLIENT, USER = common.bootstrap(ARGS.data_home, ARGS.report)

from projects.models import AccessIncident, ForecastAnalysis, QueueAnalysis  # noqa: E402

call, log, Failure = common.call, common.log, common.Failure
SCENARIOS = ("junction-zero-full", "junction-zero-full-failed")


def detail(incident_id):
    return call(CLIENT, "GET", f"/api/access-incidents/{incident_id}", what="incident")["incident"]


def recommend(incident_id, at_pts=None):
    body = {} if at_pts is None else {"at_pts": round(at_pts, 2)}
    return call(CLIENT, "POST", f"/api/access-incidents/{incident_id}/recommendations", body, 201, "recommendations")["recommendations"]


def summary(rows):
    return [{"entry": row["entry_id"], "status": row["status"], "rank": row["rank"], "reason": row["reason"]} for row in rows]


def decide(incident_id, rec, decision, source_pts, **extra):
    incident = detail(incident_id)
    payload = {"decision": decision, "expected_revision": incident["revision"], **extra}
    if source_pts is not None:
        payload["source_pts"] = round(source_pts, 2)
    return CLIENT.post(rec["decision_url"], data=json.dumps(payload), content_type="application/json")


def verify(incident_id, as_of=None):
    body = {} if as_of is None else {"as_of_pts": round(as_of, 2)}
    return call(CLIENT, "POST", f"/api/access-incidents/{incident_id}/verify", body, 201, "verify")["results"]


def act(incident_id, action, **extra):
    incident = detail(incident_id)
    response = CLIENT.post(f"/api/access-incidents/{incident_id}/actions",
                           data=json.dumps({"action": action, "expected_revision": incident["revision"], **extra}),
                           content_type="application/json")
    return response.status_code, response.json()


def scenario_run(scenario: str, p05: dict, p06: dict, report: dict) -> dict:
    queue = QueueAnalysis.objects.select_related("match_set").get(id=p05["per_scenario"][scenario]["analysis_id"])
    forecast = ForecastAnalysis.objects.get(id=p06["per_scenario"][scenario]["forecast_id"])
    members = list(queue.match_set.mapped_sets.select_related("alignment"))
    offsets = {str(m.execution_id): float(m.alignment.offset_seconds) for m in members}
    blocked = list(AccessIncident.objects.filter(execution_id__in=list(offsets), kind=AccessIncident.KIND_BLOCKED_ACCESS)
                   .order_by("candidate_pts"))
    out = {"queue_analysis_id": str(queue.id), "forecast_id": str(forecast.id)}
    if not blocked:
        out["error"] = "No blocked-access incident was recorded for the van."
        return out
    incident = min(blocked, key=lambda row: (row.stopped_since_pts + offsets[str(row.execution_id)], str(row.execution_id)))
    offset = offsets[str(incident.execution_id)]
    warnings = sorted(forecast.emergency_warnings, key=lambda item: item["raised_t"])
    at_common = warnings[0]["raised_t"] if warnings else incident.candidate_pts + offset
    at_pts = max(incident.candidate_pts, at_common - offset)
    out["incident_id"] = str(incident.id)
    out["evaluated_at_pts"] = round(at_pts, 2)
    out["emergency_warning"] = ({k: warnings[0][k] for k in ("warning_id", "raised_t", "zone_state_at_raise", "arrival_at_raise")}
                                if warnings else None)
    rows = recommend(str(incident.id), at_pts)
    out["first_recommendations"] = summary(rows)
    top = next((row for row in rows if row["status"] == "recommended"), None)
    if top is None:
        out["error"] = "No option was recommended."
        return out
    response = decide(str(incident.id), top, "accept", at_pts)
    if response.status_code != 201:
        raise Failure(f"{scenario}: accept refused {response.status_code}: {response.content[:400]!r}")
    out["accepted"] = {"entry": top["entry_id"], "intervention": top["entry"]["intervention"], "source_pts": round(at_pts, 2),
                       "expected": top["entry"]["expected_outcome"], "state_after": response.json()["state"]}
    early = verify(str(incident.id), at_pts + 2.0)
    final = verify(str(incident.id))
    out["verification"] = {"two_seconds_later": early[0]["result"] if early else None, "end_of_recording": final[0]["result"] if final else None}
    result = final[0]["result"] if final else {}
    log(f"{scenario}: accepted {top['entry_id']} at {at_pts:.1f} s; outcome {result.get('status')}: {result.get('reason')}")
    if result.get("status") == "not_achieved":
        again = recommend(str(incident.id), result.get("as_of_pts"))
        out["escalation_recommendations"] = summary(again)
        options = [row for row in again if row["status"] == "recommended"]
        nxt = next((row for row in options if row["entry_id"] != top["entry_id"]), options[0] if options else None)
        if nxt is not None:
            response = decide(str(incident.id), nxt, "change", result.get("as_of_pts"),
                              intervention=f"{result.get('next_step')}", reason="Escalation: the first intervention was not achieved.")
            out["escalation"] = {"status": response.status_code, "next_step": result.get("next_step"), "entry": nxt["entry_id"],
                                 "body": response.json() if response.status_code != 201 else None}
    if result.get("status") == "achieved":
        clear_from = detail(str(incident.id))["clearance"].get("observed_clear_from_pts")
        out["closure"] = {"observed_clear_from_pts": clear_from}
        code, body = act(str(incident.id), "mark_clearance_pending")
        out["closure"]["mark_pending"] = code
        if clear_from is not None:
            code, body = act(str(incident.id), "confirm_clearance", source_pts=max(0.0, clear_from - 3.0))
            out["closure"]["confirm_before_clear"] = {"status": code, "error": body.get("error")}
            code, body = act(str(incident.id), "confirm_clearance", source_pts=clear_from)
            out["closure"]["confirm_at_clear"] = {"status": code, "state": body.get("incident", {}).get("state")}
    final_detail = detail(str(incident.id))
    out["final_state"] = final_detail["state"]
    out["history"] = [{"action": row["action"], "kind": row.get("kind"), "source_pts": row.get("source_pts"),
                       "reason": (row.get("reason") or "")[:160]} for row in final_detail["actions"]]
    rule_incidents = AccessIncident.objects.filter(execution_id__in=list(offsets)).exclude(kind=AccessIncident.KIND_BLOCKED_ACCESS)
    out["rule_incidents"] = {}
    for row in rule_incidents:
        reproduced = call(CLIENT, "GET", f"/api/access-incidents/{row.id}/reproduce", what="reproduce")
        out["rule_incidents"][str(row.id)] = {"kind": row.kind, "label": row.label, "reproduced": reproduced["reproduced"]}
    return out


def capability_check(p05: dict, incident_id: str) -> dict:
    site_id = QueueAnalysis.objects.get(id=next(iter(p05["per_scenario"].values()))["analysis_id"]).site_id
    default = p05["configuration"]["configuration"]
    reduced = {key: value for key, value in default.items() if key != "version"}
    reduced["capabilities"] = [item for item in default["capabilities"] if item != "signal_priority"]
    row = call(CLIENT, "POST", "/api/junction/configurations", {"site_id": str(site_id), "configuration": reduced}, 201, "reduced configuration")
    rows = recommend(incident_id)
    restored = {key: value for key, value in default.items() if key != "version"}
    call(CLIENT, "POST", "/api/junction/configurations", {"site_id": str(site_id), "configuration": restored}, 201, "restore configuration")
    return {"configuration_version": row["configuration"]["version"], "capabilities": reduced["capabilities"],
            "recommendations": summary(rows)}


def main() -> int:
    t0 = time.monotonic()
    p05 = json.loads(ARGS.phase05_report.read_text())
    p06 = json.loads(ARGS.phase06_report.read_text())
    report = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "origin": "simulated renders", "per_scenario": {}}
    for scenario in SCENARIOS:
        if scenario in p05["per_scenario"]:
            report["per_scenario"][scenario] = scenario_run(scenario, p05, p06, report)
    spill = None
    for scenario in p05["per_scenario"]:
        executions = list(QueueAnalysis.objects.get(id=p05["per_scenario"][scenario]["analysis_id"]).match_set.mapped_sets
                          .values_list("execution_id", flat=True))
        spill = AccessIncident.objects.filter(execution_id__in=executions, kind=AccessIncident.KIND_QUEUE_SPILLBACK_RISK).first()
        if spill is not None:
            break
    if spill is not None:
        report["spillback_incident"] = {"incident_id": str(spill.id), "recommendations": summary(recommend(str(spill.id)))}
        report["capability_check"] = capability_check(p05, str(spill.id))
    report["runtime_seconds"] = round(time.monotonic() - t0, 1)
    ARGS.report.write_text(json.dumps(report, indent=2, default=str))
    write_markdown(report, ARGS.report.with_suffix(".md"))
    log(f"Report written to {ARGS.report}")
    return 0


def write_markdown(report: dict, path: Path) -> None:
    lines = ["# Junction Zero phase 07: recommendations, decisions and outcome checks", "",
             f"Generated {report['generated_at']}. Simulated renders only.", ""]
    for scenario, row in report["per_scenario"].items():
        lines += [f"## `{scenario}`", ""]
        if row.get("error"):
            lines += [row["error"], ""]
            continue
        lines.append(f"- Evaluated at {row['evaluated_at_pts']} s (recording time), emergency warning: {json.dumps(row['emergency_warning'])}.")
        lines.append("- Recommendations: " + "; ".join(f"{r['rank'] or '—'}. {r['entry']} ({r['status']})" for r in row["first_recommendations"]))
        lines.append(f"- Accepted: {row['accepted']['intervention']} at {row['accepted']['source_pts']} s.")
        final = row["verification"]["end_of_recording"] or {}
        early = row["verification"]["two_seconds_later"] or {}
        lines.append(f"- Check 2 s later: {early.get('status_label')} ({early.get('reason')}).")
        lines.append(f"- Check at the end of the recording: {final.get('status_label')} ({final.get('reason')}; measured {final.get('measured')}).")
        if row.get("escalation"):
            lines.append(f"- Next step shown: {row['escalation']['next_step']}. Escalation recorded (HTTP {row['escalation']['status']}).")
        if row.get("closure"):
            c = row["closure"]
            lines.append(f"- Closure: clear from {c['observed_clear_from_pts']} s; confirming 3 s earlier refused (HTTP {c.get('confirm_before_clear', {}).get('status')}); "
                         f"confirming at the clear time gave {c.get('confirm_at_clear', {}).get('state')}.")
        lines.append(f"- Final state: {row['final_state']}. History: {', '.join(item['action'] for item in row['history'])}.")
        reproduced = row.get("rule_incidents", {})
        if reproduced:
            lines.append(f"- Rule incidents repeated: {sum(1 for v in reproduced.values() if v['reproduced'])} of {len(reproduced)} gave the same evidence.")
        lines.append("")
    if report.get("capability_check"):
        c = report["capability_check"]
        lines += ["## Capability check", "", f"Configuration v{c['configuration_version']} without signal priority: " +
                  "; ".join(f"{r['entry']} ({r['status']}: {r['reason']})" for r in c["recommendations"]), ""]
    path.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
