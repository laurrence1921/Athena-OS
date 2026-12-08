"""Junction Zero phase 02: incident operations.

Covers the state machine and annotations (every transition and every wrong-state refusal),
optimistic revisions, owner isolation, grouping of repeated observations, replay runs and
related incidents, evidence media status and retention, the repeat-evaluation endpoint and
the history kinds.
"""

from __future__ import annotations

import json
from datetime import timedelta
from io import StringIO
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from .models import AccessIncident, AccessIncidentAction, AccessIncidentObservation, OperationExecution
from .operations import access_incidents as service
from .operations.access_incidents import CandidateConflictError
from .tests import grant
from .tests_access_execution import ScheduledVehicleDetector, VehicleAccessExecutionTests
from .tests_access_incidents import IncidentBase
from .tests_t21_inference import REQUIRE_FFMPEG, InferenceBase, make_clip
from .training import register_backend, unregister_backend

OPEN = ("needs_review", "confirmed", "monitoring", "clearance_pending")
ALL_STATES = OPEN + ("dismissed", "closed")
# A valid body for every action (reason and source time where needed).
BODIES = {
    "confirm": {},
    "dismiss": {"reason": "Permitted vehicle."},
    "keep_in_review": {"reason": "Evidence uncertain: the vehicle is half hidden."},
    "record_response": {"reason": "Security called."},
    "mark_clearance_pending": {},
    "resume_monitoring": {"reason": "The vehicle came back."},
    "confirm_clearance": {"source_pts": 41.0},
    "acknowledge": {},
    "assign": {"assignee": "Gate team"},
    "note": {"reason": "Driver says two minutes."},
}
# action -> the states it is accepted in.
ACCEPTED = {
    "confirm": ("needs_review",),
    "dismiss": ("needs_review",),
    "keep_in_review": ("needs_review",),
    "record_response": ("confirmed", "monitoring"),
    "mark_clearance_pending": ("monitoring",),
    "resume_monitoring": ("clearance_pending",),
    "confirm_clearance": ("clearance_pending",),
    "acknowledge": OPEN,
    "assign": OPEN,
    "note": ALL_STATES,
}
# How to reach each state from needs_review.
PATHS = {
    "needs_review": [],
    "confirmed": ["confirm"],
    "monitoring": ["confirm", "record_response"],
    "clearance_pending": ["confirm", "record_response", "mark_clearance_pending"],
    "dismissed": ["dismiss"],
    "closed": ["confirm", "record_response", "mark_clearance_pending", "confirm_clearance"],
}


class OperationsBase(IncidentBase):
    _counter = 0

    def reach(self, state, **record):
        if "identity" not in record:
            OperationsBase._counter += 1
            record["identity"] = f"reach-{OperationsBase._counter}"
        incident = self.record(**record)
        for action in PATHS[state]:
            response = self.act(incident, action, **BODIES[action])
            self.assertEqual(response.status_code, 200, response.content)
        incident.refresh_from_db()
        self.assertEqual(incident.state, state)
        return incident

    def detail(self, incident, client=None):
        response = (client or self.client).get(f"/api/access-incidents/{incident.pk}")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["incident"]

    def later(self, identity, start, *, clear_from=None, **changes):
        """A candidate for a stop starting at ``start`` seconds (same zone)."""
        last = start + 10.0
        clearance = {
            "observed_clear_from_pts": clear_from,
            "clear_seconds_required": 5.0,
            "zone_observed_until_pts": 120.0 if clear_from is not None else last + 1.0,
            "reason": "observed_empty" if clear_from is not None else "lost_visibility",
        }
        return self.candidate(
            identity=identity,
            first_seen_pts=start,
            stopped_since_pts=start,
            candidate_pts=start + 5.0,
            last_observed_in_zone_pts=last,
            clearance=clearance,
            **changes,
        )


