"""Junction Zero phase 03: the camera-to-road homography (pure math, no database).

A synthetic pinhole camera gives exact picture positions of known road points, so fit, check and
leave-one-out errors can be compared with the truth.
"""

from __future__ import annotations

import math

from django.test import SimpleTestCase

from . import road_mapping as rm
from .operations import camera_matching, clock_alignment


class PinholeCamera:
    """A camera at ``position`` (x, height, z) looking at ``target`` on the ground. Normalized image output."""

    def __init__(self, position, target, *, focal=1.0, aspect=16 / 9):
        self.position = position
        forward = self._norm([target[i] - position[i] for i in range(3)])
        right = self._norm(self._cross(forward, [0.0, 1.0, 0.0]))
        up = self._cross(right, forward)
        self.forward, self.right, self.up = forward, right, up
        self.fx, self.fy = focal, focal * aspect

    @staticmethod
    def _norm(v):
        length = math.sqrt(sum(c * c for c in v))
        return [c / length for c in v]

    @staticmethod
    def _cross(a, b):
        return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]

    def camera_coords(self, x, y, z):
        d = [x - self.position[0], y - self.position[1], z - self.position[2]]
        return (
            sum(d[i] * self.right[i] for i in range(3)),
            sum(d[i] * self.up[i] for i in range(3)),
            sum(d[i] * self.forward[i] for i in range(3)),
        )

    def project(self, x, z, y=0.0):
        cx, cy, cz = self.camera_coords(x, y, z)
        if cz <= 0.1:
            return None
        return (0.5 + 0.5 * self.fx * cx / cz, 0.5 - 0.5 * self.fy * cy / cz)

    def unproject(self, u, v):
        """Ground point (x, z) seen at normalized image point (u, v), or None above the horizon."""
        cx, cy = (u - 0.5) * 2 / self.fx, (0.5 - v) * 2 / self.fy
        ray = [self.right[i] * cx + self.up[i] * cy + self.forward[i] for i in range(3)]
        if ray[1] >= -1e-9:
            return None
        s = -self.position[1] / ray[1]
        return self.position[0] + s * ray[0], self.position[2] + s * ray[2]

    def near_edge(self, x, z):
        """Ground point whose footprint correction lands on (x, z): the vehicle's near edge, as a real box shows it."""
        from .road_mapping import FOOTPRINT_SHIFT_M

        px, pz = x, z
        for _ in range(8):
            uv = self.project(px, pz)
            if uv is None:
                return None
            up = self.unproject(uv[0], max(0.0, uv[1] - 0.01))
            if up is None:
                return None
            dx, dz = up[0] - px, up[1] - pz
            length = math.hypot(dx, dz)
            px, pz = x - FOOTPRINT_SHIFT_M * dx / length, z - FOOTPRINT_SHIFT_M * dz / length
        return px, pz

    def box(self, x, z, *, length=4.4, height=1.5):
        """A normalized detection box for a vehicle centred at ground point (x, z).

        Its bottom-centre is the vehicle's near edge, so the mapper's footprint correction recovers (x, z)."""
        near = self.near_edge(x, z)
        if near is None:
            return None
        x, z = near
        anchor = self.project(x, z)
        if anchor is None:
            return None
        depth = self.camera_coords(x, 0.0, z)[2]
        h = 0.5 * self.fy * height / depth
        w = 0.5 * self.fx * length / depth
        box = {"x": anchor[0] - w / 2, "y": anchor[1] - h, "width": w, "height": h}
        if box["x"] < 0 or box["y"] < 0 or box["x"] + w > 1 or anchor[1] > 0.995:
            return None
        return box


WEST = PinholeCamera((-33.0, 7.0, -10.0), (0.0, 0.0, -8.0))
EAST = PinholeCamera((29.0, 7.0, 12.0), (0.0, 0.0, -4.0))
LANDMARKS = {
    "road-nw": (-12.0, -3.2),
    "road-ne": (12.0, -3.2),
    "road-se": (12.0, 3.2),
    "road-sw": (-12.0, 3.2),
    "access-w": (-3.2, -15.0),
    "access-e": (3.2, -15.0),
    "centre": (0.0, 0.0),
    "access-mid": (0.0, -9.0),
}


