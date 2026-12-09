"""Blocked-access incident operations (Junction Zero phases 01 and 02): the page and its owner-scoped JSON API.

Incidents are detector results recorded by ``projects.operations.access_incidents.record_candidates``;
the actions here are the operator's. Every route is owner-scoped: only incidents whose operation the
signed-in person created are visible, anything else answers 404.
"""

from __future__ import annotations

import uuid

from django.core.files.storage import default_storage
from django.db.models import Q
from django.http import Http404, HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from .models import AccessIncident, AccessIncidentAction, ForecastAnalysis, OperationExecution, QueueAnalysis
from .operations import access_incidents as service
from .operations import junction_context
from .permissions import access, opaque_id
from .vision_views import _error, _json_body, _no_store

LIST_LIMIT = 500
ACTION_FIELDS = {"action", "expected_revision", "reason", "source_pts", "assignee"}
STATE_FILTERS = ("open", *service.STATE_WORDS)
MEDIA_MISSING_MESSAGE = (
    "The recording file is not stored any more, so the footage cannot play. "
    "The detector evidence and history below are kept."
)
ORIGIN_TEXT = "Detector result on recorded footage"


def _owned(user):
    return AccessIncident.objects.select_related(
        "operation", "execution", "recording", "recording__source"
    ).filter(operation__created_by=user)


def _content_url(incident: AccessIncident) -> str:
    return f"/api/operation-sources/{incident.recording.source_id}/recordings/{incident.recording_id}/content"


def _stored_media_status(incident: AccessIncident, user) -> str:
    """``available`` when the recording bytes are stored and the content route would serve them to ``user``."""
    recording = incident.recording
    if recording.source.site.created_by_id != user.pk:
        return "missing"
    try:
        return "available" if recording.storage_key and default_storage.exists(recording.storage_key) else "missing"
    except (OSError, ValueError):
        return "missing"


def _media(incident: AccessIncident, user) -> tuple[str, str | None]:
    """(media_status, media_message): ``expired`` when retention removed the file, else stored or missing."""
    expired = (
        incident.actions.filter(action=AccessIncidentAction.MEDIA_EXPIRED).order_by("revision").first()
    )
    if expired is not None:
        days = (expired.payload or {}).get("retention_days")
        when = expired.acted_at.date().isoformat()
        return (
            "expired",
            f"The recording file was removed on {when} under the {days}-day evidence retention. "
            "The detector evidence and history below are kept.",
        )
    status = _stored_media_status(incident, user)
    return status, (None if status == "available" else MEDIA_MISSING_MESSAGE)


class _Runs:
    """Read-time replay numbering: the owner's executions of one recording that produced access results."""

    def __init__(self, user):
        self.user = user
        self._by_recording: dict = {}

    def executions(self, recording_id) -> list:
        if recording_id not in self._by_recording:
            self._by_recording[recording_id] = list(
                OperationExecution.objects.filter(
                    recording_id=recording_id, bundle__operation__created_by=self.user
                )
                .filter(Q(result__has_key="access") | Q(access_incidents__isnull=False))
                .distinct()
                .order_by("created_at", "id")
                .values("id", "created_at", "started_at")
            )
        return self._by_recording[recording_id]

    def run(self, incident: AccessIncident) -> dict:
        rows = self.executions(incident.recording_id)
        number = next((index for index, row in enumerate(rows, start=1) if row["id"] == incident.execution_id), None)
        if number is None:  # defensive: the incident's own execution always counts
            rows = [*rows, {"id": incident.execution_id, "created_at": incident.execution.created_at, "started_at": incident.execution.started_at}]
            number = len(rows)
        row = rows[number - 1]
        started = row["started_at"] or row["created_at"]
        return {
            "execution_id": str(incident.execution_id),
            "short": str(incident.execution_id)[:8],
            "started_at": started.isoformat() if started else None,
            "number": number,
            "of": len(rows),
        }


