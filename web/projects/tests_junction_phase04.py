"""Junction Zero phase 04: possible-conflict analyses, their incidents and the review process (API level)."""

from __future__ import annotations


from django.contrib.auth import get_user_model
from django.test import TestCase

from .models import AccessIncident, AccessIncidentAction, ConflictAnalysis
from .operations import access_incidents as service
from .tests import grant
from .tests_junction_phase03 import Phase03Base
from .tests_road_mapping import EAST, WEST


def car_path(t):
    """Eastbound car on the main road (both cameras)."""
    return (-16.0 + 5.0 * t, -1.6) if 0.0 <= t <= 7.0 else None


def van_path(t):
    """A van comes up the access road toward the main road, then stops short of it (west camera only)."""
    if not 0.0 <= t <= 8.0:
        return None
    return (1.6, min(-20.0 + 5.0 * t, -6.5))


class Phase04Base(Phase03Base):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user("p4-owner")
        grant(self.user, "labeler")
        self.client.force_login(self.user)
        from .models import Site

        self.site = Site.objects.create(created_by=self.user, name="Hospital junction")
        self.west = self.camera("West camera", WEST, [("car", car_path), ("van", van_path)], start=0.0, duration=8.0)
        self.east = self.camera("East camera", EAST, [("car", car_path)], start=2.0, duration=6.0)

    def analyse(self, match_id, client=None):
        return self.post("/api/junction/conflict-analyses", {"match_set_id": match_id}, client)

    def act(self, incident_id, action, **extra):
        incident = AccessIncident.objects.get(pk=incident_id)
        return self.post(
            f"/api/access-incidents/{incident_id}/actions",
            {"action": action, "expected_revision": incident.revision, **extra},
        )


