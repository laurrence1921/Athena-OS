# Junction Zero architecture

This diagram shows the complete proposed system.
Phase 00 implements the isometric display with example data.
The processing and incident functions in phases 01–04 remain planned.
An additional [simulation mode](simulation.md) demonstrates movement, rules, and local review inside the existing viewer.
Its positions come from scripted paths or prepared SUMO trajectories.
They do not come from the camera pipeline in this diagram.
The local console runs, but vehicle detection has not been demonstrated in this workspace.

## Complete system

```mermaid
flowchart TB
    subgraph Inputs[Recorded sources and versioned setup]
        A[Recorded camera footage]
        B[Verified private recordings and source timelines]
        C[Junction layout, protected zones and rules]
        D[Camera calibration and clock alignment]
        A --> B
    end

    subgraph Processing[Background processing]
        E[Vehicle detector]
        F[Per-camera tracking and qualified observations]
        G[Protected-zone and stopping checks]
        H[Road-plane mapping and cross-camera reconciliation]
        I[Trajectory and possible-conflict estimates]
        E --> F
        F --> G
        F --> H --> I
    end

    subgraph Operations[Incident and evidence services]
        J[Incident grouping and candidate records]
        K[Evidence and version references]
        L[Operator review: confirm, dismiss or investigate]
        M[Acknowledge and record response]
        N[Monitor conditions and candidate clearance]
        O[Operator confirms clearance and closure]
        V[Retained evidence and attributed action history]
        J --> L
        K --> L
        L -->|Confirmed| M --> N
        N -->|Conditions persist or uncertain| N
        N -->|Clearance evidence| O
        O --> V
        L -->|Dismissed with reason| V
    end

    subgraph UI[Athena interface]
        P[Isometric junction and text alternative]
        Q[Source footage and evidence timeline]
        R[Incident list and response controls]
    end

    subgraph Models[Reviewed model lifecycle]
        S[Reviewed examples and versioned dataset]
        T[Training, held-out evaluation and human approval]
        U[Approved model artifact and binding]
        S --> T --> U
    end

    B --> E
    U --> E
    C -. Versioned configuration .-> G
    C -. Conflict parameters .-> I
    C -->|Prepared layout| P
    D -. Versioned mapping and time offsets .-> H
    G --> J
    I --> J
    B --> K
    F --> K
    H --> K
    I --> K
    J --> K
    H -->|Recorded scene snapshots| P
    I -->|Distinct projected paths| P
    J -->|Incident markers| P
    K --> Q
    J --> R
    R -->|Operator decisions| L
    N -->|Continue analysis| G
    N -->|Continue analysis| I
    L -. Reviewed corrections only .-> S
```

Dismissal and confirmed clearance are different final results.
Both results keep the evidence and operator action history.
Grouping rules determine whether a later observation continues an incident or starts a new incident.
Recorded playback is not a live camera service.

## Existing components and new work

| System part | Existing Athena components | Junction Zero work |
| --- | --- | --- |
| Sources | Private recordings, checksums, source timelines | Select traffic footage and align camera clocks |
| Processing | Recoverable jobs, detector execution, tracking within one camera | Add a vehicle recipe, access rules, mapping, camera matching, and conflict estimates |
| Evidence | Version references, replay tools, execution results, crossing ledger | Add incident records, action history, grouping, and clearance states |
| Interface | Django page layout, design tokens, controls, Three.js preview | Add the isometric junction and connected evidence panels |
| Models | Reviewed data, dataset versions, training, evaluation, approval | Add representative vehicle data and a compatible model binding |

## Runtime components

The Django web process checks user identity, permissions, and configuration.
It queues work and serves the scene, evidence, and incident APIs.
Background workers decode video, run models, and evaluate rules.
The first local prototype uses SQLite and private local media storage.
A later deployment can select different storage.

## Data records

Each execution stores exact references to the recording, model, geometry, and rules.
A mapped execution also stores the calibration and clock-alignment versions.

Each observation retains these values:

- Source, execution, session, and track identifiers.
- Source time and image coordinates.
- Data quality and source records.

A mapped observation also contains road coordinates and common time.
An operator action contains its action time and operator identity.
The scene snapshot comes from these stored records.

## Display

The browser displays a prepared road scene with isometric orthographic projection.
Text and footage panels provide the same incident information.
The browser does not determine hazards.
View position, zoom, and display frame rate cannot change rule results.
Phase 00 example data remains identified until mapped observations replace it.

## Model review

Operator corrections enter a dataset for review.
Training and evaluation produce a model candidate.
A person must approve the candidate before a new model binding can use it.
An operator decision does not automatically train or replace the active model.

## Phase responsibilities

| Phase | Responsibility |
| --- | --- |
| 00 | Isometric scene, controls, and identified example data |
| 01 | One-camera vehicle detection, access checks, evidence, review, and clearance |
| 02 | Incident grouping, response actions, permissions, and history |
| 03 | Road calibration, common time, camera matching, and connected scene data |
| 04 | Estimated paths and possible conflicts in the existing incident process |

See the [phase index](implementation/README.md) and [design requirements](implementation/design-requirements.md).
The proposed 5G gateway concerns future camera connections.
Recorded inputs do not measure 5G performance.
