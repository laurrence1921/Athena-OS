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

The `junction-zero-full-failed` and `signal-queue` renders, single-camera variants and training renders are not
included. Regenerate any of them with `web/scripts/simulated-footage/render.mjs`.

## `demo/`

- `Junction_Zero_Highlights_Natural_5G.mp4`: final highlights video (all five scenarios, narrated).
- `Junction_Zero_Highlights_Natural_5G.srt`: its subtitles.

It was produced from screen captures of the running console (`/junction/simulation` and the incident review) plus a
synthetic narration voice.
