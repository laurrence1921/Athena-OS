# Phase 02 — Incident operations and evidence

**Status:** complete on simulated footage (2026-12-08).
**Required input:** the working candidate, review, and clearance process from phase 01.

Use the [Athena design requirements](../design-requirements.md).

## Result

Repeated observations form one incident with stored evidence, operator decisions, response actions, and confirmed clearance.
The history remains available after reload, retries, and replay.

## What was delivered

### States and actions

The incident states are `needs_review`, `confirmed`, `monitoring`, `clearance_pending`, `dismissed`, and `closed`.
The server validates every change. Code: `web/projects/operations/access_incidents.py`.

| Action | From | To | Needs |
| --- | --- | --- | --- |
| `confirm` | Needs review | Confirmed | – |
| `dismiss` | Needs review | Dismissed | Reason |
| `keep_in_review` | Needs review | Needs review | Reason |
| `record_response` | Confirmed, Monitoring | Monitoring | Response note |
| `mark_clearance_pending` | Monitoring | Clearance pending | Observed clearance in the evidence |
| `resume_monitoring` | Clearance pending | Monitoring | Reason |
| `confirm_clearance` | Clearance pending | Closed | Recording time at or after the observed clearance |
| `acknowledge` | Any open state | Same state | Once for each person |
| `assign` | Any open state | Same state | Responder or team name; an empty name unassigns |
| `note` | Any state | Same state | Note text |

- Phase 01's direct change from confirmed to closed is removed.
- Each accepted action adds one history entry and increases the incident revision by one.
- Each request must send the revision that the operator saw. A stale revision gets HTTP 409, so concurrent decisions cannot overwrite each other.
- Each entry records the operator, the server time, and the recording time as separate values.
- The incident row keeps the current state, assignee, and acknowledgment. The history is append-only.
- The history marks each entry as a rule result, a decision (a state change), a note, or a system entry.
- The assignee is a free-text responder name, not an Athena account. Operations stay private to their owner.

### One incident for each obstruction

An incident lasts until the zone is observed clear.
A stop in the same zone before observed clearance becomes another observation of the same incident.
A stop after observed clearance starts a new incident.
A closed incident never reopens.
A different execution never joins an incident.

`AccessIncidentObservation` stores each observation with its evidence and digest.
A worker retry with the same candidates adds nothing.
A retry with different evidence is refused.

### Replay runs

Each incident shows its run, for example `Run 2 of 2 · 05846da4`.
The detail lists incidents from other runs on the same recording and zone that overlap in time.
They stay separate incidents.

### Evidence and retention

- Source recordings referenced by executions or incidents cannot be deleted.
- `manage.py expire_incident_media [--dry-run] [--now ISO]` removes recording files after the pinned `evidence_retention_days`.
- It removes a file only when every incident on the recording is dismissed or closed.
- It never removes a file with an open incident, training use, or a running execution. It writes a `media_expired` entry to each incident.
- The page shows a plain message when footage is expired or missing. The evidence and history stay visible.

### Repeat evaluation

`GET /api/access-incidents/<id>/reproduce` runs the rule again on the stored detector output, configuration, and zones.
It compares the result with the stored evidence digests and changes nothing.
The page has a **Repeat the rule on stored detections** button.

### Review page

`/junction/incidents` adds these items to the phase 01 page:

- A state filter with **Open** and the six states.
- A response panel that shows only the actions the server allows.
- The history timeline, repeated stops, and related runs.
- The selected playback time in the URL (`?incident=<id>&t=<seconds>`). A reload returns to the same time.

## Verification

- 147 access and role tests pass, including 44 new tests in `tests_access_operations.py`. The 480 tests in the other operation and pipeline suites also pass when run one after the other.
- The phase 01 script `web/scripts/junction_phase01_run.py` drives the new flow through the API: confirm, record a response, mark clearance pending, and confirm clearance.
- The page was checked against the phase 01 run data:
  - Acknowledge, assign, an empty-note refusal, a response, and a stale-revision refusal worked.
  - The repeat check matched the stored evidence.
  - A reload restored the playback time.
- The page was checked in light and dark themes and at 375 px width, with no horizontal scroll.
- A dry run of `expire_incident_media` kept the recordings with open incidents and the recordings within retention.

## Known limits

- The results come from simulated footage only.
- Grouping applies inside one execution. The same real event in two executions stays two incidents.
- Uploading the same video twice makes two recordings, so the run numbers and related incidents do not link them.
- Assignment does not share an incident with another person. Shared operations need a site permission model.
- `expire_incident_media` must be run by an administrator or a scheduler. Nothing runs it automatically.
- The obstruction does not use the crossing-event ledger. It has its own incident and action records.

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