class ConflictAnalysisTests(Phase04Base):
    def setUp(self):
        super().setUp()
        self.flow = self.full_flow()
        self.match_id = self.flow["match"]["id"]

    def test_the_rule_warns_and_records_a_possible_conflict_incident(self):
        response = self.analyse(self.match_id)
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()
        self.assertTrue(data["created"])
        analysis = data["analysis"]
        self.assertGreaterEqual(analysis["warning_count"], 1, analysis["stats"])
        warning = analysis["warnings"][0]
        self.assertEqual(sorted(warning["labels"]), ["car", "van"])
        self.assertLess(warning["warning_t"], 3.4, "the warning comes before the van reaches the main road")
        self.assertTrue(warning["explanation"].startswith("Estimate:"))
        self.assertIsNotNone(warning["clearance"]["observed_clear_from_t"], warning["clearance"])
        incident = AccessIncident.objects.get(pk=warning["incident"]["id"])
        self.assertEqual(incident.kind, AccessIncident.KIND_POSSIBLE_CONFLICT)
        self.assertEqual(incident.state, AccessIncident.NEEDS_REVIEW)
        self.assertEqual(incident.execution_id, self.west["execution"].id, "the reference camera owns the incident")
        evidence = incident.evidence
        for key in ("rule_version", "thresholds", "assumptions", "decision_evidence", "first_evidence", "clearance"):
            self.assertIn(key, evidence)
        vehicles = evidence["decision_evidence"]["vehicles"]
        self.assertTrue(all(vehicle["input_interval"] for vehicle in vehicles))
        self.assertTrue(evidence["evidence_frames"], "both vehicles' detector boxes are kept as evidence")
        recorded = incident.actions.get()
        self.assertEqual(recorded.action, AccessIncidentAction.RECORDED)
        self.assertEqual(recorded.payload["analysis_id"], analysis["id"])

    def test_running_again_returns_the_stored_analysis(self):
        first = self.analyse(self.match_id).json()["analysis"]
        again = self.analyse(self.match_id)
        self.assertEqual(again.status_code, 200)
        self.assertFalse(again.json()["created"])
        self.assertEqual(again.json()["analysis"]["id"], first["id"])
        self.assertEqual(ConflictAnalysis.objects.count(), 1)
        self.assertEqual(AccessIncident.objects.filter(kind=AccessIncident.KIND_POSSIBLE_CONFLICT).count(),
                         len({w["incident"]["id"] for w in first["warnings"]}))
        listed = self.client.get("/api/junction/conflict-analyses", {"match_set": self.match_id}).json()
        self.assertEqual([row["id"] for row in listed["analyses"]], [first["id"]])

    def test_estimates_at_a_time_use_no_future_observation(self):
        analysis = self.analyse(self.match_id).json()["analysis"]
        warning = analysis["warnings"][0]
        before = self.client.get(f"/api/junction/conflict-analyses/{analysis['id']}/at", {"t": warning["warning_t"] - 0.2}).json()
        self.assertEqual(before["warnings"], [], "a warning is not shown before it is raised")
        at = self.client.get(f"/api/junction/conflict-analyses/{analysis['id']}/at", {"t": warning["warning_t"]}).json()
        self.assertEqual([item["warning_id"] for item in at["warnings"]], [warning["warning_id"]])
        self.assertFalse(at["rules"]["future_observations_used"])
        t = at["t"]
        for vehicle in at["vehicles"]:
            for row in vehicle.get("observed_trail", []):
                self.assertLessEqual(row["common_t"], t + 1e-9)
            if vehicle["status"] == "ok":
                self.assertLessEqual(vehicle["input_interval"][1], t + 1e-9)
                self.assertEqual(vehicle["estimated_path"][-1]["dt_s"], at["horizon_seconds"])
        self.assertIn("conflict", {pair["status"] for pair in at["pairs"]})

    def test_time_is_validated(self):
        analysis = self.analyse(self.match_id).json()["analysis"]
        for value in ("", "x", "nan", "500"):
            response = self.client.get(f"/api/junction/conflict-analyses/{analysis['id']}/at", {"t": value})
            self.assertEqual(response.status_code, 400, value)
            self.assertIn("Choose a time", response.json()["error"])

    def test_the_warning_goes_through_review_response_and_operator_confirmed_closure(self):
        analysis = self.analyse(self.match_id).json()["analysis"]
        warning = analysis["warnings"][0]
        incident_id = warning["incident"]["id"]
        clear_pts = AccessIncident.objects.get(pk=incident_id).current_clearance()["observed_clear_from_pts"]
        self.assertIsNotNone(clear_pts)
        for action, extra in (
            ("confirm", {}),
            ("record_response", {"reason": "Site team asked the van driver to wait."}),
        ):
            response = self.act(incident_id, action, **extra)
            self.assertEqual(response.status_code, 200, response.content)
        early = self.act(incident_id, "mark_clearance_pending")
        self.assertEqual(early.status_code, 200, early.content)
        refused = self.act(incident_id, "confirm_clearance", source_pts=clear_pts - 1.0)
        self.assertEqual(refused.status_code, 409, refused.content)
        self.assertIn("vehicles were observed clear", refused.json()["error"])
        closed = self.act(incident_id, "confirm_clearance", source_pts=clear_pts)
        self.assertEqual(closed.status_code, 200, closed.content)
        incident = AccessIncident.objects.get(pk=incident_id)
        self.assertEqual(incident.state, AccessIncident.CLOSED)
        detail = self.client.get(f"/api/access-incidents/{incident_id}").json()["incident"]
        actions = [row["action"] for row in detail["actions"]]
        self.assertEqual(actions, ["recorded", "confirm", "record_response", "mark_clearance_pending", "confirm_clearance"])
        self.assertEqual(detail["kind"], "possible_conflict")

    def test_the_rule_can_be_repeated_on_the_stored_positions(self):
        analysis = self.analyse(self.match_id).json()["analysis"]
        incident_id = analysis["warnings"][0]["incident"]["id"]
        response = self.client.get(f"/api/access-incidents/{incident_id}/reproduce")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["reproduced"], response.json())
        self.assertIn("stored camera positions", response.json()["message"])

    def test_the_snapshot_lists_the_warning_as_a_possible_conflict_incident(self):
        analysis = self.analyse(self.match_id).json()["analysis"]
        warning = analysis["warnings"][0]
        snapshot = self.snapshot(self.match_id, warning["warning_t"]).json()
        kinds = {item["kind"] for item in snapshot["incidents"]}
        self.assertIn("possible_conflict", kinds)

    def test_another_person_gets_404_and_a_viewer_cannot_run_the_rule(self):
        analysis = self.analyse(self.match_id).json()["analysis"]
        User = get_user_model()
        other = User.objects.create_user("p4-other")
        grant(other, "labeler")
        client = self.client_class()
        client.force_login(other)
        self.assertEqual(client.get(f"/api/junction/conflict-analyses/{analysis['id']}").status_code, 404)
        self.assertEqual(client.get(f"/api/junction/conflict-analyses/{analysis['id']}/at", {"t": 2}).status_code, 404)
        self.assertEqual(self.analyse(self.match_id, client).status_code, 404)
        self.assertEqual(client.get("/api/junction/conflict-analyses").json()["analyses"], [])
        viewer = User.objects.create_user("p4-viewer")
        grant(viewer, "viewer")
        client.force_login(viewer)
        self.assertEqual(self.analyse(self.match_id, client).status_code, 403)

    def test_bad_requests_are_refused_with_a_sentence(self):
        for payload in ({}, {"match_set_id": "nope"}, {"match_set_id": self.match_id, "extra": 1}):
            response = self.analyse(None) if not payload else self.post("/api/junction/conflict-analyses", payload)
            self.assertEqual(response.status_code, 400, payload)
            self.assertTrue(response.json()["error"].endswith("."))

    def test_the_pages_render(self):
        page = self.client.get("/junction/recorded")
        # The operator dashboard follows the brief: no separate possible-conflict panel, a timeline instead.
        self.assertNotContains(page, 'data-testid="jr-conflicts"')
        self.assertContains(page, 'data-testid="jr-timeline"')
        self.assertContains(self.client.get("/junction/incidents"), 'id="aci-observations-help"')


class ConflictClearanceRefusalTests(TestCase):
    def test_conflict_refusals_talk_about_the_vehicles(self):
        incident = AccessIncident(
            kind=AccessIncident.KIND_POSSIBLE_CONFLICT,
            clearance={"observed_clear_from_pts": None, "clear_seconds_required": 1.0, "zone_observed_until_pts": 5.0},
        )
        self.assertEqual(service.clearance_refusal(incident, 4.0), service.NO_OBSERVED_SEPARATION)
        incident.clearance = {"observed_clear_from_pts": 3.0, "clear_seconds_required": 1.0, "zone_observed_until_pts": 5.0}
        self.assertIn("vehicles were observed clear", service.clearance_refusal(incident, 2.0))
        self.assertIn("vehicles were last observed", service.clearance_refusal(incident, 6.0))
        self.assertIsNone(service.clearance_refusal(incident, 3.5))
        blocked = AccessIncident(kind=AccessIncident.KIND_BLOCKED_ACCESS, clearance={"observed_clear_from_pts": None})
        self.assertEqual(service.clearance_refusal(blocked, 1.0), service.NO_OBSERVED_CLEARANCE)


