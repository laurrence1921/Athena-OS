"""Blocked-access incident records and incident operations (Junction Zero phases 01 and 02).

Two entry points:

* :func:`record_candidates` is called by the worker after a ``vehicle_access`` execution's
  rule evaluation. It validates every candidate strictly, groups repeated stops in one zone
  into one incident until the zone is observed clear, and writes one ``AccessIncident`` per
  group with one ``AccessIncidentObservation`` per candidate, idempotently: the same execution
  with the same candidates creates nothing new, a different payload under an identity that is
  already recorded is refused loudly (:class:`CandidateConflictError`), and different
  executions never merge.
* :func:`review_incident` applies one operator action (see :data:`TRANSITIONS` and the
  annotations acknowledge, assign and note) under a row lock and an optimistic
  ``expected_revision`` check, and appends exactly one entry to the incident's history.

Grouping rule: an incident lasts until the zone is observed clear. A stop after observed
clearance starts a new incident. A closed incident never reopens; a later stop is a new
incident. A different execution never joins an incident.

Rules that matter for safety:

* A detector result is a candidate (``needs_review``); only a person confirms or dismisses it.
* Closing needs clearance the detector actually **observed**: the evidence must carry
  ``clearance.observed_clear_from_pts`` and the person's reviewed source time must be at or after
  it. Lost visibility, the end of the recording or a feed gap never clears an incident.
* Insufficient evidence stays in ``needs_review`` and is marked; a person can still decide it.
"""

from __future__ import annotations

import hashlib
import json
import math
import re

from django.db import IntegrityError, transaction
from django.utils import timezone

from ..models import AccessIncident, AccessIncidentAction, AccessIncidentObservation, OperationExecution

MAX_EVIDENCE_FRAMES = 20
MAX_REASON_LENGTH = 1000
MAX_ASSIGNEE_LENGTH = 120
_HEX64 = re.compile(r"[0-9a-f]{64}")
_TOLERANCE = 1e-6

CANDIDATE_KEYS = frozenset(
    {
        "identity_sha256",
        "kind",
        "evidence_status",
        "insufficient_reasons",
        "zone",
        "track_id",
        "label",
        "first_seen_pts",
        "stopped_since_pts",
        "candidate_pts",
        "last_observed_in_zone_pts",
        "stop_duration_seconds",
        "motion",
        "observation",
        "clearance",
        "evidence_frames",
        "refs",
    }
)
ZONE_KEYS = frozenset({"id", "name", "corners"})
MOTION_KEYS = frozenset({"max_displacement", "threshold", "window_seconds"})
OBSERVATION_KEYS = frozenset({"frames_in_episode", "max_gap_seconds", "visible_frames"})
CLEARANCE_KEYS = frozenset({"observed_clear_from_pts", "clear_seconds_required", "zone_observed_until_pts", "reason"})
FRAME_KEYS = frozenset({"frame_index", "pts", "box"})
BOX_KEYS = frozenset({"x", "y", "width", "height", "score"})
REFS_KEYS = frozenset(
    {
        "recording_id",
        "recording_sha256",
        "source_id",
        "execution_id",
        "recipe_version_id",
        "recipe_sha256",
        "recipe_configuration",
        "geometry_version_id",
        "geometry_sha256",
        "model_version_id",
        "model_artifact_sha256",
        "frame_policy",
        "origin",
    }
)

Action = AccessIncidentAction
State = AccessIncident
OPEN_STATES = AccessIncident.OPEN_STATES
TERMINAL_STATES = AccessIncident.TERMINAL_STATES

