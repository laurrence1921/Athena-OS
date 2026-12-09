"""Junction Zero phases 05-07: run the queue, forecast and recommendation rules on stored records.

* Phase 05 (:func:`run_queue_analysis`): classify emergency vehicles, run the queue rule over a match set's
  phase 04 estimates, record each ``obstruction`` as a ``lane_obstruction`` incident and each blocked-access
  incident of an emergency vehicle as a "likely permitted" suggestion.
* Phase 06 (:func:`run_forecast_analysis`): queue forecasts, zones at risk and emergency arrival over a stored
  queue analysis; spillback warnings become ``queue_spillback_risk`` incidents and emergency access conflicts
  ``emergency_access_conflict`` incidents.
* Phase 07 (:func:`recommend_for_incident`, :func:`decide`, :func:`verify_incident`): recommendations from the
  versioned playbook, operator decisions through the phase 02 actions, and outcome verification.

Every rule result stores its inputs, versions and thresholds. Rule incidents use the phase 02 review, response,
clearance and history process unchanged.
"""

from __future__ import annotations

import hashlib
import math
import uuid

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from ..models import (
    AccessIncident,
    AccessIncidentAction,
    AccessIncidentObservation,
    ForecastAnalysis,
    IncidentRecommendation,
    IncidentSuggestion,
    JunctionConfigurationVersion,
    LaneGeometryVersion,
    QueueAnalysis,
    RecommendationDecision,
    RecommendationVerification,
)
from . import access_incidents as service
from . import emergency as emergency_rules
from . import forecast_analysis, queue_rules, recommendations, verification
from .access_incidents import canonical_json, evidence_digest
from .conflict_incidents import camera_inputs, entities_for, reference_member, time_range
from .lanes import LaneGeometry
from .road_observations import canonical_sha256

MAX_EVIDENCE_FRAMES = 40
SUGGESTION_ACTION = "dismiss"
SUGGESTION_REASON = "Likely permitted: emergency vehicle (detected). Review the footage before you dismiss."


def _r(value, digits=3):
    if value is None:
        return None
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


class ContextError(ValueError):
    status = 400

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# --- versioned inputs ---------------------------------------------------------------------------------------------


def validate_geometry(geometry) -> dict:
    if not isinstance(geometry, dict) or not isinstance(geometry.get("lanes"), list) or not geometry["lanes"]:
        raise ContextError("Send the lanes as a list (geometry.lanes).")
    seen = set()
    for lane in geometry["lanes"]:
        if not isinstance(lane, dict) or not isinstance(lane.get("id"), str) or not lane["id"]:
            raise ContextError("Every lane needs an id.")
        if lane["id"] in seen:
            raise ContextError(f"Lane {lane['id']} appears twice.")
        seen.add(lane["id"])
        for key in ("start", "end"):
            point = lane.get(key)
            if not (isinstance(point, list) and len(point) == 2 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in point)):
                raise ContextError(f"Lane {lane['id']} needs {key} as [x, z] in metres.")
        if lane["start"] == lane["end"]:
            raise ContextError(f"Lane {lane['id']} has no length.")
    for lane in geometry["lanes"]:
        for downstream in lane.get("downstream") or []:
            if downstream not in seen:
                raise ContextError(f"Lane {lane['id']} names an unknown downstream lane {downstream}.")
    LaneGeometry(geometry)
    return geometry


def create_lane_geometry(site, geometry, user) -> LaneGeometryVersion:
    geometry = validate_geometry(geometry)
    digest = canonical_sha256(geometry)
    latest = LaneGeometryVersion.objects.filter(site=site).order_by("-version").first()
    if latest is not None and latest.geometry_sha256 == digest:
        return latest
    return LaneGeometryVersion.objects.create(site=site, version=(latest.version + 1) if latest else 1, geometry=geometry,
                                              geometry_sha256=digest, created_by=user)


def validate_configuration(configuration) -> dict:
    if not isinstance(configuration, dict):
        raise ContextError("Send the junction configuration as an object.")
    capabilities = configuration.get("capabilities")
    if not isinstance(capabilities, list) or not all(isinstance(item, str) for item in capabilities):
        raise ContextError("List the junction's capabilities as text (configuration.capabilities).")
    known = set(recommendations.load_playbook().get("capability_names", {}))
    unknown = sorted(set(capabilities) - known)
    if unknown:
        raise ContextError(f"Unknown capability: {', '.join(unknown)}. Known: {', '.join(sorted(known))}.")
    lanes = configuration.get("emergency_destination_lanes", [])
    if not isinstance(lanes, list) or not all(isinstance(item, str) for item in lanes):
        raise ContextError("emergency_destination_lanes must be a list of lane ids.")
    return configuration


def create_configuration(site, configuration, user) -> JunctionConfigurationVersion:
    configuration = validate_configuration(configuration)
    latest = JunctionConfigurationVersion.objects.filter(site=site).order_by("-version").first()
    body = {key: value for key, value in configuration.items() if key != "version"}
    digest = canonical_sha256(body)
    if latest is not None and latest.configuration_sha256 == digest:
        return latest
    version = (latest.version + 1) if latest else 1
    return JunctionConfigurationVersion.objects.create(site=site, version=version, configuration={**body, "version": version},
                                                       configuration_sha256=digest, created_by=user)


# --- phase 05 -----------------------------------------------------------------------------------------------------


def _layout(match_set) -> dict:
    return match_set.layout_version.layout or {}


def zones_for(match_set) -> list[dict]:
    return [zone for zone in _layout(match_set).get("zones", []) if zone.get("state", "protected") == "protected"]


def visibility_regions(members) -> list:
    regions = []
    for member in members:
        region = member.calibration.valid_region_road
        if isinstance(region, dict):
            region = region.get("polygon") or region.get("points")
        if isinstance(region, list) and len(region) >= 3:
            regions.append(region)
    return regions


def camera_positions(match_set, members) -> dict:
    cameras = {str(item.get("name", "")).lower(): item for item in _layout(match_set).get("cameras", [])}
    cameras.update({str(item.get("id", "")).lower(): item for item in _layout(match_set).get("cameras", [])})
    out = {}
    for member in members:
        source = member.execution.recording.source
        camera = cameras.get(source.name.lower())
        if camera is not None:
            out[str(source.id)] = (float(camera["x"]), float(camera["z"]))
    return out


