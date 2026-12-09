"""Junction Zero phase 07: playbook recommendations and outcome verification (no database)."""

from __future__ import annotations

from django.test import SimpleTestCase

from .operations import recommendations as rec
from .operations import verification as ver

FULL = {"version": 1, "capabilities": ["variable_message_sign", "loudspeaker", "tow_service", "signal_priority"]}


def ids(result, status=rec.RECOMMENDED):
    return [row["entry_id"] for row in result["recommendations"] if row["status"] == status]


class PlaybookTests(SimpleTestCase):
    def setUp(self):
        self.playbook = rec.load_playbook()

    def test_playbook_is_versioned_data_with_a_digest(self):
        self.assertEqual(self.playbook["version"], "junction-playbook-2")
        self.assertEqual(len(self.playbook["sha256"]), 64)
        self.assertEqual(rec.default_configuration()["version"], 1)

    def test_each_playbook_entry_is_recommended_in_its_situation(self):
        cases = {
            "ask-driver-to-move": ("blocked_access", {}),
            "divert-emergency-and-move-driver": ("blocked_access", {"emergency_approaching": True}),
            "tow-and-lane-closed": ("lane_obstruction", {}),
            "extend-green-hold-upstream": ("queue_spillback_risk", {}),
            "slow-down-message": ("possible_conflict", {}),
            "dismiss-permitted-emergency": ("blocked_access", {"likely_permitted": True}),
        }
        for entry_id, (kind, context) in cases.items():
            with self.subTest(entry_id):
                result = rec.recommend(kind, context, self.playbook, FULL)
                self.assertEqual(ids(result)[0], entry_id)
                top = result["recommendations"][0]
                self.assertEqual(top["rank"], 1)
                self.assertIn("matches", top["reason"])
                self.assertIn("description", top["expected_outcome"])

    def test_every_recommendation_names_who_is_called(self):
        catalogue = {item["role_id"] for item in self.playbook["responders"]}
        cases = {"ask-driver-to-move": ("blocked_access", {}, ["security"]),
                 "divert-emergency-and-move-driver": ("blocked_access", {"emergency_approaching": True}, ["ambulance_crew", "security"]),
                 "tow-and-lane-closed": ("lane_obstruction", {}, ["tow_service", "traffic_officer"]),
                 "extend-green-hold-upstream": ("queue_spillback_risk", {}, ["signal_control", "traffic_officer"]),
                 "dismiss-permitted-emergency": ("blocked_access", {"likely_permitted": True}, [])}
        for entry_id, (kind, context, roles) in cases.items():
            with self.subTest(entry_id):
                top = rec.recommend(kind, context, self.playbook, FULL)["recommendations"][0]
                self.assertEqual([r["role_id"] for r in top["responders"]], roles)
                for r in top["responders"]:
                    self.assertIn(r["role_id"], catalogue)
                    self.assertTrue(r["task"] and r["role"] and r["channel"])
                    self.assertIn("expected_acknowledge_seconds", r)

    def test_emergency_access_conflict_recommends_diversion(self):
        result = rec.recommend("emergency_access_conflict", {"emergency_approaching": True}, self.playbook, FULL)
        self.assertEqual(ids(result), ["divert-emergency-and-move-driver"])
        self.assertEqual(result["recommendations"][0]["deadline_seconds"], 60)

    def test_missing_capability_is_shown_as_unavailable_not_hidden(self):
        result = rec.recommend("lane_obstruction", {}, self.playbook, {"version": 2, "capabilities": ["loudspeaker"]})
        self.assertEqual(ids(result), [])
        row = result["recommendations"][0]
        self.assertEqual(row["status"], rec.UNAVAILABLE)
        self.assertIn("not available at this junction", row["reason"])
        self.assertIn("Tow service", row["reason"])

    def test_alternative_capability_is_enough(self):
        result = rec.recommend("blocked_access", {}, self.playbook, {"version": 3, "capabilities": ["variable_message_sign"]})
        self.assertEqual(ids(result), ["ask-driver-to-move"])

    def test_failed_safety_condition_is_shown_with_the_condition(self):
        result = rec.recommend("queue_spillback_risk", {"conflict_lanes": ["west-in"]}, self.playbook, FULL)
        row = result["recommendations"][0]
        self.assertEqual(row["status"], rec.UNSAFE)
        self.assertEqual(row["failed"][0]["name"], "no_conflict_on_approach")
        self.assertIn("west-in", row["reason"])
        result = rec.recommend("queue_spillback_risk", {"hold_queue_reaches_zones": ["Keep access clear"]}, self.playbook, FULL)
        self.assertEqual(result["recommendations"][0]["failed"][0]["name"], "hold_queue_clear_of_zones")

    def test_no_matching_entry(self):
        result = rec.recommend("unheard_of_kind", {}, self.playbook, FULL)
        self.assertEqual(result["recommendations"], [])
        self.assertIn("No playbook entry", result["message"])

    def test_ranking_is_by_severity_then_time(self):
        playbook = dict(self.playbook)
        playbook["entries"] = [
            {**self.playbook["entries"][2], "id": "slow", "severity": 2, "expected_outcome": {"metric": "zone_clear", "within_seconds": 90}},
            {**self.playbook["entries"][2], "id": "fast", "severity": 2, "expected_outcome": {"metric": "zone_clear", "within_seconds": 30}},
            {**self.playbook["entries"][2], "id": "urgent", "severity": 1, "expected_outcome": {"metric": "zone_clear", "within_seconds": 120}},
        ]
        self.assertEqual(ids(rec.recommend("blocked_access", {}, playbook, FULL)), ["urgent", "fast", "slow"])


