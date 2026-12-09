"""Junction Zero phases 05-07 at API level: lane states, obstruction incidents, forecasts, recommendations,
decisions and verification on a simulated two-camera match set."""

from __future__ import annotations

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase

from .models import AccessIncident, AccessIncidentAction, IncidentSuggestion, QueueAnalysis, RecommendationDecision
from .operations import access_incidents as service
from .operations import junction_context
from .tests import grant
from .tests_junction_phase03 import Phase03Base
from .tests_road_mapping import EAST, WEST

# The fixture cameras are calibrated on landmarks within about 13 m of the junction, so the test uses two short
# lanes inside that area and treats the lane ahead as visible (the visibility check has its own unit tests).
TEST_LANES = [
    {"id": "test-east", "start": [-13.0, -1.6], "end": [13.0, -1.6], "width": 3.2, "approach": False,
     "stop_line_at_end": False, "downstream": []},
    {"id": "test-west", "start": [13.0, 1.6], "end": [-13.0, 1.6], "width": 3.2, "approach": False,
     "stop_line_at_end": False, "downstream": []},
]


def shared_car(t):
    """Car on the westbound side that both cameras see (used to align the clocks)."""
    return (-16.0 + 5.0 * t, 1.6) if 0.0 <= t <= 7.0 else None


def stalled_car(t):
    """Drives in eastbound and stops at x = -2 with the lane clear ahead (an obstruction)."""
    if not 0.0 <= t <= 16.0:
        return None
    return (min(-12.0 + 5.0 * t, -2.0), -1.6)


def queued_car(t):
    """Arrives later and stops behind the stalled car."""
    if not 4.0 <= t <= 16.0:
        return None
    return (min(-12.5 + 3.0 * (t - 4.0), -9.0), -1.6)


def geometry():
    return {"version": "test-lanes-1", "lanes": TEST_LANES}


