# Junction Zero integration with Athena-OS

## Decision

Phase 00 provides the isometric example view inside Athena.
The detection and incident functions below remain planned.

Use the existing Athena Django application for the first detection phase.
Reuse its sign-in controls, private video storage, geometry versions, model bindings, job records, and review tools.
Add a Junction Zero process for traffic incidents.

The earlier brief proposed a separate FastAPI service and React application.
The initial Athena extension does not need these components.
Keep detection rules and incident rules in separate modules with defined inputs and outputs.
These interfaces permit a separate service or interface later.

The default junction view uses isometric orthographic projection.
Every screen follows the existing Athena design.

See the [phase plans](implementation/README.md), [design requirements](implementation/design-requirements.md), and [architecture diagram](architecture.md).
Technical terms have definitions in the [writing guide](writing-guide.md).

## Existing components and required changes

| Function | Existing Athena component | Required change |
| --- | --- | --- |
| Configure a junction | Sites, sources, MP4 imports, source views, counting lines, four-corner bays | Add protected zones and vehicle rules |
| Detect vehicles | Recorded-frame inference, model bindings, artifact and label checks | Add a vehicle recipe and a compatible model |
| Track vehicles | Repeatable matching within one camera session | Evaluate vehicle tracking on the selected footage |
| Map camera observations | Image coordinates and a local scale reference | Add road-plane mapping, common time, and matching between cameras |
| Detect blocked access | Vehicle-to-bay matching and occupancy states | Add stop duration, visibility checks, and protected-access rules |
| Estimate conflicts | Track observations with timestamps | Add path estimates, conflict rules, and uncertainty |
| Review incidents | Execution results, replay tools, reviewed examples, crossing ledger | Add incident records, response actions, and clearance checks |
| Display the junction | Example 3D scene and local model viewer | Connect positions, zones, incidents, and estimated paths |

The current operation adapter accepts only the `people_counting` recipe.
That recipe requires the `person` label.
Vehicle detection needs changes to this contract.

## Proposed data flow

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

The first detection phase uses the protected-zone branch.
Later phases add shared mapping and conflict estimates.
Detector results, reference labels, and operator decisions remain separate.

## Required implementation changes

### Vehicle recipe and inference

The [operation detector adapter](../../web/projects/operations/inference.py) supports only `people_counting`.
The [RecipeVersion model](../../web/projects/models.py) also limits the recipe keys.
The new recipe needs changes to creation, validation, model binding, configuration, and execution.
A model with vehicle labels alone does not create a vehicle operation.

The [execution module](../../web/projects/operations/executions.py) can run a bound model on recorded frames.
It then tracks detections and calculates crossing events.
Without a model binding, it can compare manual reference events with the same reference events.
This reference replay checks the software connections.
It does not detect incidents.

The adapter normally selects six frames.
It also has a policy for all recorded frames.
A small sample can miss a short obstruction or an approaching vehicle.

1. Select an explicit frame policy.
2. Show the selected policy in the result.
3. Keep the source timestamps.
4. Measure gaps before you report detection times.

A frame-drop policy for recorded analysis does not provide continuous RTSP execution.

### Protected zones

The [parking module](../../web/projects/operations/parking.py) matches vehicle footprints to bays.
It also supplies occupancy delays and unknown states for unclear or stale evidence.
A protected access zone needs its own traffic rule.
It is not an ordinary parking bay.

A blocked-access candidate needs sufficient evidence that a vehicle occupies a protected zone for a configured duration.
A claim that the vehicle has stopped also needs a motion measurement over time.
The rules must distinguish passing traffic, permitted stops, obstructions, and zones with insufficient visibility.
A missing detection does not prove clearance.

Store the rule thresholds, vehicle labels, zone geometry, and rule versions with the execution.
These records must support later explanation and replay.

### Incidents and operator actions

The [event ledger](../../web/projects/operations/ledger.py) accepts crossing event types.
Its duplicate check applies within one execution.
It does not supply a complete incident process.
It does not combine the same incident across separate replay runs.

