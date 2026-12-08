"""Junction Zero phase 01: a ``vehicle_access`` execution end to end, in-process.

The operation is built through the real JSON API (source view, access-zone geometry with no
counting line, vehicle_access recipe, policy, model binding, screen, draft with a test
recording, release bundle, execution), then the worker step runs on a tiny synthetic MP4.
The detector is a registered stand-in backend whose boxes follow a per-frame schedule, so the
real inference adapter, tracking, access rule and incident recording all run unchanged.
"""

from __future__ import annotations

import json
from unittest import skipUnless

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection

from .models import AccessIncident, AccessIncidentObservation, ModelVersion, OperationReleaseBundle
from .operations import executions
from .tests_t21_inference import REQUIRE_FFMPEG, InferenceBase, make_clip
from .training import register_backend, unregister_backend
from .training.base import Availability, BoxPrediction, TrainingBackend

ZONE = [[0.3, 0.4], [0.7, 0.4], [0.7, 0.9], [0.3, 0.9]]
CONFIG = {
    "obstruction_seconds": 3.0,
    "stop_window_seconds": 1.0,
    "max_motion_ratio": 0.25,
    "max_gap_seconds": 1.5,
    "clearance_seconds": 1.0,
    "min_zone_overlap": 0.3,
    "min_score": 0.5,
}
PARKED = BoxPrediction("car", 0.4, 0.5, 0.2, 0.3, 0.9)  # ground anchor (0.5, 0.8): inside the zone


class ScheduledVehicleDetector(TrainingBackend):
    """Stand-in detector: ``schedule(call_number)`` gives the boxes for the n-th analysed frame."""

    name = "access-fake-detector"
    description = "Phase 01 test double."
    license_note = "Test only; no third-party code."
    calls = 0
    schedule = staticmethod(lambda n: [PARKED])

    def check_available(self) -> Availability:
        return Availability(True, "ready")

    def default_config(self):
        return {}

    def validate_config(self, config):
        return {}

    def train(self, dataset_dir, config, progress_cb, cancel_cb):
        raise NotImplementedError

    def predict(self, artifact, image, thresholds):
        number = type(self).calls
        type(self).calls += 1
        return [b for b in type(self).schedule(number) if b.score >= thresholds.get("confidence", 0)]