class TransitionTableTests(OperationsBase):
    def test_every_action_in_every_state(self):
        expected_to = {
            "confirm": "confirmed",
            "dismiss": "dismissed",
            "keep_in_review": "needs_review",
            "record_response": "monitoring",
            "mark_clearance_pending": "clearance_pending",
            "resume_monitoring": "monitoring",
            "confirm_clearance": "closed",
        }
        for state in ALL_STATES:
            for action in service.OPERATOR_ACTIONS:
                with self.subTest(state=state, action=action):
                    incident = self.reach(state)
                    before = incident.revision
                    count = incident.actions.count()
                    response = self.act(incident, action, **BODIES[action])
                    incident.refresh_from_db()
                    if state in ACCEPTED[action]:
                        self.assertEqual(response.status_code, 200, response.content)
                        self.assertEqual(incident.state, expected_to.get(action, state))
                        self.assertEqual(incident.revision, before + 1)
                        self.assertEqual(incident.actions.count(), count + 1)
                        last = incident.actions.order_by("-revision").first()
                        self.assertEqual((last.action, last.actor_id, last.revision), (action, self.user.pk, before + 1))
                        self.assertEqual((last.from_state, last.to_state), (state, incident.state))
                    else:
                        self.assertEqual(response.status_code, 409, response.content)
                        error = response.json()["error"]
                        self.assertTrue(error.endswith("."), error)
                        self.assertNotIn("_", error)
                        self.assertEqual((incident.state, incident.revision), (state, before))
                        self.assertEqual(incident.actions.count(), count)

    def test_allowed_actions_follow_the_table(self):
        for state in ALL_STATES:
            with self.subTest(state=state):
                incident = self.reach(state)
                allowed = self.detail(incident)["allowed_actions"]
                self.assertEqual(allowed, [a for a in service.OPERATOR_ACTIONS if state in ACCEPTED[a]])

    def test_mark_clearance_pending_needs_observed_clearance(self):
        incident = self.reach("monitoring", clear_from=None)
        self.assertNotIn("mark_clearance_pending", self.detail(incident)["allowed_actions"])
        response = self.act(incident, "mark_clearance_pending")
        self.assertEqual(response.status_code, 409)
        self.assertIn("never counts as clearance", response.json()["error"])

    def test_confirm_clearance_checks_the_reviewed_time(self):
        incident = self.reach("clearance_pending")
        self.assertIn("before the zone was observed clear", self.act(incident, "confirm_clearance", source_pts=39.0).json()["error"])
        self.assertEqual(self.act(incident, "confirm_clearance", source_pts=121.0).status_code, 409)  # after observed until
        self.assertEqual(self.act(incident, "confirm_clearance").status_code, 400)
        self.assertEqual(self.act(incident, "confirm_clearance", source_pts=40.0).status_code, 200)

    def test_confirm_clearance_refuses_a_time_after_the_recording_end(self):
        recording = self.execution.recording
        type(recording).objects.filter(pk=recording.pk).update(duration_seconds=50.0)
        incident = self.reach("clearance_pending")
        response = self.act(incident, "confirm_clearance", source_pts=60.0)
        self.assertEqual(response.status_code, 400)
        self.assertIn("after the end of the recording", response.json()["error"])

    def test_wrong_state_sentences_are_specific(self):
        incident = self.reach("needs_review")
        self.assertIn("Confirm this incident before you record a response", self.act(incident, "record_response", reason="x").json()["error"])
        self.assertIn("Confirm this incident before you confirm clearance", self.act(incident, "confirm_clearance", source_pts=41.0).json()["error"])
        incident = self.reach("confirmed")
        self.assertIn("Record the response before", self.act(incident, "mark_clearance_pending").json()["error"])
        self.assertIn("Mark clearance pending before", self.act(incident, "confirm_clearance", source_pts=41.0).json()["error"])
        incident = self.reach("closed")
        self.assertIn("Only an open incident can be acknowledged", self.act(incident, "acknowledge").json()["error"])


class InputTests(OperationsBase):
    def test_reasons_are_required(self):
        for action in ("dismiss", "keep_in_review", "record_response", "resume_monitoring", "note"):
            state = next(s for s in ALL_STATES if s in ACCEPTED[action])
            with self.subTest(action=action):
                incident = self.reach(state)
                for reason in (None, "", "   "):
                    body = {} if reason is None else {"reason": reason}
                    response = self.act(incident, action, **body)
                    self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(self.act(incident, action, reason="x" * 1001).status_code, 400)
                incident.refresh_from_db()
                self.assertEqual(incident.state, state)

    def test_bad_input_answers_400(self):
        incident = self.record()
        cases = [
            {"action": "close"},
            {"action": "confirm", "extra": 1},
            {"action": "confirm", "source_pts": -1},
            {"action": "confirm", "source_pts": "10"},
            {"action": "confirm", "assignee": "Gate team"},
            {"action": "assign"},
            {"action": "assign", "assignee": 5},
            {"action": "assign", "assignee": "x" * 121},
        ]
        for body in cases:
            with self.subTest(body=body):
                self.assertEqual(self.act(incident, **body).status_code, 400)
        for revision in (None, "1", 0, True):
            response = self.client.post(
                f"/api/access-incidents/{incident.pk}/actions",
                data=json.dumps({"action": "confirm", "expected_revision": revision}),
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 400)
        incident.refresh_from_db()
        self.assertEqual(incident.revision, 1)