def classify_emergency(match_set, members, entities, *, light_bar: bool = True) -> dict:
    cameras = camera_inputs(members)
    first = emergency_rules.classify_entities(
        entities,
        frame_heights={str(m.execution_id): int(m.execution.recording.height) for m in members},
        camera_positions=camera_positions(match_set, members),
    )
    checks: dict = {}
    if light_bar:
        candidates = {}
        for entity in entities:
            if first[entity.id]["status"] == "unknown" and first[entity.id].get("code") in ("too_short", "too_small"):
                continue
            labels = first[entity.id].get("evidence", {}).get("labels", {})
            if labels.get("ambulance") or entity.label in ("van", "ambulance", "truck"):
                for camera, track in entity.tracks:
                    candidates[(str(camera["execution_id"]), track.key[1])] = entity.id
        recordings = {str(m.execution_id): m.execution.recording for m in members}
        checks = emergency_rules.light_bar_for_cameras(cameras, recordings, candidates, settings.DATA_HOME)
    return emergency_rules.classify_entities(
        entities,
        frame_heights={str(m.execution_id): int(m.execution.recording.height) for m in members},
        light_bar=checks,
        camera_positions=camera_positions(match_set, members),
    )


def queue_inputs(match_set, members, lane_geometry, signals, light_bar: bool = True) -> dict:
    return {
        "light_bar_check": bool(light_bar),
        "match_set_id": str(match_set.id),
        "match_set_sha256": match_set.sha256,
        "lane_geometry_id": str(lane_geometry.id),
        "lane_geometry_version": lane_geometry.version,
        "lane_geometry_sha256": lane_geometry.geometry_sha256,
        "zones": zones_for(match_set),
        "signals": signals,
        "signal_source": (signals or {}).get("source") if signals else "no signal at this junction",
        "visibility_regions": visibility_regions(members),
        "emergency_parameters": emergency_rules.parameters(),
    }


def compute_queue_analysis(match_set, members, lane_geometry, signals, *, light_bar: bool = True) -> dict:
    entities = entities_for(match_set, members)
    emergency = classify_emergency(match_set, members, entities, light_bar=light_bar)
    inputs = queue_inputs(match_set, members, lane_geometry, signals, light_bar)
    start, end = time_range(members)
    result = queue_rules.analyse(
        entities, start, end, LaneGeometry(lane_geometry.geometry), inputs["zones"], signals,
        queue_rules.visibility_from_regions(inputs["visibility_regions"]), emergency,
    )
    result["stats"]["time_range"] = [_r(start), _r(end)]
    result["stats"]["emergency"] = {status: sum(1 for item in emergency.values() if item["status"] == status)
                                    for status in ("emergency", "not_emergency", "unknown")}
    return {"inputs": inputs, "emergency": emergency, **result}


def run_queue_analysis(match_set, members, lane_geometry, signals, user, *, light_bar: bool = True) -> tuple[QueueAnalysis, bool]:
    inputs = queue_inputs(match_set, members, lane_geometry, signals, light_bar)
    inputs_sha = canonical_sha256({key: value for key, value in inputs.items() if key != "match_set_sha256"})
    params = queue_rules.parameters()
    existing = QueueAnalysis.objects.filter(match_set=match_set, rule_version=params["rule_version"],
                                            lane_geometry=lane_geometry, inputs_sha256=inputs_sha, created_by=user).first()
    if existing is not None:
        record_queue_incidents(existing, members)
        record_suggestions(existing, members)
        return existing, False
    result = compute_queue_analysis(match_set, members, lane_geometry, signals, light_bar=light_bar)
    try:
        with transaction.atomic():
            row = QueueAnalysis.objects.create(
                site_id=match_set.site_id, match_set=match_set, lane_geometry=lane_geometry,
                rule_version=params["rule_version"], parameters=params, inputs=result["inputs"], inputs_sha256=inputs_sha,
                emergency=result["emergency"], frames=result["frames"], events=result["events"], stats=result["stats"],
                sha256=canonical_sha256({"inputs": inputs_sha, "parameters": params, "events": result["events"],
                                         "emergency": result["emergency"]}),
                created_by=user,
            )
            record_queue_incidents(row, members)
            record_suggestions(row, members)
    except IntegrityError:
        row = QueueAnalysis.objects.get(match_set=match_set, rule_version=params["rule_version"], lane_geometry=lane_geometry,
                                        inputs_sha256=inputs_sha, created_by=user)
        return row, False
    return row, True


def _offset(member) -> float:
    return float(member.alignment.offset_seconds)


def _evidence_frames(member, vehicle_sources: list, start_t: float, end_t: float) -> list[dict]:
    wanted = {source["track_id"] for source in vehicle_sources if source["execution_id"] == str(member.execution_id)}
    rows = [row for row in member.observations
            if row["track_id"] in wanted and start_t - 1e-9 <= row["common_t"] <= end_t + 1e-9 and row.get("box")]
    rows.sort(key=lambda row: (row["pts"], str(row["track_id"])))
    times = sorted({row["pts"] for row in rows})
    if len(times) > MAX_EVIDENCE_FRAMES:
        step = len(times) / MAX_EVIDENCE_FRAMES
        keep = {times[int(index * step)] for index in range(MAX_EVIDENCE_FRAMES)}
        rows = [row for row in rows if row["pts"] in keep]
    return [{"frame_index": row["frame_index"], "pts": row["pts"], "track_id": row["track_id"], "label": row["label"],
             "box": {**row["box"], "score": row.get("score") or 0.0}} for row in rows]


def _identity(kind: str, analysis_id: str, key: str, start: float) -> str:
    return hashlib.sha256(canonical_json({"kind": kind, "analysis_id": analysis_id, "key": key, "start": start}).encode()).hexdigest()


def _incident_member(members, sources: list):
    """The member camera whose recording the incident belongs to: the reference camera if it saw the vehicle,
    else the first camera that did."""
    executions = {source["execution_id"] for source in sources}
    reference = reference_member(members)
    if str(reference.execution_id) in executions or not executions:
        return reference
    for member in members:
        if str(member.execution_id) in executions:
            return member
    return reference


