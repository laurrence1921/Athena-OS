"""Junction Zero phase 04: run a conflict analysis on a match set and record its warnings as incidents.

Warnings become ``possible_conflict`` :class:`AccessIncident` rows, so they use the phase 02 review, response,
clearance and history process unchanged. The incident belongs to the match set's reference camera execution (the
one with the smallest clock offset); its source times are that recording's times.

Warnings that share a vehicle and follow each other within ``MERGE_SECONDS`` are one incident with one observation
per warning (for example the same car seen as two markers, or a second approach soon after the first).
"""

from __future__ import annotations

import hashlib

from django.db import IntegrityError, transaction
from django.utils import timezone

from ..models import AccessIncident, AccessIncidentAction, AccessIncidentObservation, CameraMatchSet, ConflictAnalysis
from . import conflict_rules
from .access_incidents import canonical_json, evidence_digest
from .road_observations import canonical_sha256

MERGE_SECONDS = conflict_rules.MERGE_SECONDS
MAX_EVIDENCE_FRAMES = 40
ZONE_NAME = "Possible conflict"


def _r(value, digits=3):
    if value is None:
        return None
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


def camera_inputs(members) -> list[dict]:
    """The rule's per-camera inputs from the match set's mapped observation sets."""
    cameras = []
    for member in members:
        recording = member.execution.recording
        cameras.append(
            {
                "source_id": str(recording.source_id),
                "name": recording.source.name,
                "execution_id": str(member.execution_id),
                "offset_seconds": float(member.alignment.offset_seconds),
                "duration_seconds": float(recording.duration_seconds),
                "residual_error_seconds": float(member.alignment.residual_error_seconds or 0.0),
                "alignment_method": member.alignment.method,
                "rms_check_m": (member.calibration.check_result or {}).get("rms_check_m"),
                "calibration_status": member.calibration.status,
                "calibration_id": str(member.calibration_id),
                "valid_region_road": member.calibration.valid_region_road,
                "observations": member.observations,
            }
        )
    return cameras


def entities_for(match_set: CameraMatchSet, members) -> list:
    return conflict_rules.build_entities(camera_inputs(members), match_set.groups, match_set.uncertain)


def time_range(members) -> tuple[float, float]:
    starts = [float(m.alignment.offset_seconds) for m in members]
    ends = [float(m.alignment.offset_seconds) + float(m.execution.recording.duration_seconds) for m in members]
    return min(starts), max(ends)


def run_analysis(match_set: CameraMatchSet, members) -> dict:
    start, end = time_range(members)
    result = conflict_rules.analyse(entities_for(match_set, members), start, end)
    cameras = camera_inputs(members)
    result["stats"]["cameras"] = [
        {
            "name": camera["name"],
            "execution_id": camera["execution_id"],
            "offset_seconds": camera["offset_seconds"],
            "clock_error_seconds": camera["residual_error_seconds"],
            "alignment_method": camera["alignment_method"],
            "calibration_check_rms_m": camera["rms_check_m"],
            "calibration_status": camera["calibration_status"],
        }
        for camera in cameras
    ]
    result["stats"]["time_range"] = [_r(start, 3), _r(end, 3)]
    return result


def reference_member(members):
    return min(members, key=lambda member: (float(member.alignment.offset_seconds), str(member.execution_id)))


# --- incidents --------------------------------------------------------------------------------------------------


def group_warnings(warnings: list[dict]) -> list[list[dict]]:
    groups: list[dict] = []
    for warning in sorted(warnings, key=lambda item: (item["first_conflict_t"], item["pair"])):
        vehicles = set(warning["vehicle_ids"])
        for group in groups:
            if group["vehicles"] & vehicles and warning["first_conflict_t"] <= group["end"] + MERGE_SECONDS:
                group["items"].append(warning)
                group["vehicles"] |= vehicles
                group["end"] = max(group["end"], warning["end_t"])
                break
        else:
            groups.append({"items": [warning], "vehicles": vehicles, "end": warning["end_t"]})
    return [group["items"] for group in groups]


def short_vehicle(vehicle_id: str) -> str:
    if vehicle_id.startswith("cam:"):
        parts = vehicle_id.split(":")
        return f"{parts[1][:8]} t{parts[-1]}"
    return vehicle_id