class RevisionTests(OperationsBase):
    def test_a_stale_revision_cannot_overwrite_a_decision(self):
        incident = self.record()
        stale = incident.revision
        self.assertEqual(self.act(incident, "confirm").status_code, 200)
        for action, extra in (("dismiss", {"reason": "Duplicate."}), ("note", {"reason": "late note"}), ("acknowledge", {})):
            with self.subTest(action=action):
                response = self.client.post(
                    f"/api/access-incidents/{incident.pk}/actions",
                    data=json.dumps({"action": action, "expected_revision": stale, **extra}),
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 409)
                self.assertIn("Someone else changed", response.json()["error"])
        incident.refresh_from_db()
        self.assertEqual((incident.state, incident.revision, incident.actions.count()), ("confirmed", 2, 2))

    def test_two_people_deciding_from_the_same_revision(self):
        incident = self.record()
        colleague = get_user_model().objects.create_user("aci-colleague")
        # Same owner scope is needed to see the incident; the colleague acts as the owner's second session.
        second = Client()
        second.force_login(self.user)
        revision = incident.revision
        first = self.client.post(
            f"/api/access-incidents/{incident.pk}/actions",
            data=json.dumps({"action": "confirm", "expected_revision": revision}),
            content_type="application/json",
        )
        late = second.post(
            f"/api/access-incidents/{incident.pk}/actions",
            data=json.dumps({"action": "dismiss", "expected_revision": revision, "reason": "Permitted."}),
            content_type="application/json",
        )
        self.assertEqual((first.status_code, late.status_code), (200, 409))
        incident.refresh_from_db()
        self.assertEqual(incident.state, "confirmed")
        self.assertIsNotNone(colleague.pk)


class AnnotationTests(OperationsBase):
    def test_acknowledge_once_per_user(self):
        incident = self.record()
        self.assertIn("acknowledge", self.detail(incident)["allowed_actions"])
        response = self.act(incident, "acknowledge")
        self.assertEqual(response.status_code, 200)
        data = response.json()["incident"]
        self.assertEqual((data["state"], data["acknowledged"], data["acknowledged_by_you"]), ("needs_review", True, True))
        self.assertNotIn("acknowledge", data["allowed_actions"])
        again = self.act(incident, "acknowledge")
        self.assertEqual(again.status_code, 409)
        self.assertIn("already acknowledged", again.json()["error"])
        # Another person on the same owner scope (a second session of another account) may acknowledge too.
        other = get_user_model().objects.create_user("aci-second")
        grant(other, "labeler")
        incident.refresh_from_db()
        updated = service.review_incident(incident, actor=other, action="acknowledge", expected_revision=incident.revision)
        self.assertEqual(updated.acknowledged_by_id, self.user.pk)  # the first acknowledgment stays
        self.assertEqual(incident.actions.filter(action="acknowledge").count(), 2)
        listed = self.client.get("/api/access-incidents").json()["incidents"][0]
        self.assertTrue(listed["acknowledged"])
        self.assertTrue(listed["acknowledged_by_you"])

    def test_assign_and_unassign(self):
        incident = self.record()
        response = self.act(incident, "assign", assignee="")
        self.assertEqual(response.status_code, 409)
        self.assertIn("not assigned", response.json()["error"])
        response = self.act(incident, "assign", assignee="  Gate team  ")
        self.assertEqual(response.status_code, 200)
        data = response.json()["incident"]
        self.assertEqual(data["assignee"], "Gate team")
        self.assertEqual(data["actions"][-1]["assignee"], "Gate team")
        self.assertEqual(data["actions"][-1]["kind"], "note")
        self.assertEqual(self.act(incident, "assign", assignee="Gate team").status_code, 409)
        self.assertEqual(self.act(incident, "assign", assignee="Security").json()["incident"]["assignee"], "Security")
        response = self.act(incident, "assign", assignee="")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["incident"]["assignee"], "")
        self.assertEqual(self.client.get("/api/access-incidents").json()["incidents"][0]["assignee"], "")
        incident.refresh_from_db()
        self.assertEqual(incident.revision, 4)

    def test_note_on_terminal_states(self):
        for state in ("dismissed", "closed"):
            with self.subTest(state=state):
                incident = self.reach(state)
                response = self.act(incident, "note", reason="Follow-up: permit checked.")
                self.assertEqual(response.status_code, 200, response.content)
                data = response.json()["incident"]
                self.assertEqual(data["state"], state)
                self.assertEqual(data["actions"][-1]["reason"], "Follow-up: permit checked.")
                self.assertEqual(self.act(incident, "assign", assignee="Gate team").status_code, 409)