def _create_rule_incident(member, kind: str, candidate: dict, *, zone_name: str, track: str, label: str,
                          first_pts: float, stopped_pts: float, candidate_pts: float, observed_until_pts: float,
                          payload: dict) -> AccessIncident:
    execution = member.execution
    existing = AccessIncident.objects.filter(execution=execution, identity_sha256=candidate["identity_sha256"]).first()
    if existing is not None:
        return existing
    digest = evidence_digest(candidate)
    now = timezone.now()
    try:
        with transaction.atomic():
            incident = AccessIncident.objects.create(
                operation=execution.bundle.operation, execution=execution, recording=execution.recording,
                identity_sha256=candidate["identity_sha256"], kind=kind, evidence_status=AccessIncident.SUFFICIENT,
                zone_id=candidate["zone"]["id"][:120], zone_name=zone_name[:200], track_id=track[:120], label=label[:120],
                first_seen_pts=max(0.0, first_pts), stopped_since_pts=max(0.0, stopped_pts),
                candidate_pts=max(0.0, candidate_pts), last_observed_pts=max(0.0, observed_until_pts),
                evidence=candidate, evidence_sha256=digest, clearance=candidate["clearance"], observation_count=1,
                last_action_at=now,
            )
            AccessIncidentObservation.objects.create(
                incident=incident, execution=execution, identity_sha256=candidate["identity_sha256"], sequence=0,
                evidence=candidate, evidence_sha256=digest, stopped_since_pts=incident.stopped_since_pts,
                candidate_pts=incident.candidate_pts, last_observed_pts=incident.last_observed_pts, created_at=now,
            )
            AccessIncidentAction.objects.create(
                incident=incident, action=AccessIncidentAction.RECORDED, from_state="", to_state=AccessIncident.NEEDS_REVIEW,
                revision=incident.revision, actor=None, acted_at=now, source_pts=incident.candidate_pts,
                payload={"execution_id": str(execution.pk), "evidence_sha256": digest, "observation_count": 1, **payload},
            )
    except IntegrityError:
        incident = AccessIncident.objects.get(execution=execution, identity_sha256=candidate["identity_sha256"])
    return incident


def _entity_sources(analysis_emergency: dict, vehicle_id: str) -> list:
    return (analysis_emergency.get(vehicle_id) or {}).get("sources") or []


def obstruction_candidate(analysis: QueueAnalysis, event: dict, member) -> dict:
    offset = _offset(member)

    def pts(value):
        return None if value is None else _r(float(value) - offset)

    sources = _entity_sources(analysis.emergency, event["vehicle_id"])
    clearance = event["clearance"]
    frame = queue_rules.frame_at(analysis.frames, event["raised_t"]) or {"queues": []}
    queue = next((item for item in frame["queues"] if item["head"] == event["vehicle_id"]), None)
    lane = LaneGeometry(analysis.lane_geometry.geometry).lanes.get(event["lane"]) if event.get("lane") else None
    clear_lane = None
    if lane is not None and queue is not None:
        start = queue["head_front_s"]
        clear_lane = {"from": [_r(v) for v in lane.point(start)],
                      "to": [_r(v) for v in lane.point(start + analysis.parameters["clear_ahead_m"])],
                      "length_m": analysis.parameters["clear_ahead_m"]}
    identity = _identity(AccessIncident.KIND_LANE_OBSTRUCTION, str(analysis.id), event["vehicle_id"], event["start_t"])
    return {
        "kind": AccessIncident.KIND_LANE_OBSTRUCTION,
        "identity_sha256": identity,
        "evidence_status": AccessIncident.SUFFICIENT,
        "rule_version": analysis.rule_version,
        "analysis_id": str(analysis.id),
        "match_set_id": str(analysis.match_set_id),
        "lane_geometry_version": analysis.lane_geometry.version,
        "event_id": event["event_id"],
        "vehicle_id": event["vehicle_id"],
        "label": event["label"],
        "lane": event["lane"],
        "sources": sources,
        "clock": {"execution_id": str(member.execution_id), "offset_seconds": offset},
        "head_position": event["position"],
        "first_stopped_pts": pts(event["first_stopped_t"]),
        "obstruction_from_pts": pts(event["start_t"]),
        "raised_pts": pts(event["raised_t"]),
        "end_pts": pts(event["end_t"]),
        "clear_lane_ahead": clear_lane,
        "queue_behind": event["queue_behind"],
        "max_queue_vehicles": event["max_queue"],
        "max_queue_length_m": event.get("max_queue_length_m"),
        "explanation": (f"{event['label'].capitalize()} stopped on {event['lane']} with the lane clear ahead for "
                        f"{analysis.parameters['clear_ahead_m']:.0f} m, for more than {analysis.parameters['obstruction_seconds']:.0f} s. "
                        f"{len(event['queue_behind'])} vehicle(s) queued behind it. The rule sees an obstruction, not its cause."),
        "thresholds": {key: analysis.parameters[key] for key in (
            "stopped_seconds", "queue_gap_m", "clear_ahead_m", "obstruction_seconds", "hysteresis_seconds")},
        "clearance": {
            "observed_clear_from_pts": pts(clearance["observed_clear_from_t"]),
            "clear_seconds_required": analysis.parameters["hysteresis_seconds"],
            "zone_observed_until_pts": pts(clearance["observed_until_t"]),
            "reason": clearance["reason"],
        },
        "zone": {"id": f"lane:{event['lane']}", "name": f"Lane {event['lane']}", "corners": []},
        "evidence_frames": _evidence_frames(member, sources, event["start_t"] - 1.0, event["end_t"]),
        "note": queue_rules.NOTE,
    }


