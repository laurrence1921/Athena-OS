#!/usr/bin/env python
"""Compare camera-east detector quality before and after two-camera training.

Scores the stored camera-east executions of two east-detection reports (the phase 01 west-only
model and the two-camera model) against the exact render labels, with the phase 01 scoring rule
(IoU 0.5, trainable vehicles only, the access rule's minimum score).

Usage (from web/)::

    DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_two_camera_compare.py \
        --data-home ../../.athena-data-junction-phase01 \
        --footage ../examples/junction-zero/simulated-footage-two-camera \
        --before ../../artifacts/junction-zero-phase03/east-detection.json \
        --after ../../artifacts/junction-zero-two-camera/east-detection.json \
        --report ../../artifacts/junction-zero-two-camera/east-detector.json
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
    parser.add_argument("--footage", required=True, type=Path)
    parser.add_argument("--before", required=True, type=Path)
    parser.add_argument("--after", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()

    script = str(WEB / "scripts" / "junction_phase01_run.py")
    sys.argv = [script, "--data-home", args.data_home, "--footage", str(args.footage), "--report", str(args.report), "--evaluate"]
    g = runpy.run_path(script, run_name="phase01")["detector_metrics"].__globals__
    OperationExecution, access_rules = g["OperationExecution"], g["access_rules"]
    min_score = access_rules.validate_configuration(dict(access_rules.DEFAULT_CONFIGURATION))["min_score"]
    items = {i["scenario"]: i for i in g["footage_items"]() if i["camera"] == "camera-east" and i["variant"] == 0}

    report = {"score_threshold": min_score, "per_scenario": {}, "overall": {}}
    for name, path in (("before", args.before), ("after", args.after)):
        east = json.loads(path.read_text())
        totals = {"true_positives": 0, "false_positives": 0, "false_negatives": 0}
        for scenario, execution_id in sorted(east["executions"].items()):
            labels = g["read_labels"](items[scenario])
            result = OperationExecution.objects.get(id=execution_id).result
            metrics = g["detector_metrics"](labels, result.get("detector") or {}, min_score)
            report["per_scenario"].setdefault(scenario, {})[name] = metrics
            for key in totals:
                totals[key] += metrics[key]
        tp, fp, fn = totals["true_positives"], totals["false_positives"], totals["false_negatives"]
        report["overall"][name] = totals | {
            "model_version_id": east["model_version_id"],
            "recall": round(tp / (tp + fn), 4) if tp + fn else None,
            "precision": round(tp / (tp + fp), 4) if tp + fp else None,
        }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2))
    for scenario, row in report["per_scenario"].items():
        b, a = row["before"], row["after"]
        print(f"{scenario}: recall {b['recall']} -> {a['recall']}, precision {b['precision']} -> {a['precision']}")
    b, a = report["overall"]["before"], report["overall"]["after"]
    print(f"overall: recall {b['recall']} -> {a['recall']}, precision {b['precision']} -> {a['precision']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
