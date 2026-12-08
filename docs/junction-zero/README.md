# Junction Zero: building on Athena-OS

Junction Zero is a hackathon prototype for **Safer Urban Mobility and Incident Detection**. It uses recorded camera footage of a hospital access junction to identify blocked critical access and, in a later stage, estimate possible conflicts between vehicle paths. Operators review the evidence, record a response, and confirm clearance.

**Athena-OS provides a foundation, but does not implement this complete workflow.** Its recorded-video, geometry, model, worker, and evidence components can be extended. Junction Zero needs vehicle-specific configuration, incident rules, an operator incident workflow, and a connected junction view.

## Documents

- [Integration and build sequence](integration.md): workflow mapping, architecture, extension points, and demo acceptance criteria.
- [Implementation plans](implementation/README.md): one folder per phase, dependencies, tasks, and completion gates.
- [Architecture diagram](architecture.md): the complete proposed system, evidence flow, and human review loop.
- [Local development with uv](local-development.md): isolated packages and data, startup, and current runtime limits.

## Scope and evidence

This assessment is based on source inspection of Athena-OS **1.13.0**, at base commit `1f537917edb96501c027a0c4e0f9543dad23de13`, on 8 December 2026. The existing planning chat is titled **Junction Zero — Hackathon Planning**. Proposed behavior below is not an implemented capability or a measured accuracy claim.

The planned demonstration is a van blocking hospital access, an approaching vehicle producing a possible-conflict warning, operator review, and eventual clearance. The first implementation milestone narrows that story to one recorded camera and blocked access. Multiple cameras, the shared 3D junction, and conflict estimation remain later milestones within the intended project.

The shared junction view defaults to **isometric orthographic projection**. Junction Zero follows Athena's existing shell, navigation, components, typography, semantic tokens, and light/dark themes. An early visual scaffold precedes the detection milestones; illustrative positions remain clearly labelled until real mapping is connected.

SUMO and hypothetical response simulation are outside the prototype scope. The proposed 5G role is camera connectivity where wired access is impractical; a recorded-video demo does not validate 5G performance.

## Current workspace

The parent hackathon workspace contains the Athena checkout and a separate local data directory. Additional project files can be siblings of the checkout. These documents live inside Athena so they can be versioned on a dedicated branch in the fork.

Only the local console has been started and health-checked. Vehicle inference, incident rules, multi-camera mapping, and operator response have not been demonstrated in this workspace.
