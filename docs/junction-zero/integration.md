# Junction Zero integration with Athena-OS

## Decision

Extend Athena's existing Django application and recorded-video operations path for the first milestone. Reuse its authentication, private recording storage, versioned geometry and model bindings, job lifecycle, and review tools. Add a Junction Zero workflow for traffic incidents.

This is a proposed architecture, not a completed integration. A separate FastAPI service and React application were suggested in the planning brief; neither is required to start from Athena. Keep detection and incident logic in modules with explicit inputs and outputs so a separate service or richer frontend can be introduced if the demo needs it.

**Agreed presentation decisions:** the shared junction defaults to an isometric orthographic view, and every screen follows Athena's existing design. See the [phase plans](implementation/README.md), [design requirements](implementation/design-requirements.md), and [complete architecture diagram](architecture.md).

## Workflow fit

| Junction Zero step | Existing Athena foundation | Required extension |
| --- | --- | --- |
| Configure a junction and camera | Sites, sources, recorded MP4 imports, source views, versioned counting lines and four-corner bays | Protected access zones, junction configuration, and suitable vehicle rules |
| Detect vehicles | Recorded-frame detector adapter, approved model bindings, artifact checksum and label checks | Vehicle recipe and model integration; the current operation recipe accepts `people_counting` with `person` labels |
| Track movement | Deterministic association using motion-compensated overlap, scoped to one camera/session | Evaluate vehicle tracking on the chosen footage; replace or extend association if needed |
| Map into a shared junction | Image coordinates and a local linear scale reference | Perspective mapping to a road plane, timestamp alignment, and reconciliation of overlapping camera observations |
| Detect blocked access | Vehicle-to-bay matching, temporal occupancy, and explicit unknown/stale states | Protected-zone obstruction rules, stopping duration, visibility checks, and incident grouping |
| Estimate possible conflicts | Timestamped per-track observations | Road-coordinate motion estimates, projected paths, conflict criteria, and uncertainty handling |
| Alert and review evidence | Execution results, replay diagnosis, reviewed learning examples, and an append-only crossing ledger | Incident records, evidence links, acknowledgement, dismissal, response actions, and clearance review |
| Show the junction | Illustrative 3D scene and browser-local model viewer | Feed observed positions, zones, incident markers, and separately styled projections into the view |

## Proposed execution flow

```mermaid
flowchart TD
    A[Recorded camera footage] --> B[Verified recording and source timeline]
    B --> C[Vehicle detector and per-camera tracking]
    C --> D[Protected-zone occupancy and stopping checks]
    C --> E[Later: road-plane mapping and camera reconciliation]
    E --> F[Later: projected-path conflict estimates]
    D --> G[Incident grouping and evidence references]
    F --> G
    G --> H[Operator reviews footage and location]
    H --> I{Decision}
    I -->|Dismiss| J[Record reason]
    I -->|Uncertain| H
    I -->|Confirm| K[Acknowledge and record response]
    K --> L[Continue observing conditions]
    L --> M[Candidate clearance]
    M --> N[Operator confirms closure]
```

The first milestone follows the protected-zone branch. The later shared-junction branch adds conflict estimates. Detection results, operator decisions, and reference annotations remain distinguishable throughout.

## Implementation boundaries

### Vehicle recipe and inference

The current [operation detector adapter](../../web/projects/operations/inference.py) supports only `people_counting`; [RecipeVersion](../../web/projects/models.py) also restricts supported recipe keys. Extending the demo requires tracing recipe creation, validation, model binding, and execution together. Selecting a model with vehicle classes alone does not create a vehicle operation.

The recorded execution path already runs actual model inference when a compatible model is bound, then tracks detections and derives crossing episodes. Without a model binding, it can compare reference events with themselves. That reference replay is useful for exercising plumbing, but must never be presented as successful incident detection. See [execution orchestration](../../web/projects/operations/executions.py).

Frame policy also matters. The adapter defaults to a small deterministic sample of six frames, and contains an explicit full-recording policy. Sparse sampling can miss a short obstruction or approaching vehicle. Choose and expose the processing policy, preserve source timestamps, and measure gaps before making timing claims. A frame-drop policy in recorded analysis is not proof of a working continuous RTSP service.

### Protected zones and obstruction rules

The [parking module](../../web/projects/operations/parking.py) provides vehicle-footprint matching, occupancy confirmation delays, and unknown states for ambiguous or stale evidence. Reuse those primitives where appropriate, but define protected access as a traffic rule rather than treating it as an ordinary parking bay.

For the first milestone, define a blocked-access candidate from a vehicle occupying a protected zone for a configured duration with sufficient observable evidence. If the UI claims the vehicle is stopped, also establish low motion over time. Distinguish passing traffic, a permitted stop, an obstruction, and an unobservable zone. A missing detection does not prove that access is clear.

