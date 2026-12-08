"""Junction Zero phase 01 ("recorded blocked access"): end-to-end evaluation run.

Trains a real vehicle detector through Athena's own project / dataset / training / approval
flow on simulated TRAINING renders, then runs real ``vehicle_access`` operation executions
(actual recorded inference through ``manage.py operation_worker``) on the held-out EVALUATION
renders (variant 0) and measures the blocked-access rule against the exact render labels.

Everything goes through the console's JSON API with ``django.test.Client`` signed in as one
superuser operator, and through the real workers (``manage.py train_worker --once`` and
``manage.py operation_worker --once``, run as subprocesses with the same data home).

Usage (from ``web/``)::

    DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_phase01_run.py \
        --data-home ../../.athena-data-junction-phase01 \
        --footage ../examples/junction-zero/simulated-footage \
        --report ../../artifacts/junction-zero-phase01/report.json \
        --train --evaluate

``--data-home`` is required and must not be the everyday console data folder. The COCO
starting weights (about 74 MB from download.pytorch.org) are fetched once with the documented
``ATHENA_TRAINING_ALLOW_DOWNLOAD=1`` switch, set for this script and its train worker only.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WEB_DIR))

# permitted-stop renders byte-identical to blocked-access (the permit is metadata the camera cannot see), so
# its variants would leak the evaluation positive into training.
TRAINING_SCENARIOS = ("normal-traffic", "approaching-conflict")
TRAINING_VARIANTS = (1, 2, 3)
EVALUATION_SCENARIOS = ("normal-traffic", "blocked-access", "permitted-stop", "approaching-conflict", "car-breakdown")
LABELS = ("car", "van")
MIN_VISIBLE_FRACTION = 0.3
MIN_BOX_PIXELS = 12  # each side, at 1280x720
AMBIGUOUS_VISIBLE_FRACTION = 0.1  # a frame holding a visible-but-unlabelled vehicle is left out
PROJECT_NAME = "Junction Zero phase 01 vehicles"
OPERATOR = "junction-phase01-operator"
ZONE_ID, ZONE_NAME = "hospital-access", "Hospital access"
IOU_MATCH = 0.5
GT_MERGE_GAP_SECONDS = 0.5  # stopped intervals of one vehicle separated by at most this are one stop
STATE_FILE = "junction-phase01-state.json"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-home", required=True, help="Dedicated Athena data home (required).")
    parser.add_argument("--footage", default=str(WEB_DIR.parent / "examples" / "junction-zero" / "simulated-footage"))
    parser.add_argument("--report", default=str(WEB_DIR.parent.parent / "artifacts" / "junction-zero-phase01" / "report.json"))
    parser.add_argument("--train", action="store_true", help="Build the dataset, train, stage and approve.")
    parser.add_argument("--evaluate", action="store_true", help="Set up the operation, run executions, evaluate.")
    parser.add_argument("--stride", type=int, default=5, help="Use every Nth training frame.")
    parser.add_argument("--epochs", type=int, default=8)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--max-train-images", type=int, default=900)
    parser.add_argument("--persistence-check", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not (args.train or args.evaluate or args.persistence_check):
        parser.error("choose --train, --evaluate, or both")
    home = Path(args.data_home).expanduser().resolve()
    default_home = (WEB_DIR.parent.parent / ".athena-data").resolve()
    if home == default_home or home == (Path.home() / ".athena-os").resolve():
        parser.error("refusing to use the everyday console data home; pass a dedicated --data-home")
    args.data_home = home
    args.footage = Path(args.footage).expanduser().resolve()
    args.report = Path(args.report).expanduser().resolve()
    return args


ARGS = parse_args()
os.environ["ATHENA_DATA_HOME"] = str(ARGS.data_home)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "athena_web.settings")
os.environ.setdefault("DJANGO_DEBUG", "1")
# The documented download switch, for this process and the workers it starts (user-approved COCO weights).
os.environ["ATHENA_TRAINING_ALLOW_DOWNLOAD"] = "1"

import django  # noqa: E402

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.test import Client  # noqa: E402

from projects.models import (  # noqa: E402
    AccessIncident,
    ModelVersion,
    OperationExecution,
    Project,
    TrainingRun,
)
from projects.operations import access_rules  # noqa: E402


class Failure(RuntimeError):
    pass


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def expect(response, status, what):
    if response.status_code != status:
        body = response.content[:2000].decode("utf-8", "replace")
        raise Failure(f"{what}: expected HTTP {status}, got {response.status_code}: {body}")
    return response.json() if response.content else {}


def post_json(client, url, payload, status, what):
    return expect(client.post(url, json.dumps(payload), content_type="application/json"), status, what)


def put_json(client, url, payload, status, what):
    return expect(client.put(url, json.dumps(payload), content_type="application/json"), status, what)


def state_path() -> Path:
    return ARGS.data_home / STATE_FILE


def load_state() -> dict:
    path = state_path()
    return json.loads(path.read_text()) if path.is_file() else {}


def save_state(state: dict) -> None:
    state_path().write_text(json.dumps(state, indent=2, sort_keys=True))


def operator_client():
    users = get_user_model()
    user = users.objects.filter(username=OPERATOR).first()
    if user is None:
        user = users.objects.create_superuser(OPERATOR, email="", password=None)
    client = Client()
    client.force_login(user)
    return client, user


def manage(*command, timeout=3600) -> tuple[float, str]:
    started = time.monotonic()
    completed = subprocess.run(
        [sys.executable, str(WEB_DIR / "manage.py"), *command],
        cwd=str(WEB_DIR),
        env=dict(os.environ),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise Failure(f"manage.py {' '.join(command)} failed ({completed.returncode}): {output[-3000:]}")
    return time.monotonic() - started, output


# -- footage -------------------------------------------------------------------------------------


def footage_items() -> list[dict]:
    """Every rendered MP4 with its labels: scenario, camera, variant, paths."""
    if not ARGS.footage.is_dir():
        raise Failure(f"The footage folder {ARGS.footage} does not exist yet.")
    items = []
    for labels_path in sorted(ARGS.footage.glob("*.labels.json")):
        stem = labels_path.name[: -len(".labels.json")]
        mp4 = labels_path.with_name(stem + ".mp4")
        parts = stem.split(".")
        if len(parts) != 3 or not parts[2].startswith("v") or not mp4.is_file():
            continue
        items.append(
            {"scenario": parts[0], "camera": parts[1], "variant": int(parts[2][1:]), "mp4": mp4, "labels": labels_path}
        )
    return items


def read_labels(item) -> dict:
    labels = json.loads(Path(item["labels"]).read_text())
    if int(labels.get("variant", -1)) != item["variant"] or labels.get("scenario") != item["scenario"]:
        raise Failure(f"{item['labels'].name}: its scenario/variant do not match the file name.")
    return labels


def box_pixels(bbox, width, height):
    return bbox[2] * width, bbox[3] * height


def trainable(vehicle, width, height) -> bool:
    if not vehicle.get("in_frame") or not vehicle.get("bbox") or vehicle.get("kind") not in LABELS:
        return False
    w, h = box_pixels(vehicle["bbox"], width, height)
    return vehicle.get("visible_fraction", 0) >= MIN_VISIBLE_FRACTION and w >= MIN_BOX_PIXELS and h >= MIN_BOX_PIXELS


def ambiguous(vehicle, width, height) -> bool:
    if not vehicle.get("in_frame") or not vehicle.get("bbox"):
        return False
    w, h = box_pixels(vehicle["bbox"], width, height)
    return (
        not trainable(vehicle, width, height)
        and vehicle.get("visible_fraction", 0) >= AMBIGUOUS_VISIBLE_FRACTION
        and w >= MIN_BOX_PIXELS
        and h >= MIN_BOX_PIXELS
    )


def clipped_box(bbox):
    x, y, w, h = (max(0.0, float(v)) for v in bbox)
    x, y = min(x, 1.0), min(y, 1.0)
    w, h = min(w, 1.0 - x), min(h, 1.0 - y)
    q = lambda v: float(f"{v:.6f}")  # noqa: E731 - well inside the 8-decimal column
    x, y, w, h = q(x), q(y), q(w), q(h)
    if x + w > 1:
        w = q(1 - x)
    if y + h > 1:
        h = q(1 - y)
    return x, y, w, h


def extract_frames(mp4: Path, indices: list[int], dest: Path) -> dict[int, Path]:
    """Exact frames by index (select filter, no re-timing), as high-quality JPEGs."""
    dest.mkdir(parents=True, exist_ok=True)
    expr = "+".join(f"eq(n\\,{i})" for i in indices)
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(mp4),
            "-vf", f"select='{expr}'", "-fps_mode", "passthrough", "-q:v", "2",
            str(dest / "f-%05d.jpg"), "-y",
        ],
        check=True,
        timeout=600,
    )
    produced = sorted(dest.glob("f-*.jpg"))
    if len(produced) != len(indices):
        raise Failure(f"{mp4.name}: asked for {len(indices)} frames, ffmpeg wrote {len(produced)}.")
    return dict(zip(indices, produced))


# -- stage 1+2: dataset, training, approval ------------------------------------------------------


def stage_train(report: dict) -> None:
    started = time.monotonic()
    items = [
        i for i in footage_items() if i["scenario"] in TRAINING_SCENARIOS and i["variant"] in TRAINING_VARIANTS
    ]
    if any(i["variant"] == 0 for i in items):
        raise Failure("An evaluation render (variant 0) was selected for training.")
    if not items:
        raise Failure("No training renders (variants 1-3) found yet.")
    client, user = operator_client()
    if Project.objects.filter(name=PROJECT_NAME).exists():
        raise Failure(f"A project named {PROJECT_NAME!r} already exists in this data home; use a fresh data home.")

    # Pick frames.
    selected = []  # (item, frame_index, [boxes])
    skipped = {"no_trainable_vehicle": 0, "ambiguous_vehicle": 0}
    per_source = {}
    for item in items:
        labels = read_labels(item)
        width, height = labels["width"], labels["height"]
        chosen = 0
        for frame in labels["frames"][:: ARGS.stride]:
            vehicles = frame["vehicles"]
            boxes = [(v["kind"], clipped_box(v["bbox"])) for v in vehicles if trainable(v, width, height)]
            if not boxes:
                skipped["no_trainable_vehicle"] += 1
                continue
            if any(ambiguous(v, width, height) for v in vehicles):
                skipped["ambiguous_vehicle"] += 1
                continue
            selected.append((item, frame["index"], boxes))
            chosen += 1
        per_source[item["mp4"].name] = chosen
    if len(selected) > ARGS.max_train_images:
        step = len(selected) / ARGS.max_train_images
        selected = [selected[int(i * step)] for i in range(ARGS.max_train_images)]
    log(f"Training frames selected: {len(selected)} from {len(items)} renders (skipped {skipped}).")

    project = post_json(
        client,
        "/api/projects",
        {"name": PROJECT_NAME, "modality": "image", "task": "Detect vehicles (car, van)", "labels": list(LABELS)},
        201,
        "create project",
    )["project"]
    project_id = project["id"]

    scratch = ARGS.data_home / "phase01-frames"
    box_count = {label: 0 for label in LABELS}
    image_count = 0
    by_item: dict[str, list] = {}
    for entry in selected:
        by_item.setdefault(str(entry[0]["mp4"]), []).append(entry)
    for mp4_path, entries in by_item.items():
        item = entries[0][0]
        frames = extract_frames(Path(mp4_path), [e[1] for e in entries], scratch / Path(mp4_path).stem)
        for start in range(0, len(entries), 20):
            batch = entries[start : start + 20]
            handles = [
                SimpleUploadedFile(
                    f"{item['scenario']}.v{item['variant']}.f{index:05d}.jpg", frames[index].read_bytes(), "image/jpeg"
                )
                for _, index, _ in batch
            ]
            body = expect(client.post(f"/api/projects/{project_id}/assets", {"images": handles}), 201, "upload images")
            assets = body["assets"]
            if len(assets) != len(batch):
                raise Failure("The upload returned a different number of assets.")
            for asset, (_, _, boxes) in zip(assets, batch):
                for kind, (x, y, w, h) in boxes:
                    post_json(
                        client,
                        f"/api/projects/{project_id}/assets/{asset['id']}/annotations",
                        {"label": kind, "x": x, "y": y, "width": w, "height": h},
                        201,
                        "add box",
                    )
                    box_count[kind] += 1
            image_count += len(batch)
        log(f"  uploaded {len(entries)} frames from {Path(mp4_path).name}")
    dataset = post_json(client, f"/api/projects/{project_id}/datasets", {}, 201, "freeze dataset version")["dataset"]
    dataset_seconds = time.monotonic() - started
    log(f"Dataset version {dataset['version']} frozen: {dataset['counts']} ({split_counts(dataset['id'])}).")

    # Training: the worker must have reported in before a ready-made start is accepted.
    manage("train_worker", "--once")
    config = {"pretrained": "coco", "epochs": ARGS.epochs, "batch_size": ARGS.batch_size, "seed": 0}
    run = post_json(
        client,
        f"/api/projects/{project_id}/training/runs",
        {"dataset_id": dataset["id"], "backend": "torchvision-fasterrcnn", "config": config, "acknowledge_pretrained_terms": True},
        202,
        "start training run",
    )["run"]
    log(f"Training run {run['id']} queued ({config}); running the train worker...")
    train_started = time.monotonic()
    _, worker_output = manage("train_worker", "--once", timeout=4 * 3600)
    train_seconds = time.monotonic() - train_started
    run_row = TrainingRun.objects.get(id=run["id"])
    if run_row.status != TrainingRun.SUCCEEDED:
        raise Failure(f"Training run ended {run_row.status}: {run_row.error}\n{worker_output[-2000:]}")
    model_row = ModelVersion.objects.get(training_run=run_row)
    log(f"Training finished in {train_seconds:.0f} s: model v{model_row.version} ({model_row.stage}).")

    stage_started = time.monotonic()
    post_json(
        client,
        f"/api/projects/{project_id}/models/{model_row.id}/stage",
        {"note": "Phase 01 evaluation candidate; held-out report read."},
        200,
        "stage model",
    )
    approve_payload = {"note": "Approved for the Junction Zero phase 01 recorded evaluation on simulated footage only."}
    response = client.post(
        f"/api/projects/{project_id}/models/{model_row.id}/approve",
        json.dumps(approve_payload),
        content_type="application/json",
    )
    weak_ack = False
    if response.status_code == 409 and response.json().get("needs_acknowledgement"):
        weak_ack = response.json().get("weak_results")
        approve_payload["acknowledge_weak_results"] = True
        response = client.post(
            f"/api/projects/{project_id}/models/{model_row.id}/approve",
            json.dumps(approve_payload),
            content_type="application/json",
        )
    expect(response, 200, "approve model")
    model_row.refresh_from_db()
    run_row.refresh_from_db()
    evaluation = model_row.evaluation or {}
    report["training"] = {
        "renders": sorted(str(i["mp4"].name) for i in items),
        "selection": {
            "stride": ARGS.stride,
            "min_visible_fraction": MIN_VISIBLE_FRACTION,
            "min_box_pixels": MIN_BOX_PIXELS,
            "frames_left_out": skipped,
            "frames_per_render": per_source,
            "max_train_images": ARGS.max_train_images,
        },
        "project_id": project_id,
        "dataset": {
            "id": dataset["id"],
            "version": dataset["version"],
            "manifest_sha256": dataset.get("manifest_sha256"),
            "image_count": dataset["counts"]["images"],
            "box_count": dataset["counts"]["boxes"],
            "images_uploaded": image_count,
            "boxes_per_label": box_count,
            "excluded": dataset.get("excluded"),
            "split_config": dataset.get("split_config"),
            "split_images": split_counts(dataset["id"]),
            "split_note": (
                "Athena splits by image checksum, so neighbouring frames of one render can land in train and test; "
                "the held-out training report is therefore optimistic. The phase 01 numbers below use only the "
                "variant-0 evaluation renders, which were never used for training."
            ),
        },
        "run": {
            "id": str(run_row.id),
            "backend": run_row.backend,
            "config": run_row.config,
            "status": run_row.status,
            "metrics": run_row.metrics,
            "runtime_info": run_row.runtime_info,
            "worker_seconds": round(train_seconds, 1),
        },
        "model": {
            "id": str(model_row.id),
            "version": model_row.version,
            "stage": model_row.stage,
            "artifact_sha256": model_row.artifact_sha256,
            "artifact_size_bytes": model_row.artifact_size_bytes,
            "label_names": model_row.label_names,
            "weak_results_acknowledged": weak_ack,
        },
        "athena_evaluation": {k: evaluation.get(k) for k in ("available", "overall", "per_label", "data", "thresholds") if k in evaluation},
        "runtime_seconds": {
            "dataset_build": round(dataset_seconds, 1),
            "training_worker": round(train_seconds, 1),
            "stage_and_approve": round(time.monotonic() - stage_started, 1),
            "total": round(time.monotonic() - started, 1),
        },
    }
    state = load_state()
    state.update({"project_id": project_id, "model_version_id": str(model_row.id)})
    save_state(state)


def split_counts(dataset_id) -> dict:
    from projects.models import DatasetVersion
    from projects.training import lifecycle

    return lifecycle.split_counts(DatasetVersion.objects.get(id=dataset_id))


# -- stage 3: operation setup and executions -----------------------------------------------------


def zone_corners(labels) -> tuple[list, str]:
    zone = labels["zone"]
    corners = [[float(x), float(y)] for x, y in zone["corners"]]
    if zone.get("fully_in_frame"):
        return corners, "projected ground rectangle, fully in frame"
    clamped = [[min(1.0, max(0.0, x)), min(1.0, max(0.0, y))] for x, y in corners]
    return clamped, "projected ground rectangle clamped to the frame (it is not fully in frame)"


def setup_operation(client, user, model_version_id, evaluation_items, report) -> dict:
    timings = {}
    t0 = time.monotonic()
    site = post_json(client, "/api/operation-sites", {"name": "Junction Zero (simulated)", "timezone_name": "Europe/Dublin"}, 201, "site")["site"]
    source = post_json(
        client, "/api/operation-sources", {"site_id": site["id"], "name": "Camera west (simulated)", "kind": "recorded_video"}, 201, "source"
    )["source"]
    operation = post_json(
        client, "/api/operations", {"name": "Hospital access watch", "site_id": site["id"], "source_id": source["id"]}, 201, "operation"
    )["operation"]
    recordings = {}
    for item in evaluation_items:
        size = item["mp4"].stat().st_size
        if size > 50 * 1024 * 1024:
            raise Failure(f"{item['mp4'].name} is larger than the 50 MB import limit.")
        with open(item["mp4"], "rb") as handle:
            body = expect(
                client.post(f"/api/operation-sources/{source['id']}/recordings", {"video": handle}),
                201,
                f"import {item['mp4'].name}",
            )
        recordings[item["scenario"]] = body["recording"]
    timings["import_recordings"] = round(time.monotonic() - t0, 1)

    view = post_json(
        client,
        f"/api/operations/{operation['id']}/source-views",
        {"configuration": {"width": 1280, "height": 720, "rotation": 0, "horizontal_flip": False, "vertical_flip": False}},
        201,
        "source view",
    )["source_view"]
    # One geometry per distinct zone projection (all variant-0 renders share one camera pose).
    zone_sets = {}
    for item in evaluation_items:
        corners, note = zone_corners(item["labels_data"])
        zone_sets.setdefault(json.dumps(corners), {"corners": corners, "note": note, "scenarios": []})["scenarios"].append(item["scenario"])
    recipe = post_json(
        client,
        f"/api/operations/{operation['id']}/recipe-versions",
        {"recipe_key": "vehicle_access", "configuration": dict(access_rules.DEFAULT_CONFIGURATION)},
        201,
        "recipe",
    )["recipe_version"]
    policy = post_json(
        client,
        f"/api/operations/{operation['id']}/policy-versions",
        {"configuration": {"evidence_retention_days": 30, "max_coverage_gap_seconds": 1.0, "frame_processing_policy": "recorded_full"}},
        201,
        "policy",
    )["policy_version"]
    binding = post_json(
        client, f"/api/operations/{operation['id']}/model-bindings", {"model_version_id": model_version_id}, 201, "model binding"
    )["model_binding"]
    screen = post_json(
        client,
        f"/api/operations/{operation['id']}/screen-versions",
        {"configuration": {"title": "Hospital access", "show_entries": False, "show_exits": False}},
        201,
        "screen",
    )["screen_version"]

    bundles = {}
    geometries = []
    for key, zone_set in zone_sets.items():
        geometry = post_json(
            client,
            f"/api/operations/{operation['id']}/geometry-versions",
            {
                "source_view_version_id": view["id"],
                "geometry": {"access_zones": [{"id": ZONE_ID, "name": ZONE_NAME, "corners": zone_set["corners"]}]},
            },
            201,
            "geometry",
        )["geometry_version"]
        geometries.append({"id": geometry["id"], "corners": zone_set["corners"], "note": zone_set["note"], "scenarios": zone_set["scenarios"]})
        draft = post_json(
            client, "/api/operation-drafts", {"name": "Hospital access watch", "operation_id": operation["id"]}, 201, "draft"
        )["draft"]
        # The draft's test recording: the first scenario of this zone set.
        test_item = next(i for i in evaluation_items if i["scenario"] == zone_set["scenarios"][0])
        with open(test_item["mp4"], "rb") as handle:
            draft = expect(
                client.post(f"/api/operation-drafts/{draft['id']}/recording", {"video": handle, "revision": str(draft["revision"])}),
                201,
                "attach test recording",
            )["draft"]
        draft = put_json(
            client,
            f"/api/operation-drafts/{draft['id']}",
            {
                "name": "Hospital access watch",
                "revision": draft["revision"],
                "geometry_version_id": geometry["id"],
                "recipe_version_id": recipe["id"],
                "policy_version_id": policy["id"],
                "model_binding_id": binding["id"],
                "screen_version_id": screen["id"],
            },
            200,
            "pin draft components",
        )["draft"]
        bundle = post_json(client, f"/api/operation-drafts/{draft['id']}/release-bundles", {}, 201, "release bundle")["release_bundle"]
        for scenario in zone_set["scenarios"]:
            bundles[scenario] = bundle["id"]
    timings["components_and_bundles"] = round(time.monotonic() - t0 - timings["import_recordings"], 1)
    report["operation"] = {
        "site_id": site["id"],
        "source_id": source["id"],
        "operation_id": operation["id"],
        "source_view_version_id": view["id"],
        "geometry_versions": geometries,
        "recipe_version": {"id": recipe["id"], "configuration": recipe.get("configuration")},
        "policy_version": {"id": policy["id"], "configuration": policy.get("configuration")},
        "model_binding_id": binding["id"],
        "screen_version_id": screen["id"],
        "bundles": bundles,
        "recordings": {k: {"id": v["id"], "filename": v.get("filename"), "duration_seconds": v.get("duration_seconds")} for k, v in recordings.items()},
        "recipe_choice": (
            "Defaults from access_rules.DEFAULT_CONFIGURATION, unchanged. obstruction_seconds = 10 s sits between "
            "passing traffic (no long stop) and the scenario stops (the blocked-access van stops for 20 s; the "
            "breakdown car stays). It was fixed before any execution ran and was not tuned on the outcome."
        ),
        "setup_seconds": timings,
    }
    return {"recordings": recordings, "bundles": bundles, "operation_id": operation["id"]}


def run_executions(client, setup, evaluation_items, report) -> dict:
    executions = {}
    for item in evaluation_items:
        scenario = item["scenario"]
        body = post_json(
            client,
            f"/api/operation-release-bundles/{setup['bundles'][scenario]}/executions",
            {"recording_id": setup["recordings"][scenario]["id"]},
            202,
            f"queue execution {scenario}",
        )
        executions[scenario] = body["execution"]["id"]
    worker = {}
    for scenario in executions:
        seconds, output = manage("operation_worker", "--once", timeout=3 * 3600)
        log(f"  operation_worker --once: {output.splitlines()[-1] if output else ''} ({seconds:.0f} s)")
    for scenario, execution_id in executions.items():
        row = OperationExecution.objects.get(id=execution_id)
        if row.status != OperationExecution.SUCCEEDED:
            raise Failure(f"Execution {scenario} ended {row.status}: {row.error}")
        worker[scenario] = round((row.finished_at - row.started_at).total_seconds(), 1)
    report.setdefault("runtime_seconds", {})["executions"] = worker
    return executions


# -- stage 4: evaluation -------------------------------------------------------------------------


def iou(a, b) -> float:
    ax0, ay0, ax1, ay1 = a[0], a[1], a[0] + a[2], a[1] + a[3]
    bx0, by0, bx1, by1 = b[0], b[1], b[0] + b[2], b[1] + b[3]
    iw, ih = max(0.0, min(ax1, bx1) - max(ax0, bx0)), max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def detector_metrics(labels, detector, min_score) -> dict:
    """Per-frame detection quality at IoU 0.5 against the exact render boxes.

    Ground truth = vehicles with visible_fraction >= 0.3 and both sides >= 12 px (the training rule).
    A prediction matching only a smaller / more hidden vehicle is ignored, neither TP nor FP."""
    width, height = labels["width"], labels["height"]
    by_index = {f["index"]: f for f in labels["frames"]}
    fps = labels["fps"]
    tp = fp = fn = tp_class = 0
    misaligned = 0
    for frame in detector["frames"]:
        gt_frame = by_index.get(frame["frame_index"])
        if gt_frame is None:
            continue
        if abs(gt_frame["time_seconds"] - float(frame["pts"])) > 0.5 / fps:
            misaligned += 1
        gts = [(v["kind"], v["bbox"]) for v in gt_frame["vehicles"] if trainable(v, width, height)]
        ignore = [v["bbox"] for v in gt_frame["vehicles"] if v.get("bbox") and not trainable(v, width, height)]
        preds = sorted(
            [d for d in frame["detections"] if d["score"] >= min_score], key=lambda d: -d["score"]
        )
        used = set()
        for pred in preds:
            box = (pred["x"], pred["y"], pred["width"], pred["height"])
            best, best_iou = None, IOU_MATCH
            for k, (_, gt_box) in enumerate(gts):
                if k in used:
                    continue
                value = iou(box, gt_box)
                if value >= best_iou:
                    best, best_iou = k, value
            if best is not None:
                used.add(best)
                tp += 1
                tp_class += int(gts[best][0] == pred["label"])
            elif any(iou(box, b) >= IOU_MATCH for b in ignore):
                continue
            else:
                fp += 1
        fn += len(gts) - len(used)
    return {
        "frames": len(detector["frames"]),
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "recall": round(tp / (tp + fn), 4) if tp + fn else None,
        "precision": round(tp / (tp + fp), 4) if tp + fp else None,
        "label_accuracy_of_matches": round(tp_class / tp, 4) if tp else None,
        "frames_with_pts_mismatch": misaligned,
        "score_threshold": min_score,
    }


def gt_stops(labels) -> list[dict]:
    """Ground-truth stopped-in-zone intervals, merged per vehicle across sub-0.5 s breaks."""
    permitted = set(labels.get("permitted_vehicle_ids") or [])
    raw = sorted(
        (e for e in labels["events"] if e["type"] == "stopped_in_zone"),
        key=lambda e: (e["vehicle_id"], e["start_seconds"]),
    )
    in_zone = [e for e in labels["events"] if e["type"] == "in_zone"]
    merged = []
    for event in raw:
        last = merged[-1] if merged else None
        if last and last["vehicle_id"] == event["vehicle_id"] and event["start_seconds"] - last["end_seconds"] <= GT_MERGE_GAP_SECONDS:
            last["end_seconds"] = event["end_seconds"]
            last["end_frame"] = event["end_frame"]
            continue
        merged.append(dict(event))
    duration = labels["duration_seconds"]
    for stop in merged:
        stop["permitted"] = stop["vehicle_id"] in permitted or bool(stop.get("permitted"))
        stop["duration_seconds"] = round(stop["end_seconds"] - stop["start_seconds"], 3)
        containing = [
            e for e in in_zone
            if e["vehicle_id"] == stop["vehicle_id"] and e["start_seconds"] <= stop["start_seconds"] + 1e-6 and e["end_seconds"] >= stop["end_seconds"] - 1e-6
        ]
        leave = containing[0]["end_seconds"] if containing else stop["end_seconds"]
        stop["leave_zone_seconds"] = leave
        stop["still_in_zone_at_end"] = leave >= duration - 1e-6
        # The first time after the stop that no vehicle has its centre in the zone.
        empty = None
        for frame in labels["frames"]:
            if frame["time_seconds"] + 1e-9 >= leave and not any(v["in_zone"] for v in frame["vehicles"]):
                empty = frame["time_seconds"]
                break
        stop["zone_empty_from_seconds"] = empty
    return merged


def oracle_result(labels, configuration) -> dict:
    """The access rule on the exact render boxes (every frame, score 1.0): separates rule errors from detector errors."""
    from projects.operations import tracking

    width, height = labels["width"], labels["height"]
    frames = [
        {
            "frame_index": f["index"],
            "pts": f["time_seconds"],
            "session": 0,
            "detections": [
                {"label": v["kind"], "x": b[0], "y": b[1], "width": b[2], "height": b[3], "score": 1.0}
                for v in f["vehicles"]
                if trainable(v, width, height)
                for b in [clipped_box(v["bbox"])]
            ],
        }
        for f in labels["frames"]
    ]
    tracks = tracking.track_detections(frames, camera_key="oracle", max_gap_seconds=configuration["max_gap_seconds"])
    zone = {"id": ZONE_ID, "name": ZONE_NAME, "corners": zone_corners(labels)[0]}
    candidates = access_rules.evaluate(
        frames=frames, tracks=tracks.tracks, zones=[zone], configuration=configuration,
        execution_id="oracle", sampled_analysis=False, refs={},
    )
    return {
        "access": {
            "vehicle_track_count": tracks.track_count,
            "analysed_frame_count": len(frames),
            "candidates": [
                {
                    "identity_sha256": c["identity_sha256"], "zone_id": c["zone"]["id"], "track_id": c["track_id"],
                    "evidence_status": c["evidence_status"], "stopped_since_pts": c["stopped_since_pts"],
                    "candidate_pts": c["candidate_pts"], "last_observed_in_zone_pts": c["last_observed_in_zone_pts"],
                    "observed_clear_from_pts": c["clearance"]["observed_clear_from_pts"],
                }
                for c in candidates
            ],
        },
        "detector": {"frames": frames, "frame_count": len(frames), "frame_policy": "oracle"},
    }


def evaluate_recording(scenario, labels, result, incidents, configuration) -> dict:
    obstruction = configuration["obstruction_seconds"]
    stops = gt_stops(labels)
    positives = [s for s in stops if s["duration_seconds"] >= obstruction - 1e-6]
    candidates = result["access"]["candidates"]
    # Phase 02: a candidate may be a later observation grouped into an earlier incident.
    by_identity = {}
    for incident in incidents:
        by_identity[incident.identity_sha256] = incident
        for observation in incident.observations.all():
            by_identity[observation.identity_sha256] = incident
    matched_positive = {}
    rows = []
    for cand in candidates:
        lo, hi = cand["stopped_since_pts"], cand["last_observed_in_zone_pts"]
        hits = [
            k for k, s in enumerate(positives)
            if cand["zone_id"] == ZONE_ID and lo < s["end_seconds"] and hi >= s["start_seconds"]
        ]
        incident = by_identity.get(cand["identity_sha256"])
        evidence = incident.evidence if incident else {}
        row = {
            "identity_sha256": cand["identity_sha256"],
            "incident_id": str(incident.id) if incident else None,
            "track_id": cand["track_id"],
            "evidence_status": cand["evidence_status"],
            "insufficient_reasons": evidence.get("insufficient_reasons"),
            "stopped_since_pts": lo,
            "candidate_pts": cand["candidate_pts"],
            "last_observed_in_zone_pts": hi,
            "observed_clear_from_pts": cand["observed_clear_from_pts"],
            "clearance_reason": (evidence.get("clearance") or {}).get("reason"),
            "observation": evidence.get("observation"),
            "matched_ground_truth": None,
        }
        if hits:
            k = hits[0]
            stop = positives[k]
            row["matched_ground_truth"] = {"vehicle_id": stop["vehicle_id"], "permitted": stop["permitted"]}
            row["duplicate_of_earlier_candidate"] = k in matched_positive
            matched_positive.setdefault(k, row)
            row["alert_delay_from_stop_start_seconds"] = round(cand["candidate_pts"] - stop["start_seconds"], 3)
            row["alert_delay_after_threshold_seconds"] = round(cand["candidate_pts"] - (stop["start_seconds"] + obstruction), 3)
            if cand["observed_clear_from_pts"] is not None:
                row["clearance_vs_leave_seconds"] = round(cand["observed_clear_from_pts"] - stop["leave_zone_seconds"], 3)
                if stop["zone_empty_from_seconds"] is not None:
                    row["clearance_vs_zone_empty_seconds"] = round(cand["observed_clear_from_pts"] - stop["zone_empty_from_seconds"], 3)
        rows.append(row)
    true_alerts = [r for r in rows if r["matched_ground_truth"] and not r["matched_ground_truth"]["permitted"] and not r.get("duplicate_of_earlier_candidate")]
    permitted_alerts = [r for r in rows if r["matched_ground_truth"] and r["matched_ground_truth"]["permitted"] and not r.get("duplicate_of_earlier_candidate")]
    duplicates = [r for r in rows if r.get("duplicate_of_earlier_candidate")]
    false_alarms = [r for r in rows if not r["matched_ground_truth"]]
    unpermitted_positives = [k for k, s in enumerate(positives) if not s["permitted"]]
    missed = [positives[k] for k in unpermitted_positives if k not in matched_positive]
    missed_permitted = [s for k, s in enumerate(positives) if s["permitted"] and k not in matched_positive]
    detector = result.get("detector") or {}
    gaps = result.get("gap_accounting") or {}
    return {
        "scenario": scenario,
        "recording_seconds": labels["duration_seconds"],
        "ground_truth": {
            "stopped_in_zone_intervals": [
                {k: s[k] for k in ("vehicle_id", "kind", "permitted", "start_seconds", "end_seconds", "duration_seconds", "leave_zone_seconds", "still_in_zone_at_end", "zone_empty_from_seconds")}
                for s in stops
            ],
            "positives": len(unpermitted_positives),
            "permitted_long_stops": len(positives) - len(unpermitted_positives),
        },
        "candidates": rows,
        "counts": {
            "candidates": len(rows),
            "true_alerts": len(true_alerts),
            "missed_incidents": len(missed),
            "false_alarms": len(false_alarms),
            "permitted_stop_candidates": len(permitted_alerts),
            "permitted_stops_not_alerted": len(missed_permitted),
            "duplicate_candidates_for_one_stop": len(duplicates),
            "insufficient_evidence": sum(1 for r in rows if r["evidence_status"] == "insufficient"),
        },
        "missed": [{k: s[k] for k in ("vehicle_id", "start_seconds", "end_seconds", "duration_seconds")} for s in missed],
        "detector": detector_metrics(labels, detector, configuration["min_score"]),
        "tracks": {
            "vehicle_track_count": result["access"].get("vehicle_track_count"),
            "analysed_frame_count": result["access"].get("analysed_frame_count"),
        },
        "coverage": {
            "frame_policy": detector.get("frame_policy"),
            "analysed_frames": detector.get("frame_count"),
            "timeline_frames": (result.get("frame_timeline") or {}).get("frame_count"),
            "gap_accounting": {k: gaps.get(k) for k in ("coverage_status", "within_policy", "gap_count", "max_gap_seconds", "full_frame_coverage") if k in gaps},
            "max_observation_gap_in_candidates": max((r["observation"] or {}).get("max_gap_seconds", 0) for r in rows) if rows else None,
        },
    }


def summarize(per_scenario) -> dict:
    total = {k: 0 for k in ("candidates", "true_alerts", "missed_incidents", "false_alarms", "permitted_stop_candidates", "duplicate_candidates_for_one_stop", "insufficient_evidence")}
    positives = 0
    delays, delays_after, clear_leave = [], [], []
    tp = fp = fn = 0
    for item in per_scenario.values():
        for key in total:
            total[key] += item["counts"][key]
        positives += item["ground_truth"]["positives"]
        for row in item["candidates"]:
            if row["matched_ground_truth"] and not row["matched_ground_truth"]["permitted"] and not row.get("duplicate_of_earlier_candidate"):
                delays.append(row["alert_delay_from_stop_start_seconds"])
                delays_after.append(row["alert_delay_after_threshold_seconds"])
                if "clearance_vs_leave_seconds" in row:
                    clear_leave.append(row["clearance_vs_leave_seconds"])
        tp += item["detector"]["true_positives"]
        fp += item["detector"]["false_positives"]
        fn += item["detector"]["false_negatives"]
    stat = lambda xs: {"n": len(xs), "min": min(xs), "max": max(xs), "mean": round(sum(xs) / len(xs), 3)} if xs else {"n": 0}  # noqa: E731
    return {
        "positives": positives,
        **total,
        "alert_delay_from_stop_start_seconds": stat(delays),
        "alert_delay_after_threshold_seconds": stat(delays_after),
        "clearance_minus_vehicle_leave_seconds": stat(clear_leave),
        "detector": {
            "true_positives": tp,
            "false_positives": fp,
            "false_negatives": fn,
            "recall": round(tp / (tp + fn), 4) if tp + fn else None,
            "precision": round(tp / (tp + fp), 4) if tp + fp else None,
        },
    }


# -- stage 5: incident API exercise --------------------------------------------------------------


def act(client, incident_id, payload):
    response = client.post(f"/api/access-incidents/{incident_id}/actions", json.dumps(payload), content_type="application/json")
    return response.status_code, response.json()


def exercise_incidents(client, executions, per_scenario) -> dict:
    out = {"steps": []}

    def step(name, ok, detail):
        out["steps"].append({"step": name, "ok": bool(ok), "detail": detail})
        log(f"  incident API: {name}: {'ok' if ok else 'FAILED'} - {detail}")

    listing = expect(client.get("/api/access-incidents"), 200, "list incidents")
    out["listed"] = len(listing["incidents"])
    step("list incidents", listing["incidents"], f"{len(listing['incidents'])} incident(s) listed")

    def pick(scenario, predicate):
        for row in per_scenario.get(scenario, {}).get("candidates", []):
            if row["incident_id"] and predicate(row):
                return row
        return None

    blocked = pick("blocked-access", lambda r: r["matched_ground_truth"] and r["observed_clear_from_pts"] is not None) or pick(
        "blocked-access", lambda r: True
    )
    if blocked is None:
        step("confirm blocked-access candidate", False, "no blocked-access incident was recorded")
    else:
        detail = expect(client.get(f"/api/access-incidents/{blocked['incident_id']}"), 200, "incident detail")["incident"]
        step("evidence opens the right recording", detail["recording"]["id"] == executions_recording(executions, "blocked-access") and detail["media_status"] == "available",
             f"recording {detail['recording']['filename']}, media {detail['media_status']}, content {detail['recording']['content_url']}")
        code, body = act(client, blocked["incident_id"], {"action": "confirm", "expected_revision": detail["revision"]})
        step("confirm blocked-access candidate", code == 200 and body["incident"]["state"] == "confirmed", f"HTTP {code}, state {body.get('incident', {}).get('state')}")
        revision = body.get("incident", {}).get("revision")
        code, body = act(client, blocked["incident_id"], {"action": "record_response", "expected_revision": revision, "reason": "Security called to move the vehicle."})
        step("record response (monitoring)", code == 200 and body["incident"]["state"] == "monitoring", f"HTTP {code}, state {body.get('incident', {}).get('state')}")
        revision = body.get("incident", {}).get("revision", revision)
        clear_from = (body.get("incident", {}).get("clearance") or {}).get("observed_clear_from_pts", blocked["observed_clear_from_pts"])
        if clear_from is None:
            code, body = act(client, blocked["incident_id"], {"action": "mark_clearance_pending", "expected_revision": revision})
            step("clearance pending refused (not observed in this recording)", code == 409, f"HTTP {code}: {body.get('error')}")
        else:
            code, body = act(client, blocked["incident_id"], {"action": "mark_clearance_pending", "expected_revision": revision})
            step("mark clearance pending", code == 200 and body["incident"]["state"] == "clearance_pending", f"HTTP {code}, state {body.get('incident', {}).get('state')}")
            revision = body.get("incident", {}).get("revision", revision)
            code, body = act(client, blocked["incident_id"], {"action": "confirm_clearance", "expected_revision": revision, "source_pts": max(0.0, clear_from - 2.0)})
            step("clearance before observed_clear_from refused", code == 409, f"HTTP {code}: {body.get('error')}")
            code, body = act(client, blocked["incident_id"], {"action": "confirm_clearance", "expected_revision": revision, "source_pts": clear_from})
            step("record clearance at observed_clear_from", code == 200 and body["incident"]["state"] == "closed", f"HTTP {code}, state {body.get('incident', {}).get('state')} at {clear_from} s")
        out["blocked_access_incident_id"] = blocked["incident_id"]

    permitted = pick("permitted-stop", lambda r: True)
    if permitted is None:
        step("dismiss permitted-stop candidate", False, "no permitted-stop incident was recorded")
    else:
        detail = expect(client.get(f"/api/access-incidents/{permitted['incident_id']}"), 200, "incident detail")["incident"]
        code, body = act(client, permitted["incident_id"], {"action": "dismiss", "expected_revision": detail["revision"]})
        step("dismiss without a reason refused", code == 400, f"HTTP {code}: {body.get('error')}")
        code, body = act(client, permitted["incident_id"], {"action": "dismiss", "expected_revision": detail["revision"], "reason": "Permitted vehicle: demonstration permit for van-01."})
        step("dismiss permitted-stop candidate with reason", code == 200 and body["incident"]["state"] == "dismissed", f"HTTP {code}, state {body.get('incident', {}).get('state')}")
        out["permitted_stop_incident_id"] = permitted["incident_id"]

    unobserved = None
    for scenario in ("car-breakdown", "blocked-access", "permitted-stop", "approaching-conflict", "normal-traffic"):
        unobserved = pick(scenario, lambda r: r["observed_clear_from_pts"] is None and r["incident_id"] != out.get("blocked_access_incident_id") and r["incident_id"] != out.get("permitted_stop_incident_id"))
        if unobserved:
            break
    if unobserved is None:
        step("clearance refused when not observed", False, "no candidate without observed clearance was available")
    else:
        detail = expect(client.get(f"/api/access-incidents/{unobserved['incident_id']}"), 200, "incident detail")["incident"]
        revision = detail["revision"]
        if detail["state"] == "needs_review":
            code, body = act(client, unobserved["incident_id"], {"action": "confirm", "expected_revision": revision})
            revision = body.get("incident", {}).get("revision", revision)
        state = body.get("incident", {}).get("state", detail["state"]) if detail["state"] == "needs_review" else detail["state"]
        if state in ("confirmed", "monitoring"):
            code, body = act(client, unobserved["incident_id"], {"action": "record_response", "expected_revision": revision, "reason": "Security called."})
            revision = body.get("incident", {}).get("revision", revision)
        # Without observed clearance the incident cannot reach clearance_pending, so it cannot close.
        code, body = act(client, unobserved["incident_id"], {"action": "mark_clearance_pending", "expected_revision": revision})
        step("clearance refused when not observed", code == 409, f"HTTP {code}: {body.get('error')}")
        out["unobserved_clearance_incident_id"] = unobserved["incident_id"]
    return out


def executions_recording(executions, scenario):
    return str(OperationExecution.objects.get(id=executions[scenario]).recording_id)


def replay_execution(execution_id) -> dict:
    """Re-run one execution's worker step as a lease takeover after a crash would: same row, new owner."""
    from datetime import timedelta

    from django.utils import timezone

    from projects.operations import executions as ex

    before = list(AccessIncident.objects.filter(execution_id=execution_id).order_by("identity_sha256").values_list("identity_sha256", "id", "state"))
    now = timezone.now()
    owner = "phase01-replay-worker"
    OperationExecution.objects.filter(pk=execution_id).update(
        status=OperationExecution.RUNNING, lease_owner=owner, heartbeat_at=now, started_at=now,
        lease_expires_at=now + timedelta(seconds=ex.LEASE_SECONDS), finished_at=None,
    )
    row = OperationExecution.objects.get(pk=execution_id)
    started = time.monotonic()
    finished = ex.run_execution(row, owner)
    after = list(AccessIncident.objects.filter(execution_id=execution_id).order_by("identity_sha256").values_list("identity_sha256", "id", "state"))
    return {
        "execution_id": str(execution_id),
        "status": finished.status,
        "error": finished.error,
        "incidents_before": len(before),
        "incidents_after": len(after),
        "same_identities_and_rows": [(a, str(b)) for a, b, _ in before] == [(a, str(b)) for a, b, _ in after],
        "states_kept": [c for _, _, c in before] == [c for _, _, c in after],
        "seconds": round(time.monotonic() - started, 1),
        "method": (
            "Same OperationExecution row re-claimed by a new owner (status RUNNING, fresh lease) and run again with "
            "projects.operations.executions.run_execution, as a takeover after a worker crash would."
        ),
    }


