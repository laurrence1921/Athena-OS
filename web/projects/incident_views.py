"""Blocked-access incident review (Junction Zero phase 01): the page and its owner-scoped JSON API.

Incidents are detector results recorded by ``projects.operations.access_incidents.record_candidates``;
the decisions here are the operator's. Every route is owner-scoped: only incidents whose operation the
signed-in person created are visible, anything else answers 404.
"""

from __future__ import annotations

import uuid

from django.core.files.storage import default_storage
from django.http import HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from .models import AccessIncident
from .operations import access_incidents as service
from .permissions import access, opaque_id
from .vision_views import _error, _json_body, _no_store

LIST_LIMIT = 500
ACTION_FIELDS = {"action", "expected_revision", "reason", "source_pts"}
ORIGIN_TEXT = "Detector result on recorded footage"


def _owned(user):
    return AccessIncident.objects.select_related(
        "operation", "execution", "recording", "recording__source"
    ).filter(operation__created_by=user)


def _content_url(incident: AccessIncident) -> str:
    return f"/api/operation-sources/{incident.recording.source_id}/recordings/{incident.recording_id}/content"


def _media_status(incident: AccessIncident, user) -> str:
    """``available`` when the recording bytes are stored and the content route would serve them to ``user``."""
    recording = incident.recording
    if recording.source.site.created_by_id != user.pk:
        return "missing"
    try:
        return "available" if recording.storage_key and default_storage.exists(recording.storage_key) else "missing"
    except (OSError, ValueError):
        return "missing"


def _summary(incident: AccessIncident) -> dict:
    evidence = incident.evidence or {}
    clearance = evidence.get("clearance") or {}
    return {
        "id": str(incident.id),
        "kind": incident.kind,
        "state": incident.state,
        "state_label": service.STATE_WORDS.get(incident.state, incident.state),
        "revision": incident.revision,
        "evidence_status": incident.evidence_status,
        "origin": "detector",
        "zone": {"id": incident.zone_id, "name": incident.zone_name},
        "track_id": incident.track_id,
        "label": incident.label,
        "first_seen_pts": incident.first_seen_pts,
        "stopped_since_pts": incident.stopped_since_pts,
        "candidate_pts": incident.candidate_pts,
        "last_observed_pts": incident.last_observed_pts,
        "observed_clear_from_pts": clearance.get("observed_clear_from_pts"),
        "operation": {"id": str(incident.operation_id), "name": incident.operation.name},
        "execution_id": str(incident.execution_id),
        "recording_id": str(incident.recording_id),
        "recording_filename": incident.recording.filename,
        "source_name": incident.recording.source.name,
        "created_at": incident.created_at.isoformat(),
        "updated_at": incident.updated_at.isoformat(),
    }


def _action_data(row) -> dict:
    return {
        "id": str(row.id),
        "action": row.action,
        "action_label": dict(row.ACTION_CHOICES).get(row.action, row.action),
        "by": "operator" if row.actor_id else "detector",
        "actor": opaque_id(row.actor) if row.actor_id else None,
        "from_state": row.from_state or None,
        "to_state": row.to_state,
        "revision": row.revision,
        "acted_at": row.acted_at.isoformat(),
        "source_pts": row.source_pts,
        "reason": row.reason,
    }


def _detail(incident: AccessIncident, user) -> dict:
    recording = incident.recording
    data = _summary(incident)
    data.update(
        {
            "origin_text": ORIGIN_TEXT,
            "evidence": incident.evidence,
            "evidence_sha256": incident.evidence_sha256,
            "identity_sha256": incident.identity_sha256,
            "allowed_actions": service.allowed_actions(incident),
            "clearance_refusal": service.clearance_refusal(
                incident, (incident.evidence.get("clearance") or {}).get("observed_clear_from_pts")
            ),
            "recording": {
                "id": str(recording.id),
                "source_id": str(recording.source_id),
                "source_name": recording.source.name,
                "filename": recording.filename,
                "sha256": recording.sha256,
                "width": recording.width,
                "height": recording.height,
                "duration_seconds": recording.duration_seconds,
                "content_url": _content_url(incident),
            },
            "media_status": _media_status(incident, user),
            "actions": [_action_data(row) for row in incident.actions.select_related("actor").order_by("revision", "acted_at", "id")],
        }
    )
    return data


@access()
@require_http_methods(["GET", "HEAD"])
@ensure_csrf_cookie
def incidents_page(request: HttpRequest):
    """The operator review page. Data arrives from the JSON API below."""
    return render(request, "projects/access_incidents.html", {"nav": "junction-incidents"})


@access()
@require_http_methods(["GET"])
def access_incidents(request: HttpRequest):
    rows = _owned(request.user)
    operation_id = request.GET.get("operation_id", "").strip()
    if operation_id:
        try:
            rows = rows.filter(operation_id=uuid.UUID(operation_id))
        except ValueError:
            return _error("Choose a valid operation.")
    state = request.GET.get("state", "").strip()
    if state:
        if state not in service.STATE_WORDS:
            return _error("Choose a state: needs_review, confirmed, dismissed or closed.")
        rows = rows.filter(state=state)
    rows = list(rows.order_by("-created_at", "candidate_pts", "id")[: LIST_LIMIT + 1])
    return _no_store(
        JsonResponse(
            {
                "incidents": [_summary(row) for row in rows[:LIST_LIMIT]],
                "truncated": len(rows) > LIST_LIMIT,
            }
        )
    )


@access()
@require_http_methods(["GET"])
def access_incident_detail(request: HttpRequest, incident_id):
    incident = get_object_or_404(_owned(request.user), id=incident_id)
    return _no_store(JsonResponse({"incident": _detail(incident, request.user)}))


@access(POST="label")
@require_http_methods(["POST"])
def access_incident_actions(request: HttpRequest, incident_id):
    """Apply one operator decision: confirm, dismiss (with a reason) or confirm clearance (with a source time)."""
    incident = get_object_or_404(_owned(request.user), id=incident_id)
    try:
        payload = _json_body(request)
    except ValueError as error:
        return _error(str(error))
    extra = set(payload) - ACTION_FIELDS
    if extra:
        return _error(f"Unsupported field: {', '.join(sorted(map(str, extra)))}.")
    try:
        updated = service.review_incident(
            incident,
            actor=request.user,
            action=payload.get("action"),
            expected_revision=payload.get("expected_revision"),
            reason=payload.get("reason") or "",
            source_pts=payload.get("source_pts"),
        )
    except service.IncidentError as error:
        return _error(error.message, error.status)
    fresh = _owned(request.user).get(pk=updated.pk)
    return _no_store(JsonResponse({"incident": _detail(fresh, request.user)}))
