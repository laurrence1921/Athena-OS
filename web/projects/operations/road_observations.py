"""Junction Zero phase 03: map one run's tracked vehicle detections onto the road plane.

The tracks are rebuilt from the run's stored detector frames with the same vehicle filter, minimum score and
gap limit the blocked-access rule used (``executions.access_vehicle_frames`` + ``tracking.track_detections``),
so local track ids are the ones phase 01 incidents name. Each track observation becomes one mapped observation
(road position, covariance, ~95 % radius, source time and common time) or one rejected observation with its
reason. Nothing invalid is ever placed at the road origin.
"""

from __future__ import annotations

import hashlib
import json
import uuid

from django.db import IntegrityError, transaction

from .. import road_mapping
from ..calibration import moved_view_diff

VIEW_CHANGED = "The camera view changed; review the calibration before mapping."
EDGE_PIXELS = 1.5


class MappingError(ValueError):
    """A mapping request refused with a plain reason."""


def canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def canonical_sha256(value) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _r(value, digits=4):
    return road_mapping._r(value, digits)


def pinned_source_view_id(execution) -> str | None:
    """The exact source-view version the run's release bundle pinned (through its geometry)."""
    pins = execution.pins if isinstance(execution.pins, dict) and execution.pins else None
    if pins is None:
        pins = (execution.bundle.snapshot or {}).get("component_pins") or {}
    view = pins.get("source_view") or {}
    view_id = view.get("id") if isinstance(view, dict) else None
    if not view_id:
        geometry = pins.get("geometry") or {}
        view_id = geometry.get("source_view_version_id") if isinstance(geometry, dict) else None
    try:
        return str(uuid.UUID(str(view_id))) if view_id else None
    except ValueError:
        return None


def view_review_reason(calibration, recording, execution=None) -> str | None:
    """Why ``calibration`` cannot be used for ``recording`` (and the run), or None when it can."""
    if recording.source_id != calibration.source_id:
        return "The calibration belongs to a different camera."
    if execution is not None:
        pinned = pinned_source_view_id(execution)
        if pinned is None or pinned != str(calibration.source_view_version_id):
            return VIEW_CHANGED
    configuration = calibration.source_view_version.configuration or {}
    try:
        diff = moved_view_diff(
            recorded_width=int(configuration["width"]),
            recorded_height=int(configuration["height"]),
            recorded_duration=float(recording.duration_seconds),
            new_width=int(recording.width),
            new_height=int(recording.height),
            new_duration=float(recording.duration_seconds),
        )
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return VIEW_CHANGED
    if diff is not None and any(change["kind"] == "dimensions" for change in diff["changes"]):
        return VIEW_CHANGED
    return None


def _configuration(execution) -> dict:
    """The rule settings the run used: the stored access configuration, else the pinned recipe's."""
    from ..models import RecipeVersion
    from . import access_rules, executions

    result = execution.result if isinstance(execution.result, dict) else {}
    access = result.get("access")
    try:
        if isinstance(access, dict) and isinstance(access.get("configuration"), dict):
            return access_rules.validate_configuration(access["configuration"])
        recipe = executions._pinned_component(execution, "recipe", RecipeVersion)
        return access_rules.validate_configuration(recipe.configuration)
    except (ValueError, KeyError, TypeError) as error:
        raise MappingError("The run's vehicle settings cannot be read, so its detections cannot be mapped.") from error


def build_tracks(execution, configuration: dict):
    """(vehicle frames, tracking report) exactly as the blocked-access rule builds them."""
    from . import executions, tracking

    result = execution.result if isinstance(execution.result, dict) else {}
    detector = result.get("detector")
    if not isinstance(detector, dict) or not isinstance(detector.get("frames"), list):
        raise MappingError("The run has no stored detector output, so it cannot be mapped.")
    try:
        frames = executions.access_vehicle_frames(detector["frames"], configuration)
        report = tracking.track_detections(
            frames,
            camera_key=f"recording:{execution.recording_id}",
            max_gap_seconds=configuration["max_gap_seconds"],
        )
    except (tracking.TrackingError, KeyError, TypeError) as error:
        raise MappingError("The run's stored detector output cannot be read, so it cannot be mapped.") from error
    return frames, report


def map_tracks(*, tracks, calibration_data: dict, width: int, height: int, offset: float):
    """Pure mapping of tracker output. Returns (observations, rejected)."""
    h = calibration_data["homography"]
    region = calibration_data["valid_region_image"]
    rms = calibration_data.get("rms_check_m")
    if rms is None:
        rms = calibration_data.get("rms_fit_m") or 0.0
    observations, rejected = [], []
    for track in tracks:
        for obs in track.observations:
            x, y, w, hgt = obs.box
            box = {"x": x, "y": y, "width": w, "height": hgt}
            anchor = road_mapping.box_anchor(box)
            row = {
                "track_id": track.track_id,
                "frame_index": obs.frame_index,
                "pts": _r(obs.pts, 6),
                "common_t": _r(obs.pts + offset, 6),
                "label": obs.label,
                "score": _r(obs.score, 4),
                "box": {key: _r(value, 6) for key, value in box.items()},
                "anchor_image": [_r(anchor[0], 6), _r(anchor[1], 6)],
            }
            reason, road = road_mapping.classify_anchor(
                h, box, region_image=region, frame_height=height, edge_pixels=EDGE_PIXELS
            )
            if reason is not None:
                rejected.append({**row, "road": None, "cov": None, "radius_m": None, "quality": "rejected", "reason": reason})
                continue
            cov, radius = road_mapping.position_covariance(
                h,
                anchor[0],
                anchor[1],
                box_height=hgt,
                frame_width=width,
                frame_height=height,
                calibration_rms_m=rms,
            )
            road, cov, radius = road_mapping.footprint_correction(h, anchor[0], anchor[1], road, cov)
            observations.append(
                {
                    **row,
                    "road": [_r(road[0]), _r(road[1])],
                    "cov": [[_r(cov[0][0], 6), _r(cov[0][1], 6)], [_r(cov[1][0], 6), _r(cov[1][1], 6)]],
                    "radius_m": _r(radius, 3),
                    "quality": "ok",
                }
            )
    key = lambda item: (item["common_t"], item["track_id"], item["frame_index"])  # noqa: E731
    observations.sort(key=key)
    rejected.sort(key=key)
    return observations, rejected


