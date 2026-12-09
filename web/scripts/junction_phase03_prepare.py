#!/usr/bin/env python
"""Prepare the phase 03 two-camera evaluation set from simulated renders (no Django needed).

For each camera-east evaluation render this script:

* cuts the first ``--offset`` seconds, so the east recording starts later than the west one by a
  known amount (unequal recording starts; true clock offset = +offset seconds);
* for ``--stale-scenario`` also cuts the end, so that camera stops early (a stale camera);
* rewrites the labels to the new frame indices and times, and records what was cut;
* writes ``reference-points.<camera>.json``: ground landmarks projected into each camera with the
  exact simulated camera, plus seeded pixel noise that stands in for an operator clicking them.

Usage (from web/)::

    ../.venv-web/bin/python scripts/junction_phase03_prepare.py \
        --west ../examples/junction-zero/simulated-footage \
        --east ../../sample-media/simulated-east \
        --out ../examples/junction-zero/simulated-footage-two-camera
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import subprocess
from pathlib import Path

SCENARIOS = ("normal-traffic", "approaching-conflict", "blocked-access", "permitted-stop", "car-breakdown")

# Ground-plane landmarks (road metres, X east-west, Z north-south). Road edges, the access-road mouth,
# the protected-zone corners and points along the main road. An operator would pick these on a site plan.
LANDMARKS = [
    {"id": "mouth-west", "name": "Access road mouth, west kerb", "road": [-3.2, -3.2]},
    {"id": "mouth-east", "name": "Access road mouth, east kerb", "road": [3.2, -3.2]},
    {"id": "zone-nw", "name": "Protected zone, north-west corner", "road": [-3.2, -5.5]},
    {"id": "zone-ne", "name": "Protected zone, north-east corner", "road": [3.2, -5.5]},
    {"id": "zone-sw", "name": "Protected zone, south-west corner", "road": [-3.2, -18.5]},
    {"id": "zone-se", "name": "Protected zone, south-east corner", "road": [3.2, -18.5]},
    {"id": "main-n-w20", "name": "Main road north kerb, 20 m west", "road": [-20.0, 3.2]},
    {"id": "main-n-w10", "name": "Main road north kerb, 10 m west", "road": [-10.0, 3.2]},
    {"id": "main-n-0", "name": "Main road north kerb, centre", "road": [0.0, 3.2]},
    {"id": "main-n-e10", "name": "Main road north kerb, 10 m east", "road": [10.0, 3.2]},
    {"id": "main-n-e20", "name": "Main road north kerb, 20 m east", "road": [20.0, 3.2]},
    {"id": "main-s-w20", "name": "Main road south kerb, 20 m west", "road": [-20.0, -3.2]},
    {"id": "main-s-w10", "name": "Main road south kerb, 10 m west", "road": [-10.0, -3.2]},
    {"id": "main-s-e10", "name": "Main road south kerb, 10 m east", "road": [10.0, -3.2]},
    {"id": "main-s-e20", "name": "Main road south kerb, 20 m east", "road": [20.0, -3.2]},
    {"id": "access-w-12", "name": "Access road west kerb, 12 m south", "road": [-3.2, -12.0]},
    {"id": "access-e-12", "name": "Access road east kerb, 12 m south", "road": [3.2, -12.0]},
    {"id": "access-w-26", "name": "Access road west kerb, 26 m south", "road": [-3.2, -26.0]},
    {"id": "access-e-26", "name": "Access road east kerb, 26 m south", "road": [3.2, -26.0]},
]
# Landmarks kept out of the fit and used only to check it (independent reference points).
CHECK_IDS = {"zone-ne", "main-n-w10", "main-s-e10", "access-w-26"}
CLICK_NOISE_PX = 1.0


def project(camera: dict, width: int, height: int, x: float, z: float):
    """World ground point (x, 0, z) to normalized image coordinates with the exact simulated camera."""
    view, proj = camera["view_matrix"], camera["projection_matrix"]  # three.js column-major 4x4

    def mul(m, v):
        return [sum(m[c * 4 + r] * v[c] for c in range(4)) for r in range(4)]

    clip = mul(proj, mul(view, [x, 0.0, z, 1.0]))
    if clip[3] <= 1e-6:
        return None
    nx, ny = clip[0] / clip[3], clip[1] / clip[3]
    return (nx + 1) / 2, (1 - ny) / 2


def reference_points(labels: dict, seed: str) -> dict:
    width, height = labels["width"], labels["height"]
    rng = random.Random(hashlib.sha256(seed.encode()).hexdigest())
    points = []
    for item in LANDMARKS:
        uv = project(labels["camera"], width, height, *item["road"])
        # Keep points comfortably inside the frame, as an operator would only click visible marks.
        if uv is None or not (0.02 <= uv[0] <= 0.98 and 0.02 <= uv[1] <= 0.98):
            continue
        u = uv[0] + rng.gauss(0, CLICK_NOISE_PX) / width
        v = uv[1] + rng.gauss(0, CLICK_NOISE_PX) / height
        points.append(
            {
                "landmark_id": item["id"],
                "image": [round(u, 6), round(v, 6)],
                "use": "check" if item["id"] in CHECK_IDS else "fit",
                "exact_image": [round(uv[0], 6), round(uv[1], 6)],
            }
        )
    return {
        "camera": labels["camera"]["pose"]["camera_id"],
        "origin": "simulated: exact projection plus seeded click noise",
        "click_noise_px": CLICK_NOISE_PX,
        "points": points,
    }


def cut(mp4_in: Path, mp4_out: Path, start_frame: int, end_frame: int | None) -> None:
    trim = f"trim=start_frame={start_frame}" + (f":end_frame={end_frame}" if end_frame else "")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(mp4_in), "-vf", f"{trim},setpts=PTS-STARTPTS",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "20", "-an",
         "-metadata", "creation_time=2026-12-08T09:00:00Z", str(mp4_out)],
        check=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--west", required=True, type=Path)
    parser.add_argument("--east", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--offset", type=float, default=2.0, help="Seconds cut from the start of each east render.")
    parser.add_argument("--stale-scenario", default="car-breakdown")
    parser.add_argument("--stale-cut", type=float, default=15.0, help="Seconds cut from the end of the stale camera.")
    parser.add_argument("--scenarios", default=",".join(SCENARIOS), help="Comma-separated scenarios (phase 05 adds its own).")
    parser.add_argument("--copy-west", action="store_true", help="Copy the camera-west videos too (one folder for detection).")
    args = parser.parse_args()
    scenarios = [item for item in args.scenarios.split(",") if item]
    args.out.mkdir(parents=True, exist_ok=True)
    manifest = {"true_offsets_seconds": {}, "renders": [], "notes": []}
    for scenario in scenarios:
        west_labels = json.loads((args.west / f"{scenario}.camera-west.v0.labels.json").read_text())
        east_labels = json.loads((args.east / f"{scenario}.camera-east.v0.labels.json").read_text())
        fps = east_labels["fps"]
        start = int(round(args.offset * fps))
        end = None
        if scenario == args.stale_scenario:
            end = east_labels["frame_count"] - int(round(args.stale_cut * fps))
        east_mp4 = args.out / f"{scenario}.camera-east.v0.mp4"
        cut(args.east / f"{scenario}.camera-east.v0.mp4", east_mp4, start, end)
        frames = [f for f in east_labels["frames"] if f["index"] >= start and (end is None or f["index"] < end)]
        for f in frames:
            f["source_index"] = f["index"]
            f["index"] -= start
            f["time_seconds"] = round(f["time_seconds"] - args.offset, 6)
        east_labels.update(
            {
                "frames": frames,
                "frame_count": len(frames),
                "duration_seconds": round(len(frames) / fps, 6),
                "mp4_file": east_mp4.name,
                "mp4_sha256": hashlib.sha256(east_mp4.read_bytes()).hexdigest(),
                "mp4_bytes": east_mp4.stat().st_size,
                "cut": {
                    "start_seconds": args.offset,
                    "end_seconds": None if end is None else round(end / fps, 6),
                    "reason": "unequal recording start" + ("; camera stops early (stale camera)" if end else ""),
                },
                # Events keep render time; this is the source-time shift to apply to them.
                "events_time_shift_seconds": -args.offset,
            }
        )
        (args.out / f"{scenario}.camera-east.v0.labels.json").write_text(json.dumps(east_labels, indent=1))
        shutil.copy2(args.west / f"{scenario}.camera-west.v0.labels.json", args.out / f"{scenario}.camera-west.v0.labels.json")
        manifest["true_offsets_seconds"][scenario] = {"camera-west": 0.0, "camera-east": args.offset}
        # The camera-west videos stay in the phase 01 folder; only their labels are copied here.
        if args.copy_west:
            shutil.copy2(args.west / f"{scenario}.camera-west.v0.mp4", args.out / f"{scenario}.camera-west.v0.mp4")
            manifest["renders"] += [f"{scenario}.camera-west.v0.mp4", east_mp4.name]
        else:
            manifest["renders"] += [f"../simulated-footage/{scenario}.camera-west.v0.mp4", east_mp4.name]
        if scenario == scenarios[0]:
            for labels, camera in ((west_labels, "camera-west"), (east_labels, "camera-east")):
                refs = reference_points(labels, f"{camera}|reference-points")
                (args.out / f"reference-points.{camera}.json").write_text(json.dumps(refs, indent=1))
                manifest["notes"].append(f"{camera}: {len(refs['points'])} reference points in view")
    manifest["landmarks"] = LANDMARKS
    manifest["common_time"] = "camera-west source time (offset 0). East source time + offset = common time."
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(json.dumps({k: manifest[k] for k in ("true_offsets_seconds", "notes")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
