#!/usr/bin/env python
"""Train the two-camera vehicle detector: phase 01 project, camera-west frames plus camera-east frames.

Phase 01 trained on camera-west renders only. This driver adds camera-east training renders
(``normal-traffic`` and ``approaching-conflict``, variants 1-3) to the SAME phase 01 project, freezes
a new dataset version (all west images already there plus the new east ones), trains a new model
version with the same backend and settings, then stages and approves it. Variant 0 stays held out.

It reuses the phase 01 script's steps through runpy, like junction_phase03_east_detection.py.
The new model version id goes into the run state as ``two_camera_model_version_id``; the phase 01
``model_version_id`` is left alone, so the west-only results stay reproducible.

Usage (from web/)::

    DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_two_camera_train.py \
        --data-home ../../.athena-data-junction-phase01 \
        --east-training ../../sample-media/simulated-east-training \
        --report ../../artifacts/junction-zero-two-camera/training.json
"""

from __future__ import annotations

import argparse
import json
import runpy
import sys
import time
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent


EDGE = 1e-6


def inside_box(box):
    """Pull a box flush with the right or bottom edge in by 1e-6.

    The API accepts x + width == 1 (exact decimals), but the database bounds check (y <= 1 - height)
    runs in floating point on SQLite and can refuse it by rounding, which the API reports as a 500."""
    x, y, w, h = box
    if x + w >= 1 - EDGE:
        w = round(1 - x - EDGE, 6)
    if y + h >= 1 - EDGE:
        h = round(1 - y - EDGE, 6)
    return x, y, w, h


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-home", required=True)
    parser.add_argument("--east-training", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--max-east-images", type=int, default=600)
    parser.add_argument(
        "--east-stride", type=int, default=2, help="Every Nth east frame: fewer east frames hold a trainable vehicle."
    )
    args = parser.parse_args()
    args.report.parent.mkdir(parents=True, exist_ok=True)

    script = str(WEB / "scripts" / "junction_phase01_run.py")
    sys.argv = [script, "--data-home", args.data_home, "--footage", str(args.east_training), "--report", str(args.report), "--train"]
    mod = runpy.run_path(script, run_name="phase01")
    g = mod["stage_train"].__globals__
    log, post_json, expect, Failure = g["log"], g["post_json"], g["expect"], g["Failure"]
    phase01_args = g["ARGS"]
    ModelVersion, TrainingRun = g["ModelVersion"], g["TrainingRun"]
    SimpleUploadedFile = g["SimpleUploadedFile"]

    started = time.monotonic()
    state = g["load_state"]()
    project_id = state.get("project_id")
    if not project_id:
        raise Failure("No phase 01 project in the run state; run phase 01 --train first.")
    if state.get("two_camera_model_version_id"):
        raise Failure("A two-camera model version is already recorded in the run state.")
    phase01_model = ModelVersion.objects.get(id=state["model_version_id"])

    items = [
        i
        for i in g["footage_items"]()
        if i["camera"] == "camera-east" and i["scenario"] in g["TRAINING_SCENARIOS"] and i["variant"] in g["TRAINING_VARIANTS"]
    ]
    if any(i["variant"] == 0 for i in items):
        raise Failure("An evaluation render (variant 0) was selected for training.")
    if len(items) != len(g["TRAINING_SCENARIOS"]) * len(g["TRAINING_VARIANTS"]):
        raise Failure(f"Expected 6 camera-east training renders, found {len(items)}.")

    # Same frame selection rules as phase 01.
    selected, skipped, per_source = [], {"no_trainable_vehicle": 0, "ambiguous_vehicle": 0}, {}
    for item in items:
        labels = g["read_labels"](item)
        width, height = labels["width"], labels["height"]
        chosen = 0
        for frame in labels["frames"][:: args.east_stride]:
            vehicles = frame["vehicles"]
            boxes = [(v["kind"], inside_box(g["clipped_box"](v["bbox"]))) for v in vehicles if g["trainable"](v, width, height)]
            if not boxes:
                skipped["no_trainable_vehicle"] += 1
                continue
            if any(g["ambiguous"](v, width, height) for v in vehicles):
                skipped["ambiguous_vehicle"] += 1
                continue
            selected.append((item, frame["index"], boxes))
            chosen += 1
        per_source[item["mp4"].name] = chosen
    if len(selected) > args.max_east_images:
        step = len(selected) / args.max_east_images
        selected = [selected[int(i * step)] for i in range(args.max_east_images)]
    log(f"Camera-east training frames selected: {len(selected)} from {len(items)} renders (skipped {skipped}).")

    client, user = g["operator_client"]()
    scratch = phase01_args.data_home / "two-camera-frames"
    box_count = {label: 0 for label in g["LABELS"]}
    by_item: dict[str, list] = {}
    for entry in selected:
        by_item.setdefault(str(entry[0]["mp4"]), []).append(entry)
    for mp4_path, entries in by_item.items():
        item = entries[0][0]
        frames = g["extract_frames"](Path(mp4_path), [e[1] for e in entries], scratch / Path(mp4_path).stem)
        for start in range(0, len(entries), 20):
            batch = entries[start : start + 20]
            handles = [
                SimpleUploadedFile(
                    f"{item['scenario']}.east.v{item['variant']}.f{index:05d}.jpg", frames[index].read_bytes(), "image/jpeg"
                )
                for _, index, _ in batch
            ]
            body = expect(client.post(f"/api/projects/{project_id}/assets", {"images": handles}), 201, "upload images")
            if len(body["assets"]) != len(batch):
                raise Failure("The upload returned a different number of assets.")
            for asset, (_, _, boxes) in zip(body["assets"], batch):
                for kind, (x, y, w, h) in boxes:
                    post_json(
                        client,
                        f"/api/projects/{project_id}/assets/{asset['id']}/annotations",
                        {"label": kind, "x": x, "y": y, "width": w, "height": h},
                        201,
                        "add box",
                    )
                    box_count[kind] += 1
        log(f"  uploaded {len(entries)} frames from {Path(mp4_path).name}")
    dataset = post_json(client, f"/api/projects/{project_id}/datasets", {}, 201, "freeze dataset version")["dataset"]
    dataset_seconds = time.monotonic() - started
    log(f"Dataset version {dataset['version']} frozen: {dataset['counts']}.")

    g["manage"]("train_worker", "--once")
    config = {"pretrained": "coco", "epochs": phase01_args.epochs, "batch_size": phase01_args.batch_size, "seed": 0}
    run = post_json(
        client,
        f"/api/projects/{project_id}/training/runs",
        {"dataset_id": dataset["id"], "backend": "torchvision-fasterrcnn", "config": config, "acknowledge_pretrained_terms": True},
        202,
        "start training run",
    )["run"]
    log(f"Training run {run['id']} queued ({config}); running the train worker...")
    train_started = time.monotonic()
    _, worker_output = g["manage"]("train_worker", "--once", timeout=4 * 3600)
    train_seconds = time.monotonic() - train_started
    run_row = TrainingRun.objects.get(id=run["id"])
    if run_row.status != TrainingRun.SUCCEEDED:
        raise Failure(f"Training run ended {run_row.status}: {run_row.error}\n{worker_output[-2000:]}")
    model_row = ModelVersion.objects.get(training_run=run_row)
    log(f"Training finished in {train_seconds:.0f} s: model v{model_row.version} ({model_row.stage}).")

    post_json(
        client,
        f"/api/projects/{project_id}/models/{model_row.id}/stage",
        {"note": "Two-camera candidate (camera-west and camera-east training renders); held-out report read."},
        200,
        "stage model",
    )
    approve = {"note": "Approved for the Junction Zero two-camera evaluation on simulated footage only."}
    response = client.post(f"/api/projects/{project_id}/models/{model_row.id}/approve", json.dumps(approve), content_type="application/json")
    weak_ack = False
    if response.status_code == 409 and response.json().get("needs_acknowledgement"):
        weak_ack = response.json().get("weak_results")
        approve["acknowledge_weak_results"] = True
        response = client.post(
            f"/api/projects/{project_id}/models/{model_row.id}/approve", json.dumps(approve), content_type="application/json"
        )
    expect(response, 200, "approve model")
    model_row.refresh_from_db()
    run_row.refresh_from_db()
    evaluation = model_row.evaluation or {}

    report = {
        "project_id": project_id,
        "previous_model": {"id": str(phase01_model.id), "version": phase01_model.version},
        "east_renders": sorted(i["mp4"].name for i in items),
        "east_selection": {
            "stride": args.east_stride,
            "frames_left_out": skipped,
            "frames_per_render": per_source,
            "max_east_images": args.max_east_images,
            "images_uploaded": len(selected),
            "boxes_per_label": box_count,
        },
        "dataset": {
            "id": dataset["id"],
            "version": dataset["version"],
            "manifest_sha256": dataset.get("manifest_sha256"),
            "image_count": dataset["counts"]["images"],
            "box_count": dataset["counts"]["boxes"],
            "split_images": g["split_counts"](dataset["id"]),
        },
        "run": {
            "id": str(run_row.id),
            "backend": run_row.backend,
            "config": run_row.config,
            "status": run_row.status,
            "metrics": run_row.metrics,
            "worker_seconds": round(train_seconds, 1),
        },
        "model": {
            "id": str(model_row.id),
            "version": model_row.version,
            "stage": model_row.stage,
            "artifact_sha256": model_row.artifact_sha256,
            "label_names": model_row.label_names,
            "weak_results_acknowledged": weak_ack,
        },
        "athena_evaluation": {k: evaluation.get(k) for k in ("available", "overall", "per_label", "data") if k in evaluation},
        "runtime_seconds": {
            "dataset_build": round(dataset_seconds, 1),
            "training_worker": round(train_seconds, 1),
            "total": round(time.monotonic() - started, 1),
        },
    }
    args.report.write_text(json.dumps(report, indent=2, default=str))
    state = g["load_state"]()
    state["two_camera_model_version_id"] = str(model_row.id)
    g["save_state"](state)
    log(f"Two-camera training report written to {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