# State-changing operator actions: action -> (states it may start from, state it ends in).
TRANSITIONS = {
    Action.CONFIRM: ((State.NEEDS_REVIEW,), State.CONFIRMED),
    Action.DISMISS: ((State.NEEDS_REVIEW,), State.DISMISSED),
    Action.KEEP_IN_REVIEW: ((State.NEEDS_REVIEW,), State.NEEDS_REVIEW),
    Action.RECORD_RESPONSE: ((State.CONFIRMED, State.MONITORING), State.MONITORING),
    Action.MARK_CLEARANCE_PENDING: ((State.MONITORING,), State.CLEARANCE_PENDING),
    Action.RESUME_MONITORING: ((State.CLEARANCE_PENDING,), State.MONITORING),
    Action.CONFIRM_CLEARANCE: ((State.CLEARANCE_PENDING,), State.CLOSED),
}
# Annotations leave the state unchanged: action -> states it is allowed in.
ANNOTATIONS = {
    Action.ACKNOWLEDGE: OPEN_STATES,
    Action.ASSIGN: OPEN_STATES,
    Action.NOTE: OPEN_STATES + TERMINAL_STATES,
}
# Every action a person may send, in the order the response panel offers them.
OPERATOR_ACTIONS = (
    Action.CONFIRM,
    Action.DISMISS,
    Action.KEEP_IN_REVIEW,
    Action.RECORD_RESPONSE,
    Action.MARK_CLEARANCE_PENDING,
    Action.RESUME_MONITORING,
    Action.CONFIRM_CLEARANCE,
    Action.ACKNOWLEDGE,
    Action.ASSIGN,
    Action.NOTE,
)
REASON_REQUIRED = {
    Action.DISMISS: "Say why you are dismissing this incident, for example: permitted vehicle, not stopped, wrong zone or detector error.",
    Action.KEEP_IN_REVIEW: "Say why the incident stays in review, for example: evidence uncertain, the vehicle is hidden.",
    Action.RECORD_RESPONSE: "Describe the response, for example: security called, driver asked to move.",
    Action.RESUME_MONITORING: "Say why monitoring resumes, for example: the vehicle came back into the zone.",
    Action.NOTE: "Write the note.",
}
# History entry kinds the API shows.
DECISION_ACTIONS = frozenset(
    {Action.CONFIRM, Action.DISMISS, Action.MARK_CLEARANCE_PENDING, Action.RESUME_MONITORING, Action.CONFIRM_CLEARANCE}
)
NOTE_ACTIONS = frozenset({Action.ACKNOWLEDGE, Action.ASSIGN, Action.NOTE, Action.KEEP_IN_REVIEW, Action.RECORD_RESPONSE})


def action_kind(action: str, from_state: str = "", to_state: str = "") -> str:
    """``rule_result`` (detector), ``decision`` (state change), ``note`` (operator annotation) or ``system``.

    An operator entry that changed the state is a decision, even for an action that can also leave
    the state unchanged (the first ``record_response`` moves a confirmed incident to monitoring)."""
    if action == Action.RECORDED:
        return "rule_result"
    if action in (Action.MEDIA_EXPIRED, "verification"):
        return "system"
    if action in DECISION_ACTIONS or (from_state and to_state and from_state != to_state):
        return "decision"
    return "note"


class IncidentError(ValueError):
    """A refusal with a plain-language sentence and the HTTP status a view should answer with."""

    status = 400

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        if status is not None:
            self.status = status


class CandidateValidationError(IncidentError):
    """A candidate dict does not match the contract."""


class CandidateConflictError(IncidentError):
    """A different payload claims an identity that is already recorded for this execution."""

    status = 409


class IncidentConflict(IncidentError):
    """The decision does not fit the incident's current state, revision or evidence."""

    status = 409


# -- candidate validation ---------------------------------------------------------------------