class OwnerIsolationTests(OperationsBase):
    def test_another_user_gets_404_everywhere(self):
        incident = self.record()
        other = get_user_model().objects.create_user("aci-stranger")
        grant(other, "approver")
        client = Client()
        client.force_login(other)
        self.assertEqual(client.get("/api/access-incidents").json()["incidents"], [])
        self.assertEqual(client.get("/api/access-incidents?state=open").json()["incidents"], [])
        self.assertEqual(client.get(f"/api/access-incidents/{incident.pk}").status_code, 404)
        self.assertEqual(client.get(f"/api/access-incidents/{incident.pk}/reproduce").status_code, 404)
        for action, body in BODIES.items():
            self.assertEqual(self.act(incident, action, client=client, **body).status_code, 404)
        incident.refresh_from_db()
        self.assertEqual((incident.state, incident.revision), ("needs_review", 1))

    def test_related_and_runs_never_cross_owners(self):
        incident = self.record()
        other = get_user_model().objects.create_user("aci-stranger2")
        grant(other, "labeler")
        # The other owner runs their own execution of the same recording.
        foreign = self.make_execution(other, recording=self.execution.recording)
        foreign.bundle.operation.created_by = other
        service.record_candidates(foreign, [self.candidate(foreign)])
        data = self.detail(incident)
        self.assertEqual(data["related"], [])
        self.assertEqual((data["run"]["number"], data["run"]["of"]), (1, 1))


