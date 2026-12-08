"""Blocked-access rule (Junction Zero phase 01): stops, passing traffic, gaps, and clearance."""

from __future__ import annotations

from django.test import SimpleTestCase

from .operations import access_rules, tracking

ZONE = {"id": "access", "name": "Keep access clear", "corners": [[0.4, 0.5], [0.6, 0.5], [0.6, 0.9], [0.4, 0.9]]}
CONFIG = dict(access_rules.DEFAULT_CONFIGURATION)
REFS = {"recording_id": "r", "execution_id": "e"}
PARKED = {"x": 0.45, "y": 0.55, "width": 0.1, "height": 0.2}  # ground anchor (0.5, 0.75): inside the zone


def _box(x, y=0.55, label="car", score=0.9, w=0.1, h=0.2):
    return {"label": label, "x": x, "y": y, "width": w, "height": h, "score": score}


def _frames(duration, fps=10.0, at=None, skip=()):
    """Analysed frames at ``fps``; ``at(t)`` returns the detections at source time t."""
    frames, index = [], 0
    count = int(round(duration * fps))
    for i in range(count + 1):
        t = round(i / fps, 6)
        if any(lo <= t < hi for lo, hi in skip):
            continue
        frames.append({"frame_index": index, "pts": t, "session": 1, "detections": at(t) if at else []})
        index += 1
    return frames


def _evaluate(frames, config=None, sampled=False, zones=None):
    config = config or CONFIG
    report = tracking.track_detections(frames, camera_key="test", max_gap_seconds=config["max_gap_seconds"])
    return access_rules.evaluate(
        frames=frames,
        tracks=report.tracks,
        zones=zones or [ZONE],
        configuration=config,
        execution_id="00000000-0000-0000-0000-000000000001",
        sampled_analysis=sampled,
        refs=REFS,
    )


class StopRuleTests(SimpleTestCase):
    def test_sustained_obstruction_is_one_sufficient_candidate_with_observed_clearance(self):
        frames = _frames(40, at=lambda t: [_box(0.45)] if 5 <= t < 25 else [])
        [candidate] = _evaluate(frames)
        self.assertEqual(candidate["evidence_status"], "sufficient")
        self.assertEqual(candidate["insufficient_reasons"], [])
        self.assertAlmostEqual(candidate["stopped_since_pts"], 5.0)
        self.assertAlmostEqual(candidate["candidate_pts"], 15.0)
        self.assertAlmostEqual(candidate["last_observed_in_zone_pts"], 24.9)
        self.assertAlmostEqual(candidate["clearance"]["observed_clear_from_pts"], 25.0)
        self.assertEqual(candidate["refs"]["origin"], "detector")
        self.assertLessEqual(len(candidate["evidence_frames"]), access_rules.MAX_EVIDENCE_FRAMES)
        self.assertTrue(any(abs(f["pts"] - 15.0) < 1e-6 for f in candidate["evidence_frames"]))

    def test_passing_traffic_never_becomes_a_candidate(self):
        # A car crosses the zone at constant speed, entering and leaving within the clip.
        frames = _frames(12, at=lambda t: [_box(0.09 * t)] if t <= 9.5 else [])
        self.assertEqual(_evaluate(frames), [])

    def test_queueing_vehicle_that_creeps_forward_is_not_a_stop(self):
        frames = _frames(30, at=lambda t: [_box(0.42 + 0.008 * t)] if t < 20 else [])
        self.assertEqual(_evaluate(frames), [])

    def test_brief_permitted_stop_is_below_the_duration_limit(self):
        frames = _frames(30, at=lambda t: [_box(0.45)] if 5 <= t < 11 else [])
        self.assertEqual(_evaluate(frames), [])

    def test_duration_limit_boundary(self):
        just_short = _frames(30, at=lambda t: [_box(0.45)] if 5 <= t < 14.95 else [])
        self.assertEqual(_evaluate(just_short), [])
        enough = _frames(30, at=lambda t: [_box(0.45)] if 5 <= t < 15.05 else [])
        [candidate] = _evaluate(enough)
        self.assertAlmostEqual(candidate["candidate_pts"], 15.0)

    def test_single_occupied_frame_never_establishes_a_stop(self):
        frames = _frames(30, at=lambda t: [_box(0.45)] if t == 5.0 else [])
        self.assertEqual(_evaluate(frames), [])

    def test_vehicle_outside_the_zone_is_ignored(self):
        frames = _frames(30, at=lambda t: [_box(0.05)])
        self.assertEqual(_evaluate(frames), [])

    def test_low_score_and_non_vehicle_detections_are_ignored(self):
        frames = _frames(30, at=lambda t: [_box(0.45, score=0.2), _box(0.45, label="person")])
        self.assertEqual(_evaluate(frames), [])


    def test_brief_detector_blip_keeps_one_stop(self):
        # A parked car whose score dips, or whose box jitters out of the zone, for a few frames
        # stays on the same track; the rule must re-join the runs instead of opening new stops.
        def low_score(t):
            return [_box(0.45, score=0.3 if 18.0 <= t < 18.3 else 0.9)] if 5 <= t < 50 else []

        def jitter(t):
            return [_box(0.9 if 30.0 <= t < 30.2 else 0.45)] if 5 <= t < 50 else []

        for at in (low_score, jitter):
            with self.subTest(at.__name__):
                [candidate] = _evaluate(_frames(60, at=at))
                self.assertEqual(candidate["evidence_status"], "sufficient")
                self.assertAlmostEqual(candidate["stopped_since_pts"], 5.0)
                self.assertAlmostEqual(candidate["last_observed_in_zone_pts"], 49.9)


