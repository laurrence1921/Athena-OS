"""Incident timeline for one recorded match set (Junction Zero brief: Observe, Predict, Detect, Assess, Respond, Verify).

The timeline is read-only and derived from records that already exist for the match set:

* forecast warnings (queue growth towards the protected access, emergency vehicle approaching),
* access incidents on the set's recordings, with their review history (clearance, dismissal),
* the stored recommendation for each incident, the operator's decision and its verification result.

Every entry has a start time on the common clock and, when the record shows a resolution, a resolved time and
a plain resolution name. The page compares both with the playback time, so no further request is needed while
the recording plays. Leaving the camera view never counts as a resolution.
"""

from __future__ import annotations

from django.db.models import Count

from .models import AccessIncident, AccessIncidentAction, ForecastAnalysis

STAGES = {"predict": "Predict", "detect": "Detect", "assess": "Assess", "respond": "Respond", "verify": "Verify"}
INCIDENT_KINDS = (AccessIncident.KIND_BLOCKED_ACCESS, AccessIncident.KIND_LANE_OBSTRUCTION)
HANDOVER_SECONDS = 1.0

# How a response ended, by the playbook entry the operator accepted.
RESOLUTION_BY_ENTRY = {
    "ask-driver-to-move": "cleared after removal",
    "tow-and-lane-closed": "cleared after removal",
    "divert-emergency-and-move-driver": "diverted, then cleared",
    "extend-green-hold-upstream": "queue held back",
}


def _r(value, digits=2):
    return None if value is None else round(float(value), digits)


def _entry(key, t, stage, text, *, detail="", resolved_t=None, resolution=None, incident_id=None, pts=None):
    return {
        "id": key, "t": _r(t), "stage": stage, "stage_label": STAGES[stage], "text": text, "detail": detail,
        "resolved_t": _r(resolved_t), "resolution": resolution, "incident_id": incident_id, "source_pts": _r(pts),
    }


def _latest_forecast(user, match_set):
    """The newest forecast run on any queue analysis of this match set (a set can have been analysed again)."""
    return (ForecastAnalysis.objects.filter(queue_analysis__match_set=match_set, created_by=user)
            .order_by("-created_at").first())


def _forecast_entries(forecast, end_of_footage: float) -> list[dict]:
    entries = []
    for item in forecast.spillback_warnings if forecast else []:
        reason = str(item.get("end_reason") or "")
        resolved = reason.startswith("the forecast is over") and item.get("end_t") is not None
        label = (item.get("forecast_at_raise") or {}).get("label")
        entries.append(_entry(
            f"spillback:{item['warning_id']}", item["raised_t"], "predict",
            f"Queue growth flagged near {item.get('zone_name') or 'the protected access'}",
            detail=f"Estimate: the queue reaches the protected access in {label}." if label and label != "reached"
            else "Estimate: the queue has reached the protected access.",
            resolved_t=item["end_t"] if resolved else None, resolution="queue shortened" if resolved else None))
    # A tracker can lose the vehicle and pick it up again under a new id: a warning that opens within
    # HANDOVER_SECONDS of the previous one closing, for the same label, continues that warning.
    chains = []
    for item in sorted(forecast.emergency_warnings if forecast else [], key=lambda w: w["raised_t"]):
        previous = chains[-1][-1] if chains else None
        if (previous is not None and previous.get("end_t") is not None and previous.get("label") == item.get("label")
                and 0 <= item["raised_t"] - previous["end_t"] <= HANDOVER_SECONDS):
            chains[-1].append(item)
        else:
            chains.append([item])
    for chain in chains:
        item, final = chain[0], chain[-1]
        arrival = (item.get("arrival_at_raise") or {}).get("seconds")
        last = ((final.get("last") or {}).get("arrival") or {}).get("seconds")
        end_t = final.get("end_t")
        reached = end_t is not None and end_t < end_of_footage - 0.5 and last is not None and last <= 1.0
        blocked = item.get("zone_state_at_raise") == "blocked"
        entries.append(_entry(
            f"emergency:{item['warning_id']}", item["raised_t"], "assess",
            f"{(item.get('label') or 'Emergency vehicle').capitalize()} detected"
            + (f", ETA {arrival:.0f} s" if arrival is not None else ""),
            detail=f"The protected access is {'blocked' if blocked else 'at risk'} on arrival (estimate, detector result).",
            resolved_t=end_t if reached else None, resolution="ambulance reached the entrance" if reached else None))
    return entries


def _intervention_text(recommendation) -> str:
    entry = recommendation.entry or {}
    return str(entry.get("intervention") or recommendation.entry_id)


