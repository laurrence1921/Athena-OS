"""Access and data-boundary checks for the read-only junction example."""

from __future__ import annotations

import json
import re

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse

from .junction_data import example_scene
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
