"""Junction Zero phase 04: possible vehicle conflicts in a recorded junction.

Owner-scoped JSON API (anything another person created answers 404):

* ``GET/POST /api/junction/conflict-analyses``: list, or run the rule on a match set (``{"match_set_id"}``).
  Running it again with the same rule version returns the stored analysis.
* ``GET /api/junction/conflict-analyses/<id>``: warnings with their incidents, parameters and statistics.
* ``GET /api/junction/conflict-analyses/<id>/at?t=``: the rule's estimates at one common time, for the
  recorded junction view: observed trails, estimated paths, pair decisions and the warnings raised by then.
  Nothing after ``t`` is used.

Warnings are reviewed, answered and closed through the phase 02 incident API.
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict

from django.db import IntegrityError, transaction
from django.http import Http404, HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_http_methods

from .models import AccessIncident, ConflictAnalysis
from .operations import conflict_incidents, conflict_rules
from .permissions import access
from .road_views import _body, _keys, _match_sets, _ordered_members, _uuid
from .vision_views import _error, _no_store

LIST_LIMIT = 200


def _ok(data: dict, status: int = 200):
    return _no_store(JsonResponse(data, status=status))


def _analyses(user):
    return ConflictAnalysis.objects.select_related("match_set", "match_set__site").filter(
        created_by=user, match_set__site__created_by=user
    )


def _incidents_by_identity(user, analysis: ConflictAnalysis) -> dict:
    identities = [conflict_incidents.warning_identity(analysis, warning) for warning in analysis.warnings]
    rows = (
        AccessIncident.objects.filter(
            kind=AccessIncident.KIND_POSSIBLE_CONFLICT,
            operation__created_by=user,
            observations__identity_sha256__in=identities,
        )
        .prefetch_related("observations")
        .distinct()
    )
    found = {}
    for incident in rows:
        for observation in incident.observations.all():
            found[observation.identity_sha256] = incident
    return found


def _incident_link(incident: AccessIncident | None, pts: float | None) -> dict | None:
    if incident is None:
        return None
    query = f"incident={incident.id}" + (f"&t={pts:.3f}" if pts is not None else "")
    return {
        "id": str(incident.id),
        "state": incident.state,
        "state_label": dict(AccessIncident.STATE_CHOICES).get(incident.state, incident.state),
        "url": f"/junction/incidents?{query}",
    }


def _warning_row(analysis, warning, incidents, offset) -> dict:
    incident = incidents.get(conflict_incidents.warning_identity(analysis, warning))
    return {
        "warning_id": warning["warning_id"],
        "pair": warning["pair"],
        "vehicle_ids": warning["vehicle_ids"],
        "vehicles": [conflict_incidents.short_vehicle(item) for item in warning["vehicle_ids"]],
        "labels": warning["labels"],
        "first_conflict_t": warning["first_conflict_t"],
        "warning_t": warning["warning_t"],
        "last_conflict_t": warning.get("last_conflict_t"),
        "end_t": warning["end_t"],
        "closest": warning["closest"],
        "clearance": warning["clearance"],
        "explanation": warning["decision_evidence"]["explanation"],
        "sources": warning["sources"],
        "incident": _incident_link(incident, round(warning["warning_t"] - offset, 3)),
    }


def _summary(row: ConflictAnalysis) -> dict:
    return {
        "id": str(row.id),
        "match_set_id": str(row.match_set_id),
        "match_set_name": row.match_set.name,
        "rule_version": row.rule_version,
        "warning_count": len(row.warnings),
        "stats": row.stats,
        "sha256": row.sha256,
        "created_at": row.created_at.isoformat(),
    }


def _detail(user, row: ConflictAnalysis, members) -> dict:
    offset = float(conflict_incidents.reference_member(members).alignment.offset_seconds) if members else 0.0
    incidents = _incidents_by_identity(user, row)
    return {
        **_summary(row),
        "parameters": row.parameters,
        "warnings": [_warning_row(row, warning, incidents, offset) for warning in row.warnings],
        "timeline": row.timeline,
        "note": conflict_rules.NOTE,
        "at_url": f"/api/junction/conflict-analyses/{row.id}/at",
    }


@access(POST="label")
@require_http_methods(["GET", "POST"])
def conflict_analyses(request: HttpRequest):
    if request.method == "GET":
        rows = _analyses(request.user)
        wanted = request.GET.get("match_set", "").strip()
        if wanted:
            try:
                rows = rows.filter(match_set_id=_uuid(wanted, "match set"))
            except ValueError as error:
                return _error(str(error))
        return _ok({"analyses": [_summary(row) for row in rows[:LIST_LIMIT]], "note": conflict_rules.NOTE})
    try:
        payload = _body(request)
        _keys(payload, {"match_set_id"})
        match_set_id = _uuid(payload["match_set_id"], "match set")
    except ValueError as error:
        return _error(str(error))
    match_set = get_object_or_404(_match_sets(request.user), id=match_set_id)
    members = _ordered_members(match_set)
    if len(members) < 1:
        return _error("This match set has no mapped recordings.", 409)
    parameters = conflict_rules.parameters()
    existing = _analyses(request.user).filter(match_set=match_set, rule_version=parameters["rule_version"]).first()
    if existing is not None:
        conflict_incidents.record_warnings(existing, members)
        return _ok({"analysis": _detail(request.user, existing, members), "created": False})
    result = conflict_incidents.run_analysis(match_set, members)
    try:
        with transaction.atomic():
            row = ConflictAnalysis.objects.create(
                site_id=match_set.site_id,
                match_set=match_set,
                rule_version=parameters["rule_version"],
                parameters=parameters,
                warnings=result["warnings"],
                timeline=result["timeline"],
                stats=result["stats"],
                sha256=conflict_incidents.analysis_digest(match_set, parameters, result),
                created_by=request.user,
            )
            conflict_incidents.record_warnings(row, members)
    except IntegrityError:
        row = _analyses(request.user).get(match_set=match_set, rule_version=parameters["rule_version"])
        return _ok({"analysis": _detail(request.user, row, members), "created": False})
    row = _analyses(request.user).get(pk=row.pk)
    return _ok({"analysis": _detail(request.user, row, members), "created": True}, status=201)


@access()
@require_http_methods(["GET"])
def conflict_analysis_detail(request: HttpRequest, analysis_id):
    row = get_object_or_404(_analyses(request.user), id=analysis_id)
    return _ok(_detail(request.user, row, _ordered_members(row.match_set)))


_ENTITY_CACHE: OrderedDict = OrderedDict()
_ENTITY_LOCK = threading.Lock()
_ENTITY_CACHE_SIZE = 8


def _entities(row: ConflictAnalysis, members):
    key = (str(row.match_set_id), row.match_set.sha256)
    with _ENTITY_LOCK:
        if key in _ENTITY_CACHE:
            _ENTITY_CACHE.move_to_end(key)
            return _ENTITY_CACHE[key]
    entities = conflict_incidents.entities_for(row.match_set, members)
    with _ENTITY_LOCK:
        _ENTITY_CACHE[key] = entities
        while len(_ENTITY_CACHE) > _ENTITY_CACHE_SIZE:
            _ENTITY_CACHE.popitem(last=False)
    return entities


@access()
@require_http_methods(["GET"])
def conflict_analysis_at(request: HttpRequest, analysis_id):
    row = get_object_or_404(_analyses(request.user), id=analysis_id)
    members = _ordered_members(row.match_set)
    if not members:
        return _error("This match set has no mapped recordings.", 409)
    start, end = conflict_incidents.time_range(members)
    raw = request.GET.get("t", "").strip()
    try:
        t = float(raw)
    except ValueError:
        t = math.nan
    if not raw or not math.isfinite(t) or not start - 1.0 <= t <= end + 1.0:
        return _error(f"Choose a time t within the recordings' common time, from {start:.1f} s to {end:.1f} s.")
    if row.rule_version != conflict_rules.RULE_VERSION:
        return _error("This analysis used another rule version. Run the current rule on the match set again.", 409)
    entities = _entities(row, members)
    result = conflict_rules.evaluate(entities, t)
    by_id = {entity.id: entity for entity in result["present"]}
    records = {
        entity_id: conflict_rules._estimate_record(by_id[entity_id], estimate, t)
        for entity_id, estimate in result["estimates"].items()
    }
    offset = float(conflict_incidents.reference_member(members).alignment.offset_seconds)
    incidents = _incidents_by_identity(request.user, row)
    raised = [
        _warning_row(row, warning, incidents, offset)
        for warning in row.warnings
        if warning["warning_t"] <= t + 1e-9 and t <= warning["end_t"] + 1e-9
    ]
    pairs = []
    for pair in result["pairs"]:
        item = {key: value for key, value in pair.items()}
        item["explanation"] = conflict_rules.explain(pair, records[pair["a"]], records[pair["b"]])
        pairs.append(item)
    order = {"conflict": 0, "unknown": 1, "excluded": 2, "clear": 3}
    pairs.sort(key=lambda item: (order[item["status"]], item["pair"]))
    return _ok(
        {
            "t": t,
            "analysis_id": str(row.id),
            "match_set_id": str(row.match_set_id),
            "rule_version": row.rule_version,
            "horizon_seconds": row.parameters["horizon_seconds"],
            "vehicles": sorted(records.values(), key=lambda item: item["vehicle_id"]),
            "pairs": pairs,
            "warnings": raised,
            "note": conflict_rules.NOTE,
            "rules": {
                "future_observations_used": False,
                "observed": "observed_trail holds mapped camera positions (measurements)",
                "estimated": "position, velocity and estimated_path are estimates",
            },
        }
    )


def analysis_for_incident(incident: AccessIncident) -> ConflictAnalysis:
    analysis_id = (incident.evidence or {}).get("analysis_id")
    if not analysis_id:
        raise Http404("The analysis was not found.")
    return get_object_or_404(ConflictAnalysis.objects.select_related("match_set"), id=analysis_id)