def record_queue_incidents(analysis: QueueAnalysis, members) -> list[AccessIncident]:
    incidents = []
    for event in analysis.events:
        member = _incident_member(members, _entity_sources(analysis.emergency, event["vehicle_id"]))
        candidate = obstruction_candidate(analysis, event, member)
        offset = _offset(member)
        observed_until = candidate["clearance"]["zone_observed_until_pts"]
        incidents.append(_create_rule_incident(
            member, AccessIncident.KIND_LANE_OBSTRUCTION, candidate, zone_name=candidate["zone"]["name"],
            track=event["vehicle_id"], label=event["label"], first_pts=event["first_stopped_t"] - offset,
            stopped_pts=event["start_t"] - offset, candidate_pts=event["raised_t"] - offset,
            observed_until_pts=observed_until if observed_until is not None else event["end_t"] - offset,
            payload={"analysis_id": str(analysis.id), "rule_version": analysis.rule_version},
        ))
    return incidents


def record_suggestions(analysis: QueueAnalysis, members) -> list[IncidentSuggestion]:
    """A "likely permitted" suggestion for each blocked-access incident of a vehicle classified ``emergency``."""
    by_track = {}
    for vehicle_id, item in analysis.emergency.items():
        if item["status"] != "emergency":
            continue
        for source in item.get("sources") or []:
            by_track[(source["execution_id"], str(source["track_id"]))] = item
    if not by_track:
        return []
    executions = [member.execution_id for member in members]
    out = []
    for incident in AccessIncident.objects.filter(kind=AccessIncident.KIND_BLOCKED_ACCESS, execution_id__in=executions):
        item = by_track.get((str(incident.execution_id), str(incident.track_id)))
        if item is None:
            continue
        try:
            with transaction.atomic():
                suggestion, _ = IncidentSuggestion.objects.get_or_create(
                    incident=incident, kind=IncidentSuggestion.LIKELY_PERMITTED, rule_version=emergency_rules.RULE_VERSION,
                    defaults={"suggested_action": SUGGESTION_ACTION, "reason": SUGGESTION_REASON,
                              "evidence": {"vehicle_id": item["vehicle_id"], "classification": item, "note": emergency_rules.NOTE},
                              "analysis_id": str(analysis.id)},
                )
        except IntegrityError:
            suggestion = IncidentSuggestion.objects.get(incident=incident, kind=IncidentSuggestion.LIKELY_PERMITTED,
                                                        rule_version=emergency_rules.RULE_VERSION)
        out.append(suggestion)
    return out


# --- phase 06 -----------------------------------------------------------------------------------------------------


def forecast_rule_version() -> str:
    from . import access_risk, queue_forecast

    return f"{queue_forecast.RULE_VERSION}+{access_risk.RISK_VERSION}+{access_risk.ARRIVAL_VERSION}"


def run_forecast_analysis(queue_analysis: QueueAnalysis, configuration: JunctionConfigurationVersion, members, user) -> tuple[ForecastAnalysis, bool]:
    version = forecast_rule_version()
    existing = ForecastAnalysis.objects.filter(queue_analysis=queue_analysis, rule_version=version,
                                               configuration=configuration, created_by=user).first()
    if existing is not None:
        record_forecast_incidents(existing, members)
        return existing, False
    entities = entities_for(queue_analysis.match_set, members)
    result = forecast_analysis.analyse(queue_analysis.frames, entities, LaneGeometry(queue_analysis.lane_geometry.geometry),
                                       queue_analysis.inputs["zones"], configuration.configuration)
    params = forecast_analysis.parameters()
    try:
        with transaction.atomic():
            row = ForecastAnalysis.objects.create(
                site_id=queue_analysis.site_id, queue_analysis=queue_analysis, configuration=configuration,
                rule_version=version, parameters=params, timeline=result["timeline"],
                spillback_warnings=result["spillback_warnings"], risks=result["risks"],
                emergency_warnings=result["emergency_warnings"], stats=result["stats"],
                sha256=canonical_sha256({"queue_analysis": queue_analysis.sha256, "configuration": configuration.configuration_sha256,
                                         "parameters": params, "spillback": result["spillback_warnings"], "risks": result["risks"],
                                         "emergency": result["emergency_warnings"]}),
                created_by=user,
            )
            record_forecast_incidents(row, members)
    except IntegrityError:
        return ForecastAnalysis.objects.get(queue_analysis=queue_analysis, rule_version=version, configuration=configuration,
                                            created_by=user), False
    return row, True


def _sources_for_vehicles(queue_analysis, vehicle_ids) -> list:
    out = []
    for vehicle_id in vehicle_ids:
        out.extend(_entity_sources(queue_analysis.emergency, vehicle_id))
    return out


def spillback_candidate(forecast: ForecastAnalysis, warning: dict, member) -> dict:
    offset = _offset(member)
    qa = forecast.queue_analysis

    def pts(value):
        return None if value is None else _r(float(value) - offset)

    head = warning["inputs"]["head"]
    sources = _sources_for_vehicles(qa, [head])
    identity = _identity(AccessIncident.KIND_QUEUE_SPILLBACK_RISK, str(forecast.id), f"{warning['queue_id']}:{warning['zone_id']}",
                         warning["raised_t"])
    reached = warning.get("reached_t")
    ended_ok = warning["end_reason"].startswith("the forecast is over") and reached is None
    return {
        "kind": AccessIncident.KIND_QUEUE_SPILLBACK_RISK,
        "identity_sha256": identity,
        "evidence_status": AccessIncident.SUFFICIENT,
        "rule_version": forecast.rule_version,
        "forecast_id": str(forecast.id),
        "analysis_id": str(qa.id),
        "match_set_id": str(qa.match_set_id),
        "warning_id": warning["warning_id"],
        "queue_id": warning["queue_id"],
        "lane": warning["lane"],
        "zone_id": warning["zone_id"],
        "sources": sources,
        "clock": {"execution_id": str(member.execution_id), "offset_seconds": offset},
        "raised_pts": pts(warning["raised_t"]),
        "end_pts": pts(warning["end_t"]),
        "forecast_at_raise": warning["forecast_at_raise"],
        "predicted_reach_pts": pts(warning["forecast_at_raise"]["predicted_reach_t"]),
        "reached_pts": pts(reached),
        "inputs": warning["inputs"],
        "explanation": (f"Estimate: the queue on {warning['lane']} grows by {warning['inputs']['arrivals']} arrival(s) and "
                        f"{warning['inputs']['departures']} departure(s) over the input interval. At that rate its rear reaches "
                        f"{warning['zone_name']} in about {warning['forecast_at_raise']['label']}."),
        "thresholds": {"warn_seconds": forecast.parameters["queue_forecast"]["warn_seconds"],
                       "warn_hold_seconds": forecast.parameters["queue_forecast"]["warn_hold_seconds"],
                       "clear_seconds": forecast.parameters["queue_forecast"]["clear_seconds"],
                       "clear_hold_seconds": forecast.parameters["queue_forecast"]["clear_hold_seconds"]},
        "clearance": {
            "observed_clear_from_pts": pts(warning["end_t"]) if ended_ok else None,
            "clear_seconds_required": forecast.parameters["queue_forecast"]["clear_hold_seconds"],
            "zone_observed_until_pts": pts(warning["last_t"]),
            "reason": warning["end_reason"],
        },
        "zone": {"id": warning["zone_id"], "name": warning["zone_name"], "corners": []},
        "evidence_frames": _evidence_frames(member, sources, warning["raised_t"] - 1.0, warning["end_t"]),
        "note": "A forecast is an estimate for review. It never changes a measured state.",
    }