def _incident_entries(incident, offset: float, end_of_footage: float) -> list[dict]:
    actions = list(incident.actions.order_by("revision", "acted_at"))
    batch = incident.recommendations.order_by("-created_at").first()
    recs = list(incident.recommendations.filter(batch=batch.batch).order_by("rank", "entry_id")) if batch else []
    top = next((row for row in recs if row.rank == 1), None) or next(iter(recs), None)
    decision = top.decisions.order_by("acted_at").first() if top else None
    achieved_t = None
    failed = None
    if decision is not None:
        for check in decision.verifications.order_by("as_of_pts"):
            result = check.result or {}
            if check.status == "achieved" and result.get("achieved_t") is not None:
                achieved_t = float(result["achieved_t"])
            elif check.status == "not_achieved":
                failed = result

    # Resolution: observed clearance confirmed by the operator, or a reviewed dismissal.
    resolved_t, resolution = None, None
    for action in actions:
        if action.action == AccessIncidentAction.CONFIRM_CLEARANCE and action.source_pts is not None:
            resolved_t = action.source_pts + offset
            resolution = RESOLUTION_BY_ENTRY.get(top.entry_id if top else "", "clearance confirmed")
        elif action.action == AccessIncidentAction.DISMISS and action.source_pts is not None:
            resolved_t, resolution = action.source_pts + offset, "dismissed after review"
    if resolved_t is None and achieved_t is not None and incident.state == "closed":
        resolved_t, resolution = achieved_t, RESOLUTION_BY_ENTRY.get(top.entry_id if top else "", "clearance confirmed")

    flagged_t = incident.candidate_pts + offset
    label = (incident.label or "vehicle").strip().capitalize()
    where = "the emergency lane" if incident.kind == AccessIncident.KIND_BLOCKED_ACCESS else "the lane"
    stage_text = f"{label} stopped in {where} \u2014 incident candidate"
    entries = [_entry(
        f"incident:{incident.id}", flagged_t, "detect", stage_text,
        detail=f"Stopped since {incident.stopped_since_pts + offset:.1f} s; flagged after the dwell limit.",
        resolved_t=resolved_t, resolution=resolution, incident_id=str(incident.id), pts=incident.candidate_pts)]
    if top is not None:
        context = (top.inputs or {}).get("context") or {}
        when = context.get("evaluated_at_common_t")
        if when is None and context.get("evaluated_at_pts") is not None:
            when = context["evaluated_at_pts"] + offset
        entries.append(_entry(
            f"recommendation:{top.id}", when if when is not None else flagged_t, "respond",
            f"Recommended: {_intervention_text(top)}",
            detail=str(((top.entry or {}).get("expected_outcome") or {}).get("description") or ""),
            resolved_t=resolved_t, resolution=resolution, incident_id=str(incident.id)))
    if failed and failed.get("deadline_t") is not None and resolved_t is None:
        entries.append(_entry(
            f"verification:{incident.id}", failed["deadline_t"], "verify",
            "Response not verified: the lane was not observed clear in time",
            detail=f"Next step: {failed['next_step']}." if failed.get("next_step") else "", incident_id=str(incident.id)))
    if resolved_t is not None:
        entries.append(_entry(
            f"clearance:{incident.id}", resolved_t, "verify",
            "Clearance confirmed" if resolution != "dismissed after review" else "Dismissed after review",
            detail="The protected access was observed clear and a reviewer confirmed it." if resolution != "dismissed after review" else "",
            resolved_t=resolved_t, resolution=resolution, incident_id=str(incident.id)))
    return entries


def build_timeline(user, match_set, members, time_range: dict) -> dict:
    """Return entries sorted by common time. ``members`` are the set's mapped recordings, in order."""
    offsets = {m.execution_id: float(m.alignment.offset_seconds) for m in members}
    end = float(time_range["end"])
    entries = _forecast_entries(_latest_forecast(user, match_set), end)
    incidents = AccessIncident.objects.filter(
        execution_id__in=list(offsets), operation__created_by=user, kind__in=INCIDENT_KINDS,
    ).annotate(recommended=Count("recommendations")).order_by("-recommended", "candidate_pts", "id")
    windows = []
    for incident in incidents:
        offset = offsets[incident.execution_id]
        start, stop = incident.stopped_since_pts + offset, incident.last_observed_pts + offset
        # Both cameras can track the same stopped vehicle: keep the first record of an overlapping stop.
        if any(w[0] == (incident.kind, incident.zone_id) and start <= w[2] and stop >= w[1] for w in windows):
            continue
        windows.append(((incident.kind, incident.zone_id), start, stop))
        entries.extend(_incident_entries(incident, offset, end))
    entries.sort(key=lambda item: (item["t"], item["id"]))
    return {"match_set_id": str(match_set.id), "time_range": time_range, "entries": entries}
