# Writing guide and technical terms

## Style target

The user requested approximately 80 percent Simplified Technical English style.
This is an editing target, not a measured compliance score.
Clear technical meaning takes priority over rigid wording.

Use short sentences and direct instructions.
Give one instruction per sentence where practical.
Prefer active voice and consistent technical names.
Use American English spelling except in exact commands, identifiers, file paths, or interface labels.
Keep related descriptions together.
Keep commands and technical values exact.

The [official ASD-STE100 specification](https://www.asd-ste100.org/assets/files/ASD-STE100_ISSUE9.pdf) is the language reference.
Its sentence limits are 20 words for procedures and 25 words for descriptions.
These documents use those limits as guidance.
The rewrite does not include a complete dictionary-conformance review.

## Technical terms

| Term | Meaning in these documents |
| --- | --- |
| Calibration | Stored measurements that relate a camera view to the road plane |
| Candidate | A result that needs review; use incident candidate or model candidate where the type is unclear |
| Clearance | Evidence that the obstruction or reported conflict no longer applies, subject to operator review |
| Common time | A time reference shared by aligned recordings |
| Confidence | A model score; it does not prove correctness |
| Execution | One recorded processing run with identified inputs and versions |
| Ground plane | The approximate road surface used for position mapping |
| Homography | A perspective transform between image coordinates and a plane |
| Hysteresis | Different entry and exit conditions that reduce repeated state changes |
| Image coordinates | Positions measured within a camera image |
| Incident | A record that groups a suspected event, evidence, decisions, and response actions |
| Isometric view | An angled orthographic view with equal scale along the three principal axes |
| Model binding | A reference to an exact approved model with compatibility checks |
| Observation | A detection or measurement with source and time records |
| Orthographic projection | A projection without the size reduction caused by perspective depth |
| Prediction horizon | The future interval covered by an estimated path |
| Qualified observation | An observation that passes the configured quality checks |
| Recipe | A versioned declaration of an operation type and its parameters |
| Reference label | A manual label used for review or evaluation |
| Road coordinates | Positions in the shared road coordinate system |
| Scene snapshot | Display data for a selected time |
| Source time | A frame or event time within its original recording |
| Stale | Older than the configured period for usable evidence |
| Track | A sequence of associated observations within a defined camera session |
| Vehicle envelope | An assumed or measured space occupied by a vehicle |

Camera reconciliation means matching observations that may describe the same vehicle in overlapping views.
An artifact is a stored model file or another identified output file.
A checksum helps detect changed file bytes.
A held-out evaluation uses data excluded from training.