def reference_points(camera, fit=("road-nw", "road-ne", "road-se", "road-sw", "access-w"), check=("access-e", "centre", "access-mid")):
    points = []
    for landmark_id, use in [*((item, "fit") for item in fit), *((item, "check") for item in check)]:
        u, v = camera.project(*LANDMARKS[landmark_id])
        points.append({"landmark_id": landmark_id, "image": [u, v], "use": use})
    return points


class HomographyFitTests(SimpleTestCase):
    def test_known_transform_round_trips_in_both_directions(self):
        result = rm.calibrate(reference_points(WEST), LANDMARKS)
        self.assertEqual(result["status"], "valid", result["review_reason"])
        h, h_inverse = result["homography"], result["inverse"]
        for x, z in ((4.0, -6.0), (-8.0, 1.5), (0.5, -17.0)):
            u, v = WEST.project(x, z)
            mapped = rm.image_to_road(h, u, v)
            self.assertAlmostEqual(mapped[0], x, places=6)
            self.assertAlmostEqual(mapped[1], z, places=6)
            back = rm.road_to_image(h_inverse, *mapped)
            self.assertAlmostEqual(back[0], u, places=9)
            self.assertAlmostEqual(back[1], v, places=9)

    def test_check_points_and_leave_one_out_measure_error_in_metres(self):
        result = rm.calibrate(reference_points(WEST), LANDMARKS)
        self.assertEqual(result["fit"]["method"], "normalized DLT")
        self.assertEqual(result["fit"]["points_fit"], 5)
        self.assertLess(result["check"]["rms_check_m"], 1e-6)
        self.assertEqual(len(result["check"]["points"]), 3)
        self.assertLess(result["leave_one_out"]["rms_m"], 1e-6)
        self.assertEqual(len(result["leave_one_out"]["points"]), 5)

    def test_a_misplaced_check_point_reports_its_error_and_needs_review(self):
        points = reference_points(WEST)
        landmarks = dict(LANDMARKS)
        landmarks["centre"] = (0.0, 2.5)  # the operator typed the wrong road position: 2.5 m off
        result = rm.calibrate(points, landmarks)
        errors = {row["landmark_id"]: row["error_m"] for row in result["check"]["points"]}
        self.assertAlmostEqual(errors["centre"], 2.5, places=4)
        self.assertAlmostEqual(result["check"]["max_check_m"], 2.5, places=4)
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("2.50 m", result["review_reason"])

    def test_noisy_points_give_a_plausible_leave_one_out_error(self):
        points = reference_points(WEST, fit=("road-nw", "road-ne", "road-se", "road-sw", "access-w", "access-e"), check=("centre",))
        for index, point in enumerate(points):
            point["image"] = [point["image"][0] + (0.0008 if index % 2 else -0.0006), point["image"][1] + 0.0005 * (index % 3 - 1)]
        result = rm.calibrate(points, LANDMARKS)
        self.assertGreater(result["leave_one_out"]["rms_m"], result["fit"]["rms_fit_m"])
        self.assertLess(result["leave_one_out"]["rms_m"], 5.0)

    def test_no_check_points_means_review(self):
        result = rm.calibrate(reference_points(WEST, check=()), LANDMARKS)
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("No check points", result["review_reason"])
        self.assertIsNone(result["check"]["rms_check_m"])

    def test_four_points_have_no_leave_one_out(self):
        result = rm.calibrate(reference_points(WEST, fit=("road-nw", "road-ne", "road-se", "access-w")), LANDMARKS)
        self.assertIsNone(result["leave_one_out"]["rms_m"])
        self.assertIn("at least 5", result["leave_one_out"]["note"])