def emergency_candidate(forecast: ForecastAnalysis, warning: dict, member) -> dict:
    offset = _offset(member)
    qa = forecast.queue_analysis

    def pts(value):
        return None if value is None else _r(float(value) - offset)

    sources = _sources_for_vehicles(qa, [warning["vehicle_id"]])
    identity = _identity(AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT, str(forecast.id),
                         f"{warning['vehicle_id']}:{warning['zone_id']}", warning["raised_t"])
    arrival = warning["arrival_at_raise"]
    rng = arrival["range"]
    return {
        "kind": AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT,
        "identity_sha256": identity,
        "evidence_status": AccessIncident.SUFFICIENT,
        "rule_version": forecast.rule_version,
        "forecast_id": str(forecast.id),
        "analysis_id": str(qa.id),
        "match_set_id": str(qa.match_set_id),
        "warning_id": warning["warning_id"],
        "vehicle_id": warning["vehicle_id"],
        "label": warning["label"],
        "zone_id": warning["zone_id"],
        "sources": sources,
        "clock": {"execution_id": str(member.execution_id), "offset_seconds": offset},
        "raised_pts": pts(warning["raised_t"]),
        "end_pts": pts(warning["end_t"]),
        "zone_state_at_raise": warning["zone_state_at_raise"],
        "arrival_at_raise": arrival,
        "predicted_arrival_pts": pts(warning["predicted_arrival_t"]),
        "assumption": warning.get("assumption"),
        "evidence": warning["evidence"],
        "explanation": (f"Estimate: the emergency vehicle (detected) reaches {warning['zone_name']} in about {arrival['seconds']:.0f} s "
                        f"({rng[0]:.0f}–{'?' if rng[1] is None else f'{rng[1]:.0f}'} s) at its current speed. The zone is "
                        f"{'blocked' if warning['zone_state_at_raise'] == 'blocked' else 'at risk'}."
                        + (f" {warning['assumption'].capitalize()}." if warning.get("assumption") else "")),
        "thresholds": {"arrival_seconds": forecast.parameters["access_risk"]["arrival_seconds"]},
        "clearance": {"observed_clear_from_pts": None, "clear_seconds_required": 0,
                      "zone_observed_until_pts": pts(warning["end_t"]),
                      "reason": "close it with the blocked-access incident: the zone clearance is reviewed there"},
        "zone": {"id": warning["zone_id"], "name": warning["zone_name"], "corners": []},
        "evidence_frames": _evidence_frames(member, sources, warning["raised_t"] - 1.0, warning["end_t"]),
        "note": "An arrival time is a constant-velocity estimate for review.",
    }


def record_forecast_incidents(forecast: ForecastAnalysis, members) -> list[AccessIncident]:
    qa = forecast.queue_analysis
    out = []
    for warning in forecast.spillback_warnings:
        member = _incident_member(members, _sources_for_vehicles(qa, [warning["inputs"]["head"]]))
        candidate = spillback_candidate(forecast, warning, member)
        offset = _offset(member)
        out.append(_create_rule_incident(
            member, AccessIncident.KIND_QUEUE_SPILLBACK_RISK, candidate, zone_name=warning["zone_name"],
            track=warning["queue_id"], label=f"queue on {warning['lane']}",
            first_pts=warning["inputs"]["input_interval"][0] - offset, stopped_pts=warning["raised_t"] - offset,
            candidate_pts=warning["raised_t"] - offset, observed_until_pts=(warning["last_t"] or warning["end_t"]) - offset,
            payload={"forecast_id": str(forecast.id), "rule_version": forecast.rule_version},
        ))
    for warning in forecast.emergency_warnings:
        member = _incident_member(members, _sources_for_vehicles(qa, [warning["vehicle_id"]]))
        candidate = emergency_candidate(forecast, warning, member)
        offset = _offset(member)
        out.append(_create_rule_incident(
            member, AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT, candidate, zone_name=warning["zone_name"],
            track=warning["vehicle_id"], label=warning["label"], first_pts=warning["raised_t"] - offset,
            stopped_pts=warning["raised_t"] - offset, candidate_pts=warning["raised_t"] - offset,
            observed_until_pts=warning["end_t"] - offset,
            payload={"forecast_id": str(forecast.id), "rule_version": forecast.rule_version},
        ))
    return out


# --- phase 07 -----------------------------------------------------------------------------------------------------


def analyses_for_incident(incident: AccessIncident, user) -> dict:
    """The newest queue and forecast analyses of the user whose match set includes the incident's recording run."""
    queue = (QueueAnalysis.objects.select_related("match_set", "lane_geometry")
             .filter(created_by=user, match_set__mapped_sets__execution_id=incident.execution_id)
             .order_by("-created_at").first())
    forecast = None
    if queue is not None:
        forecast = (ForecastAnalysis.objects.select_related("configuration").filter(created_by=user, queue_analysis=queue)
                    .order_by("-created_at").first())
    return {"queue": queue, "forecast": forecast}