def persistence_check() -> None:
    """Run in a fresh process: the incident history must be readable through the API."""
    client, _ = operator_client()
    listing = expect(client.get("/api/access-incidents"), 200, "list incidents")["incidents"]
    details = {}
    for row in listing:
        detail = expect(client.get(f"/api/access-incidents/{row['id']}"), 200, "detail")["incident"]
        details[row["id"]] = {"state": detail["state"], "actions": [a["action"] for a in detail["actions"]], "revision": detail["revision"]}
    print(json.dumps({"count": len(listing), "incidents": details}))


def stage_evaluate(report: dict) -> None:
    state = load_state()
    model_version_id = state.get("model_version_id")
    if not model_version_id:
        raise Failure("No approved model recorded in this data home; run --train first.")
    model = ModelVersion.objects.get(id=model_version_id)
    if model.stage != ModelVersion.APPROVED:
        raise Failure(f"The trained model is {model.stage}, not approved.")
    items = [i for i in footage_items() if i["variant"] == 0 and i["scenario"] in EVALUATION_SCENARIOS]
    found = {i["scenario"] for i in items}
    missing = [s for s in EVALUATION_SCENARIOS if s not in found]
    if missing:
        raise Failure(f"Evaluation renders missing: {missing}")
    cameras = {i["camera"] for i in items}
    if len(cameras) > 1:
        items = [i for i in items if i["camera"] == sorted(cameras)[0]]
    for item in items:
        item["labels_data"] = read_labels(item)
    client, user = operator_client()
    t0 = time.monotonic()
    setup = setup_operation(client, user, model_version_id, items, report)
    log("Operation set up through the API; running executions with the operation worker...")
    t1 = time.monotonic()
    executions = run_executions(client, setup, items, report)
    t2 = time.monotonic()
    configuration = access_rules.validate_configuration(dict(access_rules.DEFAULT_CONFIGURATION))
    per_scenario = {}
    for item in items:
        scenario = item["scenario"]
        row = OperationExecution.objects.get(id=executions[scenario])
        result = row.result
        if "access" not in result or result.get("kind") != "recorded_detection":
            raise Failure(f"Execution {scenario} has no access outcome (kind {result.get('kind')}).")
        incidents = list(AccessIncident.objects.filter(execution_id=row.id))
        per_scenario[scenario] = evaluate_recording(scenario, item["labels_data"], result, incidents, configuration)
        per_scenario[scenario]["execution_id"] = str(row.id)
        per_scenario[scenario]["result_kind"] = result.get("kind")
        per_scenario[scenario]["render"] = item["mp4"].name
        oracle = evaluate_recording(scenario, item["labels_data"], oracle_result(item["labels_data"], configuration), [], configuration)
        per_scenario[scenario]["oracle_detector_baseline"] = {"counts": oracle["counts"], "candidates": oracle["candidates"]}
    report["evaluation"] = {
        "renders": {i["scenario"]: i["mp4"].name for i in items},
        "matching_rule": (
            "positive = ground-truth stopped-in-zone interval (speed < render stopped threshold, vehicle centre in "
            f"zone; one vehicle's intervals merged across breaks <= {GT_MERGE_GAP_SECONDS} s) lasting at least "
            "obstruction_seconds; a candidate matches when same zone and [stopped_since, last_observed_in_zone] "
            "overlaps it. Permitted vehicles' stops are reported apart from false alarms."
        ),
        "per_scenario": per_scenario,
        "overall": summarize(per_scenario),
    }
    report.setdefault("runtime_seconds", {}).update(
        {"operation_setup": round(t1 - t0, 1), "executions_total": round(t2 - t1, 1)}
    )
    log("Exercising the incident API...")
    report["incident_api"] = exercise_incidents(client, executions, per_scenario)
    replay_target = executions["blocked-access"]
    log("Replaying one execution's worker step...")
    report["incident_api"]["replay"] = replay_execution(replay_target)
    log(f"  replay: {report['incident_api']['replay']}")
    completed = subprocess.run(
        [sys.executable, __file__, "--data-home", str(ARGS.data_home), "--persistence-check"],
        cwd=str(WEB_DIR), env=dict(os.environ), capture_output=True, text=True, timeout=600,
    )
    if completed.returncode != 0:
        raise Failure(f"persistence check failed: {completed.stderr[-2000:]}")
    persisted = json.loads(completed.stdout.strip().splitlines()[-1])
    current = {str(i.id): i.state for i in AccessIncident.objects.all()}
    report["incident_api"]["restart"] = {
        "incidents_seen_by_new_process": persisted["count"],
        "states_match": all(current.get(k) == v["state"] for k, v in persisted["incidents"].items()) and len(current) == persisted["count"],
        "histories": persisted["incidents"],
    }
    log(f"  restart check: {persisted['count']} incidents, states match: {report['incident_api']['restart']['states_match']}")