class InvalidArrangementTests(SimpleTestCase):
    def pairs(self, names):
        return [(WEST.project(*LANDMARKS[name]), LANDMARKS[name]) for name in names]

    def test_three_points_are_refused(self):
        with self.assertRaisesRegex(rm.MappingRefused, "At least 4 reference points"):
            rm.fit_homography(self.pairs(["road-nw", "road-ne", "road-se"]))

    def test_collinear_points_are_refused(self):
        line = [((0.1 + 0.1 * i, 0.5 + 0.05 * i), (float(i), 2.0 * i)) for i in range(5)]
        with self.assertRaisesRegex(rm.MappingRefused, "one line"):
            rm.fit_homography(line)

    def test_road_points_on_one_line_are_refused_even_when_the_picture_points_are_spread(self):
        pairs = [((0.2, 0.6), (0.0, 0.0)), ((0.7, 0.6), (5.0, 0.0)), ((0.6, 0.9), (10.0, 0.0)), ((0.3, 0.85), (15.0, 0.0))]
        with self.assertRaisesRegex(rm.MappingRefused, "road reference points lie on one line"):
            rm.fit_homography(pairs)

    def test_three_of_four_in_a_line_are_refused(self):
        pairs = [((0.1, 0.5), (0, 0)), ((0.2, 0.6), (1, 0)), ((0.3, 0.7), (2, 0)), ((0.4, 0.2), (3, 5))]
        with self.assertRaisesRegex(rm.MappingRefused, "three in a line"):
            rm.fit_homography(pairs)

    def test_duplicate_points_are_refused(self):
        pairs = self.pairs(["road-nw", "road-ne", "road-se"])
        pairs.append(pairs[0])
        with self.assertRaisesRegex(rm.MappingRefused, "same place"):
            rm.fit_homography(pairs)

    def test_points_that_fold_the_road_through_the_horizon_are_refused(self):
        # The picture quad is in order, the road quad is a bow-tie: no flat road in front of a camera does that.
        image = [(0.2, 0.6), (0.8, 0.6), (0.8, 0.9), (0.2, 0.9)]
        road = [(0.0, 0.0), (10.0, 0.0), (0.0, 10.0), (10.0, 10.0)]
        with self.assertRaisesRegex(rm.MappingRefused, "beyond the horizon"):
            rm.fit_homography(list(zip(image, road)))
        rm.fit_homography(list(zip(image, [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)])))

    def test_non_finite_input_is_refused(self):
        pairs = self.pairs(["road-nw", "road-ne", "road-se", "road-sw"])
        pairs[0] = ((math.nan, 0.5), pairs[0][1])
        with self.assertRaisesRegex(rm.MappingRefused, "finite"):
            rm.fit_homography(pairs)