def incident_offset(incident: AccessIncident, queue: QueueAnalysis | None) -> float:
    if queue is None:
        return 0.0
    for mapped in queue.match_set.mapped_sets.select_related("alignment").all():
        if mapped.execution_id == incident.execution_id:
            return float(mapped.alignment.offset_seconds)
    return 0.0


def _incident_zone(incident: AccessIncident, zones: list[dict]) -> dict | None:
    zone_id = (incident.evidence or {}).get("zone_id") or incident.zone_id
    for zone in zones:
        if zone["id"] == zone_id:
            return zone
    return zones[0] if zones and incident.kind in (AccessIncident.KIND_BLOCKED_ACCESS, AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT) else None


def incident_context(incident: AccessIncident, user, at_pts: float | None = None) -> dict:
    found = analyses_for_incident(incident, user)
    queue, forecast = found["queue"], found["forecast"]
    offset = incident_offset(incident, queue)
    t = (at_pts if at_pts is not None else incident.candidate_pts) + offset
    zones = queue.inputs["zones"] if queue is not None else []
    zone = _incident_zone(incident, zones)
    context = {
        "evaluated_at_pts": _r(t - offset),
        "evaluated_at_common_t": _r(t),
        "queue_analysis_id": str(queue.id) if queue else None,
        "forecast_analysis_id": str(forecast.id) if forecast else None,
        "zone_id": zone["id"] if zone else None,
        "likely_permitted": incident.suggestions.filter(kind=IncidentSuggestion.LIKELY_PERMITTED).exists(),
        "emergency_approaching": incident.kind == AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT,
        "evidence": {"kind": incident.kind, "label": incident.label, "zone": incident.zone_name,
                     "candidate_pts": incident.candidate_pts, "explanation": (incident.evidence or {}).get("explanation")},
    }
    if forecast is not None:
        approaching = [w for w in forecast.emergency_warnings
                       if w["raised_t"] <= t + 1e-9 and t <= w["end_t"] + 2.0 and (zone is None or w["zone_id"] == zone["id"])]
        if approaching:
            context["emergency_approaching"] = True
            context["emergency_warnings"] = [{"vehicle_id": w["vehicle_id"], "raised_t": w["raised_t"],
                                              "arrival": w["arrival_at_raise"]} for w in approaching]
    if queue is not None and incident.kind == AccessIncident.KIND_QUEUE_SPILLBACK_RISK:
        geometry = LaneGeometry(queue.lane_geometry.geometry)
        lane_id = (incident.evidence or {}).get("lane")
        feeding = [lane for lane in geometry.lanes.values() if lane_id in lane.downstream]
        reaches = [z.get("name") or z["id"] for lane in feeding for z in zones
                   if z["id"] != context["zone_id"] and lane.interval_in_rect(z) is not None]
        context["hold_queue_reaches_zones"] = sorted(set(reaches))
        context["held_lanes"] = [lane.id for lane in feeding]
        from ..models import ConflictAnalysis

        conflict = ConflictAnalysis.objects.filter(match_set=queue.match_set, created_by=user).order_by("-created_at").first()
        lanes = set()
        if conflict is not None:
            frame = queue_rules.frame_at(queue.frames, t) or {"vehicles": []}
            lane_of = {row["vehicle_id"]: row["lane"] for row in frame["vehicles"]}
            for warning in conflict.warnings:
                if warning["warning_t"] <= t + 1e-9 and t <= warning["end_t"] + 1e-9:
                    for vehicle_id in warning["vehicle_ids"]:
                        if lane_of.get(vehicle_id) in [lane.id for lane in feeding]:
                            lanes.add(lane_of[vehicle_id])
        context["conflict_lanes"] = sorted(lanes)
    return context


def configuration_for(incident: AccessIncident, user, queue: QueueAnalysis | None) -> JunctionConfigurationVersion | None:
    if queue is not None:
        row = JunctionConfigurationVersion.objects.filter(site_id=queue.site_id).order_by("-version").first()
        if row is not None:
            return row
    return None


def recommend_for_incident(incident: AccessIncident, user, at_pts: float | None = None) -> list[IncidentRecommendation]:
    context = incident_context(incident, user, at_pts)
    found = analyses_for_incident(incident, user)
    configuration = configuration_for(incident, user, found["queue"])
    if configuration is None:
        raise ContextError("This junction has no configuration yet. Add its capabilities before asking for recommendations.", 409)
    playbook = recommendations.load_playbook()
    result = recommendations.recommend(incident.kind, context, playbook, configuration.configuration)
    batch = uuid.uuid4()
    now = timezone.now()
    rows = []
    with transaction.atomic():
        for row in result["recommendations"]:
            rows.append(IncidentRecommendation.objects.create(
                incident=incident, batch=batch, rule_version=result["rule_version"],
                playbook_version=result["playbook_version"], playbook_sha256=result["playbook_sha256"],
                configuration=configuration, entry_id=row["entry_id"], status=row["status"], rank=row["rank"],
                reason=row["reason"], entry=row, inputs={"context": context, "configuration_version": configuration.version},
                created_at=now,
            ))
    return rows


def current_batch(incident: AccessIncident) -> list[IncidentRecommendation]:
    latest = incident.recommendations.order_by("-created_at").first()
    if latest is None:
        return []
    return list(incident.recommendations.filter(batch=latest.batch).prefetch_related("decisions__verifications"))


DECISION_FIELDS = {"decision", "reason", "intervention", "source_pts", "expected_revision"}


