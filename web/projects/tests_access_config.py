"""Blocked-access recipe and protected-zone geometry through the operation API (phase 01)."""

import json

from django.contrib.auth import get_user_model
from django.test import TestCase

from .models import GeometryVersion, Operation, OperationSource, RecipeVersion, Site
from .operations import access_rules, inference
from .tests import grant

ZONE = {"id": "hospital-access", "name": "Hospital access", "corners": [[0.4, 0.5], [0.6, 0.5], [0.65, 0.9], [0.35, 0.9]]}


class AccessConfigurationApiTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("access-owner")
        self.client.force_login(self.owner)
        site = Site.objects.create(created_by=self.owner, name="Hospital")
        source = OperationSource.objects.create(site=site, name="West camera", kind="recorded_video")
        self.operation = Operation.objects.create(created_by=self.owner, site=site, source=source, name="Access")
        view = self.post(
            f"/api/operations/{self.operation.id}/source-views",
            {"configuration": {"width": 1280, "height": 720, "rotation": 0, "horizontal_flip": False, "vertical_flip": False}},
        )
        self.view_id = view.json()["source_view"]["id"]

    def post(self, path, payload, client=None):
        return (client or self.client).post(path, json.dumps(payload), content_type="application/json")

    def test_vehicle_access_recipe_is_versioned_with_its_exact_configuration(self):
        url = f"/api/operations/{self.operation.id}/recipe-versions"
        configuration = dict(access_rules.DEFAULT_CONFIGURATION)
        created = self.post(url, {"recipe_key": "vehicle_access", "configuration": configuration})
        self.assertEqual(created.status_code, 201, created.content)
        data = created.json()["recipe_version"]
        self.assertEqual(data["recipe_key"], "vehicle_access")
        self.assertEqual(data["configuration"], configuration)
        self.assertEqual(len(data["sha256"]), 64)

    def test_vehicle_access_recipe_rejects_counting_fields_and_bad_values(self):
        url = f"/api/operations/{self.operation.id}/recipe-versions"
        counting = {"dead_band": 0.01, "confirmations": 2, "max_gap_seconds": 1, "comparison_tolerance_seconds": 1}
        cases = [
            counting,
            {**access_rules.DEFAULT_CONFIGURATION, "obstruction_seconds": -1},
            {**access_rules.DEFAULT_CONFIGURATION, "min_score": 2},
            {k: v for k, v in access_rules.DEFAULT_CONFIGURATION.items() if k != "clearance_seconds"},
        ]
        for configuration in cases:
            with self.subTest(configuration=configuration):
                response = self.post(url, {"recipe_key": "vehicle_access", "configuration": configuration})
                self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(RecipeVersion.objects.exists())
        # The counting recipe still accepts its own configuration.
        self.assertEqual(self.post(url, {"recipe_key": "people_counting", "configuration": counting}).status_code, 201)

    def test_protected_zones_need_no_counting_line(self):
        url = f"/api/operations/{self.operation.id}/geometry-versions"
        created = self.post(url, {"source_view_version_id": self.view_id, "geometry": {"access_zones": [ZONE]}})
        self.assertEqual(created.status_code, 201, created.content)
        row = GeometryVersion.objects.get()
        self.assertEqual(row.geometry, {"access_zones": [ZONE]})
        self.assertNotIn("line", row.geometry)

    def test_protected_zone_geometry_is_validated(self):
        url = f"/api/operations/{self.operation.id}/geometry-versions"
        line = {"start": [0, 0], "end": [1, 1], "name": "L", "positive_label": "in", "negative_label": "out"}
        cases = [
            {"access_zones": []},
            {"access_zones": [{**ZONE, "corners": ZONE["corners"][:3]}]},
            {"access_zones": [ZONE], "line": line},
            {"access_zones": [ZONE, ZONE]},
        ]
        for geometry in cases:
            with self.subTest(geometry=geometry):
                response = self.post(url, {"source_view_version_id": self.view_id, "geometry": geometry})
                self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(GeometryVersion.objects.exists())

    def test_viewer_cannot_create_access_configuration(self):
        viewer = get_user_model().objects.create_user("access-viewer")
        grant(viewer, "viewer")
        self.client.force_login(viewer)
        response = self.post(
            f"/api/operations/{self.operation.id}/recipe-versions",
            {"recipe_key": "vehicle_access", "configuration": dict(access_rules.DEFAULT_CONFIGURATION)},
        )
        self.assertEqual(response.status_code, 403)


class _Model:
    def __init__(self, labels, stage="approved", task="vision-detection"):
        self.id, self.version, self.backend = "m", 1, "torchvision-fasterrcnn"
        self.task, self.stage, self.label_names, self.artifact_sha256 = task, stage, labels, "0" * 64


class VehicleModelCompatibilityTests(TestCase):
    def test_any_vehicle_label_satisfies_the_access_recipe(self):
        checks = inference.validate_compatibility(_Model(["car", "van"]), "vehicle_access")
        self.assertTrue(checks["compatible"], checks)
        self.assertEqual(checks["expected_labels"], ["car", "van"])

    def test_model_without_vehicle_labels_is_refused_plainly(self):
        checks = inference.validate_compatibility(_Model(["person"]), "vehicle_access")
        self.assertFalse(checks["compatible"])
        self.assertIn("vehicle", checks["reason"])

    def test_people_counting_still_needs_person(self):
        self.assertFalse(inference.validate_compatibility(_Model(["car"]), "people_counting")["compatible"])
        self.assertTrue(inference.validate_compatibility(_Model(["person"]), "people_counting")["compatible"])
