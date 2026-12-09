"""Junction Zero phase 03: road layouts, camera calibrations, clock alignments, mappings and match sets.

Owner-scoped JSON API (anything another person created answers 404) plus the recorded junction page.
Every write needs the Labeler role, like the other operation set-up routes. Refusals are one plain sentence.
"""

from __future__ import annotations

import json
import math
import threading
import uuid
from collections import OrderedDict

from django.core.exceptions import RequestDataTooBig
from django.db import IntegrityError, transaction
from django.http import Http404, HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from . import road_mapping
from .models import (
    AccessIncident,
    CameraCalibrationVersion,
    CameraMatchSet,
    ForecastAnalysis,
    MappedObservationSet,
    OperationExecution,
    OperationSource,
    OperationSourceRecording,
    RoadLayoutVersion,
    Site,
    SourceClockAlignment,
    SourceViewVersion,
)
from .operations import camera_matching, clock_alignment, road_observations, road_snapshot
from .operations.road_observations import canonical_sha256
from .junction_timeline import build_timeline
from .permissions import access
from .vision_views import _error, _no_store

MAX_BODY_BYTES = 262_144
MAX_ITEMS = 200
MAX_LANDMARKS = 64
MAX_MATCH_SETS = 8
LIST_LIMIT = 200
MATCH_NOTE = camera_matching.NOTE


# --- request helpers -------------------------------------------------------------------------------------------------


