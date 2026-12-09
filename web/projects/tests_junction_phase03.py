"""Junction Zero phase 03: layout, calibration, clock alignment, mapping, matching and snapshots through the API.

Two synthetic pinhole cameras (``tests_road_mapping``) watch known vehicle paths; the "detector output" stored on
each run is the exact projection of those paths, so mapped positions can be compared with the truth.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import uuid

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from .models import (
    AccessIncident,
    AccessIncidentAction,
    CameraCalibrationVersion,
    IncidentRecommendation,
    JunctionConfigurationVersion,
    MappedObservationSet,
    Operation,
    OperationDraft,
    OperationExecution,
    OperationReleaseBundle,
    OperationSource,
    OperationSourceRecording,
    RoadLayoutVersion,
    Site,
    SourceClockAlignment,
    SourceViewVersion,
)
from .operations import access_rules
from .operations import recommendations as playbook_rules
from .tests import grant
from .tests_road_mapping import EAST, LANDMARKS, WEST, reference_points

FPS = 10
EAST_START = 2.0  # the east camera started recording 2 s after the west camera
VIEW = {"width": 1280, "height": 720, "rotation": 0, "horizontal_flip": False, "vertical_flip": False}


def _sha(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def car_path(t):
    """Eastbound car on the main road, seen by both cameras."""
    return (-14.0 + 4.0 * t, -1.6) if 0.0 <= t <= 6.0 else None


def van_path(t):
    """A van leaving the access road, only the west camera reports it."""
    return (0.0, -16.0 + 1.5 * t) if 0.0 <= t <= 6.0 else None


def frames_for(camera, vehicles, *, start, duration, extra=None):
    frames = []
    for index in range(int(duration * FPS) + 1):
        pts = round(index / FPS, 6)
        t = pts + start
        detections = []
        for label, path in vehicles:
            position = path(t)
            if position is None:
                continue
            box = camera.box(*position)
            if box is None:
                continue
            detections.append({"label": label, "score": 0.9, **{k: round(v, 9) for k, v in box.items()}})
        for item in (extra or {}).get(index, []):
            detections.append(dict(item))
        frames.append({"frame_index": index, "pts": pts, "session": 0, "detections": detections})
    return frames


LAYOUT = {
    "id": "hospital-access-example",
    "name": "Hospital access junction",
    "data_source": "Simulated footage",
    "bounds": {"min_x": -40, "max_x": 40, "min_z": -40, "max_z": 30},
    "roads": [
        {"id": "main-road", "x": 0, "z": 0, "width": 80, "depth": 6.4},
        {"id": "access-road", "x": 0, "z": -17.5, "width": 6.4, "depth": 35},
    ],
    "buildings": [{"id": "hospital", "name": "Hospital entrance", "x": -19, "z": -23, "width": 19, "depth": 10, "height": 7}],
    "zones": [{"id": "access-zone", "name": "Keep access clear", "x": 0, "z": -12, "width": 6.4, "depth": 13, "state": "protected"}],
    "cameras": [
        {"id": "camera-west", "name": "West camera", "x": -33, "z": -10, "height": 7},
        {"id": "camera-east", "name": "East camera", "x": 29, "z": 12, "height": 7},
    ],
}
COORDINATES = {"unit": "m", "axes": "X east-west, Z north-south, Y up", "origin": "junction centre"}


class Phase03Base(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user("p3-owner")
        grant(self.user, "labeler")
        self.client.force_login(self.user)
        self.site = Site.objects.create(created_by=self.user, name="Hospital junction")
        self.west = self.camera("West camera", WEST, [("car", car_path), ("van", van_path)], start=0.0, duration=8.0)
        self.east = self.camera("East camera", EAST, [("car", car_path)], start=EAST_START, duration=8.0)

    def camera(self, name, projection, vehicles, *, start, duration, user=None, site=None, width=1280, height=720, extra=None):
        user = user or self.user
        site = site or self.site
        source = OperationSource.objects.create(site=site, name=name, kind="recorded_video")
        view = SourceViewVersion.objects.create(
            source=source, version=1, created_by=user, configuration=dict(VIEW), configuration_sha256=_sha(VIEW)
        )
        recording = OperationSourceRecording.objects.create(
            source=source,
            created_by=user,
            storage_key=f"rec/{source.id}.mp4",
            filename=f"junction-zero-sim-{name.split()[0].lower()}.mp4",
            sha256="a" * 64,
            size_bytes=10,
            width=width,
            height=height,
            duration_seconds=duration,
            captured_at=dt.datetime(2026, 12, 1, 10, 0, 0, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=start),
        )
        execution = self.execution(user, source, recording, view, frames_for(projection, vehicles, start=start, duration=duration, extra=extra))
        return {"source": source, "view": view, "recording": recording, "execution": execution, "projection": projection}

    def execution(self, user, source, recording, view, frames, *, view_id=None):
        operation = Operation.objects.create(created_by=user, site=source.site, source=source, name=f"Watch {source.name}")
        draft = OperationDraft.objects.create(created_by=user, operation=operation, name="Watch")
        pins = {"source_view": {"id": str(view_id or view.id), "source_id": str(source.id), "version": 1}}
        snapshot = {"kind": "operation_release_bundle", "component_pins": pins}
        bundle = OperationReleaseBundle.objects.create(
            operation=operation, draft=draft, draft_revision=1, number=1, created_by=user, snapshot=snapshot, snapshot_sha256=_sha(snapshot)
        )
        return OperationExecution.objects.create(
            bundle=bundle,
            recording=recording,
            created_by=user,
            bundle_sha256=bundle.snapshot_sha256,
            recording_sha256=recording.sha256,
            pins=pins,
            status=OperationExecution.SUCCEEDED,
            result={
                "detector": {"frames": frames, "model_version_id": "sim", "frame_policy": "every_frame"},
                "access": {"configuration": dict(access_rules.DEFAULT_CONFIGURATION)},
            },
        )

    # --- API helpers ---

    def post(self, url, payload, client=None):
        return (client or self.client).post(url, data=json.dumps(payload), content_type="application/json")

    def make_layout(self, site=None, client=None):
        response = self.post(
            "/api/junction/layouts",
            {
                "site_id": str((site or self.site).id),
                "coordinate_system": COORDINATES,
                "layout": LAYOUT,
                "landmarks": [{"id": key, "name": key.replace("-", " "), "road": list(value)} for key, value in LANDMARKS.items()],
            },
            client,
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["layout_version"]

    def calibrate(self, camera, layout, points=None):
        response = self.post(
            "/api/junction/calibrations",
            {
                "source_id": str(camera["source"].id),
                "source_view_version_id": str(camera["view"].id),
                "layout_version_id": layout["id"],
                "reference_points": points or reference_points(camera["projection"]),
            },
        )
        return response

    def align(self, camera, **payload):
        body = {"recording_id": str(camera["recording"].id), "clock_label": "Junction common time", **payload}
        return self.post("/api/junction/alignments", body)

    def map(self, camera, calibration_id, alignment_id):
        return self.post(
            "/api/junction/mappings",
            {"execution_id": str(camera["execution"].id), "calibration_id": calibration_id, "alignment_id": alignment_id},
        )

    def full_flow(self):
        layout = self.make_layout()
        west_cal = self.calibrate(self.west, layout)
        east_cal = self.calibrate(self.east, layout)
        self.assertEqual(west_cal.status_code, 201, west_cal.content)
        self.assertEqual(east_cal.status_code, 201, east_cal.content)
        west_cal, east_cal = west_cal.json()["calibration"], east_cal.json()["calibration"]
        west_align = self.align(self.west, method="reference")
        self.assertEqual(west_align.status_code, 201, west_align.content)
        west_map = self.map(self.west, west_cal["id"], west_align.json()["alignment"]["id"])
        self.assertEqual(west_map.status_code, 201, west_map.content)
        west_set = west_map.json()["mapped_set"]
        east_align = self.align(
            self.east,
            method="track_alignment",
            reference_mapped_set_id=west_set["id"],
            execution_id=str(self.east["execution"].id),
            calibration_id=east_cal["id"],
        )
        self.assertEqual(east_align.status_code, 201, east_align.content)
        east_alignment = east_align.json()["alignment"]
        east_map = self.map(self.east, east_cal["id"], east_alignment["id"])
        self.assertEqual(east_map.status_code, 201, east_map.content)
        east_set = east_map.json()["mapped_set"]
        match = self.post("/api/junction/match-sets", {"mapped_set_ids": [west_set["id"], east_set["id"]], "name": "Test run"})
        self.assertEqual(match.status_code, 201, match.content)
        return {
            "layout": layout,
            "west_cal": west_cal,
            "east_cal": east_cal,
            "west_set": west_set,
            "east_set": east_set,
            "east_alignment": east_alignment,
            "match": match.json()["match_set"],
        }

    def snapshot(self, match_id, t, client=None):
        return (client or self.client).get(f"/api/junction/match-sets/{match_id}/snapshot", {"t": t})


class LayoutAndCalibrationTests(Phase03Base):
    def test_layout_version_is_stored_with_its_digest_and_numbered_per_site(self):
        first = self.make_layout()
        second = self.make_layout()
        self.assertEqual((first["version"], second["version"]), (1, 2))
        self.assertEqual(first["layout_sha256"], second["layout_sha256"])
        self.assertEqual(first["coordinate_system"]["unit"], "m")
        self.assertNotIn("display_camera", json.dumps(first["layout"]))
        row = RoadLayoutVersion.objects.get(id=first["id"])
        with self.assertRaises(ValueError):
            row.save()

    def test_layout_validation_refuses_bad_input_with_a_sentence(self):
        base = {
            "site_id": str(self.site.id),
            "coordinate_system": COORDINATES,
            "layout": LAYOUT,
            "landmarks": [{"id": key, "name": key, "road": list(value)} for key, value in LANDMARKS.items()],
        }
        cases = [
            ({**base, "coordinate_system": {**COORDINATES, "unit": "ft"}}, "metres"),
            ({**base, "landmarks": base["landmarks"][:3]}, "between 4 and"),
            ({**base, "extra": 1}, "Unsupported field"),
            ({**base, "layout": {**LAYOUT, "roads": [{"id": "r", "x": 0, "z": 0, "width": -1, "depth": 2}]}}, "positive"),
            ({**base, "landmarks": [*base["landmarks"][:4], {"id": "x", "name": "x", "road": [math.inf, 0]}]}, None),
        ]
        for payload, words in cases:
            response = self.client.post("/api/junction/layouts", data=json.dumps(payload, allow_nan=True), content_type="application/json")
            self.assertEqual(response.status_code, 400, payload)
            if words:
                self.assertIn(words, response.json()["error"])

    def test_calibration_is_fitted_measured_and_versioned(self):
        layout = self.make_layout()
        response = self.calibrate(self.west, layout)
        self.assertEqual(response.status_code, 201, response.content)
        calibration = response.json()["calibration"]
        self.assertEqual(calibration["status"], "valid")
        self.assertEqual(calibration["version"], 1)
        self.assertEqual(calibration["fit"]["method"], "normalized DLT")
        self.assertLess(calibration["check"]["rms_check_m"], 1e-3)
        self.assertLess(calibration["leave_one_out"]["rms_m"], 1e-3)
        self.assertGreaterEqual(len(calibration["valid_region_road"]), 3)
        self.assertFalse(calibration["review"]["view_changed"])
        self.assertEqual(len(calibration["configuration_sha256"]), 64)
        self.assertEqual(self.calibrate(self.west, layout).json()["calibration"]["version"], 2)

    def test_degenerate_reference_points_are_refused_with_the_plain_sentence(self):
        layout = self.make_layout()
        points = reference_points(WEST)[:3]
        response = self.calibrate(self.west, layout, points)
        self.assertEqual(response.status_code, 400)
        self.assertIn("At least 4 reference points", response.json()["error"])
        line = [{"landmark_id": key, "image": [0.1 + 0.1 * i, 0.5], "use": "fit"} for i, key in enumerate(list(LANDMARKS)[:5])]
        response = self.calibrate(self.west, layout, line)
        self.assertEqual(response.status_code, 400)
        self.assertIn("one line", response.json()["error"])
        bad = reference_points(WEST)
        bad[0]["landmark_id"] = "nowhere"
        self.assertIn("landmark", self.calibrate(self.west, layout, bad).json()["error"])
        self.assertFalse(CameraCalibrationVersion.objects.exists())

    def test_a_new_view_version_puts_the_calibration_under_review(self):
        layout = self.make_layout()
        calibration = self.calibrate(self.west, layout).json()["calibration"]
        moved = {**VIEW, "width": 1920, "height": 1080}
        SourceViewVersion.objects.create(
            source=self.west["source"], version=2, created_by=self.user, configuration=moved, configuration_sha256=_sha(moved)
        )
        detail = self.client.get(f"/api/junction/calibrations/{calibration['id']}").json()["calibration"]
        self.assertTrue(detail["review"]["view_changed"])
        self.assertEqual(detail["review"]["message"], "The camera view changed; review the calibration before mapping.")


class MappingTests(Phase03Base):
    def setUp(self):
        super().setUp()
        self.layout = self.make_layout()
        self.calibration = self.calibrate(self.west, self.layout).json()["calibration"]
        self.alignment = self.align(self.west, method="reference").json()["alignment"]

    def test_mapping_recovers_true_positions_and_is_idempotent(self):
        response = self.map(self.west, self.calibration["id"], self.alignment["id"])
        self.assertEqual(response.status_code, 201, response.content)
        mapped = response.json()["mapped_set"]
        again = self.map(self.west, self.calibration["id"], self.alignment["id"])
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json()["mapped_set"]["id"], mapped["id"])
        self.assertEqual(MappedObservationSet.objects.count(), 1)
        detail = self.client.get(f"/api/junction/mappings/{mapped['id']}").json()["mapped_set"]
        self.assertGreater(len(detail["observations"]), 50)
        for row in detail["observations"]:
            truth = (car_path if row["label"] == "car" else van_path)(row["common_t"])
            self.assertLess(math.hypot(row["road"][0] - truth[0], row["road"][1] - truth[1]), 0.01)
            self.assertEqual(row["quality"], "ok")
            self.assertGreater(row["radius_m"], 0)
            self.assertEqual(row["pts"], row["common_t"])
        self.assertEqual({row["track_id"] for row in detail["observations"]}, {1, 2})

    def test_mapping_rejects_edge_horizon_and_outside_boxes_and_never_uses_the_origin(self):
        sky = {"label": "car", "score": 0.9, "x": 0.45, "y": 0.05, "width": 0.05, "height": 0.05}
        edge = {"label": "car", "score": 0.9, "x": 0.3, "y": 0.85, "width": 0.1, "height": 0.15}
        outside = {"label": "car", "score": 0.9, "x": 0.01, "y": 0.55, "width": 0.02, "height": 0.04}
        extra = {index: [sky, edge, outside] for index in range(0, 30)}
        camera = self.camera("Edge camera", WEST, [], start=0.0, duration=3.0, extra=extra)
        calibration = self.calibrate(camera, self.layout).json()["calibration"]
        alignment = self.align(camera, method="reference").json()["alignment"]
        mapped = self.map(camera, calibration["id"], alignment["id"]).json()["mapped_set"]
        detail = self.client.get(f"/api/junction/mappings/{mapped['id']}").json()["mapped_set"]
        self.assertEqual(detail["observations"], [])
        reasons = {row["reason"] for row in detail["rejected"]}
        self.assertEqual(reasons, {"behind the horizon", "box touches frame edge", "outside calibrated area"})
        self.assertTrue(all(row["road"] is None and row["quality"] == "rejected" for row in detail["rejected"]))
        self.assertEqual(detail["stats"]["rejected_count"], 90)

    def test_mapping_is_refused_when_the_view_changed_or_the_calibration_needs_review(self):
        # The run was made on a newer view version than the calibration's.
        moved = {**VIEW}
        new_view = SourceViewVersion.objects.create(
            source=self.west["source"], version=2, created_by=self.user, configuration=moved, configuration_sha256=_sha(moved)
        )
        recording = self.west["recording"]
        execution = self.execution(self.user, self.west["source"], recording, new_view, [])
        response = self.post(
            "/api/junction/mappings",
            {"execution_id": str(execution.id), "calibration_id": self.calibration["id"], "alignment_id": self.alignment["id"]},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "The camera view changed; review the calibration before mapping.")
        # The recording dimensions changed materially (same view version pinned).
        small = OperationSourceRecording.objects.create(
            source=self.west["source"], created_by=self.user, storage_key="k", filename="small.mp4", sha256="b" * 64,
            size_bytes=1, width=640, height=480, duration_seconds=8.0,
        )
        execution = self.execution(self.user, self.west["source"], small, self.west["view"], [])
        alignment = self.post(
            "/api/junction/alignments", {"recording_id": str(small.id), "clock_label": "Junction common time", "method": "reference"}
        ).json()["alignment"]
        response = self.post(
            "/api/junction/mappings",
            {"execution_id": str(execution.id), "calibration_id": self.calibration["id"], "alignment_id": alignment["id"]},
        )
        self.assertEqual(response.json()["error"], "The camera view changed; review the calibration before mapping.")
        # A calibration without check points needs review and cannot be used.
        unchecked = self.calibrate(self.west, self.layout, reference_points(WEST, check=())).json()["calibration"]
        self.assertEqual(unchecked["status"], "needs_review")
        response = self.map(self.west, unchecked["id"], self.alignment["id"])
        self.assertEqual(response.status_code, 400)
        self.assertIn("needs review", response.json()["error"])
        # An alignment of another recording is refused.
        east_alignment = self.align(self.east, method="reference").json()["alignment"]
        response = self.map(self.west, self.calibration["id"], east_alignment["id"])
        self.assertIn("different recording", response.json()["error"])
        self.assertEqual(MappedObservationSet.objects.count(), 0)


class ClockAlignmentApiTests(Phase03Base):
    def test_track_alignment_recovers_the_unequal_start_and_records_its_sources(self):
        flow = self.full_flow()
        alignment = flow["east_alignment"]
        self.assertEqual(alignment["method"], "track_alignment")
        self.assertAlmostEqual(alignment["offset_seconds"], EAST_START, delta=0.03)
        self.assertGreater(alignment["residual_error_seconds"], 0)
        records = alignment["source_records"]
        self.assertEqual(records["reference_mapped_set_id"], flow["west_set"]["id"])
        self.assertGreaterEqual(records["pairs"], 30)
        self.assertTrue(records["candidates"])
        self.assertTrue(alignment["active"])

    def test_manual_and_container_alignments_and_newest_wins(self):
        self.align(self.west, method="reference")
        manual = self.align(
            self.east, method="manual_sync_event", reference_recording_id=str(self.west["recording"].id), reference_event_pts=5.0, event_pts=3.0
        )
        self.assertEqual(manual.status_code, 201, manual.content)
        manual = manual.json()["alignment"]
        self.assertAlmostEqual(manual["offset_seconds"], 2.0)
        self.assertAlmostEqual(manual["residual_error_seconds"], 0.1)
        container = self.align(self.east, method="container_creation_time", reference_recording_id=str(self.west["recording"].id))
        self.assertEqual(container.status_code, 201, container.content)
        container = container.json()["alignment"]
        self.assertAlmostEqual(container["offset_seconds"], 2.0)
        self.assertAlmostEqual(container["residual_error_seconds"], 1.0)
        self.assertIn("do not prove", container["source_records"]["note"])
        listed = self.client.get("/api/junction/alignments", {"recording_id": str(self.east["recording"].id)}).json()["alignments"]
        self.assertEqual([(row["version"], row["active"]) for row in listed], [(2, True), (1, False)])
        self.assertEqual(SourceClockAlignment.objects.filter(recording=self.east["recording"]).count(), 2)

    def test_alignment_validation(self):
        response = self.align(self.east, method="manual_sync_event", reference_recording_id=str(self.west["recording"].id), reference_event_pts=5.0, event_pts=3.0)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Align the reference recording", response.json()["error"])
        self.assertIn("Choose a method", self.align(self.east, method="guess").json()["error"])
        self.assertIn("Unsupported field", self.align(self.east, method="reference", offset_seconds=3).json()["error"])
        self.align(self.west, method="reference")
        too_late = self.align(self.east, method="manual_sync_event", reference_recording_id=str(self.west["recording"].id), reference_event_pts=5.0, event_pts=99.0)
        self.assertIn("within its recording", too_late.json()["error"])


class MatchAndSnapshotTests(Phase03Base):
    def setUp(self):
        super().setUp()
        self.flow = self.full_flow()
        self.match = self.flow["match"]

    def test_one_vehicle_seen_twice_is_one_group_and_the_other_stays_single(self):
        self.assertEqual(len(self.match["groups"]), 1)
        group = self.match["groups"][0]
        self.assertEqual({member["source_id"] for member in group["members"]}, {str(self.west["source"].id), str(self.east["source"].id)})
        self.assertEqual(group["label"], "car")
        self.assertEqual(self.match["uncertain"], [])
        self.assertEqual([(row["source_id"], row["label"]) for row in self.match["unmatched"]], [(str(self.west["source"].id), "van")])
        self.assertIn("not proof of identity", self.match["note"])

    def test_detail_lists_layout_cameras_and_common_time(self):
        detail = self.client.get(f"/api/junction/match-sets/{self.match['id']}").json()
        self.assertEqual(detail["layout"]["roads"][0]["id"], "main-road")
        self.assertEqual(detail["layout_version"]["version"], 1)
        self.assertEqual([c["layout_camera_id"] for c in detail["cameras"]], ["camera-west", "camera-east"])
        self.assertEqual(detail["data_source"], {"kind": "simulated", "label": "Simulated footage"})
        self.assertEqual(detail["time_range"], {"start": 0.0, "end": round(EAST_START + 8.0, 6)})
        names = [camera["name"] for camera in detail["cameras"]]
        self.assertEqual(names, ["West camera", "East camera"])
        east = detail["cameras"][1]
        self.assertEqual(east["calibration"]["status"], "valid")
        self.assertAlmostEqual(east["alignment"]["offset_seconds"], EAST_START, delta=0.03)
        self.assertTrue(east["recording"]["content_url"].endswith("/content"))
        listed = self.client.get("/api/junction/match-sets").json()["match_sets"]
        self.assertEqual([row["id"] for row in listed], [self.match["id"]])
        self.assertEqual(listed[0]["camera_count"], 2)

    def test_snapshot_fuses_the_matched_car_and_shows_the_single_van(self):
        body = self.snapshot(self.match["id"], 4.0).json()
        by_status = {vehicle["status"]: vehicle for vehicle in body["vehicles"]}
        car = by_status["matched"]
        truth = car_path(4.0)
        self.assertLess(math.hypot(car["road"][0] - truth[0], car["road"][1] - truth[1]), 0.1)
        self.assertEqual(len(car["sources"]), 2)
        self.assertEqual(car["id"], "g1")
        self.assertIsNotNone(car["heading"])
        self.assertAlmostEqual(car["heading"], math.atan2(-1.0, 0.0), places=2)  # moving +X
        east_source = next(s for s in car["sources"] if s["source_id"] == str(self.east["source"].id))
        self.assertAlmostEqual(east_source["pts"], east_source["common_t"] - self.flow["east_alignment"]["offset_seconds"], places=5)
        van = by_status["single_camera"]
        self.assertEqual(van["id"], f"cam:{self.west['source'].id}:track:2")
        self.assertEqual(van["label"], "van")
        self.assertEqual({camera["status"] for camera in body["cameras"]}, {"active"})
        self.assertFalse(body["rules"]["future_observations_used"])

    def test_snapshot_never_uses_a_future_observation(self):
        west_obs = self.client.get(f"/api/junction/mappings/{self.flow['west_set']['id']}").json()["mapped_set"]["observations"]
        target = next(row for row in west_obs if row["common_t"] >= 3.0 and row["track_id"] == 2)
        t = round(target["common_t"] - 0.05, 6)
        body = self.snapshot(self.match["id"], t).json()
        for vehicle in body["vehicles"]:
            for source in vehicle["sources"]:
                self.assertLessEqual(source["common_t"], t)
                self.assertGreaterEqual(source["age_s"], 0)
        van = next(v for v in body["vehicles"] if v["label"] == "van")
        self.assertLess(van["sources"][0]["common_t"], target["common_t"])
        for t in (0.0, 0.33, 1.27, 2.01, 5.55, 9.99):
            for vehicle in self.snapshot(self.match["id"], t).json()["vehicles"]:
                self.assertTrue(all(source["common_t"] <= t + 1e-9 for source in vehicle["sources"]))

    def test_camera_status_no_data_before_start_and_stale_after_its_last_frame(self):
        body = self.snapshot(self.match["id"], 1.0).json()
        status = {camera["name"]: camera["status"] for camera in body["cameras"]}
        self.assertEqual(status, {"West camera": "active", "East camera": "no_data"})
        # Vehicles leave at t=6; the west recording runs to 8 s with empty frames, so it stays active.
        body = self.snapshot(self.match["id"], 7.5).json()
        self.assertEqual(body["vehicles"], [])
        self.assertEqual({camera["status"] for camera in body["cameras"]}, {"active"})
        body = self.snapshot(self.match["id"], 8.9).json()
        status = {camera["name"]: camera["status"] for camera in body["cameras"]}
        self.assertEqual(status, {"West camera": "no_data", "East camera": "active"})

    def test_a_camera_whose_frames_stop_is_stale(self):
        stale = self.camera("North camera", EAST, [("car", car_path)], start=0.0, duration=4.0)
        stale["recording"].duration_seconds = 9.0  # the file runs on, but analysis stopped at 4 s
        OperationSourceRecording.objects.filter(pk=stale["recording"].pk).update(duration_seconds=9.0)
        stale["recording"].refresh_from_db()
        calibration = self.calibrate(stale, self.flow["layout"]).json()["calibration"]
        alignment = self.align(stale, method="reference").json()["alignment"]
        mapped = self.map(stale, calibration["id"], alignment["id"]).json()["mapped_set"]
        match = self.post("/api/junction/match-sets", {"mapped_set_ids": [self.flow["west_set"]["id"], mapped["id"]]}).json()["match_set"]
        body = self.snapshot(match["id"], 6.0).json()
        status = {camera["name"]: (camera["status"], camera["last_common_t"]) for camera in body["cameras"]}
        self.assertEqual(status["North camera"], ("stale", 4.0))
        self.assertEqual(status["West camera"][0], "active")

    def test_snapshot_lists_incidents_on_member_recordings_with_a_link(self):
        execution = self.west["execution"]
        incident = AccessIncident.objects.create(
            operation=execution.bundle.operation,
            execution=execution,
            recording=execution.recording,
            identity_sha256="f" * 64,
            kind="blocked_access",
            evidence_status="sufficient",
            zone_id="access-zone",
            zone_name="Keep access clear",
            track_id="t2",
            label="van",
            first_seen_pts=1.0,
            stopped_since_pts=2.0,
            candidate_pts=3.0,
            last_observed_pts=5.0,
            evidence={},
            evidence_sha256="e" * 64,
        )
        body = self.snapshot(self.match["id"], 4.0).json()
        self.assertEqual(len(body["incidents"]), 1)
        row = body["incidents"][0]
        self.assertEqual(row["id"], str(incident.id))
        self.assertEqual(row["url"], f"/junction/incidents?incident={incident.id}&t=4.0")
        van = next(v for v in body["vehicles"] if v["label"] == "van")
        self.assertEqual(van["sources"][0]["incident_ids"], [str(incident.id)])
        self.assertEqual(self.snapshot(self.match["id"], 6.0).json()["incidents"], [])

    def test_timeline_lists_the_incident_candidate_and_stays_ongoing_until_resolved(self):
        execution = self.west["execution"]
        AccessIncident.objects.create(
            operation=execution.bundle.operation, execution=execution, recording=execution.recording,
            identity_sha256="d" * 64, kind="blocked_access", evidence_status="sufficient", zone_id="access-zone",
            zone_name="Keep access clear", track_id="t2", label="van", first_seen_pts=1.0, stopped_since_pts=2.0,
            candidate_pts=3.0, last_observed_pts=5.0, evidence={}, evidence_sha256="c" * 64,
        )
        response = self.client.get(f"/api/junction/match-sets/{self.match['id']}/timeline")
        self.assertEqual(response.status_code, 200)
        entries = response.json()["entries"]
        self.assertEqual([item["stage"] for item in entries], ["detect"])
        entry = entries[0]
        self.assertEqual(entry["text"], "Van stopped in the emergency lane \u2014 incident candidate")
        # Nothing resolved it: leaving view is never clearance, so the page shows Ongoing at every time.
        self.assertIsNone(entry["resolved_t"])
        self.assertIsNone(entry["resolution"])

    # --- responder steps (Respond & verify: who is called, and how far each got) ---------------------------------

    def make_incident(self, kind="blocked_access", *, stopped=2.0, candidate=3.0, last=5.0, identity="e"):
        execution = self.west["execution"]
        return AccessIncident.objects.create(
            operation=execution.bundle.operation, execution=execution, recording=execution.recording,
            identity_sha256=identity * 64, kind=kind, evidence_status="sufficient", zone_id="access-zone",
            zone_name="Keep access clear", track_id="t2", label="van", first_seen_pts=1.0, stopped_since_pts=stopped,
            candidate_pts=candidate, last_observed_pts=last, evidence={}, evidence_sha256="c" * 64,
        )

    def recommend_stored(self, incident, context=None, *, strip_responders=False, at=4.0):
        configuration, _ = JunctionConfigurationVersion.objects.get_or_create(
            site=self.site, version=1, defaults=dict(configuration_sha256="d" * 64, created_by=self.user,
            configuration={"version": 1, "capabilities": ["loudspeaker", "variable_message_sign", "tow_service", "signal_priority"]}))
        playbook = playbook_rules.load_playbook()
        result = playbook_rules.recommend(incident.kind, context or {}, playbook, configuration.configuration)
        top = result["recommendations"][0]
        entry = {k: v for k, v in top.items() if not (strip_responders and k == "responders")}
        return IncidentRecommendation.objects.create(
            incident=incident, batch=uuid.uuid4(), rule_version=result["rule_version"],
            playbook_version=result["playbook_version"], playbook_sha256=result["playbook_sha256"],
            configuration=configuration, entry_id=top["entry_id"], status=top["status"], rank=top["rank"],
            reason=top["reason"], entry=entry,
            inputs={"context": {"evaluated_at_common_t": at}, "configuration_version": 1})

    def act(self, incident, action, source_pts, revision):
        return AccessIncidentAction.objects.create(
            incident=incident, action=action, to_state="confirmed", revision=revision, actor=self.user,
            source_pts=source_pts)

    def timeline(self):
        return self.client.get(f"/api/junction/match-sets/{self.match['id']}/timeline").json()

    def respond(self, body):
        return [e for e in body["entries"] if e["stage"] == "respond"]

    def test_no_recommendation_means_no_responders(self):
        self.make_incident()
        body = self.timeline()
        self.assertEqual(self.respond(body), [])
        self.assertEqual(body["responder_roles"], [])
        self.assertEqual([e["responders"] for e in body["entries"]], [[]])

    def test_responder_steps_are_recorded_estimated_and_never_invent_a_clearance(self):
        incident = self.make_incident()
        self.recommend_stored(incident)
        body = self.timeline()
        (entry,) = self.respond(body)
        (security,) = entry["responders"]
        self.assertEqual((security["role_id"], security["channel"]), ("security", "5G push to handheld"))
        self.assertEqual(security["task"], "Go to the vehicle and ask the driver to move")
        self.assertEqual([s["state"] for s in security["steps"]], ["notified", "acknowledged", "on_scene", "cleared"])
        notified, ack, scene, cleared = security["steps"]
        self.assertEqual((notified["t"], notified["source"]), (4.0, "recorded"))
        self.assertEqual((ack["t"], ack["source"]), (14.0, "estimate"))      # 10 s expected
        self.assertEqual((scene["t"], scene["source"]), (49.0, "estimate"))  # 45 s expected
        self.assertEqual((cleared["t"], cleared["source"]), (None, None))   # not resolved: never invented
        self.assertEqual(body["responder_roles"], [{"role_id": "security", "role": "Security (ground staff)",
                                                     "channel": "5G push to handheld"}])

    def test_acknowledge_action_is_the_recorded_acknowledgement_and_clearance_is_observed(self):
        incident = self.make_incident()
        self.recommend_stored(incident)
        self.act(incident, AccessIncidentAction.ACKNOWLEDGE, 6.5, 2)
        self.act(incident, AccessIncidentAction.CONFIRM_CLEARANCE, 9.0, 3)
        (entry,) = self.respond(self.timeline())
        notified, ack, scene, cleared = entry["responders"][0]["steps"]
        self.assertEqual((ack["t"], ack["source"]), (6.5, "recorded"))
        self.assertEqual((cleared["t"], cleared["source"]), (9.0, "observed"))
        # The 45 s estimate would be after the clearance: the access cleared first, so on scene is not needed.
        self.assertEqual((scene["t"], scene["source"]), (None, "not_needed"))

    def test_old_stored_entries_without_responders_fall_back_to_the_current_playbook(self):
        incident = self.make_incident()
        self.recommend_stored(incident, strip_responders=True)
        (entry,) = self.respond(self.timeline())
        self.assertEqual([r["role_id"] for r in entry["responders"]], ["security"])
        self.assertEqual(entry["responders"][0]["steps"][0]["t"], 4.0)

    def test_signal_control_and_ambulance_crew_appear_for_conflict_and_spillback_incidents(self):
        conflict = self.make_incident("emergency_access_conflict", identity="1")
        self.recommend_stored(conflict, {"emergency_approaching": True})
        spill = self.make_incident("queue_spillback_risk", stopped=6.0, candidate=6.5, last=7.0, identity="2")
        self.recommend_stored(spill, at=6.5)
        # A possible conflict never reaches the timeline, with or without a recommendation.
        self.make_incident("possible_conflict", identity="3")
        body = self.timeline()
        self.assertEqual([e["stage"] for e in body["entries"]], ["respond", "respond"])
        roles = [[r["role_id"] for r in e["responders"]] for e in body["entries"]]
        self.assertEqual(roles, [["ambulance_crew", "security"], ["signal_control", "traffic_officer"]])
        signal = body["entries"][1]["responders"][0]
        self.assertEqual(signal["role"], "Traffic signal control centre")
        self.assertIn("Automatic", signal["channel"])
        self.assertEqual({r["role_id"] for r in body["responder_roles"]},
                         {"ambulance_crew", "security", "signal_control", "traffic_officer"})

    def test_timeline_is_empty_for_normal_conditions_and_private_to_the_owner(self):
        url = f"/api/junction/match-sets/{self.match['id']}/timeline"
        self.assertEqual(self.client.get(url).json()["entries"], [])
        other = get_user_model().objects.create_user("p3-timeline-other")
        grant(other, "viewer")
        client = self.client_class()
        client.force_login(other)
        self.assertEqual(client.get(url).status_code, 404)
        self.assertEqual(self.client_class().get(url).status_code, 401)

    def test_snapshot_time_is_validated(self):
        url = f"/api/junction/match-sets/{self.match['id']}/snapshot"
        for value in (None, "", "abc", "nan", "inf", "-5", "11.5"):
            response = self.client.get(url, {} if value is None else {"t": value})
            self.assertEqual(response.status_code, 400, value)
            self.assertIn("Choose a time t", response.json()["error"])
        self.assertEqual(self.client.get(url, {"t": "-0.5"}).status_code, 200)
        self.assertEqual(self.client.get(url, {"t": "10.9"}).status_code, 200)

    def test_match_set_validation(self):
        west = self.flow["west_set"]["id"]
        self.assertIn("between 2", self.post("/api/junction/match-sets", {"mapped_set_ids": [west]}).json()["error"])
        self.assertIn("listed twice", self.post("/api/junction/match-sets", {"mapped_set_ids": [west, west]}).json()["error"])
        self.assertIn("Unsupported field", self.post("/api/junction/match-sets", {"mapped_set_ids": [west], "x": 1}).json()["error"])


class OwnerIsolationTests(Phase03Base):
    def test_another_person_gets_404_everywhere(self):
        flow = self.full_flow()
        other = get_user_model().objects.create_user("p3-other")
        grant(other, "labeler")
        client = self.client_class()
        client.force_login(other)
        for url in (
            f"/api/junction/layouts/{flow['layout']['id']}",
            f"/api/junction/calibrations/{flow['west_cal']['id']}",
            f"/api/junction/mappings/{flow['west_set']['id']}",
            f"/api/junction/match-sets/{flow['match']['id']}",
        ):
            self.assertEqual(client.get(url).status_code, 404, url)
        self.assertEqual(self.snapshot(flow["match"]["id"], 3.0, client).status_code, 404)
        for url, listing in (
            ("/api/junction/layouts", "layout_versions"),
            ("/api/junction/calibrations", "calibrations"),
            ("/api/junction/alignments", "alignments"),
            ("/api/junction/mappings", "mapped_sets"),
            ("/api/junction/match-sets", "match_sets"),
        ):
            self.assertEqual(client.get(url).json()[listing], [], url)
        writes = [
            ("/api/junction/calibrations", {"source_id": str(self.west["source"].id), "source_view_version_id": str(self.west["view"].id), "layout_version_id": flow["layout"]["id"], "reference_points": reference_points(WEST)}),
            ("/api/junction/alignments", {"recording_id": str(self.west["recording"].id), "clock_label": "x", "method": "reference"}),
            ("/api/junction/mappings", {"execution_id": str(self.west["execution"].id), "calibration_id": flow["west_cal"]["id"], "alignment_id": flow["east_alignment"]["id"]}),
            ("/api/junction/match-sets", {"mapped_set_ids": [flow["west_set"]["id"], flow["east_set"]["id"]]}),
            ("/api/junction/layouts", {"site_id": str(self.site.id), "coordinate_system": COORDINATES, "layout": LAYOUT, "landmarks": [{"id": k, "name": k, "road": list(v)} for k, v in LANDMARKS.items()]}),
        ]
        for url, payload in writes:
            self.assertEqual(self.post(url, payload, client).status_code, 404, url)

    def test_a_viewer_cannot_write_and_anonymous_must_sign_in(self):
        viewer = get_user_model().objects.create_user("p3-viewer")
        grant(viewer, "viewer")
        client = self.client_class()
        client.force_login(viewer)
        self.assertEqual(self.post("/api/junction/layouts", {}, client).status_code, 403)
        self.assertEqual(client.get("/api/junction/match-sets").status_code, 200)
        self.assertEqual(self.client_class().get("/api/junction/match-sets").status_code, 401)

    def test_the_recorded_page_renders_for_a_viewer(self):
        viewer = get_user_model().objects.create_user("p3-page")
        grant(viewer, "viewer")
        client = self.client_class()
        client.force_login(viewer)
        response = client.get("/junction/recorded")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["nav"], "junction-recorded")
        self.assertContains(response, 'data-testid="nav-junction-recorded-link" aria-current="page"')


class TimelineEmergencyHandoverTests(SimpleTestCase):
    def test_a_warning_picked_up_under_a_new_track_continues_and_resolves(self):
        from types import SimpleNamespace

        from .junction_timeline import _forecast_entries

        def warning(wid, raised, end, eta):
            return {"warning_id": wid, "label": "ambulance", "raised_t": raised, "end_t": end,
                    "arrival_at_raise": {"seconds": 2.0}, "zone_state_at_raise": "blocked",
                    "last": {"arrival": {"seconds": eta}}}

        forecast = SimpleNamespace(spillback_warnings=[], emergency_warnings=[
            warning("e1", 25.4, 29.0, 1.5), warning("e2", 29.0, 32.6, 0.0)])
        entries = _forecast_entries(forecast, 90.0)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["t"], 25.4)
        self.assertEqual(entries[0]["resolution"], "ambulance reached the entrance")

        separate = SimpleNamespace(spillback_warnings=[], emergency_warnings=[
            warning("e1", 10.0, 12.0, 4.0), warning("e2", 30.0, 32.0, 0.0)])
        self.assertEqual(len(_forecast_entries(separate, 90.0)), 2)
