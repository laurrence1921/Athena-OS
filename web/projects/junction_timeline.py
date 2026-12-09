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

from django.db.models import Count, Q

from .models import AccessIncident, AccessIncidentAction, ForecastAnalysis
from .operations import recommendations as playbook_rules

STAGES = {"predict": "Predict", "detect": "Detect", "assess": "Assess", "respond": "Respond", "verify": "Verify"}
INCIDENT_KINDS = (AccessIncident.KIND_BLOCKED_ACCESS, AccessIncident.KIND_LANE_OBSTRUCTION)
# These kinds show only their Respond entry (who is called), and only once a recommendation was made.
RESPONSE_ONLY_KINDS = (AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT, AccessIncident.KIND_QUEUE_SPILLBACK_RISK)
RESPONDER_STATES = (("notified", "Notified"), ("acknowledged", "Acknowledged"), ("on_scene", "On scene"),
                    ("cleared", "Cleared"))
ACKNOWLEDGE_ACTIONS = (AccessIncidentAction.ACKNOWLEDGE, AccessIncidentAction.ASSIGN)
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


def _entry(key, t, stage, text, *, detail="", resolved_t=None, resolution=None, incident_id=None, pts=None,
           responders=None):
    return {
        "id": key, "t": _r(t), "stage": stage, "stage_label": STAGES[stage], "text": text, "detail": detail,
        "resolved_t": _r(resolved_t), "resolution": resolution, "incident_id": incident_id, "source_pts": _r(pts),
        "responders": responders or [],
    }


def _responder_definitions(recommendation, playbook: dict) -> list[dict]:
    """Who the stored recommendation calls, with role, channel, task and expected times.

    Rows stored before responders existed have none in their ``entry``: the current playbook entry with the same
    id supplies them. Catalogue details missing from a stored responder come from the current catalogue.
    """
    catalogue = {item["role_id"]: item for item in playbook.get("responders", [])}
    stored = (recommendation.entry or {}).get("responders")
    if stored is None:
        current = next((e for e in playbook["entries"] if e["id"] == recommendation.entry_id), None)
        return playbook_rules.resolve_responders(current, playbook) if current else []
    rows = []
    for item in stored:
        role = {**catalogue.get(item.get("role_id"), {}), **item}
        if role.get("role_id") and role.get("task"):
            rows.append(role)
    return rows


def _responder_steps(role: dict, notified_t: float, acknowledged_t, resolved_t, cleared_source: str) -> list[dict]:
    """The four steps of one responder. Only the notification and a recorded acknowledgement are records; the
    on-scene time is the playbook's expected time (an estimate). An estimated step that would fall after the
    clearance is not shown with a time: the access was clear before the responder got there ("not_needed")."""
    def estimate(value):
        if resolved_t is not None and value >= resolved_t:
            return None, "not_needed"
        return value, "estimate"

    if acknowledged_t is not None:
        ack_t, ack_source = acknowledged_t, "recorded"
    else:
        ack_t, ack_source = estimate(notified_t + float(role.get("expected_acknowledge_seconds") or 0))
    scene_t, scene_source = estimate(max(ack_t if ack_t is not None else notified_t,
                                         notified_t + float(role.get("expected_on_scene_seconds") or 0)))
    times = (
        (notified_t, "recorded"), (ack_t, ack_source), (scene_t, scene_source),
        (resolved_t, cleared_source if resolved_t is not None else None),
    )
    return [{"state": state, "label": label, "t": _r(t), "source": source}
            for (state, label), (t, source) in zip(RESPONDER_STATES, times)]


def _responders(top, playbook: dict, notified_t: float, actions, offset: float, resolved_t, resolution) -> list[dict]:
    if top is None or top.status != "recommended":
        return []
    acknowledged_t = next((a.source_pts + offset for a in actions
                           if a.action in ACKNOWLEDGE_ACTIONS and a.source_pts is not None
                           and a.source_pts + offset >= notified_t), None)
    cleared_source = "recorded" if resolution == "dismissed after review" else "observed"
    return [{
        "role_id": role["role_id"], "role": role.get("role", role["role_id"]), "channel": role.get("channel", ""),
        "task": role["task"],
        "steps": _responder_steps(role, notified_t, acknowledged_t, resolved_t, cleared_source),
    } for role in _responder_definitions(top, playbook)]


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


def _incident_entries(incident, offset: float, end_of_footage: float, playbook: dict) -> list[dict]:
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
    entries = []
    if incident.kind not in RESPONSE_ONLY_KINDS:
        entries.append(_entry(
            f"incident:{incident.id}", flagged_t, "detect", stage_text,
            detail=f"Stopped since {incident.stopped_since_pts + offset:.1f} s; flagged after the dwell limit.",
            resolved_t=resolved_t, resolution=resolution, incident_id=str(incident.id), pts=incident.candidate_pts))
    if top is not None:
        context = (top.inputs or {}).get("context") or {}
        when = context.get("evaluated_at_common_t")
        if when is None and context.get("evaluated_at_pts") is not None:
            when = context["evaluated_at_pts"] + offset
        when = when if when is not None else flagged_t
        entries.append(_entry(
            f"recommendation:{top.id}", when, "respond",
            f"Recommended: {_intervention_text(top)}",
            detail=str(((top.entry or {}).get("expected_outcome") or {}).get("description") or ""),
            resolved_t=resolved_t, resolution=resolution, incident_id=str(incident.id),
            responders=_responders(top, playbook, when, actions, offset, resolved_t, resolution)))
    if incident.kind in RESPONSE_ONLY_KINDS:
        return entries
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
        Q(kind__in=INCIDENT_KINDS) | Q(kind__in=RESPONSE_ONLY_KINDS, recommendations__isnull=False),
        execution_id__in=list(offsets), operation__created_by=user,
    ).annotate(recommended=Count("recommendations")).order_by("-recommended", "candidate_pts", "id")
    playbook = playbook_rules.load_playbook()
    windows = []
    for incident in incidents:
        offset = offsets[incident.execution_id]
        start, stop = incident.stopped_since_pts + offset, incident.last_observed_pts + offset
        # Both cameras can track the same stopped vehicle: keep the first record of an overlapping stop.
        if any(w[0] == (incident.kind, incident.zone_id) and start <= w[2] and stop >= w[1] for w in windows):
            continue
        windows.append(((incident.kind, incident.zone_id), start, stop))
        entries.extend(_incident_entries(incident, offset, end, playbook))
    entries.sort(key=lambda item: (item["t"], item["id"]))
    roles = {}
    for item in entries:
        for responder in item["responders"]:
            roles.setdefault(responder["role_id"], {key: responder[key] for key in ("role_id", "role", "channel")})
    return {"match_set_id": str(match_set.id), "time_range": time_range, "entries": entries,
            "responder_roles": list(roles.values())}