class HorizonAndRegionTests(SimpleTestCase):
    def setUp(self):
        self.result = rm.calibrate(reference_points(WEST), LANDMARKS)
        self.h = self.result["homography"]

    def test_points_beyond_the_horizon_are_refused_not_mapped_to_the_origin(self):
        horizon = self.result["horizon"]
        self.assertTrue(horizon["in_frame"])
        v_horizon = horizon["segment"][0][1]
        with self.assertRaises(rm.BehindHorizon):
            rm.image_to_road(self.h, 0.5, v_horizon - 0.05)
        with self.assertRaises(rm.BehindHorizon):
            rm.road_to_image(self.result["inverse"], -60.0, -10.0)  # behind the west camera

    def test_valid_region_is_the_grown_reference_hull_and_maps_to_the_road(self):
        region = self.result["valid_region_image"]
        self.assertGreaterEqual(len(region), 3)
        for point in reference_points(WEST):
            self.assertTrue(rm.point_in_polygon(point["image"], region))
        self.assertTrue(all(0 <= u <= 1 and 0 <= v <= 1 for u, v in region))
        for x, z in self.result["valid_region_road"]:
            self.assertTrue(math.isfinite(x) and math.isfinite(z))

    def test_classify_anchor_rejects_outside_behind_and_frame_edge(self):
        region = self.result["valid_region_image"]
        inside = WEST.box(0.0, -2.0)
        reason, road = rm.classify_anchor(self.h, inside, region_image=region, frame_height=720)
        self.assertIsNone(reason)
        # The raw anchor is the near edge; the footprint correction moves it back to the vehicle centre.
        near = WEST.near_edge(0.0, -2.0)
        self.assertAlmostEqual(road[0], near[0], places=5)
        self.assertAlmostEqual(road[1], near[1], places=5)
        self.assertAlmostEqual(math.hypot(road[0], road[1] + 2.0), rm.FOOTPRINT_SHIFT_M, places=3)
        u, v = rm.box_anchor(inside)
        cov = [[0.01, 0.0], [0.0, 0.01]]
        centre, widened, radius = rm.footprint_correction(self.h, u, v, road, cov)
        self.assertLess(math.hypot(centre[0] - 0.0, centre[1] + 2.0), 0.01)
        self.assertGreater(widened[0][0] + widened[1][1], 0.02 + rm.FOOTPRINT_SIGMA_ACROSS_M**2)
        self.assertGreater(radius, 2 * rm.FOOTPRINT_SIGMA_ACROSS_M)
        v_horizon = self.result["horizon"]["segment"][0][1]
        behind = {"x": 0.45, "y": v_horizon - 0.1, "width": 0.05, "height": 0.04}
        self.assertEqual(rm.classify_anchor(self.h, behind, region_image=region, frame_height=720), ("behind the horizon", None))
        edge = {"x": 0.4, "y": 0.9, "width": 0.1, "height": 0.1}
        self.assertEqual(rm.classify_anchor(self.h, edge, region_image=region, frame_height=720), ("box touches frame edge", None))
        outside = {"x": 0.02, "y": 0.6, "width": 0.03, "height": 0.05}
        self.assertEqual(rm.classify_anchor(self.h, outside, region_image=region, frame_height=720), ("outside calibrated area", None))

    def test_uncertainty_grows_with_distance_and_includes_calibration_error(self):
        near = WEST.box(-15.0, 0.0)
        far = WEST.box(10.0, 0.0)
        radii = []
        for box in (near, far):
            u, v = rm.box_anchor(box)
            cov, radius = rm.position_covariance(self.h, u, v, box_height=box["height"], frame_width=1280, frame_height=720, calibration_rms_m=0.0)
            self.assertGreater(cov[0][0], 0)
            radii.append(radius)
        self.assertGreater(radii[1], radii[0])
        u, v = rm.box_anchor(near)
        _, with_calibration = rm.position_covariance(self.h, u, v, box_height=near["height"], frame_width=1280, frame_height=720, calibration_rms_m=0.5)
        self.assertGreater(with_calibration, radii[0])
        self.assertGreaterEqual(with_calibration, 2 * 0.5)


def _observations(camera, vehicles, times, *, offset=0.0, start=0.0):
    """Mapped-observation rows (road = truth) for ``vehicles`` [(track_id, label, path(t) -> (x, z) | None)]."""
    rows = []
    for t in times:
        for track_id, label, path in vehicles:
            position = path(t)
            if position is None:
                continue
            rows.append(
                {
                    "track_id": track_id,
                    "frame_index": int(round(t * 10)),
                    "pts": round(t - start, 6),
                    "common_t": round(t - start + offset, 6),
                    "label": label,
                    "road": [position[0], position[1]],
                    "cov": [[0.04, 0.0], [0.0, 0.04]],
                    "radius_m": 0.4,
                    "quality": "ok",
                }
            )
    return rows


def _along_main(speed, x0, z, t0=0.0, t1=1e9):
    return lambda t: (x0 + speed * (t - t0), z) if t0 <= t <= t1 else None


