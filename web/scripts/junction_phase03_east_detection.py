#!/usr/bin/env python
"""Run the phase 01 detection pipeline on the camera-east renders, on the SAME site as the camera-west runs.

Phase 03 reuses the camera-west executions that phase 01 already stored, so only the east camera
needs new detector runs. This driver reuses the phase 01 script's API steps unchanged, with two
differences: the site is the existing phase 01 site (not a new one), and the source is "Camera east".
By default the approved phase 01 model is bound (trained on camera-west footage only);
``--model-key two_camera_model_version_id`` binds the two-camera model from junction_two_camera_train.py.

Usage (from web/)::

    DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_phase03_east_detection.py \
        --data-home ../../.athena-data-junction-phase01 \
        --footage ../examples/junction-zero/simulated-footage-two-camera \
        --phase01-report ../../artifacts/junction-zero-phase01/report.json \
        --report ../../artifacts/junction-zero-phase03/east-detection.json
"""

from __future__ import annotations

import argparse
import json
import runpy
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-home", required=True)
    parser.add_argument("--footage", required=True)
    parser.add_argument("--phase01-report", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument(
        "--model-key",
        default="model_version_id",
        choices=("model_version_id", "two_camera_model_version_id"),
        help="Which approved model in the run state to bind: phase 01 (west only) or the two-camera one.",
    )
    args = parser.parse_args()
    two_camera = args.model_key == "two_camera_model_version_id"
    phase01 = json.loads(args.phase01_report.read_text())
    site_id = phase01["operation"]["site_id"]
    args.report.parent.mkdir(parents=True, exist_ok=True)

    script = str(WEB / "scripts" / "junction_phase01_run.py")
    sys.argv = [script, "--data-home", args.data_home, "--footage", args.footage, "--report", str(args.report), "--evaluate"]
    mod = runpy.run_path(script, run_name="phase01")
    g = mod["stage_evaluate"].__globals__
    original_post = g["post_json"]

    def post_json(client, url, body, status, what):
        if url == "/api/operation-sites":
            return {"site": {"id": site_id}}
        if url == "/api/operation-sources":
            body = {**body, "name": "Camera east (simulated, two-camera model)" if two_camera else "Camera east (simulated)"}
        if url == "/api/operations":
            body = {**body, "name": "Hospital access watch (east, two-camera model)" if two_camera else "Hospital access watch (east)"}
        return original_post(client, url, body, status, what)

    g["post_json"] = post_json
    items = [i for i in g["footage_items"]() if i["variant"] == 0 and i["camera"] == "camera-east"]
    for item in items:
        item["labels_data"] = g["read_labels"](item)
    state = g["load_state"]()
    model_version_id = state.get(args.model_key)
    if not model_version_id:
        raise SystemExit(f"No {args.model_key} in the run state.")
    report = {"site_id": site_id, "model_version_id": model_version_id, "model_key": args.model_key}
    client, user = g["operator_client"]()
    setup = g["setup_operation"](client, user, model_version_id, items, report)
    g["log"]("East operation set up on the phase 01 site; running executions...")
    report["executions"] = g["run_executions"](client, setup, items, report)
    args.report.write_text(json.dumps(report, indent=2, default=str))
    g["log"](f"East detection report written to {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
