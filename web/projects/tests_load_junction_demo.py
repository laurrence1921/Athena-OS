"""``manage.py load_junction_demo``: the five brief scenarios appear for the demo user, and loading twice is safe."""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from .management.commands.load_junction_demo import DEFAULT_CLIPS
from .models import AccessIncident, CameraMatchSet, ForecastAnalysis, QueueAnalysis

SCENARIO_05 = "c15a0628-4abd-467b-bd14-d85ae7742851"


class LoadJunctionDemoTests(TestCase):
    def setUp(self):
        if not (DEFAULT_CLIPS / "manifest.json").is_file():
            self.skipTest("media/clips is not in this checkout")
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = override_settings(MEDIA_ROOT=Path(self.media.name))
        override.enable()
        self.addCleanup(override.disable)

    def load(self, *args):
        out = io.StringIO()
        call_command("load_junction_demo", *args, stdout=out)
        return out.getvalue()

    def test_loads_five_scenarios_for_the_demo_user_with_media(self):
        output = self.load("--password", "demo-only-password-1")
        user = get_user_model().objects.get(username="junction-demo")
        self.assertTrue(user.check_password("demo-only-password-1"))
        self.assertEqual(CameraMatchSet.objects.count(), 5)
        self.assertEqual(QueueAnalysis.objects.count(), 5)
        self.assertGreaterEqual(ForecastAnalysis.objects.count(), 1)
        self.assertEqual(len(list((Path(self.media.name) / "operation-source-recordings").rglob("*.mp4"))), 10)
        self.assertEqual(AccessIncident.objects.filter(operation__created_by=user).count(), AccessIncident.objects.count())
        self.assertEqual(get_user_model().objects.count(), 1)
        self.assertNotIn("demo-only-password-1", output)  # a password you chose is not echoed back
        self.client.force_login(user)
        names = [row["name"] for row in self.client.get("/api/junction/match-sets").json()["match_sets"]]
        self.assertEqual(len(names), 5)
        timeline = self.client.get(f"/api/junction/match-sets/{SCENARIO_05}/timeline").json()
        self.assertTrue(any(entry["responders"] for entry in timeline["entries"]))
        self.assertTrue(any(role["role"].startswith("Security") for role in timeline["responder_roles"]))
        recording = self.client.get(f"/api/junction/match-sets/{SCENARIO_05}").json()["cameras"][0]["recording"]
        response = self.client.get(recording["content_url"], HTTP_RANGE="bytes=0-99")
        self.assertEqual(response.status_code, 206)
        response.close()

    def test_running_twice_and_reset_keep_one_copy(self):
        self.load("--password", "demo-only-password-1")
        self.load()
        self.load("--reset")
        self.assertEqual(CameraMatchSet.objects.count(), 5)
        self.assertEqual(get_user_model().objects.filter(username="junction-demo").count(), 1)
        self.assertTrue(get_user_model().objects.get(username="junction-demo").check_password("demo-only-password-1"))

    def test_generated_password_is_printed_once_when_none_is_given(self):
        output = self.load()
        self.assertIn("password (shown once):", output)
        self.assertEqual(self.load().count("password (shown once)"), 0)

    def test_missing_clips_folder_is_a_clear_error(self):
        with self.assertRaises(CommandError):
            self.load("--clips", str(Path(self.media.name) / "missing"))
