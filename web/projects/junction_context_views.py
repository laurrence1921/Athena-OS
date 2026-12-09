"""Junction Zero phases 05-07: lane states, forecasts and recommendations, as an owner-scoped JSON API.

* ``GET/POST /api/junction/lane-geometries`` and ``/api/junction/configurations``: versioned inputs per site.
* ``GET/POST /api/junction/queue-analyses`` (``{match_set_id, lane_geometry_id, signals?, light_bar?}``), ``/<id>``,
  ``/<id>/at?t=``: vehicle states, queues and obstruction episodes. Nothing after ``t`` is used.
* ``GET/POST /api/junction/forecast-analyses`` (``{queue_analysis_id, configuration_id}``), ``/<id>``, ``/<id>/at?t=``:
  queue forecasts, zones at risk and emergency arrival estimates.
* ``GET/POST /api/access-incidents/<id>/recommendations``, ``POST .../<rec_id>/decision`` and
  ``GET/POST /api/access-incidents/<id>/verify``: the phase 07 decision support.

Anything another person created answers 404. Rule incidents are reviewed through the phase 02 incident API.
"""

from __future__ import annotations

import math

from django.http import HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_http_methods

from .models import (
    AccessIncident,
    ForecastAnalysis,
    IncidentRecommendation,
    JunctionConfigurationVersion,
    LaneGeometryVersion,
    QueueAnalysis,
    Site,
)
from .operations import access_incidents as service
from .operations import forecast_analysis, junction_context, queue_rules, recommendations
from .operations.lanes import LaneGeometry
from .permissions import access
from .road_views import _body, _keys, _match_sets, _ordered_members, _uuid
from .vision_views import _error, _no_store

LIST_LIMIT = 200
BAND_SECONDS = 30.0


def _ok(data: dict, status: int = 200):
    return _no_store(JsonResponse(data, status=status))


def _sites(user):
    return Site.objects.filter(created_by=user)


def _time(request) -> float:
    try:
        t = float(request.GET.get("t", ""))
    except ValueError:
        raise ValueError("Give the time as a number of seconds (t).") from None
    if not math.isfinite(t):
        raise ValueError("Give the time as a number of seconds (t).")
    return t


def _number_or_none(value, what):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"The {what} must be a number of seconds, zero or more.")
    return float(value)


# --- versioned inputs ---------------------------------------------------------------------------------------------


def _geometry_data(row: LaneGeometryVersion, full: bool = True) -> dict:
    data = {"id": str(row.id), "site_id": str(row.site_id), "version": row.version, "sha256": row.geometry_sha256,
            "lane_count": len(row.geometry.get("lanes", [])), "created_at": row.created_at.isoformat()}
    if full:
        data["geometry"] = row.geometry
    return data


@access(POST="label")
@require_http_methods(["GET", "POST"])
def lane_geometries(request: HttpRequest):
    if request.method == "GET":
        rows = LaneGeometryVersion.objects.filter(created_by=request.user, site__created_by=request.user).order_by("-created_at")
        return _ok({"lane_geometries": [_geometry_data(row, full=False) for row in rows[:LIST_LIMIT]]})
    try:
        payload = _body(request)
        _keys(payload, {"site_id", "geometry"})
        site = get_object_or_404(_sites(request.user), id=_uuid(payload["site_id"], "site"))
        row = junction_context.create_lane_geometry(site, payload["geometry"], request.user)
    except junction_context.ContextError as error:
        return _error(error.message, error.status)
    except ValueError as error:
        return _error(str(error))
    return _ok({"lane_geometry": _geometry_data(row)}, status=201)


def _configuration_data(row: JunctionConfigurationVersion) -> dict:
    playbook = recommendations.load_playbook()
    names = playbook.get("capability_names", {})
    return {"id": str(row.id), "site_id": str(row.site_id), "version": row.version, "sha256": row.configuration_sha256,
            "configuration": row.configuration,
            "capabilities": [{"id": item, "name": names.get(item, item)} for item in row.configuration.get("capabilities", [])],
            "created_at": row.created_at.isoformat()}


@access(POST="label")
@require_http_methods(["GET", "POST"])
def configurations(request: HttpRequest):
    if request.method == "GET":
        rows = JunctionConfigurationVersion.objects.filter(created_by=request.user, site__created_by=request.user).order_by("-created_at")
        return _ok({"configurations": [_configuration_data(row) for row in rows[:LIST_LIMIT]],
                    "default": recommendations.default_configuration()})
    try:
        payload = _body(request)
        _keys(payload, {"site_id", "configuration"})
        site = get_object_or_404(_sites(request.user), id=_uuid(payload["site_id"], "site"))
        row = junction_context.create_configuration(site, payload["configuration"], request.user)
    except junction_context.ContextError as error:
        return _error(error.message, error.status)
    except ValueError as error:
        return _error(str(error))
    return _ok({"configuration": _configuration_data(row)}, status=201)


