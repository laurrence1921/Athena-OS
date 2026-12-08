# Junction Zero SUMO scenarios

These local scenarios generate vehicle trajectories for Athena's junction replay.
The browser applies demonstration rules to the prepared trajectories.
No camera, AI detector, or live TraCI connection supplies these positions.

## Files

```text
network/
  junction.nod.xml       # Shared node positions
  junction.edg.xml       # Shared roads, priorities, lanes, and speeds
  junction.net.xml       # Generated network
scenarios/
  normal-traffic/
  blocked-access/
  permitted-stop/
  approaching-conflict/
  car-breakdown/
```

Each scenario folder contains `scenario.sumocfg`, `routes.rou.xml`, and `metadata.json`.
The current configurations use seed 42, a 0.2-second step, and a 60-second duration.

## Generate the replays

Run this command from the Athena checkout:

```bash
.venv-sumo/bin/python web/scripts/generate_sumo_scenarios.py
```

The isolated environment uses `eclipse-sumo==1.29.0`.
See the [simulation guide](../../../docs/junction-zero/simulation.md#generate-the-sumo-replays) for installation.

The generator writes browser scenes and `manifest.json` under `web/projects/static/projects/sumo-replays/`.
Raw FCD, trip, and collision output goes to `../artifacts/sumo/` by default.
The manifest records the engine version, seed, step size, sample counts, trips, collisions, and source hashes.
The source hash includes the generated network, configuration, routes, and metadata.

## Edit a scenario

1. Change vehicle `depart` times or stop `duration` in `routes.rou.xml`.
2. Update the title, description, and chapter times in `metadata.json`.
3. Regenerate the replays.
4. Run the replay tests.
5. Check the changed scenario in Athena.

Keep vehicle entries ordered by departure time.
The exporter reads each configured vehicle ID and type from the routes file.
Optional `vehicle_labels` in metadata give the vehicles readable names.
Use `incident_vehicle_id` to select the initial incident marker reference.
Changing the shared node or edge files affects all scenarios.
The generator rebuilds `junction.net.xml` after those changes.

The `permitted_vehicle_ids` list is Junction Zero demonstration policy.
It does not change SUMO traffic permissions, vehicle motion, or priority.
A permitted vehicle still occupies the protected zone.
SUMO's `passenger` class alone does not grant a demonstration stop permit.

A new scenario also needs registration in the generator's `SCENARIOS` list and the web module's `_SUMO_SCENARIOS` whitelist.
It needs matching tests and generated output.
Copying a JSON file into the output folder is insufficient.

## Coordinate conversion

[SUMO FCD coordinates](https://sumo.dlr.de/docs/Simulation/Output/FCDOutput.html) locate the center of the front bumper.
The exporter converts that position to the vehicle center with half the vehicle length.
It then translates the junction origin and maps the ground plane into Three.js X/Z coordinates.
The scene stores headings in radians.

## Checks

```bash
npm run test:simulation --prefix web/scripts/twin-viewer
```

The tests use actual generated traces for normal traffic, blocked access, permitted stopping, and an approaching conflict.
They check replay data, rule results, source references, and local review transitions.
In the current approaching replay, select the **Approach** chapter at 3 seconds to inspect a proximity warning.
The warning interval is approximately 0.4–4.8 seconds.
SUMO can avoid a collision through yielding after the warning.

The breakdown case has one immobilised car, 20 passing cars, and two cars queuing behind it.
Its three unfinished trips remain occupied at the replay end.
The manifest counts completed trips and vehicles still active at the end separately.
The browser holds the last sample for those active vehicles. It does not treat the replay end as clearance.