def _body(request: HttpRequest) -> dict:
    if request.content_type != "application/json":
        raise ValueError("Send the details as JSON.")
    try:
        raw = request.body
    except RequestDataTooBig as error:
        raise ValueError("That request is too large.") from error
    if len(raw) > MAX_BODY_BYTES:
        raise ValueError("That request is too large.")
    try:
        payload = json.loads(raw or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("The details were not valid JSON.") from error
    if not isinstance(payload, dict):
        raise ValueError("The details must be a JSON object.")
    return payload


def _keys(payload: dict, required: set, optional: set = frozenset()) -> None:
    missing = required - set(payload)
    if missing:
        raise ValueError(f"Missing field: {', '.join(sorted(missing))}.")
    extra = set(payload) - required - set(optional)
    if extra:
        raise ValueError(f"Unsupported field: {', '.join(sorted(map(str, extra)))}.")


def _uuid(value, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"Choose a valid {what}.") from None


def _number(value, what: str, *, low=None, high=None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} must be a finite number.")
    value = float(value)
    if (low is not None and value < low) or (high is not None and value > high):
        raise ValueError(f"{what} must be between {low:g} and {high:g}.")
    return value


def _text(value, what: str, *, limit=120, required=True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()) or len(value.strip()) > limit:
        raise ValueError(f"{what} must be text of up to {limit} characters.")
    return value.strip()


def _created(data: dict, created: bool = True):
    return _no_store(JsonResponse(data, status=201 if created else 200))


def _ok(data: dict):
    return _no_store(JsonResponse(data))


def _content_url(recording) -> str:
    return f"/api/operation-sources/{recording.source_id}/recordings/{recording.id}/content"


# --- owner scoping ---------------------------------------------------------------------------------------------------


def _layouts(user):
    return RoadLayoutVersion.objects.select_related("site").filter(site__created_by=user)


def _calibrations(user):
    return CameraCalibrationVersion.objects.select_related("source", "source_view_version", "layout_version").filter(
        source__site__created_by=user
    )


def _alignments(user):
    return SourceClockAlignment.objects.select_related("recording", "recording__source").filter(
        recording__source__site__created_by=user
    )


def _executions(user):
    return OperationExecution.objects.select_related(
        "recording", "recording__source", "bundle", "bundle__operation"
    ).filter(bundle__operation__created_by=user, recording__source__site__created_by=user)


def _mapped(user):
    return MappedObservationSet.objects.select_related(
        "execution",
        "execution__recording",
        "execution__recording__source",
        "calibration",
        "calibration__source_view_version",
        "calibration__layout_version",
        "alignment",
    ).filter(execution__bundle__operation__created_by=user, calibration__source__site__created_by=user)


def _match_sets(user):
    return CameraMatchSet.objects.select_related("site", "layout_version").filter(site__created_by=user)


# --- layout versions -------------------------------------------------------------------------------------------------

LAYOUT_COLLECTIONS = {
    "roads": ("x", "z", "width", "depth"),
    "buildings": ("x", "z", "width", "depth"),
    "zones": ("x", "z", "width", "depth"),
    "cameras": ("x", "z"),
}
COORD_LIMIT = 10_000.0


def _validate_item(item, where: str, numbers: tuple) -> dict:
    if not isinstance(item, dict):
        raise ValueError(f"Each {where} entry must be an object.")
    item_id = _text(item.get("id"), f"Each {where} id")
    clean = {"id": item_id}
    for key, value in item.items():
        if key == "id":
            continue
        if not isinstance(key, str) or len(key) > 40:
            raise ValueError(f"A {where} entry has an unreadable field name.")
        if isinstance(value, bool):
            clean[key] = value
        elif isinstance(value, (int, float)):
            clean[key] = _number(value, f"{where} {item_id} {key}", low=-COORD_LIMIT, high=COORD_LIMIT)
        elif isinstance(value, str):
            clean[key] = _text(value, f"{where} {item_id} {key}", limit=500, required=False)
        elif value is None:
            clean[key] = None
        else:
            raise ValueError(f"{where} {item_id} {key} must be text or a number.")
    for key in numbers:
        if key not in clean or isinstance(clean[key], (bool, str)) or clean[key] is None:
            raise ValueError(f"{where} {item_id} needs a number for {key}.")
        if key in ("width", "depth") and clean[key] <= 0:
            raise ValueError(f"{where} {item_id} {key} must be positive.")
    return clean


def validate_layout(payload: dict) -> tuple[dict, dict, list]:
    coordinate_system = payload.get("coordinate_system")
    if not isinstance(coordinate_system, dict) or set(coordinate_system) != {"unit", "axes", "origin"}:
        raise ValueError("Describe the coordinate system with its unit, axes and origin only.")
    if coordinate_system["unit"] != "m":
        raise ValueError("The road frame must be in metres (unit “m”).")
    coordinate_system = {
        "unit": "m",
        "axes": _text(coordinate_system["axes"], "The axes description", limit=300),
        "origin": _text(coordinate_system["origin"], "The origin description", limit=300),
    }
    layout = payload.get("layout")
    if not isinstance(layout, dict):
        raise ValueError("The layout must be an object with roads, zones, buildings and cameras.")
    allowed = {"id", "name", "bounds", "data_source", *LAYOUT_COLLECTIONS}
    extra = set(layout) - allowed
    if extra:
        raise ValueError(f"Unsupported layout field: {', '.join(sorted(map(str, extra)))}.")
    clean_layout: dict = {}
    for key in ("id", "name", "data_source"):
        if key in layout:
            clean_layout[key] = _text(layout[key], f"The layout {key}", limit=200)
    if "bounds" in layout:
        bounds = layout["bounds"]
        if not isinstance(bounds, dict) or set(bounds) != {"min_x", "max_x", "min_z", "max_z"}:
            raise ValueError("The layout bounds need min_x, max_x, min_z and max_z only.")
        clean_bounds = {key: _number(bounds[key], f"Bounds {key}", low=-COORD_LIMIT, high=COORD_LIMIT) for key in bounds}
        if clean_bounds["min_x"] >= clean_bounds["max_x"] or clean_bounds["min_z"] >= clean_bounds["max_z"]:
            raise ValueError("The layout bounds must have min below max.")
        clean_layout["bounds"] = clean_bounds
    ids: set = set()
    for key, numbers in LAYOUT_COLLECTIONS.items():
        items = layout.get(key, [])
        if not isinstance(items, list) or len(items) > MAX_ITEMS:
            raise ValueError(f"The layout {key} must be a list of at most {MAX_ITEMS} entries.")
        clean_layout[key] = []
        for item in items:
            clean = _validate_item(item, key[:-1], numbers)
            if clean["id"] in ids:
                raise ValueError(f"The layout id “{clean['id']}” is used twice.")
            ids.add(clean["id"])
            clean_layout[key].append(clean)
    if not clean_layout["roads"]:
        raise ValueError("The layout needs at least one road.")
    landmarks = payload.get("landmarks")
    if not isinstance(landmarks, list) or not 4 <= len(landmarks) <= MAX_LANDMARKS:
        raise ValueError(f"Provide between 4 and {MAX_LANDMARKS} landmarks on the road.")
    clean_landmarks = []
    landmark_ids: set = set()
    for landmark in landmarks:
        if not isinstance(landmark, dict) or set(landmark) != {"id", "name", "road"}:
            raise ValueError("Each landmark needs an id, a name and a road position only.")
        landmark_id = _text(landmark["id"], "Each landmark id")
        if landmark_id in landmark_ids:
            raise ValueError(f"The landmark id “{landmark_id}” is used twice.")
        landmark_ids.add(landmark_id)
        road = landmark["road"]
        if not isinstance(road, list) or len(road) != 2:
            raise ValueError(f"Landmark {landmark_id} needs a road position [x, z] in metres.")
        clean_landmarks.append(
            {
                "id": landmark_id,
                "name": _text(landmark["name"], f"Landmark {landmark_id} name", limit=200),
                "road": [
                    _number(road[0], f"Landmark {landmark_id} x", low=-COORD_LIMIT, high=COORD_LIMIT),
                    _number(road[1], f"Landmark {landmark_id} z", low=-COORD_LIMIT, high=COORD_LIMIT),
                ],
            }
        )
    return coordinate_system, clean_layout, clean_landmarks


def _layout_data(row: RoadLayoutVersion, *, full=True) -> dict:
    data = {
        "id": str(row.id),
        "site_id": str(row.site_id),
        "site_name": row.site.name,
        "version": row.version,
        "coordinate_system": row.coordinate_system,
        "layout_sha256": row.layout_sha256,
        "created_at": row.created_at.isoformat(),
        "landmark_count": len(row.landmarks or []),
    }
    if full:
        data["layout"] = row.layout
        data["landmarks"] = row.landmarks
        data["display_note"] = "The display camera position is not part of the layout; rotating the view never changes road coordinates."
    return data


@access(POST="label")
@require_http_methods(["GET", "POST"])
def road_layouts(request: HttpRequest):
    if request.method == "GET":
        rows = _layouts(request.user)
        site_id = request.GET.get("site_id", "").strip()
        if site_id:
            try:
                rows = rows.filter(site_id=_uuid(site_id, "site"))
            except ValueError as error:
                return _error(str(error))
        return _ok({"layout_versions": [_layout_data(row, full=False) for row in rows[:LIST_LIMIT]]})
    try:
        payload = _body(request)
        _keys(payload, {"site_id", "coordinate_system", "layout", "landmarks"})
        site_id = _uuid(payload["site_id"], "site")
        coordinate_system, layout, landmarks = validate_layout(payload)
    except ValueError as error:
        return _error(str(error))
    site = get_object_or_404(Site, id=site_id, created_by=request.user)
    digest = canonical_sha256({"coordinate_system": coordinate_system, "layout": layout, "landmarks": landmarks})
    for _attempt in range(3):
        version = (RoadLayoutVersion.objects.filter(site=site).order_by("-version").values_list("version", flat=True).first() or 0) + 1
        try:
            with transaction.atomic():
                row = RoadLayoutVersion.objects.create(
                    site=site,
                    version=version,
                    coordinate_system=coordinate_system,
                    layout=layout,
                    landmarks=landmarks,
                    layout_sha256=digest,
                    created_by=request.user,
                )
            break
        except IntegrityError:
            continue
    else:
        return _error("Another layout version was saved at the same moment. Try again.", 409)
    row = _layouts(request.user).get(pk=row.pk)
    return _created({"layout_version": _layout_data(row)})


@access()
@require_http_methods(["GET"])
def road_layout_detail(request: HttpRequest, layout_id):
    row = get_object_or_404(_layouts(request.user), id=layout_id)
    return _ok({"layout_version": _layout_data(row)})


# --- calibrations ----------------------------------------------------------------------------------------------------


def _calibration_review(row: CameraCalibrationVersion) -> dict:
    """Whether the source has a newer view version than the one this calibration was fitted on."""
    latest = SourceViewVersion.objects.filter(source_id=row.source_id).order_by("-version").first()
    changed = latest is not None and latest.pk != row.source_view_version_id
    return {
        "view_changed": changed,
        "latest_source_view_version_id": str(latest.pk) if latest else None,
        "message": road_observations.VIEW_CHANGED if changed else None,
    }


def _calibration_summary(row: CameraCalibrationVersion) -> dict:
    return {
        "id": str(row.id),
        "version": row.version,
        "status": row.status,
        "review_reason": row.review_reason,
        "rms_fit_m": (row.fit or {}).get("rms_fit_m"),
        "rms_check_m": (row.check_result or {}).get("rms_check_m"),
        "max_check_m": (row.check_result or {}).get("max_check_m"),
        "leave_one_out_rms_m": (row.leave_one_out or {}).get("rms_m"),
        "valid_region_road": row.valid_region_road,
    }


def _calibration_data(row: CameraCalibrationVersion, *, full=True) -> dict:
    data = {
        **_calibration_summary(row),
        "source_id": str(row.source_id),
        "source_name": row.source.name,
        "source_view_version_id": str(row.source_view_version_id),
        "source_view_version": row.source_view_version.version,
        "layout_version_id": str(row.layout_version_id),
        "layout_version": row.layout_version.version,
        "configuration_sha256": row.configuration_sha256,
        "created_at": row.created_at.isoformat(),
        "review": _calibration_review(row),
    }
    if full:
        data.update(
            {
                "reference_points": row.reference_points,
                "homography": row.homography,
                "inverse": row.inverse,
                "fit": row.fit,
                "check": row.check_result,
                "leave_one_out": row.leave_one_out,
                "valid_region_image": row.valid_region_image,
                "horizon": row.horizon,
                "limits": {
                    "check_rms_limit_m": road_mapping.CHECK_RMS_LIMIT_M,
                    "check_max_limit_m": road_mapping.CHECK_MAX_LIMIT_M,
                },
                "note": (
                    "The mapping assumes a flat road and a fixed camera. Points on one line cannot determine it. "
                    "Positions outside the calibrated area are not used."
                ),
            }
        )
    return data


def _reference_points(value, landmarks: dict) -> list[dict]:
    if not isinstance(value, list) or not value:
        raise ValueError("Provide the reference points as a list.")
    if len(value) > road_mapping.MAX_REFERENCE_POINTS:
        raise ValueError(f"Use at most {road_mapping.MAX_REFERENCE_POINTS} reference points.")
    points, used = [], set()
    for point in value:
        if not isinstance(point, dict) or set(point) != {"landmark_id", "image", "use"}:
            raise ValueError("Each reference point needs a landmark_id, an image position and a use only.")
        landmark_id = point["landmark_id"]
        if not isinstance(landmark_id, str) or landmark_id not in landmarks:
            raise ValueError("Each reference point must name a landmark of the chosen layout version.")
        if landmark_id in used:
            raise ValueError(f"The landmark “{landmark_id}” is used twice.")
        used.add(landmark_id)
        image = point["image"]
        if not isinstance(image, list) or len(image) != 2:
            raise ValueError(f"The picture position of {landmark_id} must be [u, v] between 0 and 1.")
        u = _number(image[0], f"The picture position of {landmark_id}", low=0.0, high=1.0)
        v = _number(image[1], f"The picture position of {landmark_id}", low=0.0, high=1.0)
        if point["use"] not in ("fit", "check"):
            raise ValueError("Each reference point is used to “fit” or to “check”.")
        points.append({"landmark_id": landmark_id, "image": [u, v], "use": point["use"]})
    return points


@access(POST="label")
@require_http_methods(["GET", "POST"])
def calibrations(request: HttpRequest):
    if request.method == "GET":
        rows = _calibrations(request.user)
        source_id = request.GET.get("source_id", "").strip()
        if source_id:
            try:
                rows = rows.filter(source_id=_uuid(source_id, "source"))
            except ValueError as error:
                return _error(str(error))
        return _ok({"calibrations": [_calibration_data(row, full=False) for row in rows[:LIST_LIMIT]]})
    try:
        payload = _body(request)
        _keys(payload, {"source_id", "source_view_version_id", "layout_version_id", "reference_points"})
        source_id = _uuid(payload["source_id"], "camera source")
        view_id = _uuid(payload["source_view_version_id"], "source view version")
        layout_id = _uuid(payload["layout_version_id"], "road layout version")
    except ValueError as error:
        return _error(str(error))
    source = get_object_or_404(OperationSource, id=source_id, site__created_by=request.user)
    view = get_object_or_404(SourceViewVersion, id=view_id, source=source)
    layout = get_object_or_404(_layouts(request.user), id=layout_id)
    if layout.site_id != source.site_id:
        return _error("The road layout belongs to a different site than the camera.")
    landmarks = {item["id"]: tuple(item["road"]) for item in layout.landmarks or []}
    try:
        points = _reference_points(payload["reference_points"], landmarks)
        result = road_mapping.calibrate(points, landmarks)
    except road_mapping.MappingRefused as error:
        return _error(str(error))
    except ValueError as error:
        return _error(str(error))
    configuration = {
        "source_id": str(source.id),
        "source_view_version_id": str(view.id),
        "source_view_sha256": view.configuration_sha256,
        "layout_version_id": str(layout.id),
        "layout_sha256": layout.layout_sha256,
        "reference_points": points,
        "result": result,
    }
    digest = canonical_sha256(configuration)
    for _attempt in range(3):
        version = (
            CameraCalibrationVersion.objects.filter(source=source).order_by("-version").values_list("version", flat=True).first() or 0
        ) + 1
        try:
            with transaction.atomic():
                row = CameraCalibrationVersion.objects.create(
                    source=source,
                    source_view_version=view,
                    layout_version=layout,
                    version=version,
                    reference_points=points,
                    homography=result["homography"],
                    inverse=result["inverse"],
                    fit=result["fit"],
                    check_result=result["check"],
                    leave_one_out=result["leave_one_out"],
                    valid_region_image=result["valid_region_image"],
                    valid_region_road=result["valid_region_road"],
                    horizon=result["horizon"],
                    status=result["status"],
                    review_reason=result["review_reason"],
                    configuration_sha256=digest,
                    created_by=request.user,
                )
            break
        except IntegrityError:
            continue
    else:
        return _error("Another calibration of this camera was saved at the same moment. Try again.", 409)
    row = _calibrations(request.user).get(pk=row.pk)
    return _created({"calibration": _calibration_data(row)})


@access()
@require_http_methods(["GET"])
def calibration_detail(request: HttpRequest, calibration_id):
    row = get_object_or_404(_calibrations(request.user), id=calibration_id)
    return _ok({"calibration": _calibration_data(row)})


# --- clock alignments ------------------------------------------------------------------------------------------------


def _alignment_data(row: SourceClockAlignment) -> dict:
    active = clock_alignment.active_alignment(row.recording)
    return {
        "id": str(row.id),
        "recording_id": str(row.recording_id),
        "source_id": str(row.recording.source_id),
        "version": row.version,
        "active": active is not None and active.pk == row.pk,
        "clock_label": row.clock_label,
        "offset_seconds": row.offset_seconds,
        "method": row.method,
        "residual_error_seconds": row.residual_error_seconds,
        "source_records": row.source_records,
        "alignment_sha256": row.alignment_sha256,
        "created_at": row.created_at.isoformat(),
        "rule": "common time = source time + offset",
    }


ALIGNMENT_FIELDS = {
    "reference": (set(), set()),
    "manual_sync_event": (
        {"reference_recording_id", "reference_event_pts", "event_pts"},
        {"residual_error_seconds", "description"},
    ),
    "container_creation_time": ({"reference_recording_id"}, {"residual_error_seconds"}),
    "track_alignment": ({"reference_mapped_set_id", "execution_id", "calibration_id"}, set()),
}


@access(POST="label")
@require_http_methods(["GET", "POST"])
def alignments(request: HttpRequest):
    if request.method == "GET":
        rows = _alignments(request.user)
        recording_id = request.GET.get("recording_id", "").strip()
        if recording_id:
            try:
                rows = rows.filter(recording_id=_uuid(recording_id, "recording"))
            except ValueError as error:
                return _error(str(error))
        return _ok({"alignments": [_alignment_data(row) for row in rows.order_by("-created_at", "-version")[:LIST_LIMIT]]})
    try:
        payload = _body(request)
        method = payload.get("method")
        if method not in ALIGNMENT_FIELDS:
            raise ValueError(f"Choose a method: {', '.join(ALIGNMENT_FIELDS)}.")
        required, optional = ALIGNMENT_FIELDS[method]
        _keys(payload, {"recording_id", "clock_label", "method", *required}, optional)
        recording_id = _uuid(payload["recording_id"], "recording")
        clock_label = _text(payload["clock_label"], "The clock name")
        residual = None
        if payload.get("residual_error_seconds") is not None:
            residual = _number(payload["residual_error_seconds"], "The timing error", low=0.0, high=clock_alignment.MAX_RESIDUAL)
    except ValueError as error:
        return _error(str(error))
    recording = get_object_or_404(OperationSourceRecording, id=recording_id, source__site__created_by=request.user)
    try:
        if method == "reference":
            row = clock_alignment.align_reference(recording, user=request.user, clock_label=clock_label)
        elif method in ("manual_sync_event", "container_creation_time"):
            reference = get_object_or_404(
                OperationSourceRecording,
                id=_uuid(payload["reference_recording_id"], "reference recording"),
                source__site__created_by=request.user,
            )
            if method == "manual_sync_event":
                row = clock_alignment.align_manual_event(
                    recording,
                    user=request.user,
                    clock_label=clock_label,
                    reference_recording=reference,
                    reference_event_pts=_number(payload["reference_event_pts"], "The reference event time", low=0.0, high=1e7),
                    event_pts=_number(payload["event_pts"], "The event time", low=0.0, high=1e7),
                    residual=residual,
                    description=_text(payload.get("description"), "The event description", limit=300, required=False),
                )
            else:
                row = clock_alignment.align_container_times(
                    recording, user=request.user, clock_label=clock_label, reference_recording=reference, residual=residual
                )
        else:
            reference_set = get_object_or_404(_mapped(request.user), id=_uuid(payload["reference_mapped_set_id"], "reference mapping"))
            execution = get_object_or_404(_executions(request.user), id=_uuid(payload["execution_id"], "run"))
            calibration = get_object_or_404(_calibrations(request.user), id=_uuid(payload["calibration_id"], "calibration"))
            if execution.recording_id != recording.pk:
                raise ValueError("The run belongs to a different recording.")
            observations, _rejected, _extra = road_observations.map_preview(execution, calibration, 0.0)
            row = clock_alignment.align_by_tracks(
                recording,
                user=request.user,
                clock_label=clock_label,
                reference_set=reference_set,
                other_observations=observations,
                other_meta={"execution_id": str(execution.id), "calibration_id": str(calibration.id)},
            )
    except (clock_alignment.AlignmentError, road_observations.MappingError) as error:
        return _error(str(error))
    except ValueError as error:
        return _error(str(error))
    row = _alignments(request.user).get(pk=row.pk)
    return _created({"alignment": _alignment_data(row)})


# --- mappings --------------------------------------------------------------------------------------------------------


def _mapped_data(row: MappedObservationSet, *, full=False) -> dict:
    recording = row.execution.recording
    stats = dict(row.stats or {})
    stats.pop("frame_pts", None)
    data = {
        "id": str(row.id),
        "execution_id": str(row.execution_id),
        "recording_id": str(recording.id),
        "source_id": str(recording.source_id),
        "source_name": recording.source.name,
        "calibration_id": str(row.calibration_id),
        "calibration_version": row.calibration.version,
        "layout_version_id": str(row.calibration.layout_version_id),
        "alignment_id": str(row.alignment_id),
        "clock_label": row.alignment.clock_label,
        "offset_seconds": row.alignment.offset_seconds,
        "residual_error_seconds": row.alignment.residual_error_seconds,
        "observations_sha256": row.observations_sha256,
        "stats": stats,
        "created_at": row.created_at.isoformat(),
    }
    if full:
        data["observations"] = row.observations
        data["rejected"] = row.rejected
    return data


@access(POST="label")
@require_http_methods(["GET", "POST"])
def mappings(request: HttpRequest):
    if request.method == "GET":
        rows = _mapped(request.user)
        execution_id = request.GET.get("execution_id", "").strip()
        if execution_id:
            try:
                rows = rows.filter(execution_id=_uuid(execution_id, "run"))
            except ValueError as error:
                return _error(str(error))
        return _ok({"mapped_sets": [_mapped_data(row) for row in rows[:LIST_LIMIT]]})
    try:
        payload = _body(request)
        _keys(payload, {"execution_id", "calibration_id", "alignment_id"})
        execution_id = _uuid(payload["execution_id"], "run")
        calibration_id = _uuid(payload["calibration_id"], "calibration")
        alignment_id = _uuid(payload["alignment_id"], "clock alignment")
    except ValueError as error:
        return _error(str(error))
    execution = get_object_or_404(_executions(request.user), id=execution_id)
    calibration = get_object_or_404(_calibrations(request.user), id=calibration_id)
    alignment = get_object_or_404(_alignments(request.user), id=alignment_id)
    try:
        row, created = road_observations.map_execution(execution, calibration, alignment, user=request.user)
    except road_observations.MappingError as error:
        return _error(str(error))
    row = _mapped(request.user).get(pk=row.pk)
    return _created({"mapped_set": _mapped_data(row), "created": created}, created)


@access()
@require_http_methods(["GET"])
def mapping_detail(request: HttpRequest, mapped_set_id):
    row = get_object_or_404(_mapped(request.user), id=mapped_set_id)
    return _ok({"mapped_set": _mapped_data(row, full=True)})


# --- match sets ------------------------------------------------------------------------------------------------------


def _camera_info(row: MappedObservationSet) -> dict:
    recording = row.execution.recording
    stats = row.stats or {}
    return {
        "source_id": str(recording.source_id),
        "name": recording.source.name,
        "execution_id": str(row.execution_id),
        "recording_id": str(recording.id),
        "content_url": _content_url(recording),
        "offset_seconds": float(row.alignment.offset_seconds),
        "duration_seconds": float(recording.duration_seconds),
        "frame_pts": stats.get("frame_pts") or [],
        "max_gap_seconds": (stats.get("configuration") or {}).get("max_gap_seconds"),
        "coverage_road": row.calibration.valid_region_road,
        "observations": row.observations,
        "rejected": row.rejected,
    }


def _ordered_members(match_set: CameraMatchSet) -> list[MappedObservationSet]:
    rows = {str(row.id): row for row in _mapped_any().filter(match_sets=match_set)}
    return [rows[item] for item in match_set.mapped_set_ids if item in rows]


def _mapped_any():
    return MappedObservationSet.objects.select_related(
        "execution",
        "execution__recording",
        "execution__recording__source",
        "calibration",
        "calibration__source_view_version",
        "calibration__layout_version",
        "alignment",
    )


def _data_source(layout: dict, members) -> dict:
    declared = str(layout.get("data_source") or "")
    simulated = "simul" in declared.lower() or any(
        "sim" in (row.execution.recording.filename or "").lower() for row in members
    )
    if declared:
        return {"kind": "simulated" if simulated else "recorded", "label": declared}
    return {"kind": "simulated", "label": "Simulated footage"} if simulated else {"kind": "recorded", "label": "Recorded footage"}


def _time_range(members) -> dict:
    starts = [float(row.alignment.offset_seconds) for row in members]
    ends = [float(row.alignment.offset_seconds) + float(row.execution.recording.duration_seconds) for row in members]
    return {"start": round(min(starts), 6), "end": round(max(ends), 6)}


def _match_summary(row: CameraMatchSet, members) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "site_id": str(row.site_id),
        "layout_version_id": str(row.layout_version_id),
        "camera_count": len(members),
        "time_range": _time_range(members) if members else None,
        "stats": row.stats,
        "sha256": row.sha256,
        "created_at": row.created_at.isoformat(),
    }