Thresholds, vehicle labels, zone geometry, and rule versions should be stored with the execution so an alert can be explained and reproduced.

### Incident records and operator decisions

The existing [event ledger](../../web/projects/operations/ledger.py) validates crossing event kinds, and its idempotency scope is one execution. It is not a general incident response system or a mechanism for deduplicating the same incident across replay runs.

Proposed incident states are **needs review**, **confirmed**, **dismissed**, **monitoring**, **clearance pending**, and **closed**. Acknowledgement and response assignment should be recorded actions with an actor and timestamp. Their exact transition rules remain an implementation decision.

An incident should reference its site, source recordings and time ranges, rule/model versions, protected zone, supporting detections or tracks, and operator actions. Keep operator actions in an append-only history while allowing the incident's current state to change. Decide deliberately whether new detection events extend Athena's ledger or use a separate incident event table; do not put obstruction events into crossing fields.

Deduplicate repeated observations of the same active incident, and keep separate replay executions distinguishable. Clearance needs fresh evidence plus operator confirmation; stale footage or a lost track should leave the result uncertain.

### Shared junction and 3D view

Athena's [calibration module](../../web/projects/calibration.py) explicitly provides a local linear scale approximation, not a perspective homography. Its [tracker](../../web/projects/operations/tracking.py) does not reconcile identities between cameras or sessions.

For the shared junction, calibrate each fixed camera to a prepared road plane, align recording clocks, and represent the uncertainty of mapped observations. Reconcile overlapping observations before counting them as one vehicle. Keep source references so an operator can return from a mapped position to its footage.

The 3D junction is a prepared road model populated by camera-derived observations, not a reconstruction made by stitching video. Athena's current viewer is disconnected from observations; attaching telemetry and incident state is new work. Display observed positions and projected paths differently.

Use an orthographic camera at the standard isometric orientation: 45-degree azimuth and approximately 35.264-degree elevation, looking at the junction centre. The initial view and Reset view restore that orientation and framing. Zoom changes the orthographic view extent rather than introducing perspective. Equal-sized objects at different depths retain the same projected size. Camera-to-road calibration remains a separate computation from this display projection.

An illustrative isometric scaffold can be built before footage mapping; it must state that its vehicle positions are illustrative. Once real observations are connected, show recorded source time and freshness, retain unknown states, and distinguish observed positions from predicted paths.

### Extension interfaces

The SDK exposes a [ModelAdapter](../../sdk/python/athena_sdk/interfaces/adapter.py) and [DomainPack](../../sdk/python/athena_sdk/interfaces/domain_pack.py). They are useful boundaries for inference and policy outputs, but implementing either interface does not automatically register a Django operation recipe, run the console's detector backend, or create the incident UI. The console training backend registry and the SDK adapter API are separate integration paths.

## Build sequence and acceptance criteria

| Milestone | Deliverable | Evidence required before calling it complete |
| --- | --- | --- |
| 0. Isometric visual foundation | Prepared junction scene inside Athena's shell, with zoom, reset, legend, and text alternative | Isometric initial/reset view; both themes and narrow layouts work; illustrative data is labelled; no connected-camera claim |
| 1. Recorded blocked access | One camera, a vehicle model, protected-zone configuration, obstruction candidate, review, and clearance | A labelled clip with an obstruction plus passing traffic or permitted stopping; alert links to actual model output and source footage; operator can dismiss or confirm and then close after clearance |
| 2. Reliable incident workflow | Incident grouping, response actions, evidence timeline, and replay evaluation | Repeated frames do not create duplicate active incidents; uncertain visibility stays uncertain; actions and decisions retain attribution and timestamps |
| 3. Shared junction | Camera-to-road mapping, connected junction view, and overlapping-view reconciliation | Position error measured against reference locations; timing offsets documented; duplicate observations and occlusion tested |
| 4. Possible conflicts | Projected paths with uncertainty and evidence-backed warnings | Labelled conflict/non-conflict examples; false alarms, misses, and timing evaluated; warnings remain estimates requiring review |

Use representative recorded footage and measure missed incidents, false alarms, alert delay in source time, and visibility/coverage gaps. Later measure mapping error and conflict-warning timing. Keep processing speed separate from incident time in the recording. The local web-server health check is not validation of these milestones.

## Questions to settle during implementation

- Which recording and camera view are available, and can they support the hospital-access demonstration?
- Which vehicle detector and labels will be used, and can they run fast enough on the demo machine?
- What protected-zone geometry, stop duration, and permitted-stop exceptions match the scene?
- Which prepared junction geometry and camera correspondences are available for connecting the agreed isometric view to real footage?

## Source inspection limits

This document is based on reading the checked-out source, not on running vehicle inference or the repository's test suite. Some overview documentation understates the recorded inference path as a placeholder; the implementation contains real detector and tracking branches alongside the reference replay fallback. Use the selected execution's actual output and provenance to establish which branch ran.