class GroupingTests(OperationsBase):
    def test_two_stops_without_observed_clearance_are_one_incident(self):
        a = self.later("a", 10.0, clear_from=None)
        b = self.later("b", 30.0, clear_from=50.0)
        rows = service.record_candidates(self.execution, [b, a])
        self.assertEqual(rows[0].pk, rows[1].pk)
        incident = AccessIncident.objects.get()
        self.assertEqual(incident.observation_count, 2)
        self.assertEqual(incident.identity_sha256, a["identity_sha256"])  # the first stop defines the incident
        self.assertEqual(incident.stopped_since_pts, 10.0)
        self.assertEqual(incident.last_observed_pts, 40.0)
        self.assertEqual(incident.clearance, b["clearance"])  # the last stop's clearance decides closing
        observations = list(incident.observations.order_by("sequence"))
        self.assertEqual([o.identity_sha256 for o in observations], [a["identity_sha256"], b["identity_sha256"]])
        self.assertEqual(incident.actions.count(), 1)
        data = self.detail(incident)
        self.assertEqual(data["observation_count"], 2)
        self.assertEqual([o["sequence"] for o in data["observations"]], [0, 1])
        self.assertEqual(data["observations"][1]["stopped_since_pts"], 30.0)
        self.assertEqual(data["observed_clear_from_pts"], 50.0)
        self.assertIn("mark_clearance_pending", [*PATHS["monitoring"], "mark_clearance_pending"])
        self.reach_through(incident)

    def reach_through(self, incident):
        for action in ("confirm", "record_response", "mark_clearance_pending"):
            self.assertEqual(self.act(incident, action, **BODIES[action]).status_code, 200)
        self.assertEqual(self.act(incident, "confirm_clearance", source_pts=45.0).status_code, 409)
        self.assertEqual(self.act(incident, "confirm_clearance", source_pts=50.0).status_code, 200)

    def test_a_stop_after_observed_clearance_starts_a_new_incident(self):
        a = self.later("a", 10.0, clear_from=25.0)
        b = self.later("b", 30.0, clear_from=50.0)
        rows = service.record_candidates(self.execution, [a, b])
        self.assertNotEqual(rows[0].pk, rows[1].pk)
        self.assertEqual(sorted(AccessIncident.objects.values_list("observation_count", flat=True)), [1, 1])

    def test_a_stop_before_the_observed_clearance_joins(self):
        a = self.later("a", 10.0, clear_from=None)
        a["clearance"].update(observed_clear_from_pts=35.0, zone_observed_until_pts=120.0, reason="observed_empty")
        b = self.later("b", 30.0, clear_from=50.0)
        rows = service.record_candidates(self.execution, [a, b])
        self.assertEqual(rows[0].pk, rows[1].pk)

    def test_other_zones_never_join(self):
        a = self.later("a", 10.0, clear_from=None)
        b = self.later("b", 30.0, clear_from=50.0, zone={"id": "zone-fire", "name": "Fire lane", "corners": a["zone"]["corners"]})
        rows = service.record_candidates(self.execution, [a, b])
        self.assertNotEqual(rows[0].pk, rows[1].pk)

    def test_different_executions_never_merge(self):
        other = self.make_execution(self.user, recording=self.execution.recording)
        first = service.record_candidates(self.execution, [self.later("a", 10.0, clear_from=None)])[0]
        second = service.record_candidates(other, [self.later("a", 10.0, clear_from=None, refs=self._refs(other))])[0]
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(first.observation_count, second.observation_count)
        self.assertEqual(AccessIncidentObservation.objects.count(), 2)

    def _refs(self, execution):
        return self.candidate(execution)["refs"]

    def test_retry_is_idempotent_for_grouped_incidents(self):
        batch = lambda: [  # noqa: E731
            self.later("a", 10.0, clear_from=None),
            self.later("b", 30.0, clear_from=50.0),
            self.later("c", 60.0, clear_from=80.0),
        ]
        first = service.record_candidates(self.execution, batch())
        again = service.record_candidates(self.execution, batch())
        self.assertEqual([r.pk for r in first], [r.pk for r in again])
        self.assertEqual(first[0].pk, first[1].pk)
        self.assertNotEqual(first[1].pk, first[2].pk)
        self.assertEqual(AccessIncident.objects.count(), 2)
        self.assertEqual(AccessIncidentObservation.objects.count(), 3)
        self.assertEqual(AccessIncidentAction.objects.count(), 2)

    def test_digest_conflict_is_refused(self):
        service.record_candidates(self.execution, [self.later("a", 10.0, clear_from=None), self.later("b", 30.0, clear_from=50.0)])
        changed = self.later("b", 30.0, clear_from=50.0, label="truck")
        with self.assertRaises(CandidateConflictError):
            service.record_candidates(self.execution, [self.later("a", 10.0, clear_from=None), changed])
        # A recorded group cannot grow or shrink either.
        with self.assertRaises(CandidateConflictError):
            service.record_candidates(self.execution, [self.later("a", 10.0, clear_from=None)])
        with self.assertRaises(CandidateConflictError):
            service.record_candidates(
                self.execution,
                [self.later("a", 10.0, clear_from=None), self.later("b", 30.0, clear_from=None), self.later("d", 45.0, clear_from=70.0)],
            )
        self.assertEqual(AccessIncidentObservation.objects.count(), 2)

    def test_observations_are_immutable(self):
        service.record_candidates(self.execution, [self.later("a", 10.0, clear_from=None)])
        row = AccessIncidentObservation.objects.get()
        with self.assertRaises(ValueError):
            row.save()
        with self.assertRaises(ValueError):
            AccessIncidentObservation.objects.update(sequence=3)
        with self.assertRaises(ValueError):
            AccessIncident.objects.update(clearance={})