def _layout_camera_id(layout: dict, source_name: str) -> str | None:
    """The layout camera this source is drawn as: same name, or an id made from the name ("camera-west")."""
    wanted = source_name.strip().lower()
    words = [word for word in wanted.replace("-", " ").split() if word != "camera"]
    slug = "camera-" + "-".join(words) if words else ""
    for camera in layout.get("cameras") or []:
        if str(camera.get("name", "")).strip().lower() == wanted or camera.get("id") in (wanted, slug):
            return camera.get("id")
    return None


def _match_detail(row: CameraMatchSet, members) -> dict:
    layout = row.layout_version
    cameras = []
    for member in members:
        recording = member.execution.recording
        cameras.append(
            {
                "source_id": str(recording.source_id),
                "name": recording.source.name,
                "execution_id": str(member.execution_id),
                "layout_camera_id": _layout_camera_id(layout.layout or {}, recording.source.name),
                "mapped_set_id": str(member.id),
                "recording": {
                    "id": str(recording.id),
                    "filename": recording.filename,
                    "duration_seconds": recording.duration_seconds,
                    "width": recording.width,
                    "height": recording.height,
                    "content_url": _content_url(recording),
                },
                "calibration": _calibration_summary(member.calibration),
                "alignment": {
                    "id": str(member.alignment_id),
                    "clock_label": member.alignment.clock_label,
                    "offset_seconds": member.alignment.offset_seconds,
                    "method": member.alignment.method,
                    "residual_error_seconds": member.alignment.residual_error_seconds,
                },
                "time_range": {
                    "start": member.alignment.offset_seconds,
                    "end": member.alignment.offset_seconds + recording.duration_seconds,
                },
                "observation_count": (member.stats or {}).get("observation_count"),
                "rejected_count": (member.stats or {}).get("rejected_count"),
                "rejected_by_reason": (member.stats or {}).get("rejected_by_reason"),
            }
        )
    return {
        **_match_summary(row, members),
        "layout": layout.layout,
        "layout_version": {
            "id": str(layout.id),
            "version": layout.version,
            "coordinate_system": layout.coordinate_system,
            "landmarks": layout.landmarks,
            "layout_sha256": layout.layout_sha256,
        },
        "data_source": _data_source(layout.layout or {}, members),
        "clock_label": members[0].alignment.clock_label if members else None,
        "cameras": cameras,
        "parameters": row.parameters,
        "groups": row.groups,
        "uncertain": row.uncertain,
        "unmatched": row.unmatched,
        "note": MATCH_NOTE,
        "snapshot_url": f"/api/junction/match-sets/{row.id}/snapshot",
    }


