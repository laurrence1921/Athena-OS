"""Junction Zero phase 01: blocked-access incident records and operator review.

Updated for phase 02: clearance is confirmed only from ``clearance_pending``
(confirm -> record_response -> mark_clearance_pending -> confirm_clearance). The full
phase 02 operations contract is covered in ``tests_access_operations``.

Fixtures are plain database rows (site, source, operation, draft, bundle, recording, execution);
nothing here depends on the detection rule engine. Candidates follow the documented contract.
"""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import Client, TestCase, override_settings

from .models import (
    AccessIncident,
    AccessIncidentAction,
    Operation,
    OperationDraft,
    OperationExecution,
    OperationReleaseBundle,
    OperationSource,
    OperationSourceRecording,
    Site,
)
from .operations import access_incidents as service
from .operations.access_incidents import CandidateConflictError, CandidateValidationError
from .tests import grant


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class IncidentBase(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp(prefix="aci-media-")
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)
        User = get_user_model()
        self.user = User.objects.create_user("aci-owner")
        grant(self.user, "labeler")
        self.client.force_login(self.user)
        self.execution = self.make_execution(self.user)

    def make_execution(self, user, *, recording=None, store=True, pins=None):
        site = Site.objects.create(created_by=user, name="Hospital")
        source = OperationSource.objects.create(site=site, name="North gate camera", kind="recorded_video")
        operation = Operation.objects.create(created_by=user, site=site, source=source, name="Access watch")
        if recording is None:
            key = f"operation-source-recordings/{source.id}/rec.mp4"
            if store:
                key = default_storage.save(key, ContentFile(b"fake-mp4-bytes"))
            recording = OperationSourceRecording.objects.create(
                source=source,
                created_by=user,
                storage_key=key,
                filename="junction-zero-sim-blocked.mp4",
                sha256="a" * 64,
                size_bytes=14,
                width=1280,
                height=720,
                duration_seconds=120.0,
            )
        else:
            operation = Operation.objects.create(
                created_by=user, site=recording.source.site, source=recording.source, name="Access watch 2"
            )
        draft = OperationDraft.objects.create(created_by=user, operation=operation, name="Access watch")
        snapshot = {"kind": "operation_release_bundle", "component_pins": dict(pins or {})}
        bundle = OperationReleaseBundle.objects.create(
            operation=operation,
            draft=draft,
            draft_revision=1,
            number=OperationReleaseBundle.objects.filter(operation=operation).count() + 1,
            created_by=user,
            snapshot=snapshot,
            snapshot_sha256=_sha(json.dumps(snapshot, sort_keys=True)),
        )
        return OperationExecution.objects.create(
            bundle=bundle,
            recording=recording,
            created_by=user,
            bundle_sha256=bundle.snapshot_sha256,
            recording_sha256=recording.sha256,
            status=OperationExecution.SUCCEEDED,
        )

    def candidate(self, execution=None, *, identity="1", clear_from=40.0, status="sufficient", **changes):
        execution = execution or self.execution
        data = {
            "identity_sha256": _sha(f"identity-{identity}"),
            "kind": "blocked_access",
            "evidence_status": status,
            "insufficient_reasons": [] if status == "sufficient" else ["Frames were sampled 4 s apart."],
            "zone": {"id": "zone-ambulance", "name": "Ambulance bay", "corners": [[0.1, 0.5], [0.5, 0.5], [0.5, 0.9], [0.1, 0.9]]},
            "track_id": "t7",
            "label": "car",
            "first_seen_pts": 10.0,
            "stopped_since_pts": 12.0,
            "candidate_pts": 22.0,
            "last_observed_in_zone_pts": 35.0,
            "stop_duration_seconds": 23.0,
            "motion": {"max_displacement": 0.004, "threshold": 0.01, "window_seconds": 3.0},
            "observation": {"frames_in_episode": 125, "max_gap_seconds": 0.2, "visible_frames": 120},
            "clearance": {
                "observed_clear_from_pts": clear_from,
                "clear_seconds_required": 5.0,
                "zone_observed_until_pts": 120.0 if clear_from is not None else 36.0,
                "reason": "observed_empty" if clear_from is not None else "recording_ended",
            },
            "evidence_frames": [
                {"frame_index": 300, "pts": 12.0, "box": {"x": 0.2, "y": 0.6, "width": 0.15, "height": 0.2, "score": 0.91}},
                {"frame_index": 550, "pts": 22.0, "box": {"x": 0.2, "y": 0.6, "width": 0.15, "height": 0.2, "score": 0.88}},
            ],
            "refs": {
                "recording_id": str(execution.recording_id),
                "recording_sha256": execution.recording_sha256,
                "source_id": str(execution.recording.source_id),
                "execution_id": str(execution.pk),
                "recipe_version_id": "recipe-1",
                "recipe_sha256": "b" * 64,
                "recipe_configuration": {"min_stop_seconds": 10},
                "geometry_version_id": "geo-1",
                "geometry_sha256": "c" * 64,
                "model_version_id": "yolo-vehicles-1",
                "model_artifact_sha256": "d" * 64,
                "frame_policy": "every_frame",
                "origin": "detector",
            },
        }
        data.update(changes)
        return data

    def record(self, **kwargs):
        return service.record_candidates(self.execution, [self.candidate(**kwargs)])[0]

    def to_clearance_pending(self, incident):
        """Drive an incident from needs_review to clearance_pending through the API."""
        for action, extra in (
            ("confirm", {}),
            ("record_response", {"reason": "Security called."}),
            ("mark_clearance_pending", {}),
        ):
            response = self.act(incident, action, **extra)
            self.assertEqual(response.status_code, 200, response.content)
        return response

    def act(self, incident, action, *, client=None, **extra):
        incident.refresh_from_db()
        payload = {"action": action, "expected_revision": incident.revision, **extra}
        return (client or self.client).post(
            f"/api/access-incidents/{incident.pk}/actions", data=json.dumps(payload), content_type="application/json"
        )