def _summary(incident: AccessIncident, runs: _Runs, acknowledged_by_user: bool) -> dict:
    clearance = incident.current_clearance()
    return {
        "id": str(incident.id),
        "kind": incident.kind,
        "state": incident.state,
        "state_label": service.STATE_WORDS.get(incident.state, incident.state),
        "is_open": incident.is_open,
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
        "observation_count": incident.observation_count,
        "assignee": incident.assignee,
        "acknowledged": incident.acknowledged_at is not None,
        "acknowledged_at": incident.acknowledged_at.isoformat() if incident.acknowledged_at else None,
        "acknowledged_by_you": acknowledged_by_user,
        "run": runs.run(incident),
        "operation": {"id": str(incident.operation_id), "name": incident.operation.name},
        "execution_id": str(incident.execution_id),
        "recording_id": str(incident.recording_id),
        "recording_filename": incident.recording.filename,
        "source_name": incident.recording.source.name,
        "created_at": incident.created_at.isoformat(),
        "updated_at": incident.updated_at.isoformat(),
        "last_action_at": incident.last_action_at.isoformat(),
    }


def _action_data(row) -> dict:
    return {
        "id": str(row.id),
        "action": row.action,
        "action_label": dict(row.ACTION_CHOICES).get(row.action, row.action),
        "kind": service.action_kind(row.action, row.from_state, row.to_state),
        "by": "operator" if row.actor_id else ("system" if row.action == AccessIncidentAction.MEDIA_EXPIRED else "detector"),
        "actor": opaque_id(row.actor) if row.actor_id else None,
        "actor_name": row.actor.get_username() if row.actor_id else None,
        "from_state": row.from_state or None,
        "to_state": row.to_state,
        "revision": row.revision,
        "acted_at": row.acted_at.isoformat(),
        "source_pts": row.source_pts,
        "reason": row.reason,
        "assignee": (row.payload or {}).get("assignee") if row.action == AccessIncidentAction.ASSIGN else None,
        "payload": row.payload or {},
    }


def _related(incident: AccessIncident, user, runs: _Runs) -> list[dict]:
    """Incidents of the same owner, recording and zone from OTHER executions whose stop overlaps this one."""
    rows = (
        _owned(user)
        .filter(
            recording_id=incident.recording_id,
            zone_id=incident.zone_id,
            stopped_since_pts__lte=incident.last_observed_pts,
            last_observed_pts__gte=incident.stopped_since_pts,
        )
        .exclude(execution_id=incident.execution_id)
        .order_by("execution__created_at", "stopped_since_pts", "id")
    )
    related = []
    for row in rows:
        run = runs.run(row)
        related.append(
            {
                "id": str(row.id),
                "state": row.state,
                "state_label": service.STATE_WORDS.get(row.state, row.state),
                "run": run,
                "run_short": run["short"],
                "stopped_since_pts": row.stopped_since_pts,
                "last_observed_pts": row.last_observed_pts,
            }
        )
    return related