@access(POST="label")
@require_http_methods(["GET", "POST"])
def match_sets(request: HttpRequest):
    if request.method == "GET":
        rows = list(_match_sets(request.user)[:LIST_LIMIT])
        # A set that was analysed for queues and forecasts is the one the operator dashboard should offer.
        forecasted = set(
            ForecastAnalysis.objects.filter(created_by=request.user, queue_analysis__match_set__in=rows)
            .values_list("queue_analysis__match_set_id", flat=True)
        )
        return _ok({"match_sets": [
            {**_match_summary(row, _ordered_members(row)), "has_forecast": row.id in forecasted} for row in rows
        ], "note": MATCH_NOTE})
    try:
        payload = _body(request)
        _keys(payload, {"mapped_set_ids"}, {"name"})
        ids = payload["mapped_set_ids"]
        if not isinstance(ids, list) or not 2 <= len(ids) <= MAX_MATCH_SETS:
            raise ValueError(f"Choose between 2 and {MAX_MATCH_SETS} mapped recordings.")
        ids = [str(_uuid(item, "mapped recording")) for item in ids]
        if len(set(ids)) != len(ids):
            raise ValueError("A mapped recording is listed twice.")
        name = _text(payload.get("name"), "The name", required=False)
    except ValueError as error:
        return _error(str(error))
    rows = {str(row.id): row for row in _mapped(request.user).filter(id__in=ids)}
    if len(rows) != len(ids):
        raise Http404("A mapped recording was not found.")
    members = [rows[item] for item in ids]
    sources = {row.execution.recording.source_id for row in members}
    if len(sources) != len(members):
        return _error("Choose mapped recordings from different cameras.")
    layouts = {row.calibration.layout_version_id for row in members}
    if len(layouts) != 1:
        return _error("The recordings are mapped onto different road layout versions.")
    clocks = {row.alignment.clock_label for row in members}
    if len(clocks) != 1:
        return _error("The recordings are aligned to different common clocks.")
    layout = members[0].calibration.layout_version
    try:
        result = camera_matching.match(
            [
                {
                    "execution_id": str(row.execution_id),
                    "source_id": str(row.execution.recording.source_id),
                    "residual_error_seconds": row.alignment.residual_error_seconds,
                    "observations": row.observations,
                }
                for row in members
            ]
        )
    except camera_matching.MatchingError as error:
        return _error(str(error))
    stored = {
        "layout_version_id": str(layout.id),
        "mapped_set_ids": ids,
        "mapped_set_sha256": [row.observations_sha256 for row in members],
        "parameters": result["parameters"],
        "groups": result["groups"],
        "uncertain": result["uncertain"],
        "unmatched": result["unmatched"],
        "stats": result["stats"],
    }
    with transaction.atomic():
        number = CameraMatchSet.objects.filter(site_id=layout.site_id).count() + 1
        row = CameraMatchSet.objects.create(
            site_id=layout.site_id,
            layout_version=layout,
            name=name or f"Match set {number}",
            mapped_set_ids=ids,
            parameters=result["parameters"],
            groups=result["groups"],
            uncertain=result["uncertain"],
            unmatched=result["unmatched"],
            stats=result["stats"],
            sha256=canonical_sha256(stored),
            created_by=request.user,
        )
        row.mapped_sets.add(*members)
    row = _match_sets(request.user).get(pk=row.pk)
    return _created({"match_set": _match_detail(row, _ordered_members(row))})


