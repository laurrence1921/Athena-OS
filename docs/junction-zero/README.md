# Junction Zero with Athena-OS

Junction Zero is a hackathon prototype for **safer emergency access at a hospital junction**.
It builds on Athena-OS 1.13.0 and adds contextual, predictive and decision intelligence on top of vehicle detection:
Observe, Predict, Detect, Assess, then Respond and verify.
The quick-start steps and demo video are in the [top-level README](../../README.md).

## Status

Phases 00-07 are implemented on **simulated** footage (SUMO traffic plus a browser renderer).
The results show that the rules work on simulation. They are not measured field results, and a recorded-video demo
does not measure 5G performance.

| Area | State |
| --- | --- |
| Isometric junction view, scripted demo, ten SUMO replays | Working: `/junction`, `/junction/simulation` |
| Pitch walkthrough of the five demo scenarios | Working: `/junction/pitch` |
| Blocked-access detection, incidents, response, clearance | Working: `/junction/incidents` (phases 01-02) |
| Two-camera mapping and possible-conflict warnings | Working on recordings: `/junction/recorded` (phases 03-04) |
| Emergency vehicles, queue states, forecasts, recommendations | Working on recordings (phases 05-07) |
| Live cameras and real 5G links | Not built |

The five demo scenarios are `normal-traffic`, `growing-queue`, `blocked-access`, `ambulance-blocked` and
`junction-zero-full`. Their two-camera clips are in [`media/clips`](../../media/README.md).

## Documents

- [Integration plan](integration.md): existing Athena components and the changes Junction Zero needed.
- [Phase pages](implementation/README.md): what each phase delivered, its evaluation and its known limits.
- [Architecture diagram](architecture.md): system components and data flow.
- [Simulation and SUMO replays](simulation.md): scenarios, replay generation, rules, playback and local review.
- [Local development](local-development.md): environment, workers, viewer builds and browser checks.
- [Writing guide and terms](writing-guide.md): language rules for these documents.