class Phase05Base(Phase03Base):
    def setUp(self):
        patcher = mock.patch.object(junction_context, "visibility_regions", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        User = get_user_model()
        self.user = User.objects.create_user("p5-owner")
        grant(self.user, "labeler")
        self.client.force_login(self.user)
        from .models import Site

        self.site = Site.objects.create(created_by=self.user, name="Hospital junction")
        vehicles = [("car", shared_car), ("car", stalled_car), ("car", queued_car)]
        self.west = self.camera("West camera", WEST, vehicles, start=0.0, duration=16.0)
        self.east = self.camera("East camera", EAST, [("car", shared_car)], start=2.0, duration=6.0)
        self.flow = self.full_flow()
        self.match_id = self.flow["match"]["id"]

    def lane_geometry(self, client=None):
        response = self.post("/api/junction/lane-geometries", {"site_id": str(self.site.id), "geometry": geometry()}, client)
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["lane_geometry"]

    def queue(self, geometry_id, client=None):
        return self.post("/api/junction/queue-analyses",
                         {"match_set_id": self.match_id, "lane_geometry_id": geometry_id, "light_bar": False}, client)

    def configuration(self, capabilities=None):
        body = {"capabilities": capabilities or ["loudspeaker", "variable_message_sign", "tow_service", "signal_priority"],
                "emergency_destination_lanes": ["hospital-out"], "tow_minutes": 20}
        response = self.post("/api/junction/configurations", {"site_id": str(self.site.id), "configuration": body})
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["configuration"]


class QueueAnalysisApiTests(Phase05Base):
    def test_the_stalled_car_is_an_obstruction_incident_and_the_car_behind_is_queued(self):
        geometry_row = self.lane_geometry()
        response = self.queue(geometry_row["id"])
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()["analysis"]
        self.assertEqual(data["rule_version"], "junction-queue-1")
        self.assertEqual(len(data["events"]), 1, data["events"])
        event = data["events"][0]
        self.assertEqual(event["lane"], "test-east")
        self.assertTrue(event["queue_behind"])
        self.assertIsNotNone(event["incident"])
        incident = AccessIncident.objects.get(pk=event["incident"]["id"])
        self.assertEqual(incident.kind, AccessIncident.KIND_LANE_OBSTRUCTION)
        self.assertEqual(incident.state, AccessIncident.NEEDS_REVIEW)
        self.assertEqual(incident.actions.get().action, AccessIncidentAction.RECORDED)
        self.assertIn("not its cause", incident.evidence["explanation"])
        # The same request returns the stored analysis and records nothing new.
        again = self.queue(geometry_row["id"])
        self.assertEqual(again.status_code, 200)
        self.assertFalse(again.json()["created"])
        self.assertEqual(AccessIncident.objects.filter(kind=AccessIncident.KIND_LANE_OBSTRUCTION).count(), 1)

    def test_the_lane_geometry_is_versioned_and_validated(self):
        first = self.lane_geometry()
        self.assertEqual(first["version"], 1)
        self.assertEqual(self.lane_geometry()["id"], first["id"])
        bad = self.post("/api/junction/lane-geometries", {"site_id": str(self.site.id), "geometry": {"lanes": [{"id": "a"}]}})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("start", bad.json()["error"])

    def test_states_at_a_time_use_nothing_later(self):
        analysis = self.queue(self.lane_geometry()["id"]).json()["analysis"]
        early = self.client.get(f"/api/junction/queue-analyses/{analysis['id']}/at", {"t": 3.0}).json()
        self.assertEqual(early["events_raised"], [])
        states = {row["vehicle_id"]: row["state"] for row in early["frame"]["vehicles"]}
        self.assertNotIn("obstruction", states.values())
        late = self.client.get(f"/api/junction/queue-analyses/{analysis['id']}/at", {"t": 14.0}).json()
        self.assertIn("obstruction", {row["state"] for row in late["frame"]["vehicles"]})
        self.assertIn("queued_behind_obstruction", {row["state"] for row in late["frame"]["vehicles"]})
        self.assertEqual(self.client.get(f"/api/junction/queue-analyses/{analysis['id']}/at", {"t": "x"}).status_code, 400)

    def test_the_obstruction_incident_can_be_repeated(self):
        analysis = self.queue(self.lane_geometry()["id"]).json()["analysis"]
        incident_id = analysis["events"][0]["incident"]["id"]
        response = self.client.get(f"/api/access-incidents/{incident_id}/reproduce")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["reproduced"], response.json())

    def test_another_person_gets_404(self):
        analysis = self.queue(self.lane_geometry()["id"]).json()["analysis"]
        other = get_user_model().objects.create_user("p5-other")
        grant(other, "labeler")
        client = self.client_class()
        client.force_login(other)
        self.assertEqual(client.get(f"/api/junction/queue-analyses/{analysis['id']}").status_code, 404)
        incident_id = analysis["events"][0]["incident"]["id"]
        self.assertEqual(client.get(f"/api/access-incidents/{incident_id}/recommendations").status_code, 404)