The proposed incident states are:

- Needs review.
- Confirmed.
- Dismissed.
- Monitoring.
- Clearance pending.
- Closed.

Acknowledgment and assignment are separate actions.
Each action needs an operator and a timestamp.
[Phase 02](implementation/phase-02-incident-operations/README.md) defines the proposed state changes.

Each incident needs references to its site, recordings, source time ranges, protected zone, models, and rules.
It also needs the supporting detections, tracks, and operator actions.
The current incident state can change.
The action history keeps previous entries.

Use a separate incident event table or a compatible extension to the ledger.
Do not store obstruction events in crossing fields.
Group repeated observations of one active incident.
Keep separate replay executions identifiable.

Clearance needs current evidence and operator confirmation.
Stale footage or a lost track leaves the result uncertain.

### Shared junction and 3D view

The [calibration module](../../web/projects/calibration.py) supplies an approximate local linear scale.
It does not supply perspective mapping to a road plane.
The [tracker](../../web/projects/operations/tracking.py) does not match vehicles between cameras or sessions.

1. Calibrate each fixed camera against the prepared road plane.
2. Align the recording clocks.
3. Record the uncertainty of each mapped observation.
4. Match overlapping observations before you count them as one vehicle.
5. Keep references to the source footage.

The 3D scene uses a prepared road model.
Camera observations supply estimated vehicle positions in that model.
The system does not construct the road model by joining video images.
The current Athena viewer has no connection to these observations.

The default display uses an orthographic camera.
Its isometric orientation has a 45-degree azimuth and an elevation of approximately 35.264 degrees.
The camera points at the junction center.
Initial load and **Reset view** use this orientation and framing.
Zoom changes the view area without perspective distortion.
Equal-size objects keep the same projected size at different depths.

Display projection and camera-to-road calibration are separate calculations.
An early scene can use example vehicle positions before calibration is available.
The display must identify these positions as examples.

When recorded observations are available, show their source time and age.
Keep unknown states visible.
Use different styles for observed positions and estimated paths.

### Extension interfaces

The SDK supplies a [ModelAdapter](../../sdk/python/athena_sdk/interfaces/adapter.py) and a [DomainPack](../../sdk/python/athena_sdk/interfaces/domain_pack.py).
These interfaces define model inputs, findings, policies, and actions.
They do not register a Django operation recipe or create an incident screen.
The console backend registry and the SDK adapter API are separate interfaces.

## Build sequence and acceptance criteria

| Phase | Result | Required checks |
| --- | --- | --- |
| 00 | Isometric scene inside Athena | Check initial view, reset, controls, themes, narrow screens, text alternative, and example-data labels |
| 01 | Recorded blocked-access detection | Check actual model output, source evidence, passing traffic, permitted stops, review, and clearance |
| 02 | Incident response and history | Check grouping, unknown states, operator identity, timestamps, and response records |
| 03 | Shared camera mapping | Measure position and clock errors; test overlapping views and occlusion |
| 04 | Possible-conflict warnings | Measure missed conflicts, false alarms, and warning times; check operator review |

Use representative recorded footage for evaluation.
Measure missed incidents, false alarms, source-time alert delay, and gaps in observation.
Later phases also measure mapping error and warning time before a possible conflict.
Processing speed and incident time in the recording are separate measurements.
A web-server health check does not validate these functions.

## Inputs to select

Implementation needs the following inputs:

- A suitable recording and camera view.
- A vehicle detector with suitable labels and processing speed.
- Protected-zone geometry and stop-duration thresholds.
- Rules for permitted stops.
- Prepared junction geometry and camera reference points.

## Review limits

This assessment comes from source inspection.
The review did not run vehicle inference or the repository test suite.
Some overview documents describe recorded execution as a placeholder.
The source contains both actual detector execution and reference replay.
Check each execution result and its source records to identify the path that ran.