@access()
@require_http_methods(["GET"])
def match_set_detail(request: HttpRequest, match_set_id):
    row = get_object_or_404(_match_sets(request.user), id=match_set_id)
    return _ok(_match_detail(row, _ordered_members(row)))


_INDEX_CACHE: OrderedDict = OrderedDict()
_INDEX_LOCK = threading.Lock()
_INDEX_CACHE_SIZE = 8


def _snapshot_index(row: CameraMatchSet, members) -> dict:
    """The per-match-set lookup structure; match sets are immutable, so it is cached by id and digest."""
    key = (str(row.id), row.sha256)
    with _INDEX_LOCK:
        if key in _INDEX_CACHE:
            _INDEX_CACHE.move_to_end(key)
            return _INDEX_CACHE[key]
    index = road_snapshot.build_index(
        [_camera_info(member) for member in members], row.groups, row.uncertain, row.unmatched
    )
    with _INDEX_LOCK:
        _INDEX_CACHE[key] = index
        while len(_INDEX_CACHE) > _INDEX_CACHE_SIZE:
            _INDEX_CACHE.popitem(last=False)
    return index


def _incidents_at(user, members, t: float) -> list[dict]:
    by_execution = {str(member.execution_id): member for member in members}
    rows = AccessIncident.objects.filter(
        execution_id__in=[member.execution_id for member in members], operation__created_by=user
    ).order_by("stopped_since_pts", "id")
    found = []
    for incident in rows:
        member = by_execution[str(incident.execution_id)]
        offset = float(member.alignment.offset_seconds)
        start = incident.stopped_since_pts + offset
        end = incident.last_observed_pts + offset
        if not start - 1e-9 <= t <= end + 1e-9:
            continue
        pts = round(t - offset, 3)
        found.append(
            {
                "id": str(incident.id),
                "kind": incident.kind,
                "state": incident.state,
                "zone_id": incident.zone_id,
                "zone_name": incident.zone_name,
                "label": incident.label,
                "track_id": incident.track_id,
                "track_numbers": road_snapshot.track_numbers(incident.track_id),
                "source_id": str(member.execution.recording.source_id),
                "recording_id": str(incident.recording_id),
                "execution_id": str(incident.execution_id),
                "source_pts": pts,
                "stopped_since_common_t": round(start, 6),
                "last_observed_common_t": round(end, 6),
                "url": f"/junction/incidents?incident={incident.id}&t={pts}",
            }
        )
    return found