class LostVisibilityTests(OperationsBase):
    def test_lost_visibility_never_confirms_clearance(self):
        incident = self.record(clear_from=None)
        incident.refresh_from_db()
        self.assertEqual(incident.clearance["reason"], "recording_ended")
        self.act(incident, "confirm")
        self.act(incident, "record_response", reason="Security called.")
        self.assertNotIn("mark_clearance_pending", self.detail(incident)["allowed_actions"])
        self.assertEqual(self.act(incident, "mark_clearance_pending").status_code, 409)
        self.assertEqual(self.act(incident, "confirm_clearance", source_pts=36.0).status_code, 409)
        self.assertIsNotNone(self.detail(incident)["clearance_refusal"])
        # A group whose last stop was lost from view cannot close, even if an earlier stop cleared.
        a = self.later("x", 50.0, clear_from=None)
        grouped = service.record_candidates(self.execution, [a])[0]
        self.assertIsNone(grouped.clearance["observed_clear_from_pts"])


class RunTests(OperationsBase):
    def test_runs_and_related_for_two_executions_of_one_recording(self):
        recording = self.execution.recording
        second = self.make_execution(self.user, recording=recording)
        a = self.record()
        b = service.record_candidates(second, [self.candidate(second)])[0]
        # Not overlapping in time: never related.
        c = service.record_candidates(
            second,
            [self.later("late", 90.0, clear_from=None, refs=self.candidate(second)["refs"])],
        )[0]
        data_a, data_b = self.detail(a), self.detail(b)
        self.assertEqual((data_a["run"]["number"], data_a["run"]["of"]), (1, 2))
        self.assertEqual((data_b["run"]["number"], data_b["run"]["of"]), (2, 2))
        self.assertEqual(data_a["run"]["short"], str(self.execution.pk)[:8])
        self.assertEqual(data_a["run"]["execution_id"], str(self.execution.pk))
        self.assertIsNotNone(data_a["run"]["started_at"])
        self.assertEqual([r["id"] for r in data_a["related"]], [str(b.pk)])
        self.assertEqual(data_a["related"][0]["run_short"], str(second.pk)[:8])
        self.assertEqual(data_a["related"][0]["state"], "needs_review")
        self.assertEqual(data_a["related"][0]["state_label"], "Needs review")
        self.assertEqual([r["id"] for r in data_b["related"]], [str(a.pk)])
        self.assertEqual(self.detail(c)["related"], [])
        listed = {row["id"]: row for row in self.client.get("/api/access-incidents").json()["incidents"]}
        self.assertEqual(listed[str(c.pk)]["run"]["number"], 2)
        self.assertEqual(listed[str(a.pk)]["run"]["number"], 1)


class MediaTests(OperationsBase):
    RETENTION = {"policy": {"id": "inline", "configuration": {"evidence_retention_days": 30}}}

    def setUp(self):
        super().setUp()
        self.execution = self.make_execution(self.user, pins=self.RETENTION)

    def expire(self, *args):
        out = StringIO()
        with self.captureOnCommitCallbacks(execute=True):
            call_command("expire_incident_media", *args, stdout=out)
        return out.getvalue()

    def future(self, days):
        return (timezone.now() + timedelta(days=days)).isoformat()

    def test_media_status_available_and_missing(self):
        incident = self.record()
        data = self.detail(incident)
        self.assertEqual((data["media_status"], data["media_message"]), ("available", None))
        default_storage.delete(self.execution.recording.storage_key)
        data = self.detail(incident)
        self.assertEqual(data["media_status"], "missing")
        self.assertIn("not stored any more", data["media_message"])
        self.assertIn("history below are kept", data["media_message"])

    def test_expire_skips_open_incidents(self):
        open_incident = self.record()
        self.reach("dismissed", identity="2")
        output = self.expire("--now", self.future(400))
        self.assertIn("open incident", output)
        self.assertTrue(default_storage.exists(self.execution.recording.storage_key))
        self.assertFalse(AccessIncidentAction.objects.filter(action="media_expired").exists())
        open_incident.refresh_from_db()
        self.assertEqual(open_incident.revision, 1)

    def test_expire_waits_for_retention_then_removes_and_is_idempotent(self):
        dismissed = self.reach("dismissed")
        closed = self.reach("closed", identity="2")
        key = self.execution.recording.storage_key
        self.assertIn("within the 30-day retention", self.expire("--now", self.future(29)))
        self.assertTrue(default_storage.exists(key))
        dry = self.expire("--dry-run", "--now", self.future(31))
        self.assertIn("Dry run", dry)
        self.assertTrue(default_storage.exists(key))
        self.assertFalse(AccessIncidentAction.objects.filter(action="media_expired").exists())
        before = {i.pk: i.revision for i in (dismissed, closed)}
        output = self.expire("--now", self.future(31))
        self.assertIn("Removed 1 recording file(s)", output)
        self.assertFalse(default_storage.exists(key))
        for incident in (dismissed, closed):
            incident.refresh_from_db()
            self.assertEqual(incident.revision, before[incident.pk] + 1)
            entry = incident.actions.order_by("-revision").first()
            self.assertEqual((entry.action, entry.actor_id, entry.from_state, entry.to_state), ("media_expired", None, incident.state, incident.state))
            self.assertEqual(entry.payload, {"retention_days": 30, "recording_id": str(self.execution.recording_id)})
        data = self.detail(closed)
        self.assertEqual(data["media_status"], "expired")
        self.assertIn("under the 30-day evidence retention", data["media_message"])
        self.assertEqual(data["actions"][-1]["kind"], "system")
        self.assertEqual(data["actions"][-1]["by"], "system")
        self.assertEqual(data["state"], "closed")
        # Running again changes nothing.
        output = self.expire("--now", self.future(400))
        self.assertIn("already removed", output)
        self.assertEqual(AccessIncidentAction.objects.filter(action="media_expired").count(), 2)
        self.assertTrue(type(self.execution.recording).objects.filter(pk=self.execution.recording_id).exists())

    def test_expire_skips_without_a_pinned_retention_policy(self):
        self.execution = self.make_execution(self.user)
        self.reach("dismissed")
        output = self.expire("--now", self.future(4000))
        self.assertIn("no evidence retention policy", output)
        self.assertTrue(default_storage.exists(self.execution.recording.storage_key))

    def test_expire_skips_a_recording_another_execution_still_uses(self):
        self.reach("dismissed")
        busy = self.make_execution(self.user, recording=self.execution.recording, pins=self.RETENTION)
        OperationExecution.objects.filter(pk=busy.pk).update(status=OperationExecution.QUEUED)
        output = self.expire("--now", self.future(400))
        self.assertIn("still queued or running", output)
        self.assertTrue(default_storage.exists(self.execution.recording.storage_key))


