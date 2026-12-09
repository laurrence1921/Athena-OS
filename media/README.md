# Media

All video here is **project-generated simulation** (SUMO traffic plus the browser renderer in
`web/scripts/simulated-footage/`). It contains no real people, number plates or third-party footage, and is released
under the repository licence (Apache-2.0). It is an illustration, not measured field data.

## `clips/`: two-camera renders, one pair per demo scenario

Each scenario has a `camera-west` and a `camera-east` render (variant `v0`, 1280x720) and the exact per-frame
vehicle labels. Scripts read them from a flat folder (`--footage ../media/clips` from `web/`). The east camera
starts 2.0 s later than the west one (see `manifest.json`).

| Scenario | Brief step | Files | Source |
| --- | --- | --- | --- |
| `normal-traffic` | 01 Normal conditions | `normal-traffic.camera-{west,east}.v0.{mp4,labels.json}` | phase 03 renders |
| `growing-queue` | 02 Emerging congestion | `growing-queue.camera-{west,east}.v0.{mp4,labels.json}` | phase 05 renders |
| `blocked-access` | 03 Vehicle stalled | `blocked-access.camera-{west,east}.v0.{mp4,labels.json}` | phase 03 renders |
| `ambulance-blocked` | 04 Ambulance approaching | `ambulance-blocked.camera-{west,east}.v0.{mp4,labels.json}` | phase 05 renders |
| `junction-zero-full` | 05 Coordinated response | `junction-zero-full.camera-{west,east}.v0.{mp4,labels.json}` | phase 05 renders |

Shared files:

- `manifest.json`: clock offsets per scenario, the render list and the 19 ground landmarks used for calibration.
- `reference-points.camera-west.json`, `reference-points.camera-east.json`: landmark pixel positions in each camera
  (the clicks an operator would make when calibrating).

The other simulated camera feeds (extra scenarios, variants, training and evaluation renders) are in
`simulated-feeds/`. Regenerate any of them with `web/scripts/simulated-footage/render.mjs`.

## `simulated-feeds/`

Every other simulated camera feed made for the project, with its labels (`*.labels.json`) and manifests, kept in
the folder layout the pipeline scripts used (`sample-media/<folder>` before). A file byte-identical to one in
`clips/` is not repeated here. All renders are project-generated simulation (Apache-2.0).

- `simulated/`, `simulated-east/`: single-camera scenario renders and variants, including scenarios not in the
  brief (`approaching-conflict`, `permitted-stop`, `car-breakdown`).
- `phase05-two-camera/`: the two-camera `signal-queue` and `junction-zero-full-failed` renders, plus manifest and
  reference points.
- `simulated-east-training/`, `phase05-ambulance-training-east/`, `phase05-ambulance-training-west/`: detector
  training renders.
- `phase05-eval-east/`, `phase05-eval-west/`, `phase05-eval-west-regrow/`: evaluation renders and labels.

## `demo/`

- `Junction_Zero_Highlights_Natural_5G.mp4`: final highlights video (all five scenarios, narrated).
- `Junction_Zero_Highlights_Natural_5G.srt`: its subtitles.

It was produced from screen captures of the running console (`/junction/simulation` and the incident review) plus a
synthetic narration voice.