def environment() -> dict:
    import torch
    import torchvision

    ffmpeg = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.splitlines()[0]
    return {
        "python": sys.version.split()[0],
        "torch": torch.__version__,
        "torchvision": torchvision.__version__,
        "torch_threads": torch.get_num_threads(),
        "ffmpeg": ffmpeg,
        "machine": platform.machine(),
        "platform": platform.platform(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
        "data_home": str(ARGS.data_home),
    }


def write_markdown(report: dict, path: Path) -> None:
    lines = ["# Junction Zero phase 01: recorded blocked access, evaluation", ""]
    lines.append(f"Generated {report['generated_at']}. Simulated renders only; not real camera footage.")
    lines.append("")
    training = report.get("training")
    if training:
        ds, model, run = training["dataset"], training["model"], training["run"]
        lines += [
            "## Detector",
            "",
            f"- Dataset: {ds['image_count']} images, {ds['box_count']} boxes ({ds['boxes_per_label']}), dataset version {ds['version']} ({ds['id']}).",
            f"- Training: backend {run['backend']}, config {json.dumps(run['config'])}, worker time {run['worker_seconds']} s.",
            f"- Model {model['id']} v{model['version']} ({model['stage']}), artifact sha256 `{model['artifact_sha256']}`, labels {model['label_names']}.",
            f"- Athena held-out report: {json.dumps(training['athena_evaluation'].get('overall'))}",
            "",
        ]
    evaluation = report.get("evaluation")
    if evaluation:
        lines += [
            "## Blocked-access rule on held-out renders (variant 0)",
            "",
            "| Scenario | Positives | Candidates | True alerts | Missed | False alarms | Permitted-stop candidates | Insufficient | Alert delay after threshold (s) | Clear vs leave (s) | Detector recall / precision |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for scenario, item in evaluation["per_scenario"].items():
            c = item["counts"]
            delays = [r["alert_delay_after_threshold_seconds"] for r in item["candidates"] if "alert_delay_after_threshold_seconds" in r]
            clears = [r["clearance_vs_leave_seconds"] for r in item["candidates"] if "clearance_vs_leave_seconds" in r]
            d = item["detector"]
            lines.append(
                f"| {scenario} | {item['ground_truth']['positives']} | {c['candidates']} | {c['true_alerts']} | {c['missed_incidents']} | "
                f"{c['false_alarms']} | {c['permitted_stop_candidates']} | {c['insufficient_evidence']} | "
                f"{', '.join(f'{x:+.1f}' for x in delays) or '-'} | {', '.join(f'{x:+.1f}' for x in clears) or '-'} | "
                f"{d['recall']} / {d['precision']} |"
            )
        o = evaluation["overall"]
        lines += [
            "",
            f"Overall: {o['positives']} positives, {o['true_alerts']} true alerts, {o['missed_incidents']} missed, "
            f"{o['false_alarms']} false alarms, {o['permitted_stop_candidates']} permitted-stop candidates (expected operator dismissals), "
            f"{o['insufficient_evidence']} insufficient-evidence. Detector recall {o['detector']['recall']}, precision {o['detector']['precision']} (IoU 0.5).",
            "",
            evaluation["matching_rule"],
            "",
        ]
    api = report.get("incident_api")
    if api:
        lines += ["## Incident API exercise", ""]
        for step in api["steps"]:
            lines.append(f"- {'ok' if step['ok'] else 'FAILED'}: {step['step']} ({step['detail']})")
        if "replay" in api:
            r = api["replay"]
            lines.append(f"- Replay of execution {r['execution_id']}: {r['status']}, incidents {r['incidents_before']} -> {r['incidents_after']}, same rows {r['same_identities_and_rows']}.")
        if "restart" in api:
            lines.append(f"- New process sees {api['restart']['incidents_seen_by_new_process']} incidents; states match: {api['restart']['states_match']}.")
        lines.append("")
    lines += ["## Runtime and environment", "", f"```\n{json.dumps(report.get('runtime_seconds'), indent=2)}\n{json.dumps(report.get('environment'), indent=2)}\n```", ""]
    path.write_text("\n".join(lines))


def main() -> int:
    if ARGS.persistence_check:
        persistence_check()
        return 0
    ARGS.report.parent.mkdir(parents=True, exist_ok=True)
    report = json.loads(ARGS.report.read_text()) if ARGS.report.is_file() else {}
    report["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    report["environment"] = environment()
    report["footage"] = str(ARGS.footage)
    try:
        if ARGS.train:
            log("Stage: dataset, training, approval")
            stage_train(report)
            report.setdefault("runtime_seconds", {})["training_stage"] = report["training"]["runtime_seconds"]
        if ARGS.evaluate:
            log("Stage: operation, executions, evaluation")
            stage_evaluate(report)
    except Failure as error:
        report["failure"] = str(error)
        ARGS.report.write_text(json.dumps(report, indent=2, default=str))
        log(f"FAILED: {error}")
        return 1
    finally:
        pass
    ARGS.report.write_text(json.dumps(report, indent=2, default=str))
    write_markdown(report, ARGS.report.with_name("report.md"))
    log(f"Report written to {ARGS.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
