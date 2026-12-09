"""Junction Zero phase 04: the possible-conflict rule on synthetic road-plane tracks (no database)."""

from __future__ import annotations

import math

from django.test import SimpleTestCase

from .operations import conflict_rules as rules
from .operations import trajectories

STEP = 0.1
COV = [[0.09, 0.0], [0.0, 0.09]]  # 0.3 m per axis


def rows_for(track_id, label, path, *, start=0.0, end=8.0, skip=None, cov=COV, box=None):
    rows = []
    for index in range(int(round((end - start) / STEP)) + 1):
        t = round(start + index * STEP, 6)
        if skip and skip(t):
            continue
        position = path(t)
        if position is None:
            continue
        rows.append(
            {
                "track_id": track_id,
                "frame_index": index,
                "pts": t,
                "common_t": t,
                "label": label,
                "road": [round(position[0], 4), round(position[1], 4)],
                "cov": cov,
                # A box that follows the road position (1 cm of image per metre), unless a test gives one.
                "box": box(t) if box else {"x": 0.5 + position[0] / 100.0, "y": 0.5 + position[1] / 100.0, "width": 0.04, "height": 0.03},
            }
        )
    return rows


def camera(tracks, *, source="s-west", execution="e-west", rms=0.3, residual=0.0, status="valid"):
    observations = []
    for track_id, label, path, options in tracks:
        observations.extend(rows_for(track_id, label, path, **options))
    return {
        "source_id": source,
        "name": source,
        "execution_id": execution,
        "offset_seconds": 0.0,
        "residual_error_seconds": residual,
        "rms_check_m": rms,
        "calibration_status": status,
        "observations": observations,
    }


def eastbound(speed=6.0, x0=-20.0, z=-1.6):
    return lambda t: (x0 + speed * t, z)


def northbound(speed=6.0, z0=-22.0, x=1.6, stop_z=None):
    def path(t):
        z = z0 + speed * t
        if stop_z is not None:
            z = min(z, stop_z)
        return (x, z)

    return path


def pair_at(entities, t):
    result = rules.evaluate(entities, t)
    return result["pairs"][0] if result["pairs"] else None


class EstimateTests(SimpleTestCase):
    def test_constant_velocity_is_recovered_from_the_last_second(self):
        track = trajectories.TrackRows("t1", rows_for(1, "car", eastbound(6.0)))
        estimate = trajectories.estimate(track, 3.0)
        self.assertEqual(estimate["status"], "ok")
        self.assertAlmostEqual(estimate["velocity"][0], 6.0, places=2)
        self.assertAlmostEqual(estimate["position"][0], -2.0, places=2)
        self.assertTrue(estimate["moving"])
        self.assertEqual(estimate["interval"], [2.0, 3.0])

    def test_one_position_is_not_a_velocity(self):
        track = trajectories.TrackRows("t1", rows_for(1, "car", eastbound(), start=2.0, end=2.0))
        estimate = trajectories.estimate(track, 2.0)
        self.assertEqual(estimate["status"], "insufficient")
        self.assertEqual(estimate["code"], "few_observations")

    def test_a_short_span_and_an_old_observation_are_refused(self):
        track = trajectories.TrackRows("t1", rows_for(1, "car", eastbound(), start=2.0, end=2.4))
        self.assertEqual(trajectories.estimate(track, 2.4)["code"], "short_span")
        self.assertEqual(trajectories.estimate(track, 3.0)["code"], "stale")

    def test_a_stopped_vehicle_keeps_its_last_direction(self):
        track = trajectories.TrackRows("t1", rows_for(1, "van", northbound(5.0, stop_z=-8.0)))
        estimate = trajectories.estimate(track, 6.0)
        self.assertFalse(estimate["moving"])
        self.assertEqual(estimate["velocity"], [0.0, 0.0])
        self.assertAlmostEqual(estimate["heading"], math.pi / 2, places=2)

    def test_future_observations_are_never_used(self):
        rows = rows_for(1, "car", eastbound(6.0))
        past_only = trajectories.TrackRows("t1", [row for row in rows if row["common_t"] <= 3.0])
        full = trajectories.TrackRows("t1", rows)
        self.assertEqual(trajectories.estimate(past_only, 3.0), trajectories.estimate(full, 3.0))