def _frames(warning: dict, member) -> list[dict]:
    """Detector boxes of both vehicles in the incident's recording during the warning."""
    wanted = set()
    for sources in warning["sources"]:
        for source in sources:
            if source["execution_id"] == str(member.execution_id):
                wanted.add(source["track_id"])
    start = warning["first_conflict_t"] - conflict_rules.trajectories.WINDOW_SECONDS
    end = warning["end_t"]
    rows = [
        row
        for row in member.observations
        if row["track_id"] in wanted and start - 1e-9 <= row["common_t"] <= end + 1e-9 and row.get("box")
    ]
    rows.sort(key=lambda row: (row["pts"], str(row["track_id"])))
    # Sample times, not rows, so every kept time has the boxes of both vehicles.
    times = sorted({row["pts"] for row in rows})
    per_time = max(1, len(wanted))
    limit = max(1, MAX_EVIDENCE_FRAMES // per_time)
    if len(times) > limit:
        step = len(times) / limit
        keep = {times[int(index * step)] for index in range(limit)}
        rows = [row for row in rows if row["pts"] in keep]
    return [
        {
            "frame_index": row["frame_index"],
            "pts": row["pts"],
            "track_id": row["track_id"],
            "label": row["label"],
            "box": {**row["box"], "score": row.get("score") or 0.0},
        }
        for row in rows
    ]


def warning_identity(analysis: ConflictAnalysis, warning: dict) -> str:
    return hashlib.sha256(
        canonical_json(
            {
                "match_set_id": str(analysis.match_set_id),
                "rule_version": analysis.rule_version,
                "pair": warning["pair"],
                "first_conflict_t": warning["first_conflict_t"],
            }
        ).encode()
    ).hexdigest()


def build_candidate(analysis: ConflictAnalysis, warning: dict, member) -> dict:
    offset = float(member.alignment.offset_seconds)

    def pts(value):
        return None if value is None else _r(float(value) - offset, 3)

    clearance = warning["clearance"]
    identity = warning_identity(analysis, warning)
    labels = " × ".join(warning["labels"])
    return {
        "kind": AccessIncident.KIND_POSSIBLE_CONFLICT,
        "identity_sha256": identity,
        "evidence_status": AccessIncident.SUFFICIENT,
        "rule_version": analysis.rule_version,
        "analysis_id": str(analysis.id),
        "match_set_id": str(analysis.match_set_id),
        "warning_id": warning["warning_id"],
        "pair": warning["pair"],
        "vehicle_ids": warning["vehicle_ids"],
        "vehicles": [short_vehicle(item) for item in warning["vehicle_ids"]],
        "labels": warning["labels"],
        "label": labels,
        "sources": warning["sources"],
        "clock": {"execution_id": str(member.execution_id), "offset_seconds": offset},
        "first_conflict_t": warning["first_conflict_t"],
        "warning_t": warning["warning_t"],
        "last_conflict_t": warning.get("last_conflict_t"),
        "end_t": warning["end_t"],
        "first_conflict_pts": pts(warning["first_conflict_t"]),
        "warning_pts": pts(warning["warning_t"]),
        "end_pts": pts(warning["end_t"]),
        "episodes": warning["episodes"],
        "closest": warning["closest"],
        "first_evidence": warning["first_evidence"],
        "decision_evidence": warning["decision_evidence"],
        "explanation": warning["decision_evidence"]["explanation"],
        "thresholds": {
            key: analysis.parameters[key]
            for key in (
                "horizon_seconds",
                "gap_threshold_m",
                "margin_sigmas",
                "max_margin_m",
                "start_seconds",
                "end_seconds",
                "lost_seconds",
            )
        },
        "assumptions": {
            "motion": "constant velocity over the horizon",
            "envelopes": analysis.parameters["envelopes_are"],
            "vertical_separation": analysis.parameters["vertical_separation"],
        },
        "clearance": {
            "observed_clear_from_pts": pts(clearance["observed_clear_from_t"]),
            "clear_seconds_required": clearance["clear_seconds_required"],
            "zone_observed_until_pts": pts(clearance["observed_until_t"]),
            "reason": clearance["reason"],
        },
        "zone": {"id": f"conflict:{warning['pair']}"[:120], "name": ZONE_NAME, "corners": []},
        "evidence_frames": _frames(warning, member),
        "note": conflict_rules.NOTE,
    }


def candidates_for(analysis: ConflictAnalysis, members) -> tuple[list[list[dict]], object]:
    member = reference_member(members)
    return [[build_candidate(analysis, warning, member) for warning in group] for group in group_warnings(analysis.warnings)], member


@transaction.atomic
def record_warnings(analysis: ConflictAnalysis, members) -> list[AccessIncident]:
    """Create one incident per warning group, idempotently (an existing group is returned unchanged)."""
    groups, member = candidates_for(analysis, members)
    execution = member.execution
    incidents = []
    for group in groups:
        first, last = group[0], group[-1]
        digests = {candidate["identity_sha256"]: evidence_digest(candidate) for candidate in group}
        existing = AccessIncident.objects.filter(execution=execution, identity_sha256=first["identity_sha256"]).first()
        if existing is not None:
            incidents.append(existing)
            continue
        now = timezone.now()
        try:
            with transaction.atomic():
                incident = AccessIncident.objects.create(
                    operation=execution.bundle.operation,
                    execution=execution,
                    recording=execution.recording,
                    identity_sha256=first["identity_sha256"],
                    kind=AccessIncident.KIND_POSSIBLE_CONFLICT,
                    evidence_status=AccessIncident.SUFFICIENT,
                    zone_id=first["zone"]["id"],
                    zone_name=ZONE_NAME,
                    track_id=" × ".join(first["vehicles"])[:120],
                    label=first["label"][:120],
                    first_seen_pts=float(first["first_conflict_pts"]),
                    stopped_since_pts=float(first["first_conflict_pts"]),
                    candidate_pts=float(first["warning_pts"]),
                    last_observed_pts=max(
                        float(c["clearance"]["zone_observed_until_pts"] if c["clearance"]["zone_observed_until_pts"] is not None else c["end_pts"])
                        for c in group
                    ),
                    evidence=first,
                    evidence_sha256=digests[first["identity_sha256"]],
                    clearance=last["clearance"],
                    observation_count=len(group),
                    last_action_at=now,
                )
                for sequence, candidate in enumerate(group):
                    observed_until = candidate["clearance"]["zone_observed_until_pts"]
                    AccessIncidentObservation.objects.create(
                        incident=incident,
                        execution=execution,
                        identity_sha256=candidate["identity_sha256"],
                        sequence=sequence,
                        evidence=candidate,
                        evidence_sha256=digests[candidate["identity_sha256"]],
                        stopped_since_pts=float(candidate["first_conflict_pts"]),
                        candidate_pts=float(candidate["warning_pts"]),
                        last_observed_pts=float(observed_until if observed_until is not None else candidate["end_pts"]),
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
                        "analysis_id": str(analysis.id),
                        "rule_version": analysis.rule_version,
                    },
                )
        except IntegrityError:
            incident = AccessIncident.objects.get(execution=execution, identity_sha256=first["identity_sha256"])
        incidents.append(incident)
    return incidents


def reproduce(incident: AccessIncident, analysis: ConflictAnalysis, members) -> dict:
    """Repeat the analysis on the stored mapped observations and compare each observation's evidence digest."""
    fresh = run_analysis(analysis.match_set, members)
    repeated = ConflictAnalysis(
        id=analysis.id,
        site_id=analysis.site_id,
        match_set_id=analysis.match_set_id,
        rule_version=analysis.rule_version,
        parameters=analysis.parameters,
        warnings=fresh["warnings"],
        timeline=fresh["timeline"],
        stats=fresh["stats"],
    )
    groups, _ = candidates_for(repeated, members)
    recomputed = {
        candidate["identity_sha256"]: evidence_digest(candidate) for group in groups for candidate in group
    }
    return recomputed


def analysis_digest(match_set: CameraMatchSet, parameters: dict, result: dict) -> str:
    return canonical_sha256(
        {
            "match_set_id": str(match_set.id),
            "match_set_sha256": match_set.sha256,
            "parameters": parameters,
            "warnings": result["warnings"],
        }
    )