def series(t0, t1, value_at, step=0.2):
    rows, t = [], t0
    while t <= t1 + 1e-9:
        rows.append((round(t, 3), value_at(t)))
        t += step
    return rows


ZONE_CLEAR = {"metric": "zone_clear", "hold_seconds": 5, "within_seconds": 60}


class VerificationTests(SimpleTestCase):
    def test_achieved_before_the_deadline(self):
        result = ver.verify(ZONE_CLEAR, 10.0, 90.0, series(0, 90, lambda t: t >= 40))
        self.assertEqual(result["status"], ver.ACHIEVED)
        self.assertAlmostEqual(result["achieved_t"], 45.0, places=1)
        self.assertEqual(result["deadline_t"], 70.0)

    def test_not_achieved_when_the_deadline_passes_with_observations(self):
        result = ver.verify(ZONE_CLEAR, 10.0, 90.0, series(0, 90, lambda t: False))
        self.assertEqual(result["status"], ver.NOT_ACHIEVED)
        self.assertIn("deadline passed", result["reason"])

    def test_unknown_when_evidence_is_stale_or_missing(self):
        result = ver.verify(ZONE_CLEAR, 10.0, 90.0, series(0, 40, lambda t: False))
        self.assertEqual(result["status"], ver.UNKNOWN)
        self.assertIn("stale or missing", result["reason"])
        result = ver.verify(ZONE_CLEAR, 10.0, 90.0, series(0, 90, lambda t: None))
        self.assertEqual(result["status"], ver.UNKNOWN)

    def test_pending_shows_time_left(self):
        result = ver.verify(ZONE_CLEAR, 10.0, 30.0, series(0, 30, lambda t: False))
        self.assertEqual(result["status"], ver.PENDING)
        self.assertEqual(result["time_left_s"], 40.0)

    def test_hold_is_interrupted_by_a_passing_vehicle_or_a_gap(self):
        result = ver.verify(ZONE_CLEAR, 0.0, 60.0, series(0, 60, lambda t: not (12 < t < 13) and t > 9))
        self.assertAlmostEqual(result["achieved_t"], 18.1, delta=0.15)
        gapped = [row for row in series(0, 60, lambda t: t > 9) if not 12 < row[0] < 14]
        result = ver.verify(ZONE_CLEAR, 0.0, 60.0, gapped)
        self.assertGreaterEqual(result["achieved_t"], 19.0)

    def test_warning_cleared_and_no_action(self):
        outcome = {"metric": "warning_cleared", "within_seconds": 10}
        self.assertEqual(ver.verify(outcome, 5.0, 30.0, clear_from=8.0)["status"], ver.ACHIEVED)
        self.assertEqual(ver.verify(outcome, 5.0, 30.0, clear_from=None)["status"], ver.NOT_ACHIEVED)
        self.assertEqual(ver.verify({"metric": "none"}, 5.0, 5.0)["status"], ver.ACHIEVED)
