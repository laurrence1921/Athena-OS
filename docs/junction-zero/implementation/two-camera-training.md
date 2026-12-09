# Two-camera detector training

**Status:** trained and evaluated on simulated footage (2026-12-09). Camera-east detection improves in every scenario. The phase 04 conflict rule now raises one false alarm in `blocked-access`, from a far camera-east track that phase 03 did not match. See [Known limits](#known-limits).

Phase 01 trained the vehicle detector on camera-west renders only.
Phases 03 and 04 ran that model on camera-east footage as well.
This step adds camera-east training renders and trains a second model version in the same Athena project.

## What was done

1. Rendered six camera-east training clips with `web/scripts/simulated-footage/render.mjs`: `normal-traffic` and `approaching-conflict`, variants 1–3.
   - Variant 0 stays held out for evaluation, as in phase 01.
   - The clips are in `sample-media/simulated-east-training/`, outside the repository.
2. `web/scripts/junction_two_camera_train.py` uploaded camera-east frames to the phase 01 project through the API.
   - Same frame rules as phase 01: the vehicle is at least 30 % visible, and both box sides are at least 12 px.
   - Every second frame was used (`--east-stride 2`). Most camera-east frames have no vehicle large enough, so a stride of 5 gave only 151 frames.
   - 376 camera-east frames were added to the 278 camera-west frames already in the project.
3. Froze dataset version 2: 654 images, 774 boxes.
4. Trained model version 2 with the phase 01 settings: torchvision Faster R-CNN MobileNetV3 320 FPN, COCO weights, 8 epochs, batch size 4, seed 0.
   - The training worker took 762 s on an 8-core Apple arm64 CPU.
   - The model was staged and approved through the API.
   - The run state stores it as `two_camera_model_version_id`. The phase 01 `model_version_id` is unchanged.
5. Ran camera-east detection with version 2: `junction_phase03_east_detection.py --model-key two_camera_model_version_id`.
6. Ran phase 03 and phase 04 again on the new camera-east executions.
   - Camera-west keeps its phase 01 executions (model version 1).

## Results

### Detector

Athena's held-out report (dataset split, optimistic because neighbouring frames can land in train and test):

| Model | Precision | Recall | mAP50 |
| --- | --- | --- | --- |
| Version 1 (camera-west only) | 0.586 | 0.756 | 0.832 |
| Version 2 (both cameras) | 0.802 | 0.885 | 0.925 |

Camera-east, held-out variant-0 clips, IoU 0.5 against the render labels (`junction_two_camera_compare.py`):

| Scenario | Recall v1 → v2 | Precision v1 → v2 |
| --- | --- | --- |
| normal-traffic | 0.867 → 0.992 | 0.861 → 0.901 |
| approaching-conflict | 0.776 → 0.962 | 0.829 → 0.882 |
| blocked-access | 0.948 → 0.997 | 0.916 → 0.950 |
| permitted-stop | 0.948 → 0.997 | 0.916 → 0.950 |
| car-breakdown | 0.331 → 0.473 | 0.341 → 0.429 |
| Overall | 0.560 → 0.677 | 0.566 → 0.624 |

`car-breakdown` has no training clips, and it has more vehicles and occlusion. It stays weak.

### Phase 03

| Scenario | East offset est. / true (s), v1 → v2 | East error p90 (m), v1 → v2 | Groups (false), v1 → v2 | Uncertain, v1 → v2 | Duplicate presences, v1 → v2 |
| --- | --- | --- | --- | --- | --- |
| normal-traffic | 1.80 → 2.25 / 2.0 | 3.74 → 2.54 | 3 (0) → 3 (0) | 1 → 0 | 30/43 → 30/44 |
| approaching-conflict | 1.86 → 2.08 / 2.0 | 4.70 → 2.60 | 2 (0) → 3 (0) | 1 → 0 | 30/49 → 30/50 |
| blocked-access | 1.92 → 2.25 / 2.0 | 2.83 → 2.43 | 3 (0) → 2 (0) | 1 → 1 | 32/84 → 26/84 |
| car-breakdown | 0.0 / 2.0 (refused) | 3.28 → 2.85 | 6 (3) → 10 (6) | 2 → 2 | 188/375 → 167/415 |

- The camera-east p90 mapping error falls by 0.4–2.1 m.
- The duplicate rate barely changes. Phase 03 matching still does not pass the duplicate-vehicle check.
- Clock offsets are worse in three scenarios: 2.25 s against a true 2.0 s. The stated residual is 0.04–0.09 s, so it understates the error.
- `car-breakdown` has more false groups. Its clock is still refused, and more camera-east detections give more wrong matches at the wrong offset.

### Phase 04

| Scenario | Warnings (correct), v1 → v2 | False alarms, v1 → v2 | Lead time of first warning |
| --- | --- | --- | --- |
| approaching-conflict | 2 (2) → 2 (2) | 0 → 0 | 1.2 s → 1.1 s |
| blocked-access | 0 → 1 (0) | 0 → 1 | — |
| permitted-stop | 0 → 1 (0) | 0 → 1 | — |
| normal-traffic, car-breakdown | 0 → 0 | 0 → 0 | — |

`blocked-access` and `permitted-stop` are the same render, so this is one false alarm, not two.
Both `car-breakdown` conflicts are still missed, because its clock is still refused.

The false alarm comes from camera-east track 2 in `blocked-access`:

- Version 2 detects the van about 25 m down the access road. The box is about 50 × 37 px. Version 1 did not detect it there.
- At that range a few pixels of foot-point error give metres of road error. The track maps 3.2–3.6 m sideways of the van.
- Phase 03 did not join this 0.8 s fragment to the van's group, and its clock offset was 0.25 s wrong.
- Phase 04 then treated the fragment as a second van. It is more than 3 m away, so the duplicate exclusion did not apply.
- Phase 06 found more: in the same frames, camera-east track 1 also covers the van. Track 2's box (about 0.04 × 0.05 of the frame) sits almost entirely inside track 1's box. The detector reported the van twice.

Phase 06 Part D adds conflict rule cv-4: two same-label tracks of one camera with nested boxes are a possible duplicate.
The rule was written after inspecting this case, so the re-run below is not independent evidence. Synthetic tests cover the rule on its own.
With cv-4 the false alarm is gone and the approaching-conflict warning stays (see [phase 06](phase-06-predictive-intelligence/README.md#part-d-results)).

## Known limits

- Simulated footage only. One false alarm and one found conflict are too few to report rates.
- The detector improved, but phase 03 matching and phase 04 warnings did not. Better detections alone do not fix them.
- Mapping uncertainty does not grow with distance or small box size. Far, small detections are treated as precisely as near ones. This made the duplicate box land 3–4 m away. Fix this in road mapping, not by tuning the conflict rule on the evaluation clips.
- The track-alignment residual understates the clock error.
- Camera-west still uses model version 1. Re-running camera-west with version 2 would change the phase 01 results.

## How to run

From `web/`, with the phase 01 data home:

```bash
cd web/scripts/simulated-footage && node render.mjs --scenario normal-traffic,approaching-conflict --variant 1-3 --camera camera-east --jobs 3 --out ../../../../sample-media/simulated-east-training
```

```bash
DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_two_camera_train.py --data-home ../../.athena-data-junction-phase01 --east-training ../../sample-media/simulated-east-training --report ../../artifacts/junction-zero-two-camera/training.json
```

```bash
DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_phase03_east_detection.py --data-home ../../.athena-data-junction-phase01 --footage ../examples/junction-zero/simulated-footage-two-camera --phase01-report ../../artifacts/junction-zero-phase01/report.json --report ../../artifacts/junction-zero-two-camera/east-detection.json --model-key two_camera_model_version_id
```

```bash
DJANGO_DEBUG=1 ../.venv-web/bin/python scripts/junction_two_camera_compare.py --data-home ../../.athena-data-junction-phase01 --footage ../examples/junction-zero/simulated-footage-two-camera --before ../../artifacts/junction-zero-phase03/east-detection.json --after ../../artifacts/junction-zero-two-camera/east-detection.json --report ../../artifacts/junction-zero-two-camera/east-detector.json
```

Then run `junction_phase03_run.py` with `--east-report ../../artifacts/junction-zero-two-camera/east-detection.json`, and `junction_phase04_run.py` on that phase 03 report.

A box that ends exactly at the right or bottom image edge passes the annotation API's exact-decimal check. On SQLite, the database bounds check (`y <= 1 - height`) runs in floating point and can then fail, and the API returns a 500. The training script pulls such boxes in by 1e-6.