# --- phase 05 -----------------------------------------------------------------------------------------------------


def _queue_analyses(user):
    return QueueAnalysis.objects.select_related("match_set", "lane_geometry").filter(created_by=user, match_set__site__created_by=user)


def _incident_links(user, kind: str, identities) -> dict:
    rows = AccessIncident.objects.filter(kind=kind, operation__created_by=user, identity_sha256__in=list(identities))
    return {row.identity_sha256: {"id": str(row.id), "state": row.state, "state_label": row.get_state_display(),
                                  "url": f"/junction/incidents?incident={row.id}&t={row.candidate_pts:.3f}"} for row in rows}


def _queue_summary(row: QueueAnalysis) -> dict:
    return {"id": str(row.id), "match_set_id": str(row.match_set_id), "match_set_name": row.match_set.name,
            "lane_geometry_id": str(row.lane_geometry_id), "lane_geometry_version": row.lane_geometry.version,
            "rule_version": row.rule_version, "obstruction_count": len(row.events), "stats": row.stats, "sha256": row.sha256,
            "created_at": row.created_at.isoformat()}


def _queue_detail(user, row: QueueAnalysis) -> dict:
    members = _ordered_members(row.match_set)
    links = {}
    if members:
        identities = {}
        for event in row.events:
            identities[junction_context._identity(AccessIncident.KIND_LANE_OBSTRUCTION, str(row.id), event["vehicle_id"],
                                                  event["start_t"])] = event["event_id"]
        found = _incident_links(user, AccessIncident.KIND_LANE_OBSTRUCTION, identities)
        links = {identities[key]: value for key, value in found.items()}
    return {
        **_queue_summary(row),
        "parameters": row.parameters,
        "inputs": {key: value for key, value in row.inputs.items() if key != "visibility_regions"},
        "lanes": row.lane_geometry.geometry,
        "emergency": row.emergency,
        "events": [{**event, "incident": links.get(event["event_id"])} for event in row.events],
        "state_labels": queue_rules.STATE_LABELS,
        "note": queue_rules.NOTE,
        "at_url": f"/api/junction/queue-analyses/{row.id}/at",
    }


@access(POST="label")
@require_http_methods(["GET", "POST"])
def queue_analyses(request: HttpRequest):
    if request.method == "GET":
        rows = _queue_analyses(request.user).order_by("-created_at")
        wanted = request.GET.get("match_set", "").strip()
        if wanted:
            try:
                rows = rows.filter(match_set_id=_uuid(wanted, "match set"))
            except ValueError as error:
                return _error(str(error))
        return _ok({"analyses": [_queue_summary(row) for row in rows[:LIST_LIMIT]], "note": queue_rules.NOTE})
    try:
        payload = _body(request)
        _keys(payload, {"match_set_id", "lane_geometry_id"}, {"signals", "light_bar"})
        match_set = get_object_or_404(_match_sets(request.user), id=_uuid(payload["match_set_id"], "match set"))
        geometry = get_object_or_404(LaneGeometryVersion.objects.filter(created_by=request.user, site_id=match_set.site_id),
                                     id=_uuid(payload["lane_geometry_id"], "lane geometry"))
        signals = payload.get("signals")
        if signals is not None and not isinstance(signals, dict):
            raise ValueError("Send the signal timeline as an object, or leave it out for a junction without signals.")
        light_bar = payload.get("light_bar", True)
        if not isinstance(light_bar, bool):
            raise ValueError("light_bar must be true or false.")
    except ValueError as error:
        return _error(str(error))
    members = _ordered_members(match_set)
    if not members:
        return _error("This match set has no mapped recordings.", 409)
    row, created = junction_context.run_queue_analysis(match_set, members, geometry, signals, request.user, light_bar=light_bar)
    row = _queue_analyses(request.user).get(pk=row.pk)
    return _ok({"analysis": _queue_detail(request.user, row), "created": created}, status=201 if created else 200)


@access()
@require_http_methods(["GET"])
def queue_analysis_detail(request: HttpRequest, analysis_id):
    row = get_object_or_404(_queue_analyses(request.user), id=analysis_id)
    return _ok(_queue_detail(request.user, row))


@access()
@require_http_methods(["GET"])
def queue_analysis_at(request: HttpRequest, analysis_id):
    row = get_object_or_404(_queue_analyses(request.user), id=analysis_id)
    try:
        t = _time(request)
    except ValueError as error:
        return _error(str(error))
    frame = queue_rules.frame_at(row.frames, t)
    events = [event for event in row.events if event["raised_t"] <= t + 1e-9]
    return _ok({"t": t, "frame": frame, "events_raised": [{key: event[key] for key in (
        "event_id", "vehicle_id", "lane", "raised_t", "start_t")} | {"open": event["end_t"] > t} for event in events],
        "state_labels": queue_rules.STATE_LABELS})