def _detail(incident: AccessIncident, user) -> dict:
    recording = incident.recording
    runs = _Runs(user)
    data = _summary(incident, runs, service.has_acknowledged(incident, user))
    clearance = incident.current_clearance()
    media_status, media_message = _media(incident, user)
    data.update(
        {
            "origin_text": ORIGIN_TEXT,
            "evidence": incident.evidence,
            "evidence_sha256": incident.evidence_sha256,
            "identity_sha256": incident.identity_sha256,
            "clearance": clearance,
            "observations": [
                {
                    "sequence": row.sequence,
                    "execution_id": str(row.execution_id),
                    "identity_sha256": row.identity_sha256,
                    "evidence_sha256": row.evidence_sha256,
                    "stopped_since_pts": row.stopped_since_pts,
                    "candidate_pts": row.candidate_pts,
                    "last_observed_pts": row.last_observed_pts,
                    "evidence_status": (row.evidence or {}).get("evidence_status"),
                    "evidence": row.evidence,
                }
                for row in incident.observations.order_by("sequence")
            ],
            "related": _related(incident, user, runs),
            "allowed_actions": service.allowed_actions(incident, user),
            "clearance_refusal": service.clearance_refusal(incident, clearance.get("observed_clear_from_pts")),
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
            "media_status": media_status,
            "media_message": media_message,
            "reproduce_url": f"/api/access-incidents/{incident.id}/reproduce",
            **junction_context.incident_extras(incident),
            "actions": [
                _action_data(row)
                for row in incident.actions.select_related("actor").order_by("revision", "acted_at", "id")
            ],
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
        if state not in STATE_FILTERS:
            return _error(f"Choose a state: {', '.join(STATE_FILTERS)}.")
        rows = rows.filter(state__in=AccessIncident.OPEN_STATES) if state == "open" else rows.filter(state=state)
    rows = list(rows.order_by("-created_at", "candidate_pts", "id")[: LIST_LIMIT + 1])
    runs = _Runs(request.user)
    acknowledged = set(
        AccessIncidentAction.objects.filter(
            incident_id__in=[row.pk for row in rows[:LIST_LIMIT]],
            action=AccessIncidentAction.ACKNOWLEDGE,
            actor_id=request.user.pk,
        ).values_list("incident_id", flat=True)
    )
    return _no_store(
        JsonResponse(
            {
                "incidents": [_summary(row, runs, row.pk in acknowledged) for row in rows[:LIST_LIMIT]],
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
    """Apply one operator action (see ``service.OPERATOR_ACTIONS``) at the revision the person reviewed."""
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
            assignee=payload.get("assignee"),
        )
    except service.IncidentError as error:
        return _error(error.message, error.status)
    fresh = _owned(request.user).get(pk=updated.pk)
    return _no_store(JsonResponse({"incident": _detail(fresh, request.user)}))


@access()
@require_http_methods(["GET"])
def access_incident_reproduce(request: HttpRequest, incident_id):
    """Repeat the rule on the execution's stored detector output and compare digests. Writes nothing."""
    from .operations import executions

    incident = get_object_or_404(_owned(request.user), id=incident_id)
    if incident.kind == AccessIncident.KIND_POSSIBLE_CONFLICT:
        from .conflict_views import analysis_for_incident
        from .operations import conflict_incidents
        from .road_views import _ordered_members

        analysis = analysis_for_incident(incident)
        if analysis.created_by_id != request.user.pk:
            raise Http404("The analysis was not found.")
        recomputed = conflict_incidents.reproduce(incident, analysis, _ordered_members(analysis.match_set))
        source = "the stored camera positions"
    elif incident.kind in junction_context.RULE_KINDS:
        from .road_views import _ordered_members

        try:
            recomputed, source = junction_context.reproduce(incident, request.user, _ordered_members)
        except (QueueAnalysis.DoesNotExist, ForecastAnalysis.DoesNotExist, KeyError):
            raise Http404("The analysis was not found.") from None
    else:
        try:
            candidates = executions.reproduce_access_candidates(incident.execution)
        except executions.AccessReproduceUnavailable as error:
            return _error(str(error), 409)
        recomputed = {}
        for candidate in candidates:
            try:
                recomputed[candidate["identity_sha256"]] = service.evidence_digest(candidate)
            except service.CandidateValidationError:
                recomputed[candidate["identity_sha256"]] = None
        source = "the stored detections"
    observations = [
        {
            "identity_sha256": row.identity_sha256,
            "stored_sha256": row.evidence_sha256,
            "recomputed_sha256": recomputed.get(row.identity_sha256),
            "match": recomputed.get(row.identity_sha256) == row.evidence_sha256,
        }
        for row in incident.observations.order_by("sequence")
    ]
    total = len(observations)
    differing = sum(1 for row in observations if not row["match"])
    reproduced = total > 0 and differing == 0
    noun = "observation" if total == 1 else "observations"
    if reproduced:
        same = "the same evidence" if total == 1 else f"the same evidence for all {total} {noun}"
        message = f"The rule was repeated on {source}. It produced {same}."
    else:
        message = (
            f"The rule was repeated on {source}. {differing} of {total} {noun} "
            "did not produce the same evidence."
        )
    return _no_store(JsonResponse({"reproduced": reproduced, "observations": observations, "message": message}))
