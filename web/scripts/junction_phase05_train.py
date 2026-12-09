#!/usr/bin/env python
"""Junction Zero phase 05: train the vehicle detector with an ``ambulance`` label.

Adds the label ``ambulance`` to the phase 01 project, uploads frames of the ambulance training renders
(``ambulance-traffic`` and ``ambulance-blocked``, variants 1-3, both cameras), freezes a new dataset version
(every image already in the project plus the new ones), trains a new model version with the same backend and
settings, then stages and approves it. Variant 0 stays held out for evaluation.

It reuses the phase 01 script's steps through runpy, like junction_two_camera_train.py. The new model version id
goes into the run state as ``ambulance_model_version_id``; earlier model ids are left alone.

Usage (from web/)::

    DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_phase05_train.py \\
        --data-home ../../.athena-data-junction-phase01 \\
        --training ../../sample-media/phase05-ambulance-training-west \\
        --training ../../sample-media/phase05-ambulance-training-east \\
        --report ../../artifacts/junction-zero-phase05/training.json
"""

from __future__ import annotations

import argparse
import json
import runpy
import sys
import time
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent
SCENARIOS = ("ambulance-traffic", "ambulance-blocked")
VARIANTS = (1, 2, 3)
EDGE = 1e-6


def inside_box(box):
    x, y, w, h = box
    if x + w >= 1 - EDGE:
        w = round(1 - x - EDGE, 6)
    if y + h >= 1 - EDGE:
        h = round(1 - y - EDGE, 6)
    return x, y, w, h


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-home", required=True)
    parser.add_argument("--training", required=True, type=Path, action="append")
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--max-images", type=int, default=700)
    parser.add_argument("--stride", type=int, default=2)
    args = parser.parse_args()
    args.report.parent.mkdir(parents=True, exist_ok=True)

    script = str(WEB / "scripts" / "junction_phase01_run.py")
    sys.argv = [script, "--data-home", args.data_home, "--footage", str(args.training[0]), "--report", str(args.report), "--train"]
    mod = runpy.run_path(script, run_name="phase01")
    g = mod["stage_train"].__globals__
    log, post_json, expect, Failure = g["log"], g["post_json"], g["expect"], g["Failure"]
    phase01_args = g["ARGS"]
    ModelVersion, TrainingRun, Project = g["ModelVersion"], g["TrainingRun"], g.get("Project")
    SimpleUploadedFile = g["SimpleUploadedFile"]
    # The phase 01 frame rules (visible fraction, box size, ambiguity), with the new label trainable.
    g["LABELS"] = ("car", "van", "ambulance")

    started = time.monotonic()
    state = g["load_state"]()
    project_id = state.get("project_id")
    if not project_id:
        raise Failure("No phase 01 project in the run state; run phase 01 --train first.")
    if state.get("ambulance_model_version_id"):
        raise Failure("An ambulance model version is already recorded in the run state.")
    previous_id = state.get("two_camera_model_version_id") or state["model_version_id"]
    previous = ModelVersion.objects.get(id=previous_id)

    items = []
    for folder in args.training:
        g["ARGS"].footage = folder
        items.extend(i for i in g["footage_items"]() if i["scenario"] in SCENARIOS and i["variant"] in VARIANTS)
    if any(i["variant"] == 0 for i in items):
        raise Failure("An evaluation render (variant 0) was selected for training.")
    if len(items) != len(SCENARIOS) * len(VARIANTS) * 2:
        raise Failure(f"Expected {len(SCENARIOS) * len(VARIANTS) * 2} training renders (both cameras), found {len(items)}.")

    client, user = g["operator_client"]()
    from projects.models import Project

    # The project API has no single-project GET; the label list is read from the record and changed through the API.
    names = [item["name"] if isinstance(item, dict) else item for item in Project.objects.get(id=project_id).labels]
    if "ambulance" not in names:
        response = client.patch(f"/api/projects/{project_id}", json.dumps({"labels": names + ["ambulance"], "based_on": names}),
                                content_type="application/json")
        expect(response, 200, "add the ambulance label")
        log("Added the label 'ambulance' to the project.")

    selected, skipped, per_source = [], {"no_trainable_vehicle": 0, "ambiguous_vehicle": 0}, {}
    ambulance_frames = 0
    for item in items:
        labels_json = g["read_labels"](item)
        width, height = labels_json["width"], labels_json["height"]
        chosen = 0
        for frame in labels_json["frames"][:: args.stride]:
            vehicles = frame["vehicles"]
            boxes = [(v["kind"], inside_box(g["clipped_box"](v["bbox"]))) for v in vehicles if g["trainable"](v, width, height)]
            if not boxes:
                skipped["no_trainable_vehicle"] += 1
                continue
            if any(g["ambiguous"](v, width, height) for v in vehicles):
                skipped["ambiguous_vehicle"] += 1
                continue
            selected.append((item, frame["index"], boxes))
            ambulance_frames += any(kind == "ambulance" for kind, _ in boxes)
            chosen += 1
        per_source[item["mp4"].name] = chosen
    # Frames already in the project (an earlier run) are not uploaded again.
    from projects.models import Asset

    existing = set(Asset.objects.filter(project_id=project_id).values_list("filename", flat=True))

    def upload_name(entry):
        item, index = entry[0], entry[1]
        return f"{item['scenario']}.{item['camera']}.v{item['variant']}.f{index:05d}.jpg"

    already = sum(1 for entry in selected if upload_name(entry) in existing)
    selected = [entry for entry in selected if upload_name(entry) not in existing]

    def spread(entries, count):
        if count >= len(entries):
            return list(entries)
        step = len(entries) / count
        return [entries[int(i * step)] for i in range(count)]

    if len(selected) > args.max_images:
        # Half the frames with an ambulance and half without, each spread evenly over every render (both
        # cameras), so the detector also sees many cars and vans that are not ambulances.
        with_ambulance = [entry for entry in selected if any(kind == "ambulance" for kind, _ in entry[2])]
        rest = [entry for entry in selected if not any(kind == "ambulance" for kind, _ in entry[2])]
        take_amb = min(len(with_ambulance), max(args.max_images // 2, args.max_images - len(rest)))
        selected = spread(with_ambulance, take_amb) + spread(rest, args.max_images - take_amb)
    log(f"Skipped {already} frames already in the project.")
    log(f"Training frames selected: {len(selected)} from {len(items)} renders ({ambulance_frames} with an ambulance before the cap; skipped {skipped}).")

    scratch = phase01_args.data_home / "phase05-frames"
    box_count = {label: 0 for label in g["LABELS"]}
    by_item: dict[str, list] = {}
    for entry in selected:
        by_item.setdefault(str(entry[0]["mp4"]), []).append(entry)
    for mp4_path, entries in by_item.items():
        item = entries[0][0]
        # ffmpeg refuses a very long select expression, so frames are extracted 40 at a time.
        wanted = sorted({e[1] for e in entries})
        frames = {}
        for chunk_start in range(0, len(wanted), 40):
            chunk = wanted[chunk_start: chunk_start + 40]
            dest = scratch / Path(mp4_path).stem / f"chunk-{chunk_start // 40:03d}"
            for stale in dest.glob("f-*.jpg"):
                stale.unlink()
            frames.update(g["extract_frames"](Path(mp4_path), chunk, dest))
        for start in range(0, len(entries), 20):
            batch = entries[start: start + 20]
            handles = [
                SimpleUploadedFile(f"{item['scenario']}.{item['camera']}.v{item['variant']}.f{index:05d}.jpg",
                                   frames[index].read_bytes(), "image/jpeg")
                for _, index, _ in batch
            ]
            body = expect(client.post(f"/api/projects/{project_id}/assets", {"images": handles}), 201, "upload images")
            if len(body["assets"]) != len(batch):
                raise Failure("The upload returned a different number of assets.")
            for asset, (_, _, boxes) in zip(body["assets"], batch):
                for kind, (x, y, w, h) in boxes:
                    post_json(client, f"/api/projects/{project_id}/assets/{asset['id']}/annotations",
                              {"label": kind, "x": x, "y": y, "width": w, "height": h}, 201, "add box")
                    box_count[kind] += 1
        log(f"  uploaded {len(entries)} frames from {Path(mp4_path).name}")
    dataset = post_json(client, f"/api/projects/{project_id}/datasets", {}, 201, "freeze dataset version")["dataset"]
    dataset_seconds = time.monotonic() - started
    log(f"Dataset version {dataset['version']} frozen: {dataset['counts']}.")

    g["manage"]("train_worker", "--once")
    config = {"pretrained": "coco", "epochs": phase01_args.epochs, "batch_size": phase01_args.batch_size, "seed": 0}
    run = post_json(client, f"/api/projects/{project_id}/training/runs",
                    {"dataset_id": dataset["id"], "backend": "torchvision-fasterrcnn", "config": config,
                     "acknowledge_pretrained_terms": True}, 202, "start training run")["run"]
    log(f"Training run {run['id']} queued ({config}); running the train worker...")
    train_started = time.monotonic()
    _, worker_output = g["manage"]("train_worker", "--once", timeout=4 * 3600)
    train_seconds = time.monotonic() - train_started
    run_row = TrainingRun.objects.get(id=run["id"])
    if run_row.status != TrainingRun.SUCCEEDED:
        raise Failure(f"Training run ended {run_row.status}: {run_row.error}\n{worker_output[-2000:]}")
    model_row = ModelVersion.objects.get(training_run=run_row)
    log(f"Training finished in {train_seconds:.0f} s: model v{model_row.version} ({model_row.stage}).")

    post_json(client, f"/api/projects/{project_id}/models/{model_row.id}/stage",
              {"note": "Phase 05 candidate with the ambulance label; held-out report read."}, 200, "stage model")
    approve = {"note": "Approved for the Junction Zero phase 05 evaluation on simulated footage only."}
    response = client.post(f"/api/projects/{project_id}/models/{model_row.id}/approve", json.dumps(approve),
                           content_type="application/json")
    weak_ack = False
    if response.status_code == 409 and response.json().get("needs_acknowledgement"):
        weak_ack = response.json().get("weak_results")
        approve["acknowledge_weak_results"] = True
        response = client.post(f"/api/projects/{project_id}/models/{model_row.id}/approve", json.dumps(approve),
                               content_type="application/json")
    expect(response, 200, "approve model")
    model_row.refresh_from_db()
    run_row.refresh_from_db()
    evaluation = model_row.evaluation or {}
    report = {
        "project_id": project_id,
        "previous_model": {"id": str(previous.id), "version": previous.version},
        "renders": sorted(i["mp4"].name for i in items),
        "selection": {"stride": args.stride, "frames_left_out": skipped, "frames_per_render": per_source,
                      "max_images": args.max_images, "images_uploaded": len(selected), "boxes_per_label": box_count},
        "dataset": {"id": dataset["id"], "version": dataset["version"], "manifest_sha256": dataset.get("manifest_sha256"),
                    "image_count": dataset["counts"]["images"], "box_count": dataset["counts"]["boxes"],
                    "split_images": g["split_counts"](dataset["id"])},
        "run": {"id": str(run_row.id), "backend": run_row.backend, "config": run_row.config, "status": run_row.status,
                "metrics": run_row.metrics, "worker_seconds": round(train_seconds, 1)},
        "model": {"id": str(model_row.id), "version": model_row.version, "stage": model_row.stage,
                  "artifact_sha256": model_row.artifact_sha256, "label_names": model_row.label_names,
                  "weak_results_acknowledged": weak_ack},
        "athena_evaluation": {k: evaluation.get(k) for k in ("available", "overall", "per_label", "data") if k in evaluation},
        "runtime_seconds": {"dataset_build": round(dataset_seconds, 1), "training_worker": round(train_seconds, 1),
                            "total": round(time.monotonic() - started, 1)},
    }
    args.report.write_text(json.dumps(report, indent=2, default=str))
    state = g["load_state"]()
    state["ambulance_model_version_id"] = str(model_row.id)
    g["save_state"](state)
    log(f"Phase 05 training report written to {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