class PairTests(SimpleTestCase):
    def entities(self, *tracks, **options):
        return rules.build_entities([camera(list(tracks), **options)], [], [])

    def test_vehicles_approaching_the_same_crossing_together_are_a_possible_conflict(self):
        entities = self.entities((1, "car", eastbound(6.0), {}), (2, "van", northbound(6.0), {}))
        pair = pair_at(entities, 1.5)
        self.assertEqual(pair["status"], "conflict", pair)
        self.assertLessEqual(pair["predicted_gap_m"], rules.GAP_THRESHOLD + pair["margin_m"])
        self.assertGreater(pair["time_to_closest_s"], 0)

    def test_diverging_vehicles_are_clear(self):
        entities = self.entities((1, "car", eastbound(6.0, x0=2.0), {}), (2, "van", northbound(-6.0, z0=-4.0), {}))
        pair = pair_at(entities, 1.5)
        self.assertEqual(pair["status"], "clear")
        self.assertEqual(pair["code"], "not_closing")

    def test_parallel_vehicles_in_separate_lanes_are_clear(self):
        westbound = lambda t: (20.0 - 6.0 * t, 1.6)  # noqa: E731
        entities = self.entities((1, "car", eastbound(6.0), {}), (2, "car", westbound, {}))
        pair = pair_at(entities, 1.5)
        self.assertEqual(pair["status"], "clear")
        self.assertEqual(pair["code"], "separate_lanes")

    def test_two_stopped_vehicles_are_clear(self):
        entities = self.entities((1, "car", lambda t: (-10.0, -1.6), {}), (2, "van", lambda t: (1.6, -12.0), {}))
        self.assertEqual(pair_at(entities, 3.0)["code"], "not_moving")

    def test_a_vehicle_approaching_a_stopped_one_in_its_lane_is_a_possible_conflict(self):
        entities = self.entities((1, "car", lambda t: (1.6, -10.0), {}), (2, "car", northbound(6.0, z0=-30.0), {}))
        pair = pair_at(entities, 2.0)
        self.assertEqual(pair["status"], "conflict", pair)

    def test_vehicles_reaching_the_crossing_at_different_times_are_clear(self):
        entities = self.entities((1, "car", eastbound(6.0, x0=-6.0), {}), (2, "van", northbound(6.0, z0=-40.0), {}))
        pair = pair_at(entities, 1.5)
        self.assertEqual(pair["status"], "clear", pair)

    def test_the_same_vehicle_seen_twice_is_not_compared(self):
        entities = rules.build_entities(
            [
                camera([(1, "car", eastbound(6.0), {})]),
                camera([(5, "car", lambda t: (-20.0 + 6.0 * t + 0.8, -1.2), {})], source="s-east", execution="e-east"),
            ],
            [],
            [],
        )
        pair = pair_at(entities, 2.0)
        self.assertEqual(pair["status"], "excluded")
        self.assertEqual(pair["code"], "possible_duplicate")

    def test_an_uncertain_camera_match_gives_unknown(self):
        cameras = [camera([(1, "car", eastbound(6.0), {}), (2, "van", northbound(6.0), {})])]
        uncertain = [{"tracks": [{"execution_id": "e-west", "track_id": 2}], "reason": "two candidates"}]
        entities = rules.build_entities(cameras, [], uncertain)
        pair = pair_at(entities, 1.5)
        self.assertEqual(pair["status"], "unknown")
        self.assertEqual(pair["code"], "uncertain_match")

    def test_a_stale_track_gives_unknown_never_clear(self):
        entities = self.entities((1, "car", eastbound(6.0), {}), (2, "van", northbound(6.0), {"end": 1.0}))
        pair = pair_at(entities, 1.5)
        self.assertEqual(pair["status"], "unknown")
        self.assertEqual(pair["code"], "stale")

    def test_poor_calibration_gives_unknown(self):
        entities = self.entities((1, "car", eastbound(6.0), {}), (2, "van", northbound(6.0), {}), rms=1.5)
        self.assertEqual(pair_at(entities, 1.5)["code"], "poor_calibration")
        entities = self.entities((1, "car", eastbound(6.0), {}), (2, "van", northbound(6.0), {}), status="needs_review")
        self.assertEqual(pair_at(entities, 1.5)["code"], "poor_calibration")

    def test_a_large_clock_error_makes_the_decision_unknown(self):
        entities = self.entities((1, "car", eastbound(6.0), {}), (2, "van", northbound(6.0), {}), residual=1.0)
        pair = pair_at(entities, 1.5)
        self.assertEqual(pair["status"], "unknown")
        self.assertEqual(pair["code"], "too_uncertain")


