"""Access and data-boundary checks for the read-only junction example."""

from __future__ import annotations

import json
import re

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse

from .junction_data import example_scene, simulation_scenarios, sumo_scene
from .junction_pitch_demo import CLEAR_MAX, CLEAR_MIN, STOP_MAX, STOP_MIN, pitch_run
from .tests import grant


class JunctionSceneTests(SimpleTestCase):
    def test_example_schema_has_unambiguous_origin_and_resolved_references(self):
        scene = example_scene()
        self.assertEqual(scene["schema_version"], 1)
        self.assertEqual(scene["origin"], "illustrative")
        self.assertEqual(scene["coordinate_system"]["type"], "example-road-plane")
        self.assertFalse(scene["projected_paths"])

        layout = scene["layout"]
        collections = [layout[key] for key in ("roads", "buildings", "zones", "cameras")]
        collections += [scene["vehicles"], scene["incidents"]]
        ids = [item["id"] for group in collections for item in group]
        self.assertEqual(len(ids), len(set(ids)), "Scene selection needs globally unique IDs.")
        vehicle_ids = {item["id"] for item in scene["vehicles"]}
        zone_ids = {item["id"] for item in layout["zones"]}
        for incident in scene["incidents"]:
            self.assertIn(incident["vehicle_id"], vehicle_ids)
            self.assertIn(incident["zone_id"], zone_ids)
            self.assertEqual(incident["status"], "Example only")

    def test_mutating_one_snapshot_cannot_change_another_request(self):
        first = example_scene()
        original = example_scene()
        first["layout"]["zones"][0]["x"] = 500
        first["vehicles"].clear()
        first["incidents"][0]["status"] = "confirmed"
        self.assertEqual(example_scene(), original)


class JunctionPitchRunTests(SimpleTestCase):
    def test_every_demo_rule_combination_keeps_the_checkpoints_in_order(self):
        for stop in range(STOP_MIN, STOP_MAX + 1):
            for hold in range(CLEAR_MIN, CLEAR_MAX + 1):
                with self.subTest(stop=stop, hold=hold):
                    run = pitch_run(stop, hold)
                    times = [stage["time"] for stage in run["stages"]]
                    self.assertEqual(times, sorted(set(times)))
                    incident, clearance = run["incident"], run["clearance"]
                    self.assertAlmostEqual(incident["time"] - incident["stopped_since"], stop)
                    self.assertAlmostEqual(clearance["time"] - clearance["from"], hold)
                    self.assertEqual(clearance["status"], "achieved")


class JunctionPageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("junction-viewer")
        grant(self.user, "viewer")
        self.client.force_login(self.user)
        self.url = reverse("junction-page")

    def test_anonymous_visitor_is_sent_to_sign_in(self):
        response = Client().get(self.url)
        self.assertRedirects(response, "/login/?next=%2Fjunction", fetch_redirect_response=False)

    def test_viewer_gets_the_shared_shell_and_identified_example_data(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "projects/app_base.html")
        self.assertTemplateUsed(response, "projects/junction.html")
        self.assertEqual(response.context["nav"], "junction")
        self.assertEqual(response.context["scene_data"], example_scene())
        self.assertContains(response, 'data-testid="nav-junction-link" aria-current="page"')
        self.assertContains(response, 'id="junction-scene-data"')
        match = re.search(
            r'<script[^>]+id="junction-scene-data"[^>]*>(.*?)</script>',
            response.content.decode(), re.S,
        )
        self.assertIsNotNone(match)
        self.assertEqual(json.loads(match.group(1))["origin"], "illustrative")

    def test_head_has_no_body_and_write_methods_are_refused(self):
        response = self.client.head(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        for method in ("post", "put", "patch", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(self.url)
                self.assertEqual(response.status_code, 405)
                self.assertEqual(set(response["Allow"].split(", ")), {"GET", "HEAD"})
        self.assertEqual(resolve(self.url).func.athena_access, {"GET": "view"})

    def test_loading_the_example_does_not_write_application_records(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        writes = [
            query["sql"] for query in queries.captured_queries
            if re.match(r"\s*(INSERT|UPDATE|DELETE|REPLACE)\b", query["sql"], re.I)
        ]
        self.assertEqual(writes, [])


class JunctionSimulationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("simulation-viewer")
        grant(self.user, "viewer")
        self.client.force_login(self.user)
        self.url = reverse("junction-simulation")

    def test_simulation_opens_on_the_first_brief_scenario(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["simulation_enabled"])
        self.assertEqual(response.context["selected_scenario"], "normal-traffic")
        scene = response.context["scene_data"]
        self.assertEqual(scene["origin"], "simulation")
        self.assertContains(response, "SUMO replay. No camera or AI detector.")
        self.assertContains(response, 'data-testid="simulation-play"')
        self.assertContains(response, "They do not create real incident records.")
        for label in JunctionSumoSceneTests.LABELS:
            self.assertContains(response, label)
        for removed in ("signal-queue", "approaching-conflict", "permitted-stop", "car-breakdown", "junction-zero-full-failed"):
            self.assertNotContains(response, f'value="{removed}"')
        self.assertNotContains(response, "Scripted access demonstration")

    def test_read_only_route_does_not_write_application_records(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(any(re.match(r"\s*(INSERT|UPDATE|DELETE|REPLACE)\b", query["sql"], re.I)
                             for query in queries.captured_queries))
        for method in ("post", "put", "patch", "delete"):
            self.assertEqual(getattr(self.client, method)(self.url).status_code, 405)

    def test_anonymous_users_must_sign_in(self):
        response = Client().get(self.url)
        self.assertRedirects(response, "/login/?next=%2Fjunction%2Fsimulation", fetch_redirect_response=False)

    def test_simulation_route_is_read_only_and_the_example_is_independent(self):
        scene = example_scene()
        scene["vehicles"][0]["x"] = 500
        self.assertNotEqual(example_scene()["vehicles"][0]["x"], 500)
        self.assertEqual(example_scene()["origin"], "illustrative")
        self.assertEqual(resolve(self.url).func.athena_access, {"GET": "view"})


class JunctionSumoSceneTests(SimpleTestCase):
    """Prepared SUMO files are simulation data, not arbitrary source paths."""

    # The five storyboard scenarios of the Solution Brief, in prototype order. Nothing else is offered.
    SCENARIOS = ("normal-traffic", "growing-queue", "blocked-access", "ambulance-blocked", "junction-zero-full")
    LABELS = (
        "01 Normal conditions", "02 Emerging congestion", "03 Vehicle stalled", "04 Ambulance approaching",
        "05 Coordinated response",
    )
    LONG = {"junction-zero-full": 90}

    def test_all_selector_choices_resolve_to_identified_simulation_data(self):
        self.assertEqual(tuple(item["id"] for item in simulation_scenarios()), self.SCENARIOS)
        self.assertEqual(tuple(item["name"] for item in simulation_scenarios()), self.LABELS)
        for scenario in self.SCENARIOS:
            with self.subTest(scenario=scenario):
                scene = sumo_scene(scenario)
                self.assertEqual(scene["schema_version"], 1)
                self.assertEqual(scene["origin"], "simulation")
                self.assertEqual(scene["coordinate_system"]["type"], "sumo-road-plane")
                self.assertEqual(scene["simulation"]["source"], "sumo")
                self.assertEqual(scene["simulation"]["scenario_id"], scenario)
                self.assertEqual(scene["simulation"]["duration_seconds"], self.LONG.get(scenario, 60))
                self.assertEqual(scene["replay"]["position_reference"], "vehicle-centre")
                self.assertRegex(scene["replay"]["source_sha256"], r"^[0-9a-f]{64}$")
                self.assertEqual(
                    set(scene["replay"]["tracks"]),
                    {vehicle["id"] for vehicle in scene["vehicles"]},
                )
                self.assertFalse(scene["incidents"][0]["active"])

    def test_unknown_and_path_like_ids_are_refused(self):
        for scenario in ("", "missing", "../manifest", "../../../../etc/passwd", "/etc/passwd", "normal-traffic.json"):
            with self.subTest(scenario=scenario), self.assertRaises(ValueError):
                sumo_scene(scenario)

    def test_request_snapshot_cannot_modify_another_snapshot_or_static_example(self):
        original = sumo_scene("blocked-access")
        modified = sumo_scene("blocked-access")
        static = example_scene()
        modified["replay"]["tracks"]["van-01"][0]["x"] = 500
        modified["simulation"]["chapters"].clear()
        self.assertEqual(sumo_scene("blocked-access"), original)
        self.assertEqual(example_scene(), static)


class JunctionSumoPageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("sumo-viewer")
        grant(self.user, "viewer")
        self.client.force_login(self.user)
        self.url = reverse("junction-simulation")

    def test_viewer_can_load_every_whitelisted_scenario_without_database_writes(self):
        for scenario in JunctionSumoSceneTests.SCENARIOS:
            with self.subTest(scenario=scenario):
                with CaptureQueriesContext(connection) as queries:
                    response = self.client.get(self.url, {"scenario": scenario})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["sumo_enabled"])
                self.assertEqual(response.context["selected_scenario"], scenario)
                self.assertEqual(response.context["scene_data"], sumo_scene(scenario))
                self.assertContains(response, "SUMO replay. No camera or AI detector.")
                self.assertContains(response, 'id="simulation-scrub"')
                self.assertContains(response, f'max="{JunctionSumoSceneTests.LONG.get(scenario, 60)}"')
                self.assertContains(response, f"0.0 / {JunctionSumoSceneTests.LONG.get(scenario, 60)}.0 s")
                self.assertFalse(any(
                    re.match(r"\s*(INSERT|UPDATE|DELETE|REPLACE)\b", query["sql"], re.I)
                    for query in queries.captured_queries
                ))

    def test_removed_scenarios_are_not_served(self):
        for scenario in ("signal-queue", "approaching-conflict", "permitted-stop", "car-breakdown", "junction-zero-full-failed"):
            with self.subTest(scenario=scenario):
                self.assertEqual(self.client.get(self.url, {"scenario": scenario}).status_code, 404)
                with self.assertRaises(ValueError):
                    sumo_scene(scenario)

    def test_invalid_query_values_return_404(self):
        for scenario in ("missing", "../manifest", "/etc/passwd", "normal-traffic.json"):
            with self.subTest(scenario=scenario):
                response = self.client.get(self.url, {"scenario": scenario})
                self.assertEqual(response.status_code, 404)

    def test_sumo_route_remains_authenticated_and_read_only(self):
        response = Client().get(self.url, {"scenario": "blocked-access"})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])
        response = self.client.head(self.url, {"scenario": "blocked-access"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        for method in ("post", "put", "patch", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(self.url + "?scenario=blocked-access")
                self.assertEqual(response.status_code, 405)
        self.assertEqual(resolve(self.url).func.athena_access, {"GET": "view"})