def decide(incident: AccessIncident, recommendation: IncidentRecommendation, user, *, decision: str, reason: str,
           intervention: str, source_pts, expected_revision) -> RecommendationDecision:
    """Record an operator's decision. Accept or change applies the playbook action through the phase 02 service
    (normally ``record_response``); reject adds a note. Nothing happens without this call."""
    if decision not in (RecommendationDecision.ACCEPT, RecommendationDecision.CHANGE, RecommendationDecision.REJECT):
        raise ContextError("Choose accept, change or reject.")
    if recommendation.status != IncidentRecommendation.RECOMMENDED and decision != RecommendationDecision.REJECT:
        raise ContextError("Only a recommended option can be accepted. This one is " + recommendation.get_status_display().lower() + ".", 409)
    if recommendation.decisions.exists():
        raise ContextError("This recommendation was already decided. Ask for new recommendations to decide again.", 409)
    reason = (reason or "").strip()
    intervention = (intervention or "").strip()
    if decision == RecommendationDecision.CHANGE and not intervention:
        raise ContextError("Describe the changed intervention.")
    if decision == RecommendationDecision.REJECT and not reason:
        raise ContextError("Say why you reject this recommendation.")
    if source_pts is None and decision != RecommendationDecision.REJECT:
        raise ContextError("Give the recording time you reviewed; the deadline runs from it.")
    entry = recommendation.entry
    text = intervention or entry["intervention"]
    if decision == RecommendationDecision.REJECT:
        action, words = service.Action.NOTE, f"Rejected recommendation: {entry['intervention']}. {reason}"
    elif entry.get("decision_action") == "dismiss":
        action, words = service.Action.DISMISS, reason or f"Permitted: {entry['situation'].lower()} (accepted recommendation)."
    else:
        action, words = service.Action.RECORD_RESPONSE, f"{text}" + (f" ({reason})" if reason else "")
    payload_extra = {"recommendation_id": str(recommendation.id), "playbook_entry": recommendation.entry_id,
                     "playbook_version": recommendation.playbook_version, "decision": decision}
    with transaction.atomic():
        if action == service.Action.RECORD_RESPONSE and incident.state == AccessIncident.NEEDS_REVIEW:
            # Accepting a response on an incident that still needs review is the operator's confirmation too.
            incident = service.review_incident(incident, actor=user, action=service.Action.CONFIRM,
                                               expected_revision=expected_revision,
                                               reason="Confirmed when accepting a recommendation.", source_pts=source_pts,
                                               payload_extra=payload_extra)
            expected_revision = incident.revision
        updated = service.review_incident(incident, actor=user, action=action, expected_revision=expected_revision,
                                          reason=words[: service.MAX_REASON_LENGTH], source_pts=source_pts,
                                          payload_extra=payload_extra)
        history = updated.actions.order_by("-revision").first()
        deadline = None
        within = entry.get("deadline_seconds")
        if decision != RecommendationDecision.REJECT and source_pts is not None and within is not None:
            deadline = float(source_pts) + float(within)
        return RecommendationDecision.objects.create(
            recommendation=recommendation, decision=decision, reason=reason, intervention=intervention,
            action=history, actor=user, acted_at=history.acted_at, source_pts=source_pts, deadline_pts=deadline,
        )


def _series_zone_clear(queue: QueueAnalysis, zone: dict) -> list:
    rows = []
    for frame in queue.frames:
        occupied = any(row.get("position") and queue_rules.in_rect(row["position"], zone) for row in frame["vehicles"])
        rows.append((frame["t"], not occupied))
    return rows


def _series_queue(forecast: ForecastAnalysis, lane: str, zone_id: str | None, metric: str) -> list:
    rows = []
    for frame in forecast.timeline:
        items = [item for item in frame["forecasts"] if item["lane"] == lane]
        if not items:
            rows.append((frame["t"], True if metric == "queue_not_growing" else None))
            continue
        item = max(items, key=lambda value: value["length_vehicles"])
        if item["status"] == "insufficient":
            rows.append((frame["t"], None))
            continue
        growing = item["status"] == "growing"
        if metric == "queue_not_growing":
            rows.append((frame["t"], not growing))
        else:
            reached = any(target["target"] == zone_id and target["status"] == "reached" for target in item["targets"])
            rows.append((frame["t"], (not growing) and not reached))
    return rows


def verification_for(decision: RecommendationDecision, incident: AccessIncident, user, as_of_pts: float | None = None) -> dict:
    found = analyses_for_incident(incident, user)
    queue, forecast = found["queue"], found["forecast"]
    offset = incident_offset(incident, queue)
    outcome = decision.recommendation.entry["expected_outcome"]
    accepted = float(decision.source_pts) + offset
    end = max((frame["t"] for frame in queue.frames), default=accepted) if queue is not None else accepted
    as_of = (float(as_of_pts) + offset) if as_of_pts is not None else end
    metric = outcome.get("metric")
    series, clear_from = None, None
    if metric == "zone_clear" and queue is not None:
        zone = _incident_zone(incident, queue.inputs["zones"])
        series = _series_zone_clear(queue, zone) if zone else []
    elif metric in ("queue_not_growing", "queue_rear_stops_before_zone") and forecast is not None:
        lane = (incident.evidence or {}).get("lane")
        series = _series_queue(forecast, lane, (incident.evidence or {}).get("zone_id"), metric)
    elif metric == "warning_cleared":
        value = incident.current_clearance().get("observed_clear_from_pts")
        clear_from = None if value is None else float(value) + offset
    result = verification.verify(outcome, accepted, min(as_of, end) if queue is not None else as_of, series, clear_from)
    # Report times in the incident recording's source time, like every other incident time.
    for key in ("accepted_t", "deadline_t", "as_of_t", "achieved_t", "observed_from_t", "last_observed_t"):
        if result.get(key) is not None:
            result[key.replace("_t", "_pts")] = _r(result[key] - offset)
    result["recording_end_pts"] = _r(end - offset)
    if result["status"] == verification.NOT_ACHIEVED:
        result["next_step"] = decision.recommendation.entry.get("next_step")
    if result["status"] == verification.ACHIEVED:
        result["offer"] = "Review clearance: the outcome was observed. Closing still needs your reviewed time."
    if result["status"] == verification.UNKNOWN:
        result["offer"] = "Check the footage: the evidence is stale or missing."
    return result


def verify_incident(incident: AccessIncident, user, as_of_pts: float | None = None) -> list[RecommendationVerification]:
    """Evaluate every accepted decision of the current batch and record each result in the incident history."""
    out = []
    for recommendation in current_batch(incident):
        for decision in recommendation.decisions.all():
            if decision.decision == RecommendationDecision.REJECT:
                continue
            result = verification_for(decision, incident, user, as_of_pts)
            with transaction.atomic():
                action = service.record_system_entry(
                    incident, AccessIncidentAction.VERIFICATION, source_pts=result.get("as_of_pts"),
                    reason=f"{result['status_label']}: {result['expected']}. {result['reason']}.",
                    payload={"decision_id": str(decision.id), "recommendation_id": str(recommendation.id),
                             "rule_version": verification.RULE_VERSION, "status": result["status"]},
                )
                out.append(RecommendationVerification.objects.create(
                    decision=decision, rule_version=verification.RULE_VERSION, status=result["status"], result=result,
                    as_of_pts=result.get("as_of_pts") or 0.0, action=action,
                ))
    return out