class RecordCandidatesTests(IncidentBase):
    def test_records_columns_evidence_digest_and_a_detector_history_entry(self):
        incident = self.record()
        self.assertEqual(incident.operation_id, self.execution.bundle.operation_id)
        self.assertEqual(incident.recording_id, self.execution.recording_id)
        self.assertEqual(incident.state, AccessIncident.NEEDS_REVIEW)
        self.assertEqual((incident.zone_id, incident.candidate_pts, incident.last_observed_pts), ("zone-ambulance", 22.0, 35.0))
        self.assertEqual(incident.evidence_sha256, service.evidence_digest(self.candidate()))
        entry = incident.actions.get()
        self.assertEqual((entry.action, entry.actor_id, entry.to_state), ("recorded", None, "needs_review"))

    def test_replaying_the_same_execution_creates_nothing_new(self):
        other_zone = {"id": "zone-fire", "name": "Fire lane", "corners": [[0.6, 0.5], [0.9, 0.5], [0.9, 0.9], [0.6, 0.9]]}
        batch = lambda: [self.candidate(), self.candidate(identity="2", zone=other_zone)]  # noqa: E731
        first = service.record_candidates(self.execution, batch())
        again = service.record_candidates(self.execution, batch())
        self.assertEqual([row.pk for row in first], [row.pk for row in again])
        self.assertEqual(AccessIncident.objects.count(), 2)
        self.assertEqual(AccessIncidentAction.objects.count(), 2)

    def test_a_different_payload_under_a_recorded_identity_is_refused(self):
        self.record()
        changed = self.candidate(candidate_pts=23.0)
        with self.assertRaises(CandidateConflictError):
            service.record_candidates(self.execution, [changed])
        self.assertEqual(AccessIncident.objects.get().candidate_pts, 22.0)

    def test_conflict_within_one_batch_records_nothing(self):
        with self.assertRaises(CandidateConflictError):
            service.record_candidates(self.execution, [self.candidate(), self.candidate(label="truck")])
        self.assertFalse(AccessIncident.objects.exists())

    def test_separate_executions_of_the_same_recording_stay_separate(self):
        other = self.make_execution(self.user, recording=self.execution.recording)
        a = self.record()
        b = service.record_candidates(other, [self.candidate(other)])[0]
        self.assertNotEqual(a.pk, b.pk)
        self.assertEqual(AccessIncident.objects.filter(recording=self.execution.recording).count(), 2)

    def test_strict_validation(self):
        bad = {
            "extra field": lambda c: c.update(extra=1),
            "missing field": lambda c: c.pop("motion"),
            "kind": lambda c: c.update(kind="parking"),
            "status": lambda c: c.update(evidence_status="maybe"),
            "reference origin": lambda c: c["refs"].update(origin="reference"),
            "foreign execution": lambda c: c["refs"].update(execution_id="00000000-0000-0000-0000-000000000000"),
            "wrong recording sha": lambda c: c["refs"].update(recording_sha256="e" * 64),
            "three corners": lambda c: c["zone"].update(corners=c["zone"]["corners"][:3]),
            "corner outside": lambda c: c["zone"]["corners"].__setitem__(0, [1.5, 0.2]),
            "nan": lambda c: c.update(stop_duration_seconds=float("nan")),
            "bool number": lambda c: c.update(candidate_pts=True),
            "time order": lambda c: c.update(candidate_pts=5.0),
            "too many frames": lambda c: c.update(evidence_frames=c["evidence_frames"] * 11),
            "box key": lambda c: c["evidence_frames"][0]["box"].pop("score"),
            "identity": lambda c: c.update(identity_sha256="xyz"),
            "insufficient without reason": lambda c: c.update(evidence_status="insufficient"),
            "clear before last seen": lambda c: c["clearance"].update(observed_clear_from_pts=30.0),
            "negative frames": lambda c: c["observation"].update(frames_in_episode=-1),
        }
        for name, change in bad.items():
            with self.subTest(name):
                candidate = copy.deepcopy(self.candidate())
                change(candidate)
                with self.assertRaises(CandidateValidationError):
                    service.record_candidates(self.execution, [candidate])
        with self.assertRaises(CandidateValidationError):
            service.record_candidates(self.execution, "not a list")
        self.assertFalse(AccessIncident.objects.exists())

    def test_evidence_is_immutable(self):
        incident = self.record()
        incident.candidate_pts = 1.0
        with self.assertRaises(ValueError):
            incident.save()
        with self.assertRaises(ValueError):
            AccessIncident.objects.filter(pk=incident.pk).update(evidence={})
        with self.assertRaises(ValueError):
            incident.actions.get().delete()