class ClockAlignmentTests(SimpleTestCase):
    def test_recovers_a_known_offset_with_unequal_starts_and_a_gap(self):
        times = [round(i * 0.1, 3) for i in range(0, 400)]
        vehicles = [
            (1, "car", _along_main(8.0, -30.0, -1.6, 0.0, 9.0)),
            (2, "van", _along_main(-6.0, 25.0, 1.6, 5.0, 14.0)),
            (3, "car", _along_main(10.0, -35.0, 1.6, 20.0, 27.0)),
            (4, "truck", lambda t: (0.5 * math.sin(t), -8.0 + 0.6 * (t - 30.0)) if 28.0 <= t <= 38.0 else None),
        ]
        reference = _observations(None, vehicles, times)
        # The other camera started 4.3 s later than the reference and has a 3 s gap with no observations.
        true_offset = 4.3
        other_times = [t for t in times if t >= 4.3 and not 15.0 <= t <= 18.0]
        other = _observations(None, vehicles, other_times, offset=true_offset, start=4.3)
        for row in other:  # the second camera sees the same vehicles with its own small position noise
            row["road"] = [row["road"][0] + 0.05 * math.sin(row["pts"] * 7), row["road"][1] - 0.04]
        result = clock_alignment.estimate_offset(reference, other)
        self.assertAlmostEqual(result["offset_seconds"], true_offset, delta=0.02)
        self.assertGreaterEqual(result["pairs"], clock_alignment.MIN_PAIRS)
        self.assertGreater(result["residual_error_seconds"], 0)
        self.assertLess(result["residual_error_seconds"], 0.2)
        self.assertTrue(result["candidates"])

    def test_a_parked_vehicle_alone_cannot_set_the_clock(self):
        # A stationary car matches itself at every offset, so it carries no timing information.
        times = [round(i * 0.1, 3) for i in range(0, 400)]
        parked = [(1, "car", lambda t: (2.0, -12.0))]
        reference = _observations(None, parked, times)
        other = _observations(None, parked, [t for t in times if t >= 2.0], offset=2.0, start=2.0)
        with self.assertRaisesRegex(clock_alignment.AlignmentError, "Not enough shared movement"):
            clock_alignment.estimate_offset(reference, other)

    def test_a_flat_cost_is_refused_instead_of_stored(self):
        # One vehicle driving at constant speed along a straight road: a time shift equals a position shift,
        # so a wide band of offsets fits equally well once the cameras disagree by a metre or so.
        times = [round(i * 0.1, 3) for i in range(0, 400)]
        line = [(1, "car", lambda t: (-30.0 + 1.5 * t, 1.6) if t <= 39.9 else None)]
        reference = _observations(None, line, times)
        other = _observations(None, line, [t for t in times if t >= 2.0], offset=2.0, start=2.0)
        for row in other:
            row["road"] = [row["road"][0] + 1.0 * math.sin(row["pts"] * 3), row["road"][1]]
        try:
            result = clock_alignment.estimate_offset(reference, other)
        except clock_alignment.AlignmentError as error:
            self.assertIn("does not fix the clock offset", str(error))
        else:
            self.assertLessEqual(result["residual_error_seconds"], clock_alignment.MAX_TRACK_RESIDUAL)

    def test_refuses_without_enough_shared_movement(self):
        times = [round(i * 0.1, 3) for i in range(0, 50)]
        reference = _observations(None, [(1, "car", _along_main(8.0, -30.0, -1.6))], times)
        other = _observations(None, [(1, "car", _along_main(8.0, -30.0, -1.6))], times[:20])
        with self.assertRaisesRegex(clock_alignment.AlignmentError, "Not enough shared movement"):
            clock_alignment.estimate_offset(reference, other)

    def test_motorcycles_only_pair_with_motorcycles(self):
        self.assertTrue(clock_alignment.compatible("car", "truck"))
        self.assertTrue(clock_alignment.compatible("vehicle", "bus"))
        self.assertFalse(clock_alignment.compatible("motorcycle", "car"))
        self.assertTrue(clock_alignment.compatible("motorcycle", "motorcycle"))