# --- phase 06 -----------------------------------------------------------------------------------------------------


def _forecasts(user):
    return ForecastAnalysis.objects.select_related(
        "queue_analysis", "queue_analysis__match_set", "queue_analysis__lane_geometry", "configuration"
    ).filter(created_by=user, queue_analysis__match_set__site__created_by=user)


def _forecast_summary(row: ForecastAnalysis) -> dict:
    return {"id": str(row.id), "queue_analysis_id": str(row.queue_analysis_id), "match_set_name": row.queue_analysis.match_set.name,
            "configuration_version": row.configuration.version, "rule_version": row.rule_version,
            "spillback_warning_count": len(row.spillback_warnings), "emergency_warning_count": len(row.emergency_warnings),
            "risk_count": len(row.risks), "stats": row.stats, "sha256": row.sha256, "created_at": row.created_at.isoformat()}


def _forecast_detail(user, row: ForecastAnalysis) -> dict:
    spill = {junction_context._identity(AccessIncident.KIND_QUEUE_SPILLBACK_RISK, str(row.id),
                                        f"{w['queue_id']}:{w['zone_id']}", w["raised_t"]): w["warning_id"] for w in row.spillback_warnings}
    emerg = {junction_context._identity(AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT, str(row.id),
                                        f"{w['vehicle_id']}:{w['zone_id']}", w["raised_t"]): w["warning_id"] for w in row.emergency_warnings}
    links = {spill[k]: v for k, v in _incident_links(user, AccessIncident.KIND_QUEUE_SPILLBACK_RISK, spill).items()}
    links.update({emerg[k]: v for k, v in _incident_links(user, AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT, emerg).items()})
    return {
        **_forecast_summary(row),
        "parameters": row.parameters,
        "configuration": row.configuration.configuration,
        "spillback_warnings": [{**w, "incident": links.get(w["warning_id"])} for w in row.spillback_warnings],
        "emergency_warnings": [{**w, "incident": links.get(w["warning_id"])} for w in row.emergency_warnings],
        "risks": row.risks,
        "note": "Forecasts are estimates for review. They never change a measured state.",
        "at_url": f"/api/junction/forecast-analyses/{row.id}/at",
    }


@access(POST="label")
@require_http_methods(["GET", "POST"])
def forecast_analyses(request: HttpRequest):
    if request.method == "GET":
        rows = _forecasts(request.user).order_by("-created_at")
        return _ok({"analyses": [_forecast_summary(row) for row in rows[:LIST_LIMIT]]})
    try:
        payload = _body(request)
        _keys(payload, {"queue_analysis_id", "configuration_id"})
        queue = get_object_or_404(_queue_analyses(request.user), id=_uuid(payload["queue_analysis_id"], "queue analysis"))
        configuration = get_object_or_404(
            JunctionConfigurationVersion.objects.filter(created_by=request.user, site_id=queue.site_id),
            id=_uuid(payload["configuration_id"], "junction configuration"),
        )
    except ValueError as error:
        return _error(str(error))
    members = _ordered_members(queue.match_set)
    row, created = junction_context.run_forecast_analysis(queue, configuration, members, request.user)
    row = _forecasts(request.user).get(pk=row.pk)
    return _ok({"analysis": _forecast_detail(request.user, row), "created": created}, status=201 if created else 200)


@access()
@require_http_methods(["GET"])
def forecast_analysis_detail(request: HttpRequest, analysis_id):
    row = get_object_or_404(_forecasts(request.user), id=analysis_id)
    return _ok(_forecast_detail(request.user, row))


@access()
@require_http_methods(["GET"])
def forecast_analysis_at(request: HttpRequest, analysis_id):
    row = get_object_or_404(_forecasts(request.user), id=analysis_id)
    try:
        t = _time(request)
    except ValueError as error:
        return _error(str(error))
    frame = forecast_analysis.frame_at(row.timeline, t)
    raised = lambda items: [item for item in items if item["raised_t"] <= t + 1e-9]  # noqa: E731
    geometry = LaneGeometry(row.queue_analysis.lane_geometry.geometry)
    bands = []
    for item in (frame or {}).get("forecasts", []):
        lane = geometry.lanes.get(item["lane"])
        if lane is None or item.get("status") != "growing" or not item.get("growth_mps"):
            continue
        # Queues grow upstream: the rear moves towards the lane start (smaller distance along the lane).
        to_s = max(0.0, item["rear_s"] - item["growth_mps"] * BAND_SECONDS)
        bands.append({"lane": item["lane"], "queue_id": item["queue_id"],
                      "from": [round(v, 3) for v in lane.point(item["rear_s"])],
                      "to": [round(v, 3) for v in lane.point(to_s)], "horizon_s": BAND_SECONDS,
                      "label": f"Estimate: queue rear in {BAND_SECONDS:.0f} s"})
    return _ok({
        "t": t,
        "frame": frame,
        "bands": bands,
        "spillback_warnings": [{key: w[key] for key in ("warning_id", "lane", "zone_id", "zone_name", "raised_t", "end_t",
                                                        "forecast_at_raise")} | {"open": w["end_t"] > t}
                               for w in raised(row.spillback_warnings)],
        "emergency_warnings": [{key: w[key] for key in ("warning_id", "vehicle_id", "zone_id", "zone_name", "raised_t", "end_t",
                                                        "arrival_at_raise", "zone_state_at_raise")} | {"open": w["end_t"] > t}
                               for w in raised(row.emergency_warnings)],
        "note": "Estimate: forecasts use only observations up to this time.",
    })