# --- reproduce ----------------------------------------------------------------------------------------------------


def reproduce(incident: AccessIncident, user, members_for) -> tuple[dict, str]:
    """Repeat the rule that recorded ``incident`` on the stored inputs. Returns ({identity: digest}, source words).
    ``members_for(match_set)`` gives the ordered mapped observation sets. Writes nothing."""
    evidence = incident.evidence or {}
    if incident.kind == AccessIncident.KIND_LANE_OBSTRUCTION:
        stored = QueueAnalysis.objects.select_related("match_set", "lane_geometry").get(id=evidence["analysis_id"], created_by=user)
        members = members_for(stored.match_set)
        fresh = compute_queue_analysis(stored.match_set, members, stored.lane_geometry, stored.inputs.get("signals"),
                                       light_bar=stored.inputs.get("light_bar_check", True))
        copy = QueueAnalysis(id=stored.id, site_id=stored.site_id, match_set=stored.match_set, lane_geometry=stored.lane_geometry,
                             rule_version=stored.rule_version, parameters=stored.parameters, inputs=fresh["inputs"],
                             emergency=fresh["emergency"], frames=fresh["frames"], events=fresh["events"], stats=fresh["stats"])
        out = {}
        for event in copy.events:
            member = _incident_member(members, _entity_sources(copy.emergency, event["vehicle_id"]))
            candidate = obstruction_candidate(copy, event, member)
            out[candidate["identity_sha256"]] = evidence_digest(candidate)
        return out, "the stored camera positions"
    stored = ForecastAnalysis.objects.select_related("queue_analysis", "queue_analysis__match_set", "queue_analysis__lane_geometry",
                                                     "configuration").get(id=evidence["forecast_id"], created_by=user)
    qa = stored.queue_analysis
    members = members_for(qa.match_set)
    entities = entities_for(qa.match_set, members)
    fresh = forecast_analysis.analyse(qa.frames, entities, LaneGeometry(qa.lane_geometry.geometry), qa.inputs["zones"],
                                      stored.configuration.configuration)
    copy = ForecastAnalysis(id=stored.id, site_id=stored.site_id, queue_analysis=qa, configuration=stored.configuration,
                            rule_version=stored.rule_version, parameters=stored.parameters, timeline=fresh["timeline"],
                            spillback_warnings=fresh["spillback_warnings"], risks=fresh["risks"],
                            emergency_warnings=fresh["emergency_warnings"], stats=fresh["stats"])
    out = {}
    for warning in copy.spillback_warnings:
        member = _incident_member(members, _sources_for_vehicles(qa, [warning["inputs"]["head"]]))
        candidate = spillback_candidate(copy, warning, member)
        out[candidate["identity_sha256"]] = evidence_digest(candidate)
    for warning in copy.emergency_warnings:
        member = _incident_member(members, _sources_for_vehicles(qa, [warning["vehicle_id"]]))
        candidate = emergency_candidate(copy, warning, member)
        out[candidate["identity_sha256"]] = evidence_digest(candidate)
    return out, "the stored queue states"


RULE_KINDS = (AccessIncident.KIND_LANE_OBSTRUCTION, AccessIncident.KIND_QUEUE_SPILLBACK_RISK,
              AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT)


# --- serialisation ------------------------------------------------------------------------------------------------


def suggestion_data(row: IncidentSuggestion) -> dict:
    return {"id": str(row.id), "kind": row.kind, "rule_version": row.rule_version, "suggested_action": row.suggested_action,
            "reason": row.reason, "evidence": row.evidence, "created_at": row.created_at.isoformat()}


def verification_data(row: RecommendationVerification) -> dict:
    return {"id": str(row.id), "status": row.status, "rule_version": row.rule_version, "as_of_pts": row.as_of_pts,
            "result": row.result, "created_at": row.created_at.isoformat() if hasattr(row, "created_at") and row.created_at else None}


def decision_data(row: RecommendationDecision) -> dict:
    verifications = sorted(row.verifications.all(), key=lambda item: (item.as_of_pts, str(item.id)))
    return {"id": str(row.id), "decision": row.decision, "decision_label": row.get_decision_display(), "reason": row.reason,
            "intervention": row.intervention, "source_pts": row.source_pts, "deadline_pts": row.deadline_pts,
            "acted_at": row.acted_at.isoformat(), "actor": getattr(row.actor, "username", ""),
            "action_revision": row.action.revision if row.action_id else None,
            "verifications": [verification_data(item) for item in verifications],
            "latest_verification": verification_data(verifications[-1]) if verifications else None}


def recommendation_data(row: IncidentRecommendation) -> dict:
    decisions = list(row.decisions.all())
    return {"id": str(row.id), "batch": str(row.batch), "entry_id": row.entry_id, "status": row.status,
            "status_label": row.get_status_display(), "rank": row.rank, "reason": row.reason, "entry": row.entry,
            "rule_version": row.rule_version, "playbook_version": row.playbook_version,
            "configuration_version": row.configuration.version, "inputs": row.inputs,
            "created_at": row.created_at.isoformat(),
            "decision": decision_data(decisions[0]) if decisions else None,
            "decision_url": f"/api/access-incidents/{row.incident_id}/recommendations/{row.id}/decision"}


def incident_extras(incident: AccessIncident) -> dict:
    batch = current_batch(incident)
    batch.sort(key=lambda row: (row.rank is None, row.rank or 0, row.entry_id))
    return {
        "suggestions": [suggestion_data(row) for row in incident.suggestions.order_by("created_at", "id")],
        "recommendations": [recommendation_data(row) for row in batch],
        "recommendations_url": f"/api/access-incidents/{incident.id}/recommendations",
        "verify_url": f"/api/access-incidents/{incident.id}/verify",
    }