class CameraMatchingTests(SimpleTestCase):
    times = [round(i * 0.1, 3) for i in range(0, 100)]

    def cameras(self, west_vehicles, east_vehicles):
        return [
            {"execution_id": "exec-west", "source_id": "west", "residual_error_seconds": 0.05, "observations": _observations(None, west_vehicles, self.times)},
            {"execution_id": "exec-east", "source_id": "east", "residual_error_seconds": 0.05, "observations": _observations(None, east_vehicles, self.times)},
        ]

    def test_same_vehicle_seen_by_two_cameras_is_one_group(self):
        path = _along_main(8.0, -20.0, -1.6)
        shifted = lambda t: (path(t)[0] + 0.2, path(t)[1] - 0.1)  # noqa: E731
        result = camera_matching.match(self.cameras([(1, "car", path)], [(5, "van", shifted)]))
        self.assertEqual(len(result["groups"]), 1)
        group = result["groups"][0]
        self.assertEqual(group["status"], "matched")
        self.assertEqual({(m["source_id"], m["track_id"]) for m in group["members"]}, {("west", 1), ("east", 5)})
        self.assertLess(group["score_m"], 0.5)
        self.assertEqual(result["unmatched"], [])
        self.assertIn("not proof of identity", result["note"])

    def test_two_vehicles_close_together_are_not_falsely_merged(self):
        a = _along_main(8.0, -20.0, -1.6)
        b = _along_main(8.0, -20.0, -1.0)  # 0.6 m to the side, same speed
        result = camera_matching.match(self.cameras([(1, "car", a), (2, "car", b)], [(7, "car", lambda t: (a(t)[0], -1.3))]))
        self.assertEqual(result["groups"], [])
        self.assertEqual(len(result["uncertain"]), 1)
        involved = {(ref["source_id"], ref["track_id"]) for ref in result["uncertain"][0]["tracks"]}
        self.assertEqual(involved, {("west", 1), ("west", 2), ("east", 7)})
        self.assertEqual(len(result["uncertain"][0]["candidates"]), 2)

    def test_a_vehicle_seen_by_one_camera_stays_single(self):
        a = _along_main(8.0, -20.0, -1.6)
        far = _along_main(-8.0, 30.0, 1.6)
        result = camera_matching.match(self.cameras([(1, "car", a)], [(3, "car", far)]))
        self.assertEqual(result["groups"], [])
        self.assertEqual({row["track_id"] for row in result["unmatched"]}, {1, 3})
        self.assertTrue(all(row["reason"] == "no candidate passed the checks" for row in result["unmatched"]))

    def test_class_and_motion_gates(self):
        a = _along_main(8.0, -20.0, -1.6)
        moto = camera_matching.match(self.cameras([(1, "car", a)], [(2, "motorcycle", a)]))
        self.assertEqual(moto["groups"], [])
        opposite = lambda t: (-20.0 + 8.0 * 5.0 - 8.0 * (t - 5.0), -1.6)  # noqa: E731  crosses at t=5 going the other way
        crossing = camera_matching.match(self.cameras([(1, "car", a)], [(2, "car", opposite)]))
        self.assertEqual(crossing["groups"], [])

    def test_time_disjoint_fragments_join_one_group(self):
        path = _along_main(8.0, -20.0, -1.6)
        first = lambda t: path(t) if t < 4.0 else None  # noqa: E731
        second = lambda t: path(t) if t > 5.0 else None  # noqa: E731
        result = camera_matching.match(self.cameras([(1, "car", path)], [(2, "car", first), (3, "car", second)]))
        self.assertEqual(len(result["groups"]), 1)
        self.assertEqual({m["track_id"] for m in result["groups"][0]["members"]}, {1, 2, 3})

    def test_needs_two_cameras(self):
        with self.assertRaisesRegex(camera_matching.MatchingError, "at least two"):
            camera_matching.match(self.cameras([], [])[:1])
