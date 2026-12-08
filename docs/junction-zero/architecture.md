# Junction Zero architecture

This is the **proposed complete architecture**, grounded in Athena's existing source. The implementation phases have not been built. The console currently runs locally; that is not evidence of a working traffic detector.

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

Dismissal and confirmed clearance are distinct terminal outcomes; both retain attributed action history and evidence. A new observation can continue monitoring or open a new incident episode under explicit grouping rules. Recorded playback never implies a live camera service.

## What Athena already supplies

| Boundary | Existing foundation | Junction Zero work |
| --- | --- | --- |
| Sources | Private recording imports, checksums and source timelines | Select and label useful traffic footage; align multiple camera clocks |
| Processing | Durable executions, compatible detector path and per-camera tracking | Vehicle recipe/model, protected-access rules, mapping, reconciliation and conflict estimation |
| Evidence | Version pins, replay surfaces, execution results and crossing ledger | Incident evidence schema, action history, grouping and clearance transitions |
| Interface | Django shell, design tokens, shared controls and Three.js preview | Isometric junction, observation snapshots and connected incident/evidence panels |
| Model lifecycle | Reviewed data, snapshots, training, evaluation and model approval | Representative vehicle data and validated binding to the new operation recipe |

## Runtime and data boundaries

The Django web process authenticates requests, validates configuration, queues work, and serves scene/evidence/incident APIs. Background workers perform decoding, model execution and rule evaluation. SQLite and private local media storage are sufficient for the initial local prototype; later deployment storage choices are separate decisions.

Runs pin the recording, model, geometry and rules; mapped runs also pin calibration and time alignment. Observation records retain source/run/session/track identifiers, source time, image coordinates, quality and provenance. Mapped records add road coordinates and common time. Incident actions use operator action time and attribution. Scene snapshots are derived views of this persisted evidence.

The browser renders a prepared road scene in orthographic isometric projection and exposes the same incident information through text and footage panels. It does not determine hazards. Camera pose, zoom, and rendering frame rate cannot alter rule results. Early phase 00 fixtures remain labelled until mapped observations replace them.

Feedback enters a reviewable dataset candidate. Training and evaluation produce a candidate model, and explicit human approval is required before a new binding uses it. Operator review never silently retrains or replaces the active model.

## Phase ownership

- **00:** Athena-compatible isometric scene, controls and illustrative data boundary.
- **01:** One-camera vehicle inference, protected access checks, evidence and minimal review/clearance.
- **02:** Durable incident grouping, response actions, permission checks and history.
- **03:** Road-plane calibration, common time, multi-camera reconciliation and connected scene snapshots.
- **04:** Explainable trajectory/conflict estimates using that shared view and incident workflow.

See the [phase index](implementation/README.md) and [design requirements](implementation/design-requirements.md) for tasks and acceptance gates. The proposed 5G gateway concerns future camera connectivity; recorded inputs do not validate its performance.