# --- phase 07 -----------------------------------------------------------------------------------------------------


def _incident(user, incident_id):
    return get_object_or_404(AccessIncident.objects.select_related("execution", "recording").filter(operation__created_by=user),
                             id=incident_id)


def _batch(incident) -> list[dict]:
    return junction_context.incident_extras(incident)["recommendations"]


@access(POST="label")
@require_http_methods(["GET", "POST"])
def incident_recommendations(request: HttpRequest, incident_id):
    incident = _incident(request.user, incident_id)
    if request.method == "GET":
        return _ok({"recommendations": _batch(incident), "note": recommendations.NOTE})
    try:
        payload = _body(request) if request.body else {}
        _keys(payload, set(), {"at_pts"})
        at_pts = _number_or_none(payload.get("at_pts"), "recording time")
        junction_context.recommend_for_incident(incident, request.user, at_pts)
    except junction_context.ContextError as error:
        return _error(error.message, error.status)
    except ValueError as error:
        return _error(str(error))
    return _ok({"recommendations": _batch(incident), "note": recommendations.NOTE}, status=201)


@access(POST="label")
@require_http_methods(["POST"])
def recommendation_decision(request: HttpRequest, incident_id, recommendation_id):
    incident = _incident(request.user, incident_id)
    recommendation = get_object_or_404(IncidentRecommendation.objects.filter(incident=incident), id=recommendation_id)
    try:
        payload = _body(request)
        _keys(payload, {"decision", "expected_revision"}, {"reason", "intervention", "source_pts"})
        source_pts = _number_or_none(payload.get("source_pts"), "recording time")
        for key in ("reason", "intervention"):
            if payload.get(key) is not None and (not isinstance(payload[key], str) or len(payload[key]) > service.MAX_REASON_LENGTH):
                raise ValueError(f"Keep the {key} to at most {service.MAX_REASON_LENGTH} characters.")
        decision = junction_context.decide(
            incident, recommendation, request.user, decision=payload["decision"], reason=payload.get("reason") or "",
            intervention=payload.get("intervention") or "", source_pts=source_pts,
            expected_revision=payload["expected_revision"],
        )
    except junction_context.ContextError as error:
        return _error(error.message, error.status)
    except service.IncidentError as error:
        return _error(error.message, error.status)
    except ValueError as error:
        return _error(str(error))
    incident.refresh_from_db()
    return _ok({"decision": junction_context.decision_data(decision), "recommendations": _batch(incident),
                "revision": incident.revision, "state": incident.state}, status=201)


@access(POST="label")
@require_http_methods(["GET", "POST"])
def incident_verify(request: HttpRequest, incident_id):
    """GET evaluates without writing; POST evaluates and writes each result to the incident history."""
    incident = _incident(request.user, incident_id)
    try:
        if request.method == "GET":
            as_of = _number_or_none(float(request.GET["as_of_pts"]) if request.GET.get("as_of_pts") else None, "recording time")
        else:
            payload = _body(request) if request.body else {}
            _keys(payload, set(), {"as_of_pts"})
            as_of = _number_or_none(payload.get("as_of_pts"), "recording time")
    except ValueError as error:
        return _error(str(error))
    if request.method == "GET":
        results = []
        for recommendation in junction_context.current_batch(incident):
            for decision in recommendation.decisions.all():
                if decision.decision != "reject":
                    results.append({"decision_id": str(decision.id), "entry_id": recommendation.entry_id,
                                    **junction_context.verification_for(decision, incident, request.user, as_of)})
        return _ok({"results": results})
    rows = junction_context.verify_incident(incident, request.user, as_of)
    incident.refresh_from_db()
    return _ok({"results": [junction_context.verification_data(row) for row in rows], "recommendations": _batch(incident),
                "revision": incident.revision}, status=201)
