# Phase 05 — Contextual intelligence

**Status:** implemented on simulated two-camera footage (2026-12-09). See [Evaluation](#evaluation) and [Known limits](#known-limits).
**Required inputs:** mapped observations from phase 03, blocked-access results from phase 01, and incident review from phase 02.

Use the [Athena design requirements](../design-requirements.md).

## Result

The recorded junction view identifies emergency vehicles.
It shows why each stopped vehicle is stopped: moving, normal queue, queue behind an obstruction, obstruction, or blocked access.
Each state shows its evidence and its unknown cases.
An operator still decides whether a stop is permitted.

## What was delivered

### Inputs

- SUMO scenarios `signal-queue`, `growing-queue`, `ambulance-traffic`, `ambulance-blocked`, `junction-zero-full`, and `junction-zero-full-failed` in `examples/junction-zero/sumo/`.
  `signal-queue` and `growing-queue` run a static signal program. Its timeline is stored in the replay as `signals`.
  Ambulances use `vClass="emergency"` and are 6.0 × 2.3 m.
- The browser renderer draws ambulances with side markings and a light bar that flashes at 2 Hz. Labels record `light_bar_on` per frame.
- Lane geometry `web/projects/static/projects/sumo-replays/lanes.json` (version 1): lane centre lines from the SUMO network, approach, width, stop line, downstream lane, and signal group.
- Lane geometry and the junction configuration are stored as versioned, checksummed records per site (`LaneGeometryVersion`, `JunctionConfigurationVersion`). A new upload makes a new version. An identical upload returns the existing one.

### Emergency vehicles

- The detector has a third label, `ambulance` (`scripts/junction_phase05_train.py`).
- `operations/emergency.py` (rule `junction-emergency-1`) classifies each phase 04 vehicle from its detector boxes and an optional light-bar check:
  - `unknown` when it is seen for less than 1 s, its median box is under 20 px high, or it is seen only from behind without a flashing light bar;
  - `emergency` when at least half of its boxes are labelled `ambulance`, or more than a fifth are and the light bar flashes;
  - `unknown` when the labels disagree (more than a fifth but less than half `ambulance`), or a light bar seems to flash on a vehicle the detector does not call an ambulance;
  - `not_emergency` otherwise.
- The light-bar check reads the stored recording and measures the brightness of the top of the box. A change at 2 Hz (± 0.6 Hz) over at least 1 s counts as flashing. A light bar that is not seen flashing does not count against an ambulance label, because it can be switched off.
- An emergency vehicle stopped in the access zone keeps its `blocked_access` candidate. The incident gets a "likely permitted" suggestion. The operator still decides.

### Queue and obstruction states

`operations/queue_rules.py` (rule `junction-queue-1`) gives each vehicle one of:
`moving`, `normal_queue`, `queued_behind_obstruction`, `obstruction`, `blocked_access`, or `unknown`.

- A vehicle is stopped after 1 s below the stop speed. Speed comes from phase 04 trajectories only.
- A queue is a chain of stopped vehicles in one lane with gaps of at most 8 m.
- The head of a queue is:
  - `normal_queue` at a red or amber signal within 5 m of the stop line, or behind slow traffic within 8 m;
  - `obstruction` after 5 s stopped with at least 20 m of visible, clear lane ahead and no red signal;
  - `blocked_access` when it is stopped in a protected zone (the phase 01 rule);
  - `unknown` when the signal state is unknown, the lane ahead is outside every camera's calibrated region, or the vehicle is between lanes.
- Vehicles behind a head take its state (`queued_behind_obstruction` behind an obstruction or a blocked access).
- A state change needs 1 s of hysteresis.
- Each obstruction episode records its head, the clear lane ahead, the vehicles behind it, and the raise time.

### Records and API

- `QueueAnalysis` stores the inputs and their checksums, every frame of states, the episodes, and the emergency classification. Repeating the same request returns the same record.
- Obstruction episodes become `lane_obstruction` incidents through the phase 02 review process.

| Method | Path | Purpose |
| --- | --- | --- |
| GET, POST | `/api/junction/lane-geometries` | List or add a lane geometry version |
| GET, POST | `/api/junction/configurations` | List or add a junction configuration version |
| GET, POST | `/api/junction/queue-analyses` | List, or run on a match set with a lane geometry and an optional signal record |
| GET | `/api/junction/queue-analyses/<id>` | The stored analysis |
| GET | `/api/junction/queue-analyses/<id>/at?t=` | States at one time, using only inputs up to that time |

### Pages

- `/junction/recorded` has a "Lane states and forecasts" section.
  The canvas draws each queue along its lane, a ring per vehicle state, and an emergency-vehicle marker.
  The section lists each vehicle's state with its reason, and each queue with its length in vehicles and metres. It works without the canvas.
- `/junction/incidents` shows the head, the clear lane ahead, and the queue behind a `lane_obstruction`.
  A blocked access by an emergency vehicle shows the "likely permitted" suggestion.

## Plan as written

### Starting point

- The detector identifies car, van, truck, bus, and motorcycle (`VEHICLE_LABELS` in `web/projects/operations/access_rules.py`).
- No emergency vehicle class exists. The blocked-access rule cannot tell an authorized vehicle from any other.
- The blocked-access rule separates moving vehicles from vehicles stopped in a protected zone.
- No rule identifies a queue. A queued car and a broken-down car give the same result.
- The SUMO network has no traffic signal. A normal queue at a signal cannot occur yet.

## Part A — Emergency vehicles

### Inputs

1. Add an `emergency` vehicle type to the SUMO scenarios (`vClass="emergency"`, ambulance size about 6.0 × 2.3 m).
2. Render ambulances with the [GPU renderer](../../simulation.md#realistic-footage-on-a-gpu-machine). It already draws a procedural ambulance (kind `ambulance`) with side markings and a flashing light bar. A licensed ambulance model can replace it.
3. The light bar flashes twice per second. Its phase is recorded per vehicle in each `.render.json`.
4. Render training clips from both cameras with ambulances moving, stopped in the access zone, and queued.
5. Keep held-out variants for evaluation, as in the [two-camera training](../two-camera-training.md).

### Implementation procedure

1. Add the label `ambulance` to the training labels and to `VEHICLE_LABELS`.
2. Train a new model version in the same Athena project. Keep the previous version for comparison.
3. Store the model version with each execution.
4. Optionally, add a light-bar check: brightness change in the upper box area at the configured rate over at least 1 s.
5. Combine the detector label and the light-bar check into one result: `emergency`, `not_emergency`, or `unknown`.
6. Use `unknown` when the vehicle is too small, too short-lived, or seen only from behind.
7. An ambulance in a protected zone still becomes a blocked-access candidate.
8. Mark that candidate as "likely permitted: emergency vehicle", with the evidence.
9. Offer **Dismiss as permitted** as the suggested action. Do not dismiss automatically.
10. Record the suggestion and the operator decision separately.

A detector label does not prove that a vehicle is on an emergency call.
A vehicle with similar markings can be misidentified.

## Part B — Queue and obstruction states

### Inputs

1. Add a signal (`tlLogic`) at the junction to the SUMO network.
2. Add a scenario `signal-queue`: cars queue at a red signal, then leave on green.
3. Keep `car-breakdown` as the obstruction case: two cars queue behind the failed car.
4. Define the lanes in road coordinates: centre line, width, travel direction, and stop line.
5. Store the lane geometry as a versioned record, like calibration.

### Definitions

- **Stopped:** speed below 0.5 m/s for at least 1.0 s, from the phase 04 trajectory estimate.
- **Queue:** two or more stopped vehicles in one lane. Each vehicle is within 8 m (front to rear) of the vehicle ahead.
- **Head:** the first vehicle of a queue in the travel direction.
- **Queue length:** the number of vehicles, and the distance from the head front to the last rear, in metres.

### Head classification

Classify each queue head in this order:

| Condition | State |
| --- | --- |
| Head is in a protected zone for `obstruction_seconds` | `blocked_access` (phase 01 rule) |
| Head is within 5 m of a stop line while the signal is red | `normal_queue` |
| Head is within 8 m of a moving or slow vehicle ahead | `normal_queue` (slow traffic) |
| Head has clear lane ahead for 20 m and is stopped for more than `obstruction_seconds` | `obstruction` |
| Signal state is unknown, or the lane ahead is not visible | `unknown` |

Vehicles behind an `obstruction` or `blocked_access` head are `queued_behind_obstruction`.
Vehicles behind a `normal_queue` head are `normal_queue`.

### Implementation procedure

1. Add a module `web/projects/operations/queue_rules.py`, version `junction-queue-1`.
2. Use the phase 04 trajectory estimates as inputs. Do not estimate speed again.
3. Assign each estimate to a lane by position and direction. A vehicle between lanes is `unknown`.
4. Read the signal state from the scenario record. Real signal data is outside this phase.
5. Apply hysteresis: a state starts after 1.0 s and ends after 1.0 s of the new state.
6. An `obstruction` head becomes an `AccessIncident` of the new kind `lane_obstruction`.
7. Reuse the phase 02 review, response, clearance, and history process without changes.
8. Store the inputs, lane geometry version, signal state, thresholds, and rule version with each result.
9. Add `GET /api/junction/queue-analyses/<id>/at?t=`. It returns each lane's queues, each vehicle's state, and the reason. Nothing after `t` is used.

## Pages

- On `/junction/recorded`:
  - Show each vehicle's state as a label and a color. Do not use color alone.
  - Outline each queue along its lane, with its length in vehicles and metres.
  - Mark emergency vehicles with a distinct icon and the label "Emergency vehicle (detected)".
  - The legend names each state.
- The state list works without the canvas. It shows each queue, its head state, and the reason.
- On `/junction/incidents`, a `lane_obstruction` shows the head, the clear lane ahead, the queue behind it, and the footage.

## Code structure

Keep the queue rule separate from the access and conflict rules.
Use phase 04 trajectories as the only source of speed.
Keep lane geometry and signal state as versioned inputs.
Keep rule calculations outside rendering code.

## Completion checks

- Ambulance detection reports precision and recall on held-out clips, per camera and per scenario.
- Results report how often an ambulance is labelled as a van, and the reverse.
- An ambulance in the access zone gives a candidate with the "likely permitted" suggestion, not an automatic dismissal.
- Tests cover a red-signal queue, a slow-traffic queue, a breakdown with followers, a single stopped vehicle, and a vehicle between lanes.
- `signal-queue` gives `normal_queue` and no incident.
- `car-breakdown` gives one `obstruction` and two `queued_behind_obstruction` vehicles.
- `blocked-access` and `permitted-stop` keep their phase 01 results.
- Results are scored against reference labels from SUMO, with false and missed states.
- Unknown signal state or hidden lane gives `unknown`, not `normal_queue`.
- States are readable in both themes and without the canvas.
- Existing phase 01–04 and people-counting checks still pass.

## Outside this phase

Real signal controller data, siren audio, and real ambulance footage remain outside this phase.
Queue growth prediction is in [phase 06](../phase-06-predictive-intelligence/README.md).
