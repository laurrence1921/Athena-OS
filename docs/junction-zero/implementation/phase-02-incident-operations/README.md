# Phase 02 — Incident operations and evidence

Status: planned. Dependency: the working phase 01 candidate/review loop. Follow [Athena design requirements](../design-requirements.md).

## Outcome

Repeated observations form a coherent incident with durable evidence, operator decisions, response actions and confirmed clearance. The incident history remains understandable after reload, retries and replay.

## Implementation tasks

1. Formalize the minimal phase 01 incident model. Keep its current state separate from an append-only action history. Use a dedicated incident/action schema unless a deliberate, compatible ledger extension is justified; the existing ledger validates crossing event kinds.
2. Define server-validated transitions: needs review to confirmed or dismissed; confirmed to monitoring after response; monitoring to clearance pending on fresh evidence; clearance pending to closed after operator confirmation, or back to monitoring if obstruction persists. An uncertain review stays open.
3. Record acknowledgement, assignment, response notes and review decisions as attributed actions. Store operator action time separately from source recording time.
4. Group repeated observations within the same active episode using source/run, zone, rule and temporal continuity. Keep replay runs separate; document how a later new episode opens after closure.
5. Add authenticated, owner/site-scoped APIs and check permissions on every mutation. Reuse Athena's permission helpers while explicitly enforcing private operation scope.
6. Build the incident list/detail and evidence timeline using Athena components. Link scene selection, source footage and response controls. Preserve seek position and show missing/deleted evidence explicitly.
7. Make rule outputs, manual labels and operator decisions distinguishable. Preserve immutable version references, protect active evidence from accidental cleanup, and define the lifecycle of retained media.
8. Persist enough detector/rule output to rerun comparisons, without treating a new execution as the same incident automatically.

## Likely integration points

`web/projects/models.py` and migrations for incident/action persistence; `operations/ledger.py` as an existing event-contract reference; `operation_views.py`, `execution_views.py` and permission helpers for scope; the replay surface and new feature-local incident views/templates for the UI.

## Verification and completion gate

- Illegal transitions, unauthorized actions and cross-owner incident access are rejected server-side.
- Repeated detections and worker retries do not duplicate the same active incident or action. Replay runs remain distinguishable.
- Concurrent decisions cannot silently overwrite one another; the displayed state agrees with persisted history.
- A closed incident retains its evidence and attributed timeline after restart. Missing media produces an explicit explanation.
- A lost feed or track cannot produce confirmed clearance. An uncertain decision leaves review possible.
- Run the full obstruction-to-response-to-clearance scenario through the actual browser and API in both themes, including keyboard selection and narrow layouts.

## Handoff

Phase 03 attaches mapped positions and reconciled observations to the existing incident evidence. Phase 04 introduces a second rule type without creating a separate operator workflow.
