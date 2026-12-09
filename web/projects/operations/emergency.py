"""Junction Zero phase 05: emergency vehicle identification for one vehicle (pure functions, plus a frame reader).

The result combines two pieces of evidence into ``emergency``, ``not_emergency`` or ``unknown``:

* the detector's labels on the vehicle's camera tracks (share of observations labelled ``ambulance``);
* an optional light-bar check: brightness change in the upper part of the vehicle box at the configured rate
  (2 Hz) over at least 1 s.

``unknown`` is used when the vehicle is too small in the picture, seen too briefly, or seen only from behind,
and when the two pieces of evidence disagree.

A detector label does not prove that a vehicle is on an emergency call, and a vehicle with similar markings can
be misidentified. An emergency vehicle in a protected zone still becomes a blocked-access candidate; Athena only
suggests that it is likely permitted, and an operator decides.
"""

from __future__ import annotations

import hashlib
import math
import statistics
import subprocess
import tempfile
from pathlib import Path

RULE_VERSION = "junction-emergency-1"
EMERGENCY_LABELS = ("ambulance",)
MIN_SECONDS = 1.0
MIN_BOX_PX = 20.0
EMERGENCY_SHARE = 0.5
MIXED_SHARE = 0.2
LIGHT_BAR_HZ = 2.0
LIGHT_BAR_TOLERANCE_HZ = 0.6
LIGHT_BAR_MIN_SECONDS = 1.0
LIGHT_BAR_MIN_SAMPLES = 8
LIGHT_BAR_MIN_AMPLITUDE = 12.0
LIGHT_BAR_TOP_FRACTION = 0.3
BEHIND_DEGREES = 45.0

EMERGENCY, NOT_EMERGENCY, UNKNOWN = "emergency", "not_emergency", "unknown"

NOTE = (
    "Emergency vehicle (detected) means the detector labelled the vehicle an ambulance, optionally supported by a "
    "flashing light bar. It does not prove an emergency call. A stop in protected access is still a candidate; "
    "Athena suggests it is likely permitted and an operator decides."
)


def parameters() -> dict:
    return {
        "rule_version": RULE_VERSION,
        "emergency_labels": list(EMERGENCY_LABELS),
        "min_seconds": MIN_SECONDS,
        "min_box_px": MIN_BOX_PX,
        "emergency_share": EMERGENCY_SHARE,
        "mixed_share": MIXED_SHARE,
        "light_bar": {
            "rate_hz": LIGHT_BAR_HZ,
            "tolerance_hz": LIGHT_BAR_TOLERANCE_HZ,
            "min_seconds": LIGHT_BAR_MIN_SECONDS,
            "min_samples": LIGHT_BAR_MIN_SAMPLES,
            "min_amplitude": LIGHT_BAR_MIN_AMPLITUDE,
            "box_top_fraction": LIGHT_BAR_TOP_FRACTION,
            "measure": "98th percentile of blue excess (B - max(R, G)) in the top of the box",
        },
        "behind_degrees": BEHIND_DEGREES,
    }


def _r(value, digits=3):
    if value is None:
        return None
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


# --- light bar ----------------------------------------------------------------------------------------------------


def light_bar_check(series: list[tuple[float, float]], rate_hz: float = LIGHT_BAR_HZ) -> dict:
    """Is the upper box area flashing at ``rate_hz``? ``series``: [(t, value)] for consecutive frames.

    The longest run of samples without a gap over 0.3 s is used. The rate is half the number of crossings of the
    median per second."""
    rows = sorted(series)
    runs, current = [], []
    for row in rows:
        if current and row[0] - current[-1][0] > 0.3:
            runs.append(current)
            current = []
        current.append(row)
    if current:
        runs.append(current)
    best = max(runs, key=len) if runs else []
    span = best[-1][0] - best[0][0] if len(best) >= 2 else 0.0
    if len(best) < LIGHT_BAR_MIN_SAMPLES or span < LIGHT_BAR_MIN_SECONDS - 1e-9:
        return {"status": UNKNOWN, "reason": f"only {span:.1f} s of the vehicle's roof seen", "samples": len(best),
                "span_s": _r(span, 2)}
    values = [value for _, value in best]
    ordered = sorted(values)
    p10 = ordered[int(0.1 * (len(ordered) - 1))]
    p90 = ordered[int(0.9 * (len(ordered) - 1))]
    amplitude = p90 - p10
    median = statistics.median(values)
    crossings = sum(1 for a, b in zip(values, values[1:]) if (a - median) * (b - median) < 0)
    rate = crossings / 2.0 / span
    result = {"samples": len(best), "span_s": _r(span, 2), "amplitude": _r(amplitude, 1), "rate_hz": _r(rate, 2),
              "expected_hz": rate_hz}
    if amplitude < LIGHT_BAR_MIN_AMPLITUDE:
        return {**result, "status": "not_flashing", "reason": "no brightness change at the top of the vehicle"}
    if abs(rate - rate_hz) > LIGHT_BAR_TOLERANCE_HZ:
        return {**result, "status": "not_flashing", "reason": f"brightness changes at {rate:.1f} Hz, not {rate_hz:.0f} Hz"}
    return {**result, "status": "flashing", "reason": f"flashing at about {rate:.1f} Hz for {span:.1f} s"}