@access()
@require_http_methods(["GET"])
def match_set_snapshot(request: HttpRequest, match_set_id):
    row = get_object_or_404(_match_sets(request.user), id=match_set_id)
    members = _ordered_members(row)
    if not members:
        return _error("This match set has no mapped recordings.", 409)
    time_range = _time_range(members)
    raw = request.GET.get("t", "").strip()
    try:
        t = float(raw)
    except ValueError:
        t = math.nan
    if not raw or not math.isfinite(t) or not time_range["start"] - 1.0 <= t <= time_range["end"] + 1.0:
        return _error(
            f"Choose a time t within the recordings' common time, from {time_range['start']:.1f} s "
            f"to {time_range['end']:.1f} s.",
            time_range=time_range,
        )
    index = _snapshot_index(row, members)
    data = road_snapshot.snapshot(index, t, _incidents_at(request.user, members, t))
    data["match_set_id"] = str(row.id)
    data["time_range"] = time_range
    data["note"] = MATCH_NOTE
    return _ok(data)


@access()
@require_http_methods(["GET"])
def match_set_timeline(request: HttpRequest, match_set_id):
    """The incident timeline of one match set: what happened when, and how each item was resolved."""
    row = get_object_or_404(_match_sets(request.user), id=match_set_id)
    members = _ordered_members(row)
    if not members:
        return _error("This match set has no mapped recordings.", 409)
    return _ok(build_timeline(request.user, row, members, _time_range(members)))


# --- the page --------------------------------------------------------------------------------------------------------


@access()
@require_http_methods(["GET", "HEAD"])
@ensure_csrf_cookie
def junction_recorded_page(request: HttpRequest):
    """The recorded junction view. Its data arrives from the match-set JSON API."""
    return render(request, "projects/junction_recorded.html", {"nav": "junction-recorded"})
