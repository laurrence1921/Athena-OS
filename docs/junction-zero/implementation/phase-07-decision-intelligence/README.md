# Phase 07 — Decision intelligence

**Status:** implemented on simulated footage (2026-12-09). See [Evaluation results](#evaluation-results) and [Known limits](#known-limits).
**Required inputs:** incidents from phases 01, 04, 05, and 06, and the phase 02 review, response, and clearance process.

Use the [Athena design requirements](../design-requirements.md).

## Result

For each incident, Athena recommends safe and feasible interventions.
Each recommendation states its reason, its expected outcome, and a deadline.
The operator accepts, changes, or rejects it.
Athena then checks the camera evidence against the expected outcome.
It confirms resolution, or it escalates.

## What was delivered

Athena recommends and records. It controls nothing: capabilities are declared in the junction configuration, not connected.

### Playbook and configuration (versioned data)

- `web/projects/operations/data/junction-playbook-1.json` has six entries:

  | Entry | Incident kinds | Needs | Next step if not achieved |
  | --- | --- | --- | --- |
  | Dismiss as permitted after review | blocked access by a likely permitted emergency vehicle | — | — |
  | Divert the emergency vehicle; ask the driver to move | blocked access or emergency access conflict, emergency approaching | loudspeaker | Send security to the access |
  | Ask the driver to move | blocked access | loudspeaker or roadside sign | Send security to the vehicle |
  | Request a tow; show a lane-closed message upstream | lane obstruction | tow service and roadside sign | Call the tow service again; send a traffic officer |
  | Extend the downstream green; hold upstream traffic | queue spillback risk | signal priority | Ask the driver at the queue head to move; divert arriving traffic |
  | Show a slow-down message on the approach | possible conflict | roadside sign | Review the footage; send a traffic officer |

  Each entry states its conditions, safety conditions, severity, expected outcome (metric, hold time, deadline), and next step.
- `junction-config-1.json` declares the junction's capabilities and its emergency destination lane. A new configuration is a new version (`JunctionConfigurationVersion`).

### Recommendation (`operations/recommendations.py`, rule `junction-recommend-1`)

- Matching entries are listed with a status: `recommended`, `unavailable` ("not available at this junction"), or `unsafe` (with the failed safety condition). Unavailable and unsafe options are shown, never hidden.
- Recommended options are ranked by severity, then by deadline.
- Each recommendation shows its reason, expected outcome, and deadline. It is stored (`IncidentRecommendation`) with its inputs and the playbook and configuration versions.
- Without a junction configuration the request is refused (HTTP 409).

### Operator decision

- Accept, change, or reject each recommendation (`RecommendationDecision`).
- Accept and change record the playbook action through the phase 02 review process, normally `record_response`, at the recording time the operator reviewed. On an incident that still needs review, accepting also confirms it. Change needs the changed intervention.
- Reject needs a reason and adds a note. The incident state does not change.
- The deadline runs from the reviewed recording time.

### Verification and escalation (`operations/verification.py`, rule `junction-verify-1`)

- The expected outcome is checked against the later observations: zone clear, queue not growing, queue rear stopped before the zone, or warning ended with observed clearance.
- Results: `achieved`, `not_achieved` (the playbook's next step is shown), `unknown` (no observation for 2 s), or `pending` (time left shown).
- Recording a verification adds a system entry to the incident history (`RecommendationVerification`). It never closes an incident. Closure stays with the operator through the phase 02 clearance check.

### API

| Method | Path | Purpose |
| --- | --- | --- |
| GET, POST | `/api/access-incidents/<id>/recommendations` | The current recommendations, or new ones at a recording time |
| POST | `/api/access-incidents/<id>/recommendations/<rec>/decision` | Accept, change, or reject, with the expected revision |
| GET, POST | `/api/access-incidents/<id>/verify` | Evaluate the expected outcomes, or record the result in the history |

### Pages

`/junction/incidents` has a "Decision support" section on each open incident. "Get recommendations" asks for options at the reviewed recording time.
Each option shows its status, reason, expected outcome, and deadline, with Accept, Change and accept, and Reject.
After a decision, the progress area shows the outcome check and, when it is not achieved, the next step.

## Plan as written

### Starting point

- The operator selects a response manually: acknowledge, confirm, dismiss, or record response.
- Athena does not recommend a response or compare alternatives.
- Clearance is observed, never inferred. Closure needs a reviewed time at or after the observed clearance.
- "Repeat the rule" reproduces the stored evidence.

## Definitions

- **Intervention:** an action outside Athena, for example a tow request or a variable message sign. Athena records it. It does not control traffic.
- **Capability:** an intervention that is available at a junction. A junction configuration lists its capabilities.
- **Expected outcome:** a measurable condition with a deadline, for example "zone clear for 5 s within 120 s".
- **Verification:** the comparison of the expected outcome with later observations.

## Part A — Playbook

### Implementation procedure

1. Add a versioned playbook file, `junction-playbook-1`. Each entry has:
   - the incident kind and conditions;
   - the intervention;
   - the required capabilities;
   - safety conditions;
   - the expected outcome and deadline;
   - the next step if the outcome is not observed.
2. Start with these entries:

| Situation | Intervention | Expected outcome |
| --- | --- | --- |
| `blocked_access`, driver may be present | Ask the driver to move (loudspeaker or roadside sign) | Zone clear within 60 s |
| `blocked_access`, emergency vehicle approaching | Divert the emergency vehicle; ask the driver to move | Diversion acknowledged; zone clear within 60 s |
| `lane_obstruction` (breakdown) | Request a tow; show a lane-closed message upstream | Upstream queue stops growing within 90 s; lane clear within the tow time |
| `queue_spillback_risk` | Extend the downstream green; hold upstream traffic | Queue rear stops before the zone within 30 s |
| `possible_conflict` | Show a slow-down message on the approach | Warning ends with observed clearance within 10 s |
| Likely permitted emergency vehicle | Dismiss as permitted after review | No action required |

3. Add a junction configuration with its capabilities, for example `variable_message_sign`, `signal_priority`, `loudspeaker`, `tow_service`.
4. Store the configuration as a versioned record.

## Part B — Recommendation

### Implementation procedure

1. Add a module `web/projects/operations/recommendations.py`, version `junction-recommend-1`.
2. For each open incident, select the playbook entries that match its kind and conditions.
3. Remove entries whose capabilities are not available. Show them as "not available at this junction".
4. Remove entries whose safety conditions fail. State which condition failed. Examples:
   - Do not extend a green when the phase 04 rule warns of a conflict on that approach.
   - Do not hold upstream traffic when the hold queue would reach another protected zone (phase 06 forecast).
5. Rank the remaining entries by severity, then by expected time to resolution.
6. Show the reason for each recommendation: incident evidence, matched conditions, and the playbook entry.
7. Store each recommendation with its inputs, playbook version, configuration version, and rule version.
8. Never apply an intervention automatically.

### Optional — Simulated comparison

1. For the top candidate interventions, run the matching SUMO scenario from the incident time with each intervention applied.
2. Compare the queue length, time to clearance, and conflict count.
3. Show the comparison as simulated estimates, separate from camera measurements.
4. Mark the comparison unavailable when no SUMO model of the junction exists.

## Part C — Operator decision

1. Add a recommendation panel to the incident page.
2. The operator can accept, change, or reject each recommendation, with a reason.
3. An accepted recommendation creates a phase 02 `record_response` action. The action references the recommendation.
4. Record the source time, processing time, and operator action time separately.
5. Store the deadline from the operator action time.

## Part D — Verification and escalation

1. Add a module `web/projects/operations/verification.py`, version `junction-verify-1`.
2. After each accepted recommendation, evaluate its expected outcome against later observations.
3. Results:
   - `achieved`: the outcome is observed before the deadline. Offer clearance review.
   - `not_achieved`: the deadline passes without the outcome. Offer the next playbook step.
   - `unknown`: the evidence is stale or missing. Ask the operator to check the footage.
4. Use the existing observed clearance. A verification result never closes an incident by itself.
5. Show the expected outcome, the measured value, and the time left.
6. Record each verification result in the incident history.

## Pages

- On `/junction/incidents`:
  - A recommendation panel shows ranked recommendations, their reasons, and unavailable or unsafe options with the reason.
  - Accepted recommendations show a progress line: expected outcome, measured value, and deadline.
  - `not_achieved` shows the next step as the primary action.
- On `/junction/recorded`, the selected incident shows its recommendation state.
- All recommendation content works without the canvas.

## Code structure

Keep the playbook and junction configuration as versioned data, not code.
Keep recommendation, verification, and incident records separate.
Reuse phase 02 actions for operator decisions.
A recommendation never changes a measured state or an incident state by itself.

## Evaluation

1. Add a SUMO scenario `junction-zero-full`:
   - a van blocks the access;
   - a queue grows behind a breakdown;
   - an ambulance approaches.
2. Run the complete process: detection, forecast, recommendation, operator acceptance, changed observations, verification, and closure.
3. Add a second run where the intervention fails. Check that escalation occurs at the deadline.
4. Report each recommendation, the decision, the verification result, and the times.

## Completion checks

- Tests cover each playbook entry, a missing capability, a failed safety condition, and no matching entry.
- Tests cover `achieved`, `not_achieved` with escalation, and `unknown` from stale evidence.
- A recommendation is never applied without an operator action.
- An unsafe option is shown with its failed condition, not hidden.
- The full demonstration keeps recommendations, decisions, verification results, and closure after restart.
- Simulated comparisons, if added, stay visually distinct from camera measurements.
- Recommendation pages work in both themes, at narrow width, and with the keyboard.
- Existing phase 01–06 and people-counting checks still pass.

## Outside this phase

Direct control of signals or signs, dispatch system integration, and validated live 5G performance remain outside this phase.
A recommendation supports an operator decision. It does not replace it.