@skipUnless(REQUIRE_FFMPEG, "ffmpeg and ffprobe required for execution tests")
class VehicleAccessExecutionTests(InferenceBase):
    """10 s at 5 fps (50 frames, pts 0.0 .. 9.8) on a 64x48 source."""

    def setUp(self):
        super().setUp()
        register_backend(ScheduledVehicleDetector)
        self.addCleanup(lambda: unregister_backend("access-fake-detector"))
        ScheduledVehicleDetector.calls = 0
        ScheduledVehicleDetector.schedule = staticmethod(lambda n: [PARKED] if n < 35 else [])
        self.body = make_clip(self.tmp, seconds=10)
        self.recording = self.store_recording(self.body, duration=10.0)
        self.model = self.make_model(labels=("car", "van"), backend="access-fake-detector")

    # -- API helpers -----------------------------------------------------------------------------
    def post(self, url, payload, status=201):
        response = self.client.post(url, json.dumps(payload), content_type="application/json")
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def build_bundle(self, *, policy="recorded_full"):
        op = f"/api/operations/{self.operation.id}"
        view = self.post(
            f"{op}/source-views",
            {"configuration": {"width": 64, "height": 48, "rotation": 0, "horizontal_flip": False, "vertical_flip": False}},
        )["source_view"]
        geometry = self.post(
            f"{op}/geometry-versions",
            {
                "source_view_version_id": view["id"],
                "geometry": {"access_zones": [{"id": "hospital-access", "name": "Hospital access", "corners": ZONE}]},
            },
        )["geometry_version"]
        self.assertNotIn("line", geometry.get("geometry", {}))
        recipe = self.post(f"{op}/recipe-versions", {"recipe_key": "vehicle_access", "configuration": CONFIG})["recipe_version"]
        policy_row = self.post(
            f"{op}/policy-versions",
            {"configuration": {"evidence_retention_days": 30, "max_coverage_gap_seconds": 1.0, "frame_processing_policy": policy}},
        )["policy_version"]
        binding = self.post(f"{op}/model-bindings", {"model_version_id": str(self.model.id)})["model_binding"]
        screen = self.post(
            f"{op}/screen-versions", {"configuration": {"title": "Hospital access", "show_entries": False, "show_exits": False}}
        )["screen_version"]
        draft = self.post("/api/operation-drafts", {"name": "Access watch", "operation_id": str(self.operation.id)})["draft"]
        response = self.client.post(
            f"/api/operation-drafts/{draft['id']}/recording",
            {"video": SimpleUploadedFile("test.mp4", self.body, "video/mp4"), "revision": str(draft["revision"])},
        )
        self.assertEqual(response.status_code, 201, response.content)
        draft = response.json()["draft"]
        response = self.client.put(
            f"/api/operation-drafts/{draft['id']}",
            json.dumps(
                {
                    "name": "Access watch",
                    "revision": draft["revision"],
                    "geometry_version_id": geometry["id"],
                    "recipe_version_id": recipe["id"],
                    "policy_version_id": policy_row["id"],
                    "model_binding_id": binding["id"],
                    "screen_version_id": screen["id"],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(response.json()["draft"].get("line"))
        bundle = self.post(f"/api/operation-drafts/{draft['id']}/release-bundles", {})["release_bundle"]
        return OperationReleaseBundle.objects.get(id=bundle["id"])

    def run_bundle(self, bundle):
        return executions.run_execution(self.enqueue_and_claim(bundle), "worker-a")

    # -- the contracts ---------------------------------------------------------------------------
    def test_sustained_stop_records_one_candidate_with_observed_clearance(self):
        finished = self.run_bundle(self.build_bundle())
        self.assertEqual(finished.status, "succeeded", finished.error)
        result = finished.result
        self.assertEqual(result["kind"], "recorded_detection")
        access = result["access"]
        self.assertEqual(access["recipe_key"], "vehicle_access")
        self.assertEqual(access["candidate_count"], 1)
        self.assertEqual(access["insufficient_count"], 0)
        self.assertFalse(access["sampled_analysis"])
        self.assertEqual(access["analysed_frame_count"], 50)
        candidate = access["candidates"][0]
        self.assertEqual(candidate["zone_id"], "hospital-access")
        self.assertEqual(candidate["evidence_status"], "sufficient")
        self.assertAlmostEqual(candidate["stopped_since_pts"], 0.0)
        self.assertAlmostEqual(candidate["candidate_pts"], 3.0)
        self.assertAlmostEqual(candidate["last_observed_in_zone_pts"], 6.8)
        self.assertAlmostEqual(candidate["observed_clear_from_pts"], 7.0)
        incidents = list(AccessIncident.objects.filter(execution=finished))
        self.assertEqual([str(i.id) for i in incidents], access["incident_ids"])
        self.assertEqual(incidents[0].state, AccessIncident.NEEDS_REVIEW)
        # Phase 02: one observation row per candidate; the incident's clearance is the last observation's.
        self.assertEqual(incidents[0].observation_count, 1)
        self.assertEqual(incidents[0].clearance, incidents[0].evidence["clearance"])
        observation = incidents[0].observations.get()
        self.assertEqual((observation.sequence, observation.identity_sha256), (0, candidate["identity_sha256"]))
        self.assertEqual(observation.evidence_sha256, incidents[0].evidence_sha256)
        refs = incidents[0].evidence["refs"]
        self.assertEqual(refs["model_version_id"], str(self.model.id))
        self.assertEqual(refs["frame_policy"], "recorded_full")
        self.assertEqual(refs["origin"], "detector")
        # The detector stream is recorded too; this is detection, not reference replay.
        self.assertEqual(result["detector"]["frame_count"], 50)
        self.assertEqual(result["detector"]["backend"], "access-fake-detector")

    def test_no_counting_line_is_needed_and_no_crossings_are_invented(self):
        finished = self.run_bundle(self.build_bundle())
        self.assertEqual(finished.status, "succeeded", finished.error)
        self.assertNotIn("crossing_episode_count", finished.result.get("tracks", {}))
        self.assertEqual(finished.result["comparison"]["predicted_source"], "reference_placeholder")

    def test_passing_traffic_records_nothing(self):
        ScheduledVehicleDetector.schedule = staticmethod(
            lambda n: [BoxPrediction("car", min(0.79, 0.02 * n), 0.5, 0.2, 0.3, 0.9)]
        )
        finished = self.run_bundle(self.build_bundle())
        self.assertEqual(finished.status, "succeeded", finished.error)
        self.assertEqual(finished.result["access"]["candidate_count"], 0)
        self.assertFalse(AccessIncident.objects.exists())

    def test_sampled_policy_marks_the_candidate_insufficient(self):
        ScheduledVehicleDetector.schedule = staticmethod(lambda n: [PARKED])
        finished = self.run_bundle(self.build_bundle(policy="recorded_sampled"))
        self.assertEqual(finished.status, "succeeded", finished.error)
        access = finished.result["access"]
        self.assertTrue(access["sampled_analysis"])
        self.assertLess(access["analysed_frame_count"], 50)
        self.assertGreaterEqual(access["candidate_count"], 1)
        self.assertEqual(access["insufficient_count"], access["candidate_count"])
        incident = AccessIncident.objects.get(execution=finished, identity_sha256=access["candidates"][0]["identity_sha256"])
        self.assertEqual(incident.evidence_status, "insufficient")
        self.assertTrue(any("sampled" in reason for reason in incident.evidence["insufficient_reasons"]))
        # A vehicle still in the zone at the end is never cleared by the end of the recording.
        self.assertIsNone(incident.evidence["clearance"]["observed_clear_from_pts"])

    def test_a_retired_model_fails_the_execution_explicitly(self):
        bundle = self.build_bundle()
        with connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {ModelVersion._meta.db_table} SET stage = %s WHERE id = %s",
                [ModelVersion.RETIRED, self.model.pk.hex],
            )
        finished = self.run_bundle(bundle)
        self.assertEqual(finished.status, "failed")
        self.assertIn("no longer approved", finished.error)
        self.assertFalse(AccessIncident.objects.exists())

    def test_a_bundle_without_a_model_fails_explicitly_instead_of_replaying(self):
        bundle = self.build_bundle()
        snapshot = json.loads(json.dumps(bundle.snapshot))
        snapshot["component_pins"]["model"] = None
        from .operation_views import _snapshot_sha256

        forged = OperationReleaseBundle.objects.create(
            operation=bundle.operation,
            draft=bundle.draft,
            draft_revision=bundle.draft_revision,
            number=bundle.number + 1,
            created_by=self.user,
            snapshot=snapshot,
            snapshot_sha256=_snapshot_sha256(snapshot),
        )
        finished = self.run_bundle(forged)
        self.assertEqual(finished.status, "failed")
        self.assertIn("needs a bound vehicle model", finished.error)
        self.assertFalse(AccessIncident.objects.exists())

    def test_the_bundle_api_refuses_a_missing_model_pin(self):
        draft = self.post("/api/operation-drafts", {"name": "Access watch", "operation_id": str(self.operation.id)})["draft"]
        response = self.client.post(f"/api/operation-drafts/{draft['id']}/release-bundles", "{}", content_type="application/json")
        self.assertEqual(response.status_code, 409)
        self.assertIn("model", response.json()["error"])

    def test_running_the_same_execution_again_records_no_duplicates(self):
        bundle = self.build_bundle()
        first = self.run_bundle(bundle)
        self.assertEqual(first.status, "succeeded", first.error)
        before = list(AccessIncident.objects.order_by("id").values_list("id", "identity_sha256"))
        # A takeover of the same row by another worker (as after a crash) re-runs the whole step.
        from datetime import timedelta

        from django.utils import timezone

        from .models import OperationExecution

        now = timezone.now()
        OperationExecution.objects.filter(pk=first.pk).update(
            status=OperationExecution.RUNNING, lease_owner="worker-b", lease_expires_at=now + timedelta(seconds=60),
            finished_at=None,
        )
        ScheduledVehicleDetector.calls = 0
        again = executions.run_execution(OperationExecution.objects.get(pk=first.pk), "worker-b")
        self.assertEqual(again.status, "succeeded", again.error)
        self.assertEqual(list(AccessIncident.objects.order_by("id").values_list("id", "identity_sha256")), before)
        self.assertEqual(
            AccessIncidentObservation.objects.filter(execution=first).count(), again.result["access"]["candidate_count"]
        )


@skipUnless(REQUIRE_FFMPEG, "ffmpeg and ffprobe required for execution tests")
class PeopleCountingUnchangedTests(InferenceBase):
    def setUp(self):
        super().setUp()
        self.body = make_clip(self.tmp, seconds=2, creation_time="2026-11-01T09:30:00Z")
        self.recording = self.store_recording(self.body, duration=2.0, creation_time="2026-11-01T09:30:00Z")
        self.binding = self.make_binding(self.make_model())

    def test_people_counting_with_a_model_has_no_access_outcome(self):
        finished = executions.run_execution(self.enqueue_and_claim(self.make_bundle(binding=self.binding)), "worker-a")
        self.assertEqual(finished.status, "succeeded", finished.error)
        self.assertEqual(finished.result["kind"], "reference_replay")
        self.assertNotIn("access", finished.result)
        self.assertIn("detector", finished.result)
        self.assertFalse(AccessIncident.objects.exists())

    def test_people_counting_without_a_model_still_succeeds_as_reference_replay(self):
        finished = executions.run_execution(self.enqueue_and_claim(self.make_bundle(binding=None)), "worker-a")
        self.assertEqual(finished.status, "succeeded", finished.error)
        self.assertNotIn("detector", finished.result)
        self.assertNotIn("access", finished.result)