def light_bar_value(pixels: bytes, width: int, height: int, box: dict) -> float | None:
    """The 98th percentile of blue excess in the top part of a normalized box of one RGB24 frame."""
    x0 = max(0, int(box["x"] * width))
    x1 = min(width, int(math.ceil((box["x"] + box["width"]) * width)))
    y0 = max(0, int(box["y"] * height))
    y1 = min(height, int(math.ceil((box["y"] + box["height"] * LIGHT_BAR_TOP_FRACTION) * height)))
    if x1 - x0 < 2 or y1 - y0 < 1:
        return None
    values = []
    for y in range(y0, y1):
        row = y * width * 3
        for x in range(x0, x1):
            index = row + x * 3
            r, g, b = pixels[index], pixels[index + 1], pixels[index + 2]
            values.append(b - max(r, g))
    values.sort()
    return float(values[int(0.98 * (len(values) - 1))])


def read_light_bar_series(path: Path, width: int, height: int, wanted: dict) -> dict:
    """``wanted``: {frame_index: [(key, box, pts)]} -> {key: [(pts, value)]}. Decodes the file once with ffmpeg
    (local file protocol only) as raw RGB frames."""
    out: dict = {}
    if not wanted:
        return out
    last = max(wanted)
    frame_bytes = width * height * 3
    process = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-i", str(path), "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        index = 0
        while index <= last:
            pixels = process.stdout.read(frame_bytes)
            if len(pixels) < frame_bytes:
                break
            for key, box, pts in wanted.get(index, ()):
                value = light_bar_value(pixels, width, height, box)
                if value is not None:
                    out.setdefault(key, []).append((pts, value))
            index += 1
    finally:
        process.stdout.close()
        process.kill()
        process.wait()
    return out


def stored_recording_copy(recording, directory: Path):
    """Copy a stored recording to ``directory`` while checking its digest; returns the path or None."""
    from django.core.files.storage import default_storage

    target = directory / "recording.mp4"
    digest = hashlib.sha256()
    try:
        with default_storage.open(recording.storage_key, "rb") as stored, open(target, "wb") as handle:
            for chunk in iter(lambda: stored.read(1024 * 1024), b""):
                digest.update(chunk)
                handle.write(chunk)
    except (OSError, ValueError):
        return None
    if digest.hexdigest() != recording.sha256:
        return None
    return target


def light_bar_for_cameras(cameras: list[dict], recordings: dict, candidates: dict, data_home: Path) -> dict:
    """Run the light-bar check for candidate tracks. ``candidates``: {(execution_id, track_id): vehicle_id};
    ``recordings``: {execution_id: recording}. Returns {vehicle_id: [check per camera track]}."""
    results: dict = {}
    for camera in cameras:
        execution_id = str(camera["execution_id"])
        recording = recordings.get(execution_id)
        tracks = {track_id for (ex, track_id) in candidates if ex == execution_id}
        if recording is None or not tracks:
            continue
        width = int(getattr(recording, "width", 0) or 0)
        height = int(getattr(recording, "height", 0) or 0)
        if not width or not height:
            continue
        wanted: dict = {}
        for row in camera["observations"]:
            if row["track_id"] in tracks and row.get("box"):
                wanted.setdefault(int(row["frame_index"]), []).append((row["track_id"], row["box"], float(row["pts"])))
        directory = Path(data_home) / "inference-frames"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="lightbar-", dir=directory) as work:
            path = stored_recording_copy(recording, Path(work))
            if path is None:
                continue
            try:
                series = read_light_bar_series(path, width, height, wanted)
            except (OSError, FileNotFoundError):
                continue
        for track_id, values in series.items():
            check = light_bar_check(values)
            check["execution_id"] = execution_id
            check["track_id"] = track_id
            results.setdefault(candidates[(execution_id, track_id)], []).append(check)
    return results


# --- one vehicle ---------------------------------------------------------------------------------------------------