class HistoryTests(OperationsBase):
    def test_kinds_and_state_equals_last_to_state(self):
        incident = self.record()
        steps = [
            ("acknowledge", {}),
            ("keep_in_review", {"reason": "Evidence uncertain."}),
            ("confirm", {}),
            ("assign", {"assignee": "Gate team"}),
            ("record_response", {"reason": "Security called."}),
            ("record_response", {"reason": "Tow truck requested."}),
            ("note", {"reason": "Driver found."}),
            ("mark_clearance_pending", {}),
            ("resume_monitoring", {"reason": "Came back."}),
            ("mark_clearance_pending", {}),
            ("confirm_clearance", {"source_pts": 42.0}),
            ("note", {"reason": "Closed out."}),
        ]
        for action, body in steps:
            response = self.act(incident, action, **body)
            self.assertEqual(response.status_code, 200, (action, response.content))
            data = response.json()["incident"]
            self.assertEqual(data["state"], data["actions"][-1]["to_state"])
            self.assertEqual(data["revision"], data["actions"][-1]["revision"])
        kinds = [(a["action"], a["kind"]) for a in data["actions"]]
        self.assertEqual(
            kinds,
            [
                ("recorded", "rule_result"),
                ("acknowledge", "note"),
                ("keep_in_review", "note"),
                ("confirm", "decision"),
                ("assign", "note"),
                # The first response moves confirmed -> monitoring (a decision); a later one keeps the state (a note).
                ("record_response", "decision"),
                ("record_response", "note"),
                ("note", "note"),
                ("mark_clearance_pending", "decision"),
                ("resume_monitoring", "decision"),
                ("mark_clearance_pending", "decision"),
                ("confirm_clearance", "decision"),
                ("note", "note"),
            ],
        )
        self.assertEqual(data["actions"][0]["by"], "detector")
        self.assertIsNone(data["actions"][0]["actor"])
        self.assertTrue(all(a["actor"] == f"u{self.user.pk}" for a in data["actions"][1:]))
        self.assertEqual([a["revision"] for a in data["actions"]], list(range(1, len(steps) + 2)))
        self.assertEqual(data["last_action_at"], data["actions"][-1]["acted_at"])
        self.assertEqual(data["reproduce_url"], f"/api/access-incidents/{incident.pk}/reproduce")

    def test_list_state_filter_values(self):
        for state in ALL_STATES:
            self.reach(state, identity=state)
        for state in ALL_STATES:
            rows = self.client.get(f"/api/access-incidents?state={state}").json()["incidents"]
            self.assertEqual([r["state"] for r in rows], [state])
        rows = self.client.get("/api/access-incidents?state=open").json()["incidents"]
        self.assertEqual(sorted(r["state"] for r in rows), sorted(OPEN))
        self.assertEqual(self.client.get("/api/access-incidents?state=terminal").status_code, 400)
        row = rows[0]
        for key in ("state_label", "assignee", "acknowledged", "observation_count", "run", "last_action_at"):
            self.assertIn(key, row)