class EvidenceTests(SimpleTestCase):
    def test_occlusion_gap_inside_the_stop_marks_the_evidence_insufficient(self):
        # The detector loses the vehicle for 3 s; the tracker ends the track, the rule chains it back.
        frames = _frames(40, at=lambda t: [_box(0.45)] if 5 <= t < 25 and not 12 <= t < 15 else [])
        [candidate] = _evaluate(frames)
        self.assertEqual(candidate["evidence_status"], "insufficient")
        self.assertIn("not observed for 3.1 seconds", candidate["insufficient_reasons"][0])
        self.assertIn("+", candidate["track_id"])

    def test_missing_frames_in_the_recording_mark_the_evidence_insufficient(self):
        frames = _frames(40, at=lambda t: [_box(0.45)] if 5 <= t < 25 else [], skip=[(10, 13)])
        [candidate] = _evaluate(frames)
        self.assertEqual(candidate["evidence_status"], "insufficient")

    def test_sampled_analysis_cannot_support_a_stop_claim(self):
        frames = [f for f in _frames(60, at=lambda t: [_box(0.45)] if 5 <= t < 45 else []) if f["pts"] % 10 == 0]
        [candidate] = _evaluate(frames, sampled=True)
        self.assertEqual(candidate["evidence_status"], "insufficient")
        self.assertTrue(any("sampled frames" in r for r in candidate["insufficient_reasons"]))

    def test_vehicle_still_present_at_end_has_no_observed_clearance(self):
        frames = _frames(30, at=lambda t: [_box(0.45)] if t >= 5 else [])
        [candidate] = _evaluate(frames)
        self.assertIsNone(candidate["clearance"]["observed_clear_from_pts"])

    def test_lost_frames_after_the_stop_never_clear_the_zone(self):
        frames = _frames(40, at=lambda t: [_box(0.45)] if 5 <= t < 25 else [], skip=[(25, 40.1)])
        [candidate] = _evaluate(frames)
        self.assertIsNone(candidate["clearance"]["observed_clear_from_pts"])
        self.assertIn("ended", candidate["clearance"]["reason"])

    def test_gap_during_clearance_window_restarts_the_clear_count(self):
        frames = _frames(40, at=lambda t: [_box(0.45)] if 5 <= t < 25 else [], skip=[(26, 28)])
        [candidate] = _evaluate(frames)
        self.assertAlmostEqual(candidate["clearance"]["observed_clear_from_pts"], 28.0)

    def test_short_empty_interval_at_end_is_not_clearance(self):
        frames = _frames(26, at=lambda t: [_box(0.45)] if 5 <= t < 25 else [])
        [candidate] = _evaluate(frames)
        self.assertIsNone(candidate["clearance"]["observed_clear_from_pts"])
        self.assertIn("less than", candidate["clearance"]["reason"])

    def test_candidates_are_deterministic(self):
        frames = _frames(40, at=lambda t: [_box(0.45)] if 5 <= t < 25 else [])
        self.assertEqual(_evaluate(frames), _evaluate(frames))

    def test_two_vehicles_in_two_zones_give_two_candidates(self):
        other = {"id": "bay-2", "name": "Ambulance bay", "corners": [[0.0, 0.5], [0.3, 0.5], [0.3, 0.9], [0.0, 0.9]]}
        frames = _frames(30, at=lambda t: [_box(0.45), _box(0.1)] if t >= 2 else [])
        result = _evaluate(frames, zones=[ZONE, other])
        self.assertEqual(sorted(c["zone"]["id"] for c in result), ["access", "bay-2"])
        self.assertEqual(len({c["identity_sha256"] for c in result}), 2)


class ValidationTests(SimpleTestCase):
    def test_configuration_needs_every_field_within_bounds(self):
        self.assertEqual(access_rules.validate_configuration(dict(CONFIG)), CONFIG)
        with self.assertRaises(ValueError):
            access_rules.validate_configuration({**CONFIG, "extra": 1})
        with self.assertRaises(ValueError):
            access_rules.validate_configuration({**CONFIG, "obstruction_seconds": 0})
        with self.assertRaises(ValueError):
            access_rules.validate_configuration({**CONFIG, "max_gap_seconds": True})
        with self.assertRaises(ValueError):
            access_rules.validate_configuration({**CONFIG, "stop_window_seconds": 20, "obstruction_seconds": 10})

    def test_zones_need_four_finite_normalized_corners_and_unique_ids(self):
        self.assertEqual(access_rules.validate_zones([ZONE])[0]["id"], "access")
        bad = [
            [],
            [{**ZONE, "corners": ZONE["corners"][:3]}],
            [{**ZONE, "corners": [[0, 0], [1.5, 0], [1, 1], [0, 1]]}],
            [{**ZONE, "corners": [[0, 0], [0.5, 0.5], [1, 1], [0.2, 0.2]]}],
            [ZONE, ZONE],
            [{**ZONE, "name": ""}],
        ]
        for value in bad:
            with self.assertRaises(ValueError, msg=value):
                access_rules.validate_zones(value)
