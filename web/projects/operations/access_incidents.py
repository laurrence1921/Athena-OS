"""Blocked-access incident records and operator review (Junction Zero phase 01).

Two entry points:

* :func:`record_candidates` is called by the worker after a ``vehicle_access`` execution's
  rule evaluation. It validates every candidate strictly, then writes one ``AccessIncident``
  per candidate identity, idempotently: the same execution with the same candidates creates
  nothing new, a different payload under an identity that is already recorded is refused
  loudly (:class:`CandidateConflictError`), and different executions never merge.
* :func:`review_incident` applies one operator decision (confirm, dismiss, confirm clearance)
  under a row lock and an optimistic ``expected_revision`` check, and appends the decision to
  the incident's history.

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

from ..models import AccessIncident, AccessIncidentAction, OperationExecution

MAX_EVIDENCE_FRAMES = 20
MAX_REASON_LENGTH = 1000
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

# Operator actions: action -> (states it may start from, state it ends in).
TRANSITIONS = {
    AccessIncidentAction.CONFIRM: ((AccessIncident.NEEDS_REVIEW,), AccessIncident.CONFIRMED),
    AccessIncidentAction.DISMISS: ((AccessIncident.NEEDS_REVIEW,), AccessIncident.DISMISSED),
    AccessIncidentAction.CONFIRM_CLEARANCE: ((AccessIncident.CONFIRMED,), AccessIncident.CLOSED),
}
OPERATOR_ACTIONS = tuple(TRANSITIONS)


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


@transaction.atomic
def record_candidates(execution: OperationExecution, candidates: list[dict]) -> list[AccessIncident]:
    """Record a detector run's blocked-access candidates as incidents, idempotently.

    Every candidate is validated before anything is written; one bad candidate refuses the
    whole batch. An identity already recorded for this execution with the same evidence digest
    is returned as-is; with a different digest it raises :class:`CandidateConflictError`.
    Returns the incidents in candidate order.
    """
    if not isinstance(candidates, (list, tuple)):
        raise CandidateValidationError("Record a list of candidates.")
    execution = OperationExecution.objects.select_related("bundle__operation", "recording").get(pk=execution.pk)
    prepared: list[tuple[dict, str]] = []
    seen: dict[str, str] = {}
    for index, candidate in enumerate(candidates):
        try:
            validate_candidate(execution, candidate)
        except CandidateValidationError as error:
            raise CandidateValidationError(f"Candidate {index}: {error.message}") from error
        digest = evidence_digest(candidate)
        identity = candidate["identity_sha256"]
        if identity in seen and seen[identity] != digest:
            raise CandidateConflictError(
                "Two candidates in this batch share an identity but differ in content. Nothing was recorded."
            )
        seen[identity] = digest
        prepared.append((candidate, digest))

    recorded: list[AccessIncident] = []
    for candidate, digest in prepared:
        identity = candidate["identity_sha256"]
        existing = AccessIncident.objects.filter(execution_id=execution.pk, identity_sha256=identity).first()
        if existing is None:
            try:
                with transaction.atomic():
                    existing = _create_incident(execution, candidate, digest)
            except IntegrityError:
                existing = AccessIncident.objects.filter(execution_id=execution.pk, identity_sha256=identity).first()
                if existing is None:
                    raise
        if existing.evidence_sha256 != digest:
            raise CandidateConflictError(
                "This execution already recorded a blocked-access candidate with the same identity but "
                "different evidence. Incidents are never overwritten."
            )
        recorded.append(existing)
    return recorded


def _create_incident(execution: OperationExecution, candidate: dict, digest: str) -> AccessIncident:
    incident = AccessIncident.objects.create(
        operation=execution.bundle.operation,
        execution=execution,
        recording=execution.recording,
        identity_sha256=candidate["identity_sha256"],
        kind=candidate["kind"],
        evidence_status=candidate["evidence_status"],
        zone_id=candidate["zone"]["id"],
        zone_name=candidate["zone"]["name"],
        track_id=candidate["track_id"],
        label=candidate["label"],
        first_seen_pts=float(candidate["first_seen_pts"]),
        stopped_since_pts=float(candidate["stopped_since_pts"]),
        candidate_pts=float(candidate["candidate_pts"]),
        last_observed_pts=float(candidate["last_observed_in_zone_pts"]),
        evidence=candidate,
        evidence_sha256=digest,
    )
    AccessIncidentAction.objects.create(
        incident=incident,
        action=AccessIncidentAction.RECORDED,
        from_state="",
        to_state=AccessIncident.NEEDS_REVIEW,
        revision=incident.revision,
        actor=None,
        source_pts=incident.candidate_pts,
        payload={"execution_id": str(execution.pk), "evidence_sha256": digest},
    )
    return incident


# -- operator review --------------------------------------------------------------------------

STATE_WORDS = dict(AccessIncident.STATE_CHOICES)


def clearance_refusal(incident: AccessIncident, source_pts: float | None) -> str | None:
    """Why closing is refused for this reviewed source time, or ``None`` when the evidence allows it."""
    clearance = (incident.evidence or {}).get("clearance") or {}
    clear_from = clearance.get("observed_clear_from_pts")
    if clear_from is None:
        return (
            "The recording does not show the zone clear, so this incident cannot be closed. "
            "Lost visibility, a gap in the footage or the end of the recording never counts as clearance."
        )
    if source_pts is None:
        return "Give the recording time where you saw the zone clear."
    if source_pts + _TOLERANCE < float(clear_from):
        return (
            f"The time you gave ({source_pts:.1f} s) is before the zone was observed clear "
            f"({float(clear_from):.1f} s). Review the footage from {float(clear_from):.1f} s and try again."
        )
    observed_until = clearance.get("zone_observed_until_pts")
    if observed_until is not None and source_pts > float(observed_until) + _TOLERANCE:
        return (
            f"The time you gave ({source_pts:.1f} s) is after the zone was last observed "
            f"({float(observed_until):.1f} s). Choose a time the recording actually shows."
        )
    return None


def review_incident(
    incident: AccessIncident,
    *,
    actor,
    action: str,
    expected_revision: int,
    reason: str = "",
    source_pts: float | None = None,
) -> AccessIncident:
    """Apply one operator decision to ``incident``. Raises :class:`IncidentError` with a plain sentence.

    The row is locked (``select_for_update``) and ``expected_revision`` must equal the stored
    revision, so a decision made on a stale view is refused (409) rather than applied twice.
    The caller is responsible for owner scoping before calling this.
    """
    if not isinstance(action, str) or action not in TRANSITIONS:
        raise IncidentError("Choose confirm, dismiss or confirm_clearance.")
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
    if action == AccessIncidentAction.DISMISS and not reason:
        raise IncidentError("Say why you are dismissing this incident, for example: permitted vehicle, not stopped, wrong zone or detector error.")
    if action == AccessIncidentAction.CONFIRM_CLEARANCE and source_pts is None:
        raise IncidentError("Give the recording time where you saw the zone clear.")

    with transaction.atomic():
        row = AccessIncident.objects.select_for_update().get(pk=incident.pk)
        if row.revision != expected_revision:
            raise IncidentConflict(
                "Someone else changed this incident while you were reviewing it. Reload it and decide again."
            )
        allowed_from, to_state = TRANSITIONS[action]
        if row.state not in allowed_from:
            raise IncidentConflict(_transition_refusal(action, row.state))
        if action == AccessIncidentAction.CONFIRM_CLEARANCE:
            refusal = clearance_refusal(row, source_pts)
            if refusal:
                raise IncidentConflict(refusal)
            recording_end = row.recording.duration_seconds
            if recording_end and source_pts > float(recording_end) + _TOLERANCE:
                raise IncidentError("That time is after the end of the recording.")
        from_state = row.state
        row.state = to_state
        row.revision += 1
        row.save(update_fields=("state", "revision", "updated_at"))
        AccessIncidentAction.objects.create(
            incident=row,
            action=action,
            from_state=from_state,
            to_state=to_state,
            revision=row.revision,
            actor=actor,
            source_pts=source_pts,
            reason=reason,
            payload={"evidence_status": row.evidence_status},
        )
    return row


def _transition_refusal(action: str, state: str) -> str:
    words = STATE_WORDS.get(state, state).lower()
    if action == AccessIncidentAction.CONFIRM:
        return f"This incident is already {words}, so it cannot be confirmed again."
    if action == AccessIncidentAction.DISMISS:
        return f"This incident is {words}. Only an incident that still needs review can be dismissed."
    if state == AccessIncident.NEEDS_REVIEW:
        return "Confirm this incident before you confirm clearance."
    return f"This incident is {words}, so clearance cannot be confirmed."


def allowed_actions(incident: AccessIncident) -> list[str]:
    return [action for action, (starts, _) in TRANSITIONS.items() if incident.state in starts]