class WarningTests(SimpleTestCase):
    def analyse(self, *tracks, end=8.0):
        entities = rules.build_entities([camera(list(tracks))], [], [])
        return rules.analyse(entities, 0.0, end)

    def test_a_warning_needs_evidence_time_and_ends_with_observed_clearance(self):
        # The van stops short of the main road; the car passes in front of it.
        result = self.analyse((1, "car", eastbound(6.0), {}), (2, "van", northbound(6.0, stop_z=-6.0), {}))
        self.assertEqual(len(result["warnings"]), 1, result["stats"])
        warning = result["warnings"][0]
        self.assertAlmostEqual(warning["warning_t"] - warning["first_conflict_t"], rules.START_SECONDS - STEP, places=3)
        self.assertIsNotNone(warning["clearance"]["observed_clear_from_t"])
        self.assertGreaterEqual(warning["end_t"] - warning["clearance"]["observed_clear_from_t"], rules.END_SECONDS - STEP - 1e-6)
        evidence = warning["decision_evidence"]
        self.assertEqual(len(evidence["vehicles"]), 2)
        for vehicle in evidence["vehicles"]:
            self.assertIn("observed_trail", vehicle)
            self.assertIn("estimated_path", vehicle)
            self.assertIn("input_interval", vehicle)
        self.assertTrue(evidence["explanation"].startswith("Estimate:"))

    def test_occlusion_never_counts_as_clearance(self):
        hidden = {"skip": lambda t: t >= 2.0}
        result = self.analyse((1, "car", eastbound(6.0), hidden), (2, "van", northbound(6.0), hidden), end=6.0)
        self.assertEqual(len(result["warnings"]), 1)
        clearance = result["warnings"][0]["clearance"]
        self.assertIsNone(clearance["observed_clear_from_t"])
        self.assertEqual(clearance["reason"], "a vehicle is no longer observed")

    def test_a_brief_conflict_estimate_raises_no_warning(self):
        # Estimates start at 0.6 s (four observations over 0.6 s); the recording ends 0.4 s later.
        result = self.analyse(
            (1, "car", eastbound(6.0), {"start": 0.0, "end": 0.9}),
            (2, "van", northbound(6.0), {"start": 0.0, "end": 0.9}),
            end=0.9,
        )
        self.assertEqual(result["warnings"], [])

    def test_turning_away_ends_the_warning(self):
        def turning(t):
            # Northbound toward the crossing, then turns west onto a parallel path at t = 1.6 s.
            return (1.6, -22.0 + 6.0 * t) if t <= 1.6 else (1.6 - 6.0 * (t - 1.6), -12.4)

        result = self.analyse((1, "car", eastbound(6.0, x0=-30.0, z=-1.6), {}), (2, "van", turning, {}), end=6.0)
        for warning in result["warnings"]:
            self.assertLess(warning["end_t"], 6.0)

    def test_the_analysis_is_repeatable(self):
        tracks = ((1, "car", eastbound(6.0), {}), (2, "van", northbound(6.0, stop_z=-6.0), {}))
        self.assertEqual(self.analyse(*tracks), self.analyse(*tracks))


class EnvelopeTests(SimpleTestCase):
    def test_gap_between_outlines(self):
        car = rules.shape((0.0, 0.0), 0.0, "car")  # 4.4 m along X, 2.0 m along Z
        other = rules.shape((0.0, 3.2), 0.0, "car")
        self.assertAlmostEqual(rules.gap(car, other), 1.2, places=6)
        self.assertEqual(rules.gap(car, rules.shape((1.0, 0.5), 0.3, "van")), 0.0)
        disc = rules.shape((10.0, 0.0), None, "car")
        self.assertAlmostEqual(rules.gap(car, disc), 10.0 - 2.2 - 2.2, places=6)