class ReproduceRefusalTests(OperationsBase):
    def test_missing_detector_output_answers_409(self):
        incident = self.record()
        response = self.client.get(f"/api/access-incidents/{incident.pk}/reproduce")
        self.assertEqual(response.status_code, 409)
        self.assertIn("stored detector output", response.json()["error"])

    def test_viewer_can_repeat(self):
        incident = self.record()
        grant(self.user, "viewer")
        self.assertEqual(self.client.get(f"/api/access-incidents/{incident.pk}/reproduce").status_code, 409)
        self.assertEqual(Client().get(f"/api/access-incidents/{incident.pk}/reproduce").status_code, 401)


@skipUnless(REQUIRE_FFMPEG, "ffmpeg and ffprobe required for execution tests")
class ReproduceTests(InferenceBase):
    """Repeat the rule on a real execution's stored detector output."""

    post = VehicleAccessExecutionTests.post
    build_bundle = VehicleAccessExecutionTests.build_bundle
    run_bundle = VehicleAccessExecutionTests.run_bundle

    def setUp(self):
        super().setUp()
        register_backend(ScheduledVehicleDetector)
        self.addCleanup(lambda: unregister_backend("access-fake-detector"))
        ScheduledVehicleDetector.calls = 0
        ScheduledVehicleDetector.schedule = staticmethod(lambda n: [VehicleAccessExecutionTests_PARKED] if n < 35 else [])
        self.body = make_clip(self.tmp, seconds=10)
        self.recording = self.store_recording(self.body, duration=10.0)
        self.model = self.make_model(labels=("car", "van"), backend="access-fake-detector")

    def test_reproduce_matches_the_stored_digests(self):
        finished = self.run_bundle(self.build_bundle())
        self.assertEqual(finished.status, "succeeded", finished.error)
        incident = AccessIncident.objects.get(execution=finished)
        response = self.client.get(f"/api/access-incidents/{incident.pk}/reproduce")
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertTrue(data["reproduced"])
        self.assertEqual(len(data["observations"]), 1)
        row = data["observations"][0]
        self.assertEqual(row["identity_sha256"], incident.identity_sha256)
        self.assertEqual(row["stored_sha256"], incident.evidence_sha256)
        self.assertEqual(row["recomputed_sha256"], incident.evidence_sha256)
        self.assertTrue(row["match"])
        self.assertIn("same evidence", data["message"])
        # Nothing was written.
        incident.refresh_from_db()
        self.assertEqual(incident.revision, 1)

    def test_reproduce_reports_a_difference_and_refuses_missing_output(self):
        finished = self.run_bundle(self.build_bundle())
        incident = AccessIncident.objects.get(execution=finished)
        result = json.loads(json.dumps(finished.result))
        result["detector"]["frames"] = result["detector"]["frames"][:20]  # the stop now ends earlier
        OperationExecution.objects.filter(pk=finished.pk).update(result=result)
        data = self.client.get(f"/api/access-incidents/{incident.pk}/reproduce").json()
        self.assertFalse(data["reproduced"])
        self.assertFalse(data["observations"][0]["match"])
        self.assertIn("did not produce the same evidence", data["message"])
        result.pop("detector")
        OperationExecution.objects.filter(pk=finished.pk).update(result=result)
        response = self.client.get(f"/api/access-incidents/{incident.pk}/reproduce")
        self.assertEqual(response.status_code, 409)
        self.assertIn("stored detector output", response.json()["error"])


from .tests_access_execution import PARKED as VehicleAccessExecutionTests_PARKED  # noqa: E402