class TransitionTests(IncidentBase):
    def test_confirm_then_clearance_closes_and_keeps_history(self):
        incident = self.record()
        response = self.act(incident, "confirm", source_pts=22.5)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["incident"]["state"], "confirmed")
        self.assertEqual(self.act(incident, "record_response", reason="Security called.").status_code, 200)
        self.assertEqual(self.act(incident, "mark_clearance_pending").status_code, 200)
        response = self.act(incident, "confirm_clearance", source_pts=41.0)
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["incident"]
        self.assertEqual((data["state"], data["revision"]), ("closed", 5))
        history = [(a["action"], a["by"], a["from_state"], a["to_state"], a["source_pts"]) for a in data["actions"]]
        self.assertEqual(
            history,
            [
                ("recorded", "detector", None, "needs_review", 22.0),
                ("confirm", "operator", "needs_review", "confirmed", 22.5),
                ("record_response", "operator", "confirmed", "monitoring", None),
                ("mark_clearance_pending", "operator", "monitoring", "clearance_pending", None),
                ("confirm_clearance", "operator", "clearance_pending", "closed", 41.0),
            ],
        )
        self.assertEqual(data["actions"][1]["actor"], f"u{self.user.pk}")
        self.assertEqual(data["allowed_actions"], ["note"])

    def test_dismiss_needs_a_reason(self):
        incident = self.record()
        response = self.act(incident, "dismiss", reason="   ")
        self.assertEqual(response.status_code, 400)
        self.assertIn("why", response.json()["error"])
        response = self.act(incident, "dismiss", reason="Permitted ambulance.")
        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.state, "dismissed")
        self.assertEqual(incident.actions.last().reason, "Permitted ambulance.")

    def test_invalid_transitions_answer_409(self):
        incident = self.record()
        self.assertEqual(self.act(incident, "confirm_clearance", source_pts=41.0).status_code, 409)
        self.act(incident, "confirm")
        self.assertEqual(self.act(incident, "confirm").status_code, 409)
        self.assertEqual(self.act(incident, "dismiss", reason="late").status_code, 409)
        # Phase 02: confirmed -> closed directly is no longer allowed.
        response = self.act(incident, "confirm_clearance", source_pts=41.0)
        self.assertEqual(response.status_code, 409)
        self.assertIn("Mark clearance pending", response.json()["error"])
        self.act(incident, "record_response", reason="Security called.")
        self.act(incident, "mark_clearance_pending")
        self.assertEqual(self.act(incident, "confirm_clearance", source_pts=41.0).status_code, 200)
        for action in ("confirm", "dismiss", "confirm_clearance"):
            with self.subTest(action):
                response = self.act(incident, action, reason="x", source_pts=50.0)
                self.assertEqual(response.status_code, 409)
                self.assertTrue(response.json()["error"].endswith("."))
        dismissed = self.record(identity="2")
        self.act(dismissed, "dismiss", reason="Not stopped.")
        for action in ("confirm", "dismiss", "confirm_clearance"):
            self.assertEqual(self.act(dismissed, action, reason="x", source_pts=50.0).status_code, 409)

    def test_unknown_action_and_bad_fields(self):
        incident = self.record()
        self.assertEqual(self.act(incident, "close").status_code, 400)
        self.assertEqual(self.act(incident, ["confirm"]).status_code, 400)
        self.assertEqual(self.act(incident, "confirm", note="x").status_code, 400)
        self.assertEqual(self.act(incident, "confirm", source_pts=-1).status_code, 400)
        response = self.client.post(
            f"/api/access-incidents/{incident.pk}/actions",
            data=json.dumps({"action": "confirm"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_clearance_refused_without_observed_clearance(self):
        incident = self.record(clear_from=None)
        self.act(incident, "confirm")
        self.act(incident, "record_response", reason="Security called.")
        # Without observed clearance the incident cannot even be marked clearance pending.
        response = self.act(incident, "mark_clearance_pending")
        self.assertEqual(response.status_code, 409)
        self.assertIn("never counts as clearance", response.json()["error"])
        incident.refresh_from_db()
        self.assertEqual(incident.state, "monitoring")
        detail = self.client.get(f"/api/access-incidents/{incident.pk}").json()["incident"]
        self.assertIsNotNone(detail["clearance_refusal"])

    def test_clearance_refused_before_observed_clear_time_or_without_a_time(self):
        incident = self.record(clear_from=40.0)
        self.to_clearance_pending(incident)
        response = self.act(incident, "confirm_clearance", source_pts=39.0)
        self.assertEqual(response.status_code, 409)
        self.assertIn("before the zone was observed clear", response.json()["error"])
        self.assertEqual(self.act(incident, "confirm_clearance").status_code, 400)
        self.assertEqual(self.act(incident, "confirm_clearance", source_pts=500.0).status_code, 409)
        self.assertEqual(self.act(incident, "confirm_clearance", source_pts=40.0).status_code, 200)

    def test_insufficient_evidence_stays_in_review_and_can_be_decided(self):
        incident = self.record(status="insufficient")
        self.assertEqual(incident.state, "needs_review")
        listed = self.client.get("/api/access-incidents").json()["incidents"][0]
        self.assertEqual(listed["evidence_status"], "insufficient")
        self.assertEqual(self.act(incident, "confirm").status_code, 200)

    def test_stale_revision_is_refused_with_409(self):
        incident = self.record()
        stale = incident.revision
        self.assertEqual(self.act(incident, "confirm").status_code, 200)
        response = self.client.post(
            f"/api/access-incidents/{incident.pk}/actions",
            data=json.dumps({"action": "dismiss", "expected_revision": stale, "reason": "Duplicate"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("Someone else changed", response.json()["error"])
        incident.refresh_from_db()
        self.assertEqual((incident.state, incident.actions.count()), ("confirmed", 2))


class AccessTests(IncidentBase):
    def setUp(self):
        super().setUp()
        self.incident = self.record()
        self.other = get_user_model().objects.create_user("aci-other")
        grant(self.other, "approver")
        self.other_client = Client()
        self.other_client.force_login(self.other)

    def test_another_owner_gets_404_and_an_empty_list(self):
        self.assertEqual(self.other_client.get("/api/access-incidents").json()["incidents"], [])
        self.assertEqual(self.other_client.get(f"/api/access-incidents/{self.incident.pk}").status_code, 404)
        self.assertEqual(self.act(self.incident, "confirm", client=self.other_client).status_code, 404)
        self.incident.refresh_from_db()
        self.assertEqual(self.incident.state, "needs_review")

    def test_viewer_can_read_but_not_decide(self):
        grant(self.user, "viewer")
        self.assertEqual(self.client.get("/api/access-incidents").status_code, 200)
        self.assertEqual(self.client.get(f"/api/access-incidents/{self.incident.pk}").status_code, 200)
        self.assertEqual(self.client.get("/junction/incidents").status_code, 200)
        response = self.act(self.incident, "confirm")
        self.assertEqual(response.status_code, 403)
        self.incident.refresh_from_db()
        self.assertEqual(self.incident.state, "needs_review")

    def test_anonymous_is_refused(self):
        anonymous = Client()
        self.assertEqual(anonymous.get("/api/access-incidents").status_code, 401)
        self.assertEqual(anonymous.get(f"/api/access-incidents/{self.incident.pk}").status_code, 401)
        self.assertEqual(self.act(self.incident, "confirm", client=anonymous).status_code, 401)
        self.assertIn(anonymous.get("/junction/incidents", HTTP_ACCEPT="text/html").status_code, (302, 401))

    def test_list_filters(self):
        self.act(self.incident, "confirm")
        self.record(identity="2")
        self.assertEqual(len(self.client.get("/api/access-incidents").json()["incidents"]), 2)
        confirmed = self.client.get("/api/access-incidents?state=confirmed").json()["incidents"]
        self.assertEqual([row["id"] for row in confirmed], [str(self.incident.pk)])
        operation_id = self.incident.operation_id
        self.assertEqual(len(self.client.get(f"/api/access-incidents?operation_id={operation_id}").json()["incidents"]), 2)
        self.assertEqual(len(self.client.get("/api/access-incidents?state=open").json()["incidents"]), 2)
        self.assertEqual(self.client.get("/api/access-incidents?state=bogus").status_code, 400)
        self.assertEqual(self.client.get("/api/access-incidents?operation_id=nope").status_code, 400)


class DetailAndPageTests(IncidentBase):
    def test_detail_has_media_url_and_status(self):
        incident = self.record()
        data = self.client.get(f"/api/access-incidents/{incident.pk}").json()["incident"]
        recording = self.execution.recording
        self.assertEqual(
            data["recording"]["content_url"],
            f"/api/operation-sources/{recording.source_id}/recordings/{recording.pk}/content",
        )
        self.assertEqual(data["media_status"], "available")
        self.assertEqual(data["origin_text"], "Detector result on recorded footage")
        self.assertEqual(data["recording"]["filename"], "junction-zero-sim-blocked.mp4")
        self.assertEqual(data["evidence"]["refs"]["origin"], "detector")
        self.assertEqual(self.client.get(data["recording"]["content_url"]).status_code, 200)

    def test_detail_reports_missing_media(self):
        default_storage.delete(self.execution.recording.storage_key)
        incident = self.record()
        data = self.client.get(f"/api/access-incidents/{incident.pk}").json()["incident"]
        self.assertEqual(data["media_status"], "missing")

    def test_page_renders_with_nav_entry(self):
        response = self.client.get("/junction/incidents")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('data-testid="incident-review"', html)
        self.assertIn('data-testid="nav-junction-incidents-link" aria-current="page"', html)
        self.assertIn("access-incidents.js", html)
        self.assertIn("replay-surface.js", html)
        self.assertIn("Lost visibility or the end of a recording never clears it.", html)
