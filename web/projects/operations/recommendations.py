"""Junction Zero phase 07: recommend safe, feasible interventions for one incident (pure functions).

For each open incident:

1. Select the playbook entries whose incident kind and conditions match.
2. Entries whose capabilities the junction does not have are shown as ``unavailable`` ("not available at this
   junction"), never hidden.
3. Entries whose safety conditions fail are shown as ``unsafe`` with the failed condition, never hidden.
4. The remaining entries are ``recommended``, ranked by severity, then by expected time to resolution.

Each recommendation states its reason (incident evidence, matched conditions, playbook entry), its expected outcome
and its deadline. Nothing is applied automatically: an operator accepts, changes or rejects each one, and a
recommendation never changes a measured state or an incident state by itself.

The playbook and the junction configuration are versioned data, not code.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

RULE_VERSION = "junction-recommend-1"
DATA = Path(__file__).resolve().parent / "data"
PLAYBOOK_FILE = DATA / "junction-playbook-1.json"
CONFIGURATION_FILE = DATA / "junction-config-1.json"
RECOMMENDED, UNAVAILABLE, UNSAFE = "recommended", "unavailable", "unsafe"

NOTE = (
    "Recommendations support an operator decision; they do not replace it. Athena records interventions and controls "
    "no signal, sign or vehicle."
)


def canonical_sha256(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def load_playbook() -> dict:
    data = json.loads(PLAYBOOK_FILE.read_text())
    return {**data, "sha256": canonical_sha256(data)}


def default_configuration() -> dict:
    return json.loads(CONFIGURATION_FILE.read_text())


def resolve_responders(entry: dict, playbook: dict) -> list[dict]:
    """The people or systems called for ``entry``, joined with the playbook catalogue (role, channel, expected times)."""
    catalogue = {item["role_id"]: item for item in playbook.get("responders", [])}
    rows = []
    for item in entry.get("responders") or []:
        role = catalogue.get(item["role_id"])
        if role is None:
            continue
        rows.append({**role, "task": item["task"]})
    return rows


def _capability_ok(requirement: str, available: set) -> bool:
    return any(option in available for option in requirement.split("|"))


def _capability_words(requirement: str, names: dict) -> str:
    return " or ".join(names.get(option, option) for option in requirement.split("|"))


def _matches(entry: dict, kind: str, context: dict) -> tuple[bool, list[str]]:
    if kind not in entry["kinds"]:
        return False, []
    matched = [f"incident kind is {kind}"]
    for key, wanted in entry.get("conditions", {}).items():
        value = bool(context.get(key, False))
        if value != wanted:
            return False, []
        matched.append(f"{key.replace('_', ' ')}: {'yes' if value else 'no'}")
    return True, matched


def _safety(condition: str, context: dict) -> str | None:
    """None when the condition holds, else the plain reason it failed."""
    if condition == "no_conflict_on_approach":
        lanes = context.get("conflict_lanes") or []
        if lanes:
            return f"the phase 04 rule warns of a conflict on the approach ({', '.join(sorted(lanes))})"
        return None
    if condition == "hold_queue_clear_of_zones":
        zones = context.get("hold_queue_reaches_zones") or []
        if zones:
            return f"holding traffic would queue back into {', '.join(sorted(zones))} (phase 06 forecast)"
        return None
    return f"unknown safety condition {condition}"


def recommend(kind: str, context: dict, playbook: dict, configuration: dict) -> dict:
    """The recommendations for an incident of ``kind`` with the derived ``context`` (evidence and conditions)."""
    available = set(configuration.get("capabilities") or [])
    names = playbook.get("capability_names", {})
    rows = []
    for entry in playbook["entries"]:
        ok, matched = _matches(entry, kind, context)
        if not ok:
            continue
        outcome = entry["expected_outcome"]
        row = {
            "entry_id": entry["id"],
            "situation": entry["situation"],
            "intervention": entry["intervention"],
            "decision_action": entry.get("decision_action", "record_response"),
            "severity": entry["severity"],
            "expected_outcome": outcome,
            "deadline_seconds": outcome.get("within_seconds"),
            "next_step": entry.get("next_step"),
            "responders": resolve_responders(entry, playbook),
            "matched_conditions": matched,
            "required_capabilities": [_capability_words(item, names) for item in entry["capabilities"]],
        }
        missing = [item for item in entry["capabilities"] if not _capability_ok(item, available)]
        if missing:
            rows.append({**row, "status": UNAVAILABLE,
                         "reason": f"not available at this junction: needs {', '.join(_capability_words(item, names) for item in missing)}",
                         "failed": [{"type": "capability", "name": item} for item in missing]})
            continue
        failed = []
        for condition in entry.get("safety", []):
            why = _safety(condition, context)
            if why:
                failed.append({"type": "safety", "name": condition,
                               "rule": playbook.get("safety_conditions", {}).get(condition, condition), "reason": why})
        if failed:
            rows.append({**row, "status": UNSAFE, "reason": "unsafe: " + "; ".join(item["reason"] for item in failed),
                         "failed": failed})
            continue
        rows.append({**row, "status": RECOMMENDED, "reason": "matches " + ", ".join(matched), "failed": []})
    order = {RECOMMENDED: 0, UNSAFE: 1, UNAVAILABLE: 2}
    rows.sort(key=lambda row: (order[row["status"]], row["severity"], row["deadline_seconds"] or 0, row["entry_id"]))
    rank = 0
    for row in rows:
        if row["status"] == RECOMMENDED:
            rank += 1
            row["rank"] = rank
        else:
            row["rank"] = None
    return {
        "rule_version": RULE_VERSION,
        "playbook_version": playbook["version"],
        "playbook_sha256": playbook["sha256"],
        "configuration_version": configuration.get("version"),
        "kind": kind,
        "context": context,
        "recommendations": rows,
        "message": None if rows else "No playbook entry matches this incident. Decide the response from the evidence.",
        "note": NOTE,
    }