def seen_from_behind(rows: list[dict], camera_position) -> bool:
    """True when every observation with a direction has the vehicle driving away from the camera."""
    if camera_position is None:
        return False
    seen = False
    for row in rows:
        heading = row.get("heading")
        if heading is None:
            continue
        dx, dz = row["road"][0] - camera_position[0], row["road"][1] - camera_position[1]
        if math.hypot(dx, dz) < 1e-6:
            continue
        diff = abs((heading - math.atan2(dz, dx) + math.pi) % (2 * math.pi) - math.pi)
        if math.degrees(diff) > BEHIND_DEGREES:
            return False
        seen = True
    return seen


def classify(rows: list[dict], *, frame_height: int = 720, light_bar: list[dict] | None = None,
             from_behind: bool = False) -> dict:
    """``rows``: the vehicle's detector observations (``label``, ``score``, ``box``, ``common_t``)."""
    if not rows:
        return {"status": UNKNOWN, "code": "not_observed", "reason": "not observed"}
    times = [row["common_t"] for row in rows]
    duration = max(times) - min(times)
    counts: dict = {}
    for row in rows:
        counts[row["label"]] = counts.get(row["label"], 0) + 1
    emergency_count = sum(counts.get(label, 0) for label in EMERGENCY_LABELS)
    share = emergency_count / len(rows)
    heights = [row["box"]["height"] * frame_height for row in rows if row.get("box")]
    box_px = statistics.median(heights) if heights else 0.0
    flashing = [check for check in (light_bar or []) if check.get("status") == "flashing"]
    checked = [check for check in (light_bar or []) if check.get("status") in ("flashing", "not_flashing")]
    evidence = {
        "observations": len(rows),
        "labels": dict(sorted(counts.items())),
        "emergency_share": _r(share, 3),
        "duration_s": _r(duration, 2),
        "median_box_px": _r(box_px, 1),
        "light_bar": light_bar or [],
        "seen_from_behind": from_behind,
    }
    light = "flashing" if flashing else "not_flashing" if checked else "not_checked"
    evidence["light_bar_result"] = light

    def result(status, code, reason):
        return {"status": status, "code": code, "reason": reason, "evidence": evidence}

    if duration < MIN_SECONDS - 1e-9:
        return result(UNKNOWN, "too_short", f"seen for only {duration:.1f} s")
    if box_px < MIN_BOX_PX:
        return result(UNKNOWN, "too_small", f"too small in the picture ({box_px:.0f} px)")
    if from_behind and not flashing:
        return result(UNKNOWN, "from_behind", "seen only from behind")
    if share >= EMERGENCY_SHARE:
        reason = f"detector labelled {share:.0%} of observations ambulance"
        if light == "flashing":
            reason += "; light bar flashing"
        elif light == "not_flashing":
            reason += "; light bar not seen flashing"
        return result(EMERGENCY, "detector_label", reason)
    if share > MIXED_SHARE:
        if flashing:
            return result(EMERGENCY, "label_and_light_bar", f"ambulance in {share:.0%} of observations and the light bar flashes")
        return result(UNKNOWN, "labels_disagree", f"only {share:.0%} of observations labelled ambulance")
    if flashing:
        return result(UNKNOWN, "light_bar_only", "a light bar seems to flash, but the detector does not label an ambulance")
    return result(NOT_EMERGENCY, "detector_label", f"labelled {max(counts, key=counts.get)} ({share:.0%} ambulance)")


def classify_entities(entities, *, frame_heights: dict | None = None, light_bar: dict | None = None,
                      camera_positions: dict | None = None) -> dict:
    """{vehicle_id: classification} for phase 04 entities (tracks of one or more cameras)."""
    frame_heights = frame_heights or {}
    light_bar = light_bar or {}
    camera_positions = camera_positions or {}
    out = {}
    for entity in entities:
        rows = []
        behind_flags = []
        height = 720
        for camera, track in entity.tracks:
            rows.extend(track.rows)
            height = frame_heights.get(str(camera["execution_id"]), height)
            directed = []
            previous = None
            for row in track.rows:
                if previous is not None:
                    dx, dz = row["road"][0] - previous["road"][0], row["road"][1] - previous["road"][1]
                    if math.hypot(dx, dz) >= 0.5:
                        directed.append({"road": row["road"], "heading": math.atan2(dz, dx)})
                        previous = row
                else:
                    previous = row
            behind_flags.append(seen_from_behind(directed, camera_positions.get(str(camera["source_id"]))))
        from_behind = bool(behind_flags) and all(behind_flags)
        result = classify(rows, frame_height=height, light_bar=light_bar.get(entity.id), from_behind=from_behind)
        result["vehicle_id"] = entity.id
        result["label"] = entity.label
        result["sources"] = entity.sources
        out[entity.id] = result
    return out