def calibration_data(calibration) -> dict:
    return {
        "homography": calibration.homography,
        "valid_region_image": calibration.valid_region_image,
        "rms_check_m": (calibration.check_result or {}).get("rms_check_m"),
        "rms_fit_m": (calibration.fit or {}).get("rms_fit_m"),
    }


def refusal(execution, calibration, alignment=None) -> str | None:
    """The plain reason this run cannot be mapped with this calibration (and alignment), or None."""
    from ..models import CameraCalibrationVersion, OperationExecution

    if execution.status != OperationExecution.SUCCEEDED:
        return "Only a finished run can be mapped."
    if calibration.status != CameraCalibrationVersion.VALID:
        return "The calibration needs review before it can be used for mapping."
    if alignment is not None and alignment.recording_id != execution.recording_id:
        return "The clock alignment belongs to a different recording."
    return view_review_reason(calibration, execution.recording, execution)


def map_preview(execution, calibration, offset: float = 0.0) -> tuple[list, list, dict]:
    """Mapped observations without storing anything (used to align clocks before a mapping is stored)."""
    reason = refusal(execution, calibration)
    if reason:
        raise MappingError(reason)
    configuration = _configuration(execution)
    frames, report = build_tracks(execution, configuration)
    recording = execution.recording
    observations, rejected = map_tracks(
        tracks=report.tracks,
        calibration_data=calibration_data(calibration),
        width=recording.width,
        height=recording.height,
        offset=offset,
    )
    return observations, rejected, {"frames": frames, "report": report, "configuration": configuration}


def map_execution(execution, calibration, alignment, *, user=None):
    """Map ``execution`` with ``calibration`` and ``alignment``. Returns ``(MappedObservationSet, created)``.

    Idempotent: the same three inputs return the stored set. Refuses (``MappingError``) a calibration that
    needs review, a run on another camera view, a materially resized recording, or a foreign alignment.
    """
    from ..models import MappedObservationSet

    existing = MappedObservationSet.objects.filter(
        execution=execution, calibration=calibration, alignment=alignment
    ).first()
    if existing is not None:
        return existing, False
    reason = refusal(execution, calibration, alignment)
    if reason:
        raise MappingError(reason)
    offset = float(alignment.offset_seconds)
    observations, rejected, extra = map_preview(execution, calibration, offset)
    report = extra["report"]
    frame_pts = [_r(frame["pts"], 6) for frame in extra["frames"]]
    reasons: dict[str, int] = {}
    for row in rejected:
        reasons[row["reason"]] = reasons.get(row["reason"], 0) + 1
    recording = execution.recording
    stats = {
        "observation_count": len(observations),
        "rejected_count": len(rejected),
        "rejected_by_reason": dict(sorted(reasons.items())),
        "track_count": report.track_count,
        "tracks": [
            {
                "track_id": track.track_id,
                "first_pts": _r(track.first_pts, 6),
                "last_pts": _r(track.last_pts, 6),
                "gaps": [dict(gap) for gap in track.gaps],
                "labels": sorted({o.label for o in track.observations}),
            }
            for track in report.tracks
        ],
        "frame_pts": frame_pts,
        "analysed_frame_count": len(frame_pts),
        "configuration": {
            "min_score": extra["configuration"]["min_score"],
            "max_gap_seconds": extra["configuration"]["max_gap_seconds"],
        },
        "offset_seconds": offset,
        "recording": {
            "id": str(recording.id),
            "width": recording.width,
            "height": recording.height,
            "duration_seconds": recording.duration_seconds,
        },
        "anchor": (
            "box bottom-centre (ground contact in the picture), moved "
            f"{road_mapping.FOOTPRINT_SHIFT_M} m away from the camera toward the vehicle centre (an assumption)"
        ),
        "note": (
            "Positions assume a flat road and a fixed camera. The box bottom-centre is not the vehicle centre: "
            "expect a bias of up to half a vehicle length along the viewing direction."
        ),
    }
    digest = canonical_sha256({"observations": observations, "rejected": rejected, "stats": stats})
    try:
        with transaction.atomic():
            row = MappedObservationSet.objects.create(
                execution=execution,
                calibration=calibration,
                alignment=alignment,
                observations=observations,
                rejected=rejected,
                stats=stats,
                observations_sha256=digest,
                created_by=user or execution.created_by,
            )
    except IntegrityError:
        row = MappedObservationSet.objects.get(execution=execution, calibration=calibration, alignment=alignment)
        return row, False
    return row, True
