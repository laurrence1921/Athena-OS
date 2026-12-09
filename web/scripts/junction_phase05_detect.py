#!/usr/bin/env python
"""Junction Zero phases 05-07: run the detection pipeline on one camera's evaluation renders.

Like junction_phase03_east_detection.py, this reuses the phase 01 script's API steps on the existing phase 01
site, with a named source per camera and the approved model chosen by ``--model-key`` (by default the phase 05
model with the ``ambulance`` label). Only variant-0 renders of ``--scenarios`` are used.

Usage (from web/)::

    DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_phase05_detect.py \\
        --data-home ../../.athena-data-junction-phase01 --camera camera-west \\
        --footage ../../sample-media/phase05-two-camera \\
        --phase01-report ../../artifacts/junction-zero-phase01/report.json \\
        --report ../../artifacts/junction-zero-phase05/detection-west.json
"""

from __future__ import annotations

import argparse
import json
import runpy
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent
SCENARIOS = ("signal-queue", "growing-queue", "ambulance-blocked", "junction-zero-full", "junction-zero-full-failed")
NAMES = {"camera-west": "Camera west", "camera-east": "Camera east"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-home", required=True)
    parser.add_argument("--camera", required=True, choices=sorted(NAMES))
    parser.add_argument("--footage", required=True)
    parser.add_argument("--phase01-report", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--scenarios", default=",".join(SCENARIOS))
    parser.add_argument("--model-key", default="ambulance_model_version_id")
    args = parser.parse_args()
    scenarios = [item for item in args.scenarios.split(",") if item]
    phase01 = json.loads(args.phase01_report.read_text())
    site_id = phase01["operation"]["site_id"]
    args.report.parent.mkdir(parents=True, exist_ok=True)

    script = str(WEB / "scripts" / "junction_phase01_run.py")
    sys.argv = [script, "--data-home", args.data_home, "--footage", args.footage, "--report", str(args.report), "--evaluate"]
    mod = runpy.run_path(script, run_name="phase01")
    g = mod["stage_evaluate"].__globals__
    original_post = g["post_json"]
    camera_name = f"{NAMES[args.camera]} (simulated, phase 05 model)"

    def post_json(client, url, body, status, what):
        if url == "/api/operation-sites":
            return {"site": {"id": site_id}}
        if url == "/api/operation-sources":
            body = {**body, "name": camera_name}
        if url == "/api/operations":
            body = {**body, "name": f"Hospital access watch ({NAMES[args.camera].split()[1]}, phase 05 model)"}
        return original_post(client, url, body, status, what)

    g["post_json"] = post_json
    items = [i for i in g["footage_items"]() if i["variant"] == 0 and i["camera"] == args.camera and i["scenario"] in scenarios]
    missing = sorted(set(scenarios) - {i["scenario"] for i in items})
    if missing:
        raise SystemExit(f"No {args.camera} render for: {', '.join(missing)}.")
    for item in items:
        item["labels_data"] = g["read_labels"](item)
    state = g["load_state"]()
    model_version_id = state.get(args.model_key)
    if not model_version_id:
        raise SystemExit(f"No {args.model_key} in the run state.")
    report = {"site_id": site_id, "camera": args.camera, "model_version_id": model_version_id, "model_key": args.model_key}
    client, user = g["operator_client"]()
    setup = g["setup_operation"](client, user, model_version_id, items, report)
    g["log"](f"{camera_name}: operation set up on the phase 01 site; running {len(items)} executions...")
    report["executions"] = g["run_executions"](client, setup, items, report)
    args.report.write_text(json.dumps(report, indent=2, default=str))
    g["log"](f"Detection report written to {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
