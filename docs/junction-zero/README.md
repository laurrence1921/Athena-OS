# Junction Zero with Athena-OS

Junction Zero is a hackathon prototype for **Safer Urban Mobility and Incident Detection**.
The current demonstration uses scripted paths and SUMO traffic replays.
The planned camera workflow will use recorded footage of a hospital access junction.
The first function detects vehicles that block protected access.
A later function estimates possible conflicts between vehicle paths.
An operator reviews the evidence, records a response, and confirms clearance.

Athena-OS supplies useful components for this work.
These components include video storage, geometry, models, workers, and review tools.
Junction Zero needs new vehicle settings, incident rules, incident records, and a connected junction view.
The complete Junction Zero system is not available yet.

## Documents

- [Integration plan](integration.md): existing components and required changes.
- [Phase plans](implementation/README.md): tasks, required inputs, and completion checks for each phase.
- [Architecture diagram](architecture.md): system components and data flow.
- [Simulation and SUMO replays](simulation.md): scenarios, generation, rules, playback, and local review.
- [Local development](local-development.md): installation and startup with uv.
- [Writing guide and terms](writing-guide.md): language rules and technical terms for these documents.

## Source and status

The source review used Athena-OS **1.13.0** on 8 December 2026.
The base commit is `1f537917edb96501c027a0c4e0f9543dad23de13`.
The planning chat is **Junction Zero — Hackathon Planning**.
Phase 00 now provides the isometric display with example data.
The current demonstration supports a scripted simulation and five generated SUMO replays.
Phases 01–04 still describe proposed functions.
The display does not prove detection accuracy.

## Demonstration

The planned demonstration has five events:

1. A van blocks hospital access.
2. Another vehicle approaches the van.
3. The system reports a possible conflict.
4. An operator reviews the evidence and records a response.
5. The operator confirms clearance after conditions change.

The first detection phase uses one recorded camera to detect blocked access.
Later phases add shared camera mapping and conflict estimates.
An earlier display phase provides a junction view with example data.
The display must identify this example data.

The default junction view uses **isometric orthographic projection**.
All screens use the existing Athena design.
This includes the page layout, navigation, controls, fonts, colors, and light and dark themes.

The default demonstration uses browser-based paths and simple rules.
The scenario selector also loads five SUMO-generated traffic replays.
Simulations of alternative operator responses remain outside its scope.
A proposed 5G connection could connect cameras where cables are not practical.
A recorded-video demonstration does not measure 5G performance.

## Workspace

The parent workspace contains the Athena checkout and a separate data folder.
Other hackathon files can use separate folders beside the checkout.
These documents are inside the Athena checkout on a separate Git branch.
Work remains local until the user requests otherwise.

The local console passed its health checks.
The new Junction Zero page is available at `/junction` after sign-in.
The interactive demonstration is available at `/junction/simulation`.
It includes the example road scene, selection, zoom, pan, reset, and a text alternative.
Real camera detection, persistent incident records, and shared camera mapping remain planned.
The simulation demonstrates local rules and browser-session review without creating operational records.