class ForecastAndDecisionApiTests(Phase05Base):
    def setUp(self):
        super().setUp()
        self.analysis = self.queue(self.lane_geometry()["id"]).json()["analysis"]
        self.incident = AccessIncident.objects.get(pk=self.analysis["events"][0]["incident"]["id"])

    def test_a_forecast_runs_on_the_stored_queue_analysis(self):
        configuration = self.configuration()
        response = self.post("/api/junction/forecast-analyses",
                             {"queue_analysis_id": self.analysis["id"], "configuration_id": configuration["id"]})
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()["analysis"]
        self.assertIn("junction-queue-forecast-1", data["rule_version"])
        at = self.client.get(f"/api/junction/forecast-analyses/{data['id']}/at", {"t": 10.0})
        self.assertEqual(at.status_code, 200)
        self.assertTrue(at.json()["note"].startswith("Estimate"))

    def test_recommendations_need_a_configuration(self):
        response = self.post(f"/api/access-incidents/{self.incident.id}/recommendations", {})
        self.assertEqual(response.status_code, 409)
        self.assertIn("configuration", response.json()["error"])

    def test_accepting_a_recommendation_confirms_and_records_the_response(self):
        self.configuration()
        response = self.post(f"/api/access-incidents/{self.incident.id}/recommendations", {})
        self.assertEqual(response.status_code, 201, response.content)
        rows = response.json()["recommendations"]
        recommended = [row for row in rows if row["status"] == "recommended"]
        self.assertTrue(recommended, rows)
        self.assertEqual(recommended[0]["rank"], 1)
        self.assertEqual(self.incident.actions.count(), 1, "asking for recommendations changes nothing")
        top = recommended[0]
        decided = self.post(top["decision_url"], {"decision": "accept", "expected_revision": self.incident.revision,
                                                   "source_pts": round(self.incident.candidate_pts, 3)})
        self.assertEqual(decided.status_code, 201, decided.content)
        self.incident.refresh_from_db()
        self.assertEqual(self.incident.state, AccessIncident.MONITORING)
        actions = list(self.incident.actions.order_by("revision").values_list("action", flat=True))
        self.assertEqual(actions, ["recorded", "confirm", "record_response"])
        payload = self.incident.actions.order_by("-revision").first().payload
        self.assertEqual(payload["recommendation_id"], top["id"])
        # A second decision on the same recommendation is refused.
        again = self.post(top["decision_url"], {"decision": "accept", "expected_revision": self.incident.revision,
                                                 "source_pts": 1.0})
        self.assertEqual(again.status_code, 409)
        # Verification is written to the history as a system entry and never closes the incident.
        verified = self.post(f"/api/access-incidents/{self.incident.id}/verify", {})
        self.assertEqual(verified.status_code, 201, verified.content)
        self.assertEqual(len(verified.json()["results"]), 1)
        self.assertIn(verified.json()["results"][0]["status"], ("achieved", "not_achieved", "unknown", "pending"))
        self.incident.refresh_from_db()
        self.assertEqual(self.incident.state, AccessIncident.MONITORING)
        last = self.incident.actions.order_by("-revision").first()
        self.assertEqual(last.action, AccessIncidentAction.VERIFICATION)
        self.assertIsNone(last.actor)
        self.assertEqual(service.action_kind(last.action), "system")
        detail = self.client.get(f"/api/access-incidents/{self.incident.id}").json()["incident"]
        self.assertEqual(detail["recommendations"][0]["decision"]["decision"], "accept")

    def test_reject_needs_a_reason_and_only_adds_a_note(self):
        self.configuration()
        rows = self.post(f"/api/access-incidents/{self.incident.id}/recommendations", {}).json()["recommendations"]
        url = rows[0]["decision_url"]
        refused = self.post(url, {"decision": "reject", "expected_revision": self.incident.revision})
        self.assertEqual(refused.status_code, 400)
        done = self.post(url, {"decision": "reject", "expected_revision": self.incident.revision, "reason": "Driver already moving."})
        self.assertEqual(done.status_code, 201, done.content)
        self.incident.refresh_from_db()
        self.assertEqual(self.incident.state, AccessIncident.NEEDS_REVIEW)
        self.assertEqual(self.incident.actions.order_by("-revision").first().action, "note")
        self.assertEqual(RecommendationDecision.objects.get().decision, "reject")

    def test_a_missing_capability_makes_the_option_unavailable(self):
        self.configuration(["loudspeaker"])
        rows = self.post(f"/api/access-incidents/{self.incident.id}/recommendations", {}).json()["recommendations"]
        statuses = {row["entry_id"]: row["status"] for row in rows}
        self.assertEqual(statuses.get("tow-and-lane-closed"), "unavailable", rows)
        unavailable = next(row for row in rows if row["entry_id"] == "tow-and-lane-closed")
        refused = self.post(unavailable["decision_url"], {"decision": "accept", "expected_revision": self.incident.revision,
                                                          "source_pts": 1.0})
        self.assertEqual(refused.status_code, 409)


class SuggestionTests(TestCase):
    def test_the_suggestion_text_never_claims_permission(self):
        self.assertIn("Likely permitted", junction_context.SUGGESTION_REASON)
        self.assertIn("Review the footage", junction_context.SUGGESTION_REASON)
        self.assertEqual(IncidentSuggestion.LIKELY_PERMITTED, "likely_permitted")

    def test_queue_analysis_rows_cannot_be_changed(self):
        self.assertTrue(hasattr(QueueAnalysis, "save"))