class ReliabilityTests(SimpleTestCase):
    """cv-3: far unmatched tracks and fragmented tracks; cv-4: nested duplicate boxes (phase 06 Part D)."""

    REGION = [[-13.0, -16.0], [13.0, -16.0], [13.0, 4.0], [-13.0, 4.0]]

    def test_an_unmatched_track_beyond_the_calibrated_range_has_no_estimate(self):
        cam = camera([(1, "car", eastbound(x0=-40.0), {"end": 3.0})])
        cam["valid_region_road"] = self.REGION
        (entity,) = rules.build_entities([cam], [], [])
        far = rules.vehicle_estimate(entity, 1.5)
        self.assertEqual(far["code"], "beyond_calibrated_range")
        cam_in = camera([(1, "car", eastbound(x0=-10.0), {"end": 3.0})])
        cam_in["valid_region_road"] = self.REGION
        (inside,) = rules.build_entities([cam_in], [], [])
        self.assertEqual(rules.vehicle_estimate(inside, 1.5)["status"], "ok")

    def test_a_matched_track_is_kept_beyond_the_range(self):
        cam = camera([(1, "car", eastbound(x0=-40.0), {"end": 3.0})])
        cam["valid_region_road"] = self.REGION
        groups = [{"group_id": "g1", "label": "car", "members": [{"execution_id": "e-west", "track_id": 1}]}]
        (entity,) = rules.build_entities([cam], groups, [])
        self.assertEqual(rules.vehicle_estimate(entity, 1.5)["status"], "ok")

    def test_fragments_of_one_vehicle_are_chained_in_road_coordinates(self):
        path = eastbound()
        cam = camera([(1, "car", path, {"end": 2.0}), (2, "car", path, {"start": 2.5, "end": 5.0})])
        entities = rules.build_entities([cam], [], [])
        self.assertEqual(len(entities), 1)
        self.assertEqual([source["track_id"] for source in entities[0].sources], [1, 2])
        self.assertEqual(rules.vehicle_estimate(entities[0], 2.9)["status"], "ok")

    def test_a_track_elsewhere_or_much_later_is_not_chained(self):
        path = eastbound()
        elsewhere = camera([(1, "car", path, {"end": 2.0}), (2, "car", eastbound(x0=0.0, z=1.6), {"start": 2.5, "end": 5.0})])
        self.assertEqual(len(rules.build_entities([elsewhere], [], [])), 2)
        later = camera([(1, "car", path, {"end": 2.0}), (2, "car", path, {"start": 4.0, "end": 6.0})])
        self.assertEqual(len(rules.build_entities([later], [], [])), 2)
        other_label = camera([(1, "car", path, {"end": 2.0}), (2, "van", path, {"start": 2.5, "end": 5.0})])
        self.assertEqual(len(rules.build_entities([other_label], [], [])), 2)

    def test_two_matched_tracks_are_never_chained_together(self):
        path = eastbound()
        cam = camera([(1, "car", path, {"end": 2.0}), (2, "car", path, {"start": 2.5, "end": 5.0})])
        groups = [{"group_id": "g1", "label": "car", "members": [{"execution_id": "e-west", "track_id": 1}]},
                  {"group_id": "g2", "label": "car", "members": [{"execution_id": "e-west", "track_id": 2}]}]
        self.assertEqual(len(rules.build_entities([cam], groups, [])), 2)

    def test_a_box_nested_inside_another_in_one_camera_is_a_possible_duplicate(self):
        # cv-4: the detector reports one van twice, a small box inside the large one, mapped 5 m apart.
        big = {"x": 0.60, "y": 0.40, "width": 0.07, "height": 0.08}
        small = {"x": 0.61, "y": 0.41, "width": 0.04, "height": 0.05}
        cam = camera([(1, "van", northbound(speed=5.0, x=1.6), {"end": 3.0, "box": lambda t: big}),
                      (2, "van", northbound(speed=5.0, x=-2.4, z0=-27.0), {"end": 3.0, "box": lambda t: small})])
        entities = rules.build_entities([cam], [], [])
        self.assertEqual(len(entities), 2)
        result = rules.evaluate(entities, 2.0)
        (pair,) = result["pairs"]
        self.assertEqual(pair["status"], "excluded")
        self.assertEqual(pair["code"], "possible_duplicate")
        self.assertIn("inside", pair["reason"])

    def test_boxes_of_different_labels_or_apart_are_not_duplicates(self):
        big = {"x": 0.60, "y": 0.40, "width": 0.07, "height": 0.08}
        small = {"x": 0.61, "y": 0.41, "width": 0.04, "height": 0.05}
        cam = camera([(1, "van", northbound(speed=5.0, x=1.6), {"end": 3.0, "box": lambda t: big}),
                      (2, "car", northbound(speed=5.0, x=-2.4, z0=-27.0), {"end": 3.0, "box": lambda t: small})])
        (pair,) = rules.evaluate(rules.build_entities([cam], [], []), 2.0)["pairs"]
        self.assertNotEqual(pair["code"], "possible_duplicate")
        apart = camera([(1, "van", northbound(speed=5.0, x=1.6), {"end": 3.0, "box": lambda t: big}),
                        (2, "van", northbound(speed=5.0, x=-2.4, z0=-27.0), {"end": 3.0, "box": lambda t: {**small, "x": 0.2}})])
        (pair,) = rules.evaluate(rules.build_entities([apart], [], []), 2.0)["pairs"]
        self.assertNotEqual(pair["code"], "possible_duplicate")

    def test_the_rule_version_is_cv_4(self):
        self.assertEqual(rules.parameters()["rule_version"], "junction-conflict-cv-4")