def canonical_json(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as error:
        raise CandidateValidationError("The candidate is not plain JSON (it holds NaN, infinity or a non-JSON value).") from error


def evidence_digest(candidate: dict) -> str:
    return hashlib.sha256(canonical_json(candidate).encode()).hexdigest()


def _fail(where: str, message: str):
    raise CandidateValidationError(f"Candidate {where}: {message}")


def _exact_keys(value, keys: frozenset, where: str) -> dict:
    if not isinstance(value, dict):
        _fail(where, "must be an object.")
    missing, extra = keys - set(value), set(value) - keys
    if missing:
        _fail(where, f"is missing {', '.join(sorted(missing))}.")
    if extra:
        _fail(where, f"has unsupported fields {', '.join(sorted(map(str, extra)))}.")
    return value


def _number(value, where: str, *, minimum: float | None = None, maximum: float | None = None, nullable=False):
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        _fail(where, "must be a finite number.")
    if minimum is not None and value < minimum:
        _fail(where, f"must be at least {minimum}.")
    if maximum is not None and value > maximum:
        _fail(where, f"must be at most {maximum}.")
    return float(value)


def _integer(value, where: str) -> int:
    if type(value) is not int or value < 0:
        _fail(where, "must be a nonnegative integer.")
    return value


def _text(value, where: str, *, max_length: int = 200, nullable=False, allow_empty=False):
    if value is None and nullable:
        return None
    if not isinstance(value, str) or (not allow_empty and not value.strip()) or len(value) > max_length:
        _fail(where, f"must be {'a' if allow_empty else 'a non-empty'} string of at most {max_length} characters.")
    return value


def _sha(value, where: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        _fail(where, "must be a lowercase SHA-256 hex digest.")
    return value


def validate_candidate(execution: OperationExecution, candidate) -> dict:
    """Check one candidate dict against the contract and against the execution it claims. Returns it."""
    _exact_keys(candidate, CANDIDATE_KEYS, "")
    _sha(candidate["identity_sha256"], "identity_sha256")
    if candidate["kind"] != AccessIncident.KIND_BLOCKED_ACCESS:
        _fail("kind", "must be 'blocked_access'.")
    status = candidate["evidence_status"]
    if status not in (AccessIncident.SUFFICIENT, AccessIncident.INSUFFICIENT):
        _fail("evidence_status", "must be 'sufficient' or 'insufficient'.")
    reasons = candidate["insufficient_reasons"]
    if not isinstance(reasons, list) or len(reasons) > 20:
        _fail("insufficient_reasons", "must be a list of at most 20 sentences.")
    for index, reason in enumerate(reasons):
        _text(reason, f"insufficient_reasons[{index}]", max_length=500)
    if status == AccessIncident.INSUFFICIENT and not reasons:
        _fail("insufficient_reasons", "must say why the evidence is insufficient.")
    if status == AccessIncident.SUFFICIENT and reasons:
        _fail("insufficient_reasons", "must be empty when the evidence is sufficient.")

    zone = _exact_keys(candidate["zone"], ZONE_KEYS, "zone")
    _text(zone["id"], "zone.id", max_length=120)
    _text(zone["name"], "zone.name", max_length=200)
    corners = zone["corners"]
    if not isinstance(corners, list) or len(corners) != 4:
        _fail("zone.corners", "must be four [x, y] corners.")
    for index, corner in enumerate(corners):
        if not isinstance(corner, list) or len(corner) != 2:
            _fail(f"zone.corners[{index}]", "must be an [x, y] pair.")
        for value in corner:
            _number(value, f"zone.corners[{index}]", minimum=0, maximum=1)

    _text(candidate["track_id"], "track_id", max_length=120)
    _text(candidate["label"], "label", max_length=120)
    first = _number(candidate["first_seen_pts"], "first_seen_pts", minimum=0)
    stopped = _number(candidate["stopped_since_pts"], "stopped_since_pts", minimum=0)
    rule_met = _number(candidate["candidate_pts"], "candidate_pts", minimum=0)
    last = _number(candidate["last_observed_in_zone_pts"], "last_observed_in_zone_pts", minimum=0)
    if not (first <= stopped + _TOLERANCE and stopped <= rule_met + _TOLERANCE and rule_met <= last + _TOLERANCE):
        _fail(
            "source times",
            "must be in order: first seen, stopped since, rule met, last observed in zone.",
        )
    _number(candidate["stop_duration_seconds"], "stop_duration_seconds", minimum=0)

    motion = _exact_keys(candidate["motion"], MOTION_KEYS, "motion")
    for key in MOTION_KEYS:
        _number(motion[key], f"motion.{key}", minimum=0)
    observation = _exact_keys(candidate["observation"], OBSERVATION_KEYS, "observation")
    _integer(observation["frames_in_episode"], "observation.frames_in_episode")
    _integer(observation["visible_frames"], "observation.visible_frames")
    _number(observation["max_gap_seconds"], "observation.max_gap_seconds", minimum=0)

    clearance = _exact_keys(candidate["clearance"], CLEARANCE_KEYS, "clearance")
    clear_from = _number(clearance["observed_clear_from_pts"], "clearance.observed_clear_from_pts", minimum=0, nullable=True)
    _number(clearance["clear_seconds_required"], "clearance.clear_seconds_required", minimum=0)
    observed_until = _number(
        clearance["zone_observed_until_pts"], "clearance.zone_observed_until_pts", minimum=0, nullable=True
    )
    _text(clearance["reason"], "clearance.reason", max_length=500, allow_empty=True)
    if clear_from is not None and clear_from + _TOLERANCE < last:
        _fail("clearance.observed_clear_from_pts", "cannot be before the vehicle was last observed in the zone.")
    if clear_from is not None and observed_until is not None and observed_until + _TOLERANCE < clear_from:
        _fail("clearance.zone_observed_until_pts", "cannot be before the observed clearance.")

    frames = candidate["evidence_frames"]
    if not isinstance(frames, list) or len(frames) > MAX_EVIDENCE_FRAMES:
        _fail("evidence_frames", f"must be a list of at most {MAX_EVIDENCE_FRAMES} frames.")
    for index, frame in enumerate(frames):
        where = f"evidence_frames[{index}]"
        _exact_keys(frame, FRAME_KEYS, where)
        _integer(frame["frame_index"], f"{where}.frame_index")
        _number(frame["pts"], f"{where}.pts", minimum=0)
        box = _exact_keys(frame["box"], BOX_KEYS, f"{where}.box")
        for key in ("x", "y", "width", "height", "score"):
            _number(box[key], f"{where}.box.{key}", minimum=0, maximum=1)

    refs = _exact_keys(candidate["refs"], REFS_KEYS, "refs")
    if refs["origin"] != "detector":
        _fail("refs.origin", "must be 'detector'; reference replays never become incidents.")
    if refs["execution_id"] != str(execution.pk):
        _fail("refs.execution_id", "does not match the execution recording it.")
    if refs["recording_id"] != str(execution.recording_id):
        _fail("refs.recording_id", "does not match the execution's recording.")
    if refs["recording_sha256"] != execution.recording_sha256:
        _fail("refs.recording_sha256", "does not match the execution's frozen recording digest.")
    if refs["source_id"] != str(execution.recording.source_id):
        _fail("refs.source_id", "does not match the recording's source.")
    for key in ("recipe_sha256", "geometry_sha256", "model_artifact_sha256"):
        _sha(refs[key], f"refs.{key}")
    _text(refs["recipe_version_id"], "refs.recipe_version_id", max_length=120, nullable=True)
    _text(refs["geometry_version_id"], "refs.geometry_version_id", max_length=120, nullable=True)
    _text(refs["model_version_id"], "refs.model_version_id", max_length=120)
    _text(refs["frame_policy"], "refs.frame_policy", max_length=200)
    if not isinstance(refs["recipe_configuration"], dict):
        _fail("refs.recipe_configuration", "must be an object.")
    canonical_json(candidate)
    return candidate


# -- recording candidates ---------------------------------------------------------------------


def group_candidates(candidates: list[dict]) -> list[list[dict]]:
    """Group one execution's candidates into incidents. Returns groups in (zone, stop time) order.

    Within one zone, candidate B joins the incident of the previous candidate A when the zone was
    never observed clear between them: A has no observed clearance, or B stopped before it.
    """
    ordered = sorted(
        candidates, key=lambda c: (c["kind"], c["zone"]["id"], float(c["stopped_since_pts"]), c["identity_sha256"])
    )
    groups: list[list[dict]] = []
    for candidate in ordered:
        if groups:
            previous = groups[-1][-1]
            same_zone = (previous["kind"], previous["zone"]["id"]) == (candidate["kind"], candidate["zone"]["id"])
            clear_from = previous["clearance"]["observed_clear_from_pts"]
            if same_zone and (clear_from is None or float(candidate["stopped_since_pts"]) < float(clear_from)):
                groups[-1].append(candidate)
                continue
        groups.append([candidate])
    return groups


_RECORDED_DIFFERENTLY = (
    "This execution already recorded these blocked-access candidates differently. Incidents are never overwritten."
)


@transaction.atomic
def record_candidates(execution: OperationExecution, candidates: list[dict]) -> list[AccessIncident]:
    """Record a detector run's blocked-access candidates as incidents, idempotently.

    Every candidate is validated before anything is written; one bad candidate refuses the
    whole batch. Candidates are grouped (:func:`group_candidates`); each group is one incident
    with one observation per candidate. A group already recorded for this execution with the
    same evidence digests is returned as-is; an identity recorded with a different digest, or a
    group that would change an existing incident, raises :class:`CandidateConflictError`.
    Returns, for each candidate in input order, the incident it belongs to.
    """
    if not isinstance(candidates, (list, tuple)):
        raise CandidateValidationError("Record a list of candidates.")
    # Lock the execution row so two recorders of the same execution run one after the other.
    execution = (
        OperationExecution.objects.select_for_update()
        .select_related("bundle__operation", "recording")
        .get(pk=execution.pk)
    )
    digests: dict[str, str] = {}
    unique: list[dict] = []
    for index, candidate in enumerate(candidates):
        try:
            validate_candidate(execution, candidate)
        except CandidateValidationError as error:
            raise CandidateValidationError(f"Candidate {index}: {error.message}") from error
        digest = evidence_digest(candidate)
        identity = candidate["identity_sha256"]
        if identity in digests:
            if digests[identity] != digest:
                raise CandidateConflictError(
                    "Two candidates in this batch share an identity but differ in content. Nothing was recorded."
                )
            continue
        digests[identity] = digest
        unique.append(candidate)

    stored = {
        row.identity_sha256: row
        for row in AccessIncidentObservation.objects.filter(execution_id=execution.pk, identity_sha256__in=list(digests))
    }
    for identity, row in stored.items():
        if row.evidence_sha256 != digests[identity]:
            raise CandidateConflictError(
                "This execution already recorded a blocked-access candidate with the same identity but "
                "different evidence. Incidents are never overwritten."
            )

    by_identity: dict[str, AccessIncident] = {}
    for group in group_candidates(unique):
        incident = _existing_group(execution, group, digests, stored)
        if incident is None:
            try:
                with transaction.atomic():
                    incident = _create_incident(execution, group, digests)
            except IntegrityError:
                fresh = {
                    row.identity_sha256: row
                    for row in AccessIncidentObservation.objects.filter(
                        execution_id=execution.pk, identity_sha256__in=[c["identity_sha256"] for c in group]
                    )
                }
                incident = _existing_group(execution, group, digests, fresh)
                if incident is None:
                    raise CandidateConflictError(_RECORDED_DIFFERENTLY) from None
        for candidate in group:
            by_identity[candidate["identity_sha256"]] = incident
    return [by_identity[candidate["identity_sha256"]] for candidate in candidates]


def _existing_group(execution, group: list[dict], digests: dict, stored: dict) -> AccessIncident | None:
    """The incident this group already is, ``None`` when none of it is recorded; refuses a partial match."""
    rows = [stored.get(candidate["identity_sha256"]) for candidate in group]
    if all(row is None for row in rows):
        return None
    if any(row is None for row in rows):
        raise CandidateConflictError(_RECORDED_DIFFERENTLY)
    incident_ids = {row.incident_id for row in rows}
    if len(incident_ids) != 1 or [row.sequence for row in rows] != list(range(len(group))):
        raise CandidateConflictError(_RECORDED_DIFFERENTLY)
    incident = AccessIncident.objects.get(pk=incident_ids.pop())
    if incident.observation_count != len(group) or incident.execution_id != execution.pk:
        raise CandidateConflictError(_RECORDED_DIFFERENTLY)
    for row in rows:
        if row.evidence_sha256 != digests[row.identity_sha256]:
            raise CandidateConflictError(_RECORDED_DIFFERENTLY)
    return incident


def _create_incident(execution: OperationExecution, group: list[dict], digests: dict) -> AccessIncident:
    first, last = group[0], group[-1]
    now = timezone.now()
    incident = AccessIncident.objects.create(
        operation=execution.bundle.operation,
        execution=execution,
        recording=execution.recording,
        identity_sha256=first["identity_sha256"],
        kind=first["kind"],
        evidence_status=first["evidence_status"],
        zone_id=first["zone"]["id"],
        zone_name=first["zone"]["name"],
        track_id=first["track_id"],
        label=first["label"],
        first_seen_pts=float(first["first_seen_pts"]),
        stopped_since_pts=float(first["stopped_since_pts"]),
        candidate_pts=float(first["candidate_pts"]),
        last_observed_pts=max(float(c["last_observed_in_zone_pts"]) for c in group),
        evidence=first,
        evidence_sha256=digests[first["identity_sha256"]],
        clearance=last["clearance"],
        observation_count=len(group),
        last_action_at=now,
    )
    for sequence, candidate in enumerate(group):
        AccessIncidentObservation.objects.create(
            incident=incident,
            execution=execution,
            identity_sha256=candidate["identity_sha256"],
            sequence=sequence,
            evidence=candidate,
            evidence_sha256=digests[candidate["identity_sha256"]],
            stopped_since_pts=float(candidate["stopped_since_pts"]),
            candidate_pts=float(candidate["candidate_pts"]),
            last_observed_pts=float(candidate["last_observed_in_zone_pts"]),
            created_at=now,
        )
    AccessIncidentAction.objects.create(
        incident=incident,
        action=AccessIncidentAction.RECORDED,
        from_state="",
        to_state=AccessIncident.NEEDS_REVIEW,
        revision=incident.revision,
        actor=None,
        acted_at=now,
        source_pts=incident.candidate_pts,
        payload={
            "execution_id": str(execution.pk),
            "evidence_sha256": incident.evidence_sha256,
            "observation_count": len(group),
        },
    )
    return incident


# -- operator review --------------------------------------------------------------------------

STATE_WORDS = dict(AccessIncident.STATE_CHOICES)


NO_OBSERVED_CLEARANCE = (
    "The recording does not show the zone clear, so this incident cannot be closed. "
    "Lost visibility, a gap in the footage or the end of the recording never counts as clearance."
)

NO_OBSERVED_SEPARATION = (
    "The recordings do not show the two vehicles clear of each other, so this warning cannot be closed. "
    "A vehicle leaving view, a gap in the footage or the end of the recording never counts as clearance."
)


def clearance_refusal(incident: AccessIncident, source_pts: float | None) -> str | None:
    """Why closing is refused for this reviewed source time, or ``None`` when the evidence allows it.

    Uses the incident's current clearance: that of its last observation.
    """
    clearance = incident.current_clearance()
    clear_from = clearance.get("observed_clear_from_pts")
    conflict = incident.kind == AccessIncident.KIND_POSSIBLE_CONFLICT
    what, seen = CLEARANCE_WORDS.get(incident.kind, ("the zone was", "the zone clear"))
    if clear_from is None:
        if conflict:
            return NO_OBSERVED_SEPARATION
        return NO_CLEARANCE_BY_KIND.get(incident.kind, NO_OBSERVED_CLEARANCE)
    if source_pts is None:
        return f"Give the recording time where you saw {seen}."
    if source_pts + _TOLERANCE < float(clear_from):
        return (
            f"The time you gave ({source_pts:.1f} s) is before {what} observed clear "
            f"({float(clear_from):.1f} s). Review the footage from {float(clear_from):.1f} s and try again."
        )
    observed_until = clearance.get("zone_observed_until_pts")
    if observed_until is not None and source_pts > float(observed_until) + _TOLERANCE:
        return (
            f"The time you gave ({source_pts:.1f} s) is after {what} last observed "
            f"({float(observed_until):.1f} s). Choose a time the recording actually shows."
        )
    return None


CLEARANCE_WORDS = {
    AccessIncident.KIND_POSSIBLE_CONFLICT: ("the vehicles were", "the vehicles clear of each other"),
    AccessIncident.KIND_LANE_OBSTRUCTION: ("the lane was", "the obstruction move"),
    AccessIncident.KIND_QUEUE_SPILLBACK_RISK: ("the forecast was", "the spillback forecast clear"),
    AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT: ("the zone was", "the emergency path clear"),
}
NO_CLEARANCE_BY_KIND = {
    AccessIncident.KIND_LANE_OBSTRUCTION: (
        "The recording does not show the obstruction moving, so clearance cannot be confirmed from it. "
        "Keep the incident monitored until it is observed moving."
    ),
    AccessIncident.KIND_QUEUE_SPILLBACK_RISK: (
        "The recording does not show the forecast clear, so clearance cannot be confirmed from it. "
        "Keep the incident monitored until the queue stops growing towards the zone."
    ),
    AccessIncident.KIND_EMERGENCY_ACCESS_CONFLICT: (
        "Close this warning with the blocked-access incident of the same zone: its clearance is reviewed there."
    ),
}


def record_system_entry(incident: AccessIncident, action: str, *, reason: str = "", source_pts: float | None = None,
                        payload: dict | None = None) -> AccessIncidentAction:
    """Append a history entry written by the system (no actor). Adds 1 to the revision; the state is unchanged."""
    with transaction.atomic():
        row = AccessIncident.objects.select_for_update().get(pk=incident.pk)
        now = timezone.now()
        row.revision += 1
        row.last_action_at = now
        row.save(update_fields=["revision", "last_action_at", "updated_at"])
        return AccessIncidentAction.objects.create(
            incident=row, action=action, from_state=row.state, to_state=row.state, revision=row.revision, actor=None,
            acted_at=now, source_pts=None if source_pts is None else max(0.0, float(source_pts)),
            reason=(reason or "")[:MAX_REASON_LENGTH], payload=payload or {},
        )


def has_acknowledged(incident: AccessIncident, user) -> bool:
    if user is None or not getattr(user, "pk", None):
        return False
    return incident.actions.filter(action=Action.ACKNOWLEDGE, actor_id=user.pk).exists()


def review_incident(
    incident: AccessIncident,
    *,
    actor,
    action: str,
    expected_revision: int,
    reason: str = "",
    source_pts: float | None = None,
    assignee: str | None = None,
    payload_extra: dict | None = None,
) -> AccessIncident:
    """Apply one operator action to ``incident``. Raises :class:`IncidentError` with a plain sentence.

    The row is locked (``select_for_update``) and ``expected_revision`` must equal the stored
    revision, so an action taken on a stale view is refused (409) rather than applied twice.
    Every accepted action adds 1 to the revision and appends exactly one history entry.
    The caller is responsible for owner scoping before calling this.
    """
    if not isinstance(action, str) or action not in OPERATOR_ACTIONS:
        raise IncidentError(f"Choose an action: {', '.join(OPERATOR_ACTIONS)}.")
    if type(expected_revision) is not int or expected_revision < 1:
        raise IncidentError("Send the incident revision you reviewed (expected_revision).")
    if reason is None:
        reason = ""
    if not isinstance(reason, str) or len(reason) > MAX_REASON_LENGTH:
        raise IncidentError(f"Keep the reason to at most {MAX_REASON_LENGTH} characters.")
    reason = reason.strip()
    if source_pts is not None:
        if isinstance(source_pts, bool) or not isinstance(source_pts, (int, float)) or not math.isfinite(source_pts) or source_pts < 0:
            raise IncidentError("The recording time must be a number of seconds, zero or more.")
        source_pts = float(source_pts)
    if action == Action.ASSIGN:
        if not isinstance(assignee, str):
            raise IncidentError("Give the responder or team to assign, or an empty assignee to unassign.")
        assignee = assignee.strip()
        if len(assignee) > MAX_ASSIGNEE_LENGTH:
            raise IncidentError(f"Keep the assignee to at most {MAX_ASSIGNEE_LENGTH} characters.")
    elif assignee is not None:
        raise IncidentError("Only the assign action takes an assignee.")
    if action in REASON_REQUIRED and not reason:
        raise IncidentError(REASON_REQUIRED[action])
    if action == Action.CONFIRM_CLEARANCE and source_pts is None:
        raise IncidentError("Give the recording time where you saw the zone clear.")

    with transaction.atomic():
        row = AccessIncident.objects.select_for_update().select_related("recording").get(pk=incident.pk)
        if row.revision != expected_revision:
            raise IncidentConflict(
                "Someone else changed this incident while you were reviewing it. Reload it and decide again."
            )
        refusal = _state_refusal(action, row.state)
        if refusal:
            raise IncidentConflict(refusal)
        from_state = row.state
        to_state = TRANSITIONS[action][1] if action in TRANSITIONS else row.state
        payload = {"evidence_status": row.evidence_status, **(payload_extra or {})}
        now = timezone.now()
        fields = ["state", "revision", "last_action_at", "updated_at"]
        if action == Action.MARK_CLEARANCE_PENDING:
            if row.current_clearance().get("observed_clear_from_pts") is None:
                raise IncidentConflict(NO_OBSERVED_CLEARANCE)
        elif action == Action.CONFIRM_CLEARANCE:
            refusal = clearance_refusal(row, source_pts)
            if refusal:
                raise IncidentConflict(refusal)
            recording_end = row.recording.duration_seconds
            if recording_end and source_pts > float(recording_end) + _TOLERANCE:
                raise IncidentError("That time is after the end of the recording.")
        elif action == Action.ACKNOWLEDGE:
            if row.actions.filter(action=Action.ACKNOWLEDGE, actor_id=actor.pk).exists():
                raise IncidentConflict("You already acknowledged this incident.")
            if row.acknowledged_at is None:
                row.acknowledged_at, row.acknowledged_by = now, actor
                fields += ["acknowledged_at", "acknowledged_by"]
        elif action == Action.ASSIGN:
            if not assignee and not row.assignee:
                raise IncidentConflict("This incident is not assigned, so there is nothing to unassign.")
            if assignee == row.assignee:
                raise IncidentConflict(f"This incident is already assigned to {assignee}.")
            payload.update({"assignee": assignee, "previous_assignee": row.assignee})
            row.assignee = assignee
            fields.append("assignee")
        row.state = to_state
        row.revision += 1
        row.last_action_at = now
        row.save(update_fields=fields)
        AccessIncidentAction.objects.create(
            incident=row,
            action=action,
            from_state=from_state,
            to_state=to_state,
            revision=row.revision,
            actor=actor,
            acted_at=now,
            source_pts=source_pts,
            reason=reason,
            payload=payload,
        )
    return row


_ACTION_WORDS = {
    Action.CONFIRM: "confirmed",
    Action.DISMISS: "dismissed",
    Action.KEEP_IN_REVIEW: "kept in review",
    Action.ACKNOWLEDGE: "acknowledged",
    Action.ASSIGN: "assigned",
}


def _state_refusal(action: str, state: str) -> str | None:
    """The plain sentence for an action the current state does not allow, or ``None`` when it is allowed."""
    if action in TRANSITIONS:
        if state in TRANSITIONS[action][0]:
            return None
    elif state in ANNOTATIONS[action]:
        return None
    words = STATE_WORDS.get(state, state).lower()
    terminal = state in TERMINAL_STATES
    if action == Action.CONFIRM and not terminal:
        return f"This incident is already {words}, so it cannot be confirmed again."
    if action in (Action.CONFIRM, Action.DISMISS, Action.KEEP_IN_REVIEW):
        return f"This incident is {words}. Only an incident that needs review can be {_ACTION_WORDS[action]}."
    if action == Action.RECORD_RESPONSE:
        if state == State.NEEDS_REVIEW:
            return "Confirm this incident before you record a response."
        if state == State.CLEARANCE_PENDING:
            return "Clearance is pending. Resume monitoring before you record another response."
        return f"This incident is {words}, so no response can be recorded."
    if action == Action.MARK_CLEARANCE_PENDING:
        if state in (State.NEEDS_REVIEW, State.CONFIRMED):
            return "Record the response before you mark clearance pending."
        return f"This incident is {words}. Clearance can be marked pending only while the incident is monitored."
    if action == Action.RESUME_MONITORING:
        return f"This incident is {words}. Monitoring can resume only while clearance is pending."
    if action == Action.CONFIRM_CLEARANCE:
        if state == State.NEEDS_REVIEW:
            return "Confirm this incident before you confirm clearance."
        if state in (State.CONFIRMED, State.MONITORING):
            return "Mark clearance pending before you confirm clearance."
        return f"This incident is {words}, so clearance cannot be confirmed."
    return f"This incident is {words}. Only an open incident can be {_ACTION_WORDS[action]}."


def allowed_actions(incident: AccessIncident, user=None) -> list[str]:
    """The actions valid now, in panel order. With ``user``, omits acknowledge once that user acknowledged."""
    actions = []
    for action in OPERATOR_ACTIONS:
        if _state_refusal(action, incident.state):
            continue
        if action == Action.MARK_CLEARANCE_PENDING and incident.current_clearance().get("observed_clear_from_pts") is None:
            continue
        if action == Action.ACKNOWLEDGE and user is not None and has_acknowledged(incident, user):
            continue
        actions.append(action)
    return actions
