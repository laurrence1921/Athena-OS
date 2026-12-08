# Phase 02 — Incident operations and evidence

**Status:** planned.
**Required input:** the working candidate, review, and clearance process from phase 01.

Use the [Athena design requirements](../design-requirements.md).

## Result

Repeated observations form one incident with stored evidence, operator decisions, response actions, and confirmed clearance.
The history remains available after reload, retries, and replay.

## Implementation procedure

1. Extend the initial phase 01 incident model.
2. Store the current incident state separately from the action history.
3. Use separate incident and action records unless a compatible ledger extension has a clear benefit.
4. Validate incident state changes on the server.
5. Record acknowledgment, assignment, response notes, and decisions with the operator identity.
6. Store action time separately from recording source time.
7. Group repeated observations by source, execution, zone, rule, and time continuity.
8. Keep separate replay executions identifiable.
9. Define when a new event starts another incident after closure.
10. Require authentication for incident APIs.
11. Check permissions on every data change.
12. Limit access to the permitted owner and site.
13. Enforce private operation access through Athena's permission helpers.
14. Build the incident list, detail panel, and evidence timeline with Athena components.
15. Connect scene selection, source footage, and response controls.
16. Preserve the selected playback time.
17. Show an explicit message when evidence is missing or deleted.
18. Distinguish rule results, manual labels, and operator decisions.
19. Keep exact references to configuration and model versions.
20. Protect active evidence from accidental cleanup.
21. Define retention rules for stored media.
22. Store enough detector and rule output to repeat the evaluation.

The existing ledger accepts crossing events.
An obstruction needs an appropriate incident record or a deliberate ledger extension.
A new execution does not automatically identify the same real incident.

## Proposed state changes

| Current state | Required condition or action | Next state |
| --- | --- | --- |
| Needs review | Operator confirms the evidence | Confirmed |
| Needs review | Operator dismisses the candidate with a reason | Dismissed |
| Needs review | Evidence remains uncertain | Needs review |
| Confirmed | Operator records a response | Monitoring |
| Monitoring | Current evidence indicates possible clearance | Clearance pending |
| Clearance pending | Operator confirms clearance | Closed |
| Clearance pending | Obstruction continues or clearance is uncertain | Monitoring |

Acknowledgment and assignment remain recorded actions.
The history keeps previous actions when the current state changes.

## Existing code references

| Files | Function |
| --- | --- |
| `web/projects/models.py` and migrations | Stored incident and action records |
| `web/projects/operations/ledger.py` | Existing crossing-event contract |
| `web/projects/operation_views.py`, `execution_views.py`, and permission helpers | API and access patterns |
| Replay component and new incident views | Evidence playback and operator interface |

## Completion checks

- The server rejects invalid state changes and unauthorized actions.
- Users cannot access another owner's private incidents.
- Repeated detections and worker retries do not duplicate active incidents or actions.
- Separate replay runs remain identifiable.
- Concurrent decisions cannot silently overwrite each other.
- The displayed state agrees with the stored history.
- A closed incident retains evidence, operator identities, and timestamps after restart.
- Missing media produces an explicit message.
- A lost feed or track cannot confirm clearance.
- Uncertain evidence remains available for review.
- The complete response and clearance process works through the actual browser and API.
- Both themes, keyboard selection, and narrow screens remain usable.

## Output for later phases

Phase 03 adds mapped positions and matched camera observations to the evidence.
Phase 04 adds a conflict rule to the same incident process.
