"""Junction Zero phase 05: lane assignment and queue states on synthetic estimates (no database)."""

from __future__ import annotations

import json
import math
from pathlib import Path

from django.test import SimpleTestCase

from .operations import lanes as lane_module
from .operations import queue_rules as rules

LANES = json.loads((Path(__file__).resolve().parent / "static/projects/sumo-replays/lanes.json").read_text())
ZONE = {"id": "access-zone", "name": "Keep access clear", "x": 0, "z": -12, "width": 6.4, "depth": 13}
EAST = 0.0
NORTH = math.pi / 2  # +Z: toward the junction on hospital-in
SOUTH = -math.pi / 2  # -Z: toward the hospital on hospital-out
RED = {"lanes": {"west-in": [{"state": "red", "from": 0, "to": 100}]}}
GREEN = {"lanes": {"west-in": [{"state": "green", "from": 0, "to": 100}]}}


def estimate(x, z, heading, speed=0.0):
    moving = speed >= 0.5
    vx, vz = (speed * math.cos(heading), speed * math.sin(heading)) if heading is not None else (0.0, 0.0)
    return {"status": "ok", "position": [x, z], "velocity": [vx, vz] if moving else [0.0, 0.0], "speed_mps": speed,
            "moving": moving, "heading": heading, "sigma_position_m": 0.3, "sigma_velocity_mps": 0.5}


def run(scene, *, until, signals=None, visible=None, step=0.2):
    """``scene(t)`` -> [(id, label, estimate, emergency)]. Returns the last frame."""
    rule = rules.QueueRule(lane_module.LaneGeometry(LANES), [ZONE], rules.signal_lookup(signals), visible)
    frame = None
    for t in rules.steps(0.0, until, step):
        vehicles = [rules.Vehicle(vid, label, est, emergency) for vid, label, est, emergency in scene(t)]
        frame = rule.step(vehicles, t)
    return frame


def states(frame):
    return {row["vehicle_id"]: row["state"] for row in frame["vehicles"]}


def codes(frame):
    return {row["vehicle_id"]: row["code"] for row in frame["vehicles"]}


class LaneTests(SimpleTestCase):
    def setUp(self):
        self.geometry = lane_module.LaneGeometry(LANES)

    def test_vehicle_is_assigned_by_position_and_direction(self):
        self.assertEqual(self.geometry.assign((-20, -1.6), EAST)["lane"], "west-in")
        self.assertEqual(self.geometry.assign((1.6, -20), NORTH)["lane"], "hospital-in")
        self.assertEqual(self.geometry.assign((-1.6, -20), SOUTH)["lane"], "hospital-out")

    def test_vehicle_between_lanes_or_across_them_has_no_lane(self):
        self.assertEqual(self.geometry.assign((0.0, -20), None)["code"], "between_lanes")
        self.assertEqual(self.geometry.assign((-20, 0.1), None)["code"], "between_lanes")
        self.assertEqual(self.geometry.assign((-20, -1.6), NORTH)["code"], "between_lanes")
        self.assertEqual(self.geometry.assign((0, 0), EAST)["code"], "in_junction")

    def test_zone_interval_along_a_lane(self):
        lane = self.geometry.lanes["hospital-in"]
        s0, s1 = lane.interval_in_rect(ZONE)
        self.assertAlmostEqual(s0, 16.5, places=3)
        self.assertAlmostEqual(s1, 27.8, places=3)  # the zone reaches past the stop line; clipped to the lane
        self.assertIsNone(self.geometry.lanes["west-in"].interval_in_rect(ZONE))


class QueueStateTests(SimpleTestCase):
    def test_red_signal_queue_is_a_normal_queue(self):
        def scene(t):
            return [("a", "car", estimate(-9.6, -1.6, EAST), None),
                    ("b", "car", estimate(-16.5, -1.6, EAST), None),
                    ("c", "car", estimate(-23.4, -1.6, EAST), None)]

        frame = run(scene, until=8.0, signals=RED)
        self.assertEqual(states(frame), {"a": "normal_queue", "b": "normal_queue", "c": "normal_queue"})
        self.assertEqual(codes(frame)["a"], "red_signal")
        queue = frame["queues"][0]
        self.assertEqual((queue["head"], queue["length_vehicles"], queue["is_queue"]), ("a", 3, True))
        self.assertAlmostEqual(queue["length_m"], 18.2, places=1)

    def test_slow_traffic_queue_is_a_normal_queue(self):
        def scene(t):
            return [("ahead", "car", estimate(-14.0 + 0.8 * t, -1.6, EAST, speed=0.8), None),
                    ("a", "car", estimate(-22.0, -1.6, EAST), None),
                    ("b", "car", estimate(-28.9, -1.6, EAST), None)]

        frame = run(scene, until=3.0, signals=GREEN)
        self.assertEqual(states(frame)["a"], "normal_queue")
        self.assertEqual(codes(frame)["a"], "slow_ahead")
        self.assertEqual(states(frame)["b"], "normal_queue")

    def test_breakdown_with_followers(self):
        def scene(t):
            return [("broken", "car", estimate(1.6, -27.0, NORTH), None),
                    ("f1", "car", estimate(1.6, -33.9, NORTH), None)]

        frame = run(scene, until=10.0)
        self.assertEqual(states(frame), {"broken": "obstruction", "f1": "queued_behind_obstruction"})
        self.assertEqual(codes(frame)["broken"], "clear_lane_ahead")

    def test_single_stopped_vehicle_needs_obstruction_time_and_is_not_a_queue(self):
        def scene(t):
            return [("alone", "car", estimate(1.6, -27.0, NORTH), None)]

        early = run(scene, until=4.0)
        self.assertEqual(states(early)["alone"], "unknown")
        self.assertEqual(codes(early)["alone"], "stopped_briefly")
        late = run(scene, until=8.0)
        self.assertEqual(states(late)["alone"], "obstruction")
        self.assertFalse(late["queues"][0]["is_queue"])

    def test_stopped_vehicle_between_lanes_is_unknown(self):
        def scene(t):
            return [("x", "car", estimate(0.0, -25.0, None), None)]

        frame = run(scene, until=8.0)
        self.assertEqual(states(frame)["x"], "unknown")
        self.assertEqual(codes(frame)["x"], "between_lanes")

    def test_a_stopped_vehicle_keeps_its_lane_near_the_lane_edge(self):
        # queue-2: it drives up the lane centre, then mapping noise puts its stopped centre near the edge.
        def scene(t):
            if t < 3.0:
                return [("c", "car", estimate(1.6, -40.0 + 4.0 * t, NORTH, speed=4.0), None)]
            return [("c", "car", estimate(0.45, -28.0, None), None)]

        frame = run(scene, until=12.0)
        self.assertEqual(frame["vehicles"][0]["lane"], "hospital-in")
        self.assertEqual(states(frame)["c"], "obstruction")
        never_moved = run(lambda t: [("c", "car", estimate(0.45, -28.0, None), None)], until=12.0)
        self.assertEqual(codes(never_moved)["c"], "between_lanes")

    def test_first_estimate_is_shown_at_once_after_no_estimate(self):
        # queue-2: hysteresis does not delay the first state a vehicle gets once it has an estimate.
        def scene(t):
            if t < 2.0:
                return [("m", "car", {"status": "none", "reason": "not observed"}, None)]
            return [("m", "car", estimate(-20, -1.6, EAST, speed=5.0), None)]

        rule = rules.QueueRule(lane_module.LaneGeometry(LANES), [ZONE], rules.signal_lookup(None), None)
        shown = {}
        for t in rules.steps(0.0, 2.4, 0.2):
            frame = rule.step([rules.Vehicle(v, l, e, m) for v, l, e, m in scene(t)], t)
            shown[round(t, 1)] = frame["vehicles"][0]["state"]
        self.assertEqual(shown[1.8], "unknown")
        self.assertEqual(shown[2.0], "moving")

    def test_a_forgotten_vehicle_loses_its_kept_lane(self):
        rule = rules.QueueRule(lane_module.LaneGeometry(LANES), [ZONE], rules.signal_lookup(None), None)
        rule.step([rules.Vehicle("c", "car", estimate(1.6, -28.0, NORTH, speed=4.0), None)], 0.0)
        self.assertIn("c", rule.last_lane)
        rule.step([], 0.2)
        self.assertNotIn("c", rule.last_lane)
        self.assertNotIn("c", rule.last_heading)

    def test_a_missing_estimate_is_held_briefly_then_dropped(self):
        # queue-3: the last estimate carries on (moved at its last velocity) for 1.5 s, then the vehicle is unknown.
        held = {}
        none = {"status": "none", "reason": "not observed"}
        moving = estimate(0.0, -30.0, NORTH, speed=4.0)
        first = rules.hold_estimates([rules.Vehicle("c", "car", moving, None)], held, 10.0)[0]
        self.assertEqual(first.position, (0.0, -30.0))
        brief = rules.hold_estimates([rules.Vehicle("c", "car", none, None)], held, 11.0)[0]
        self.assertEqual(brief.estimate["held_s"], 1.0)
        self.assertAlmostEqual(brief.position[1], -30.0 + brief.estimate["velocity"][1] * 1.0)
        late = rules.hold_estimates([rules.Vehicle("c", "car", none, None)], held, 11.6)[0]
        self.assertIsNone(late.position)

    def test_a_brief_moving_estimate_does_not_restart_the_stopped_time(self):
        # queue-3: estimate noise on a vehicle stopped in the protected zone must not hide the blocked access.
        def scene(t):
            blip = 4.0 <= t < 4.4 or 8.0 <= t < 8.2
            return [("v", "van", estimate(0.0, -17.0, NORTH, speed=0.8 if blip else 0.0), None)]

        frame = run(scene, until=12.0)
        self.assertEqual(states(frame)["v"], "blocked_access")
        long_move = run(lambda t: [("v", "van", estimate(0.0, -17.0, NORTH, speed=0.8 if 4.0 <= t < 6.0 else 0.0), None)],
                        until=9.0)
        self.assertNotEqual(states(long_move)["v"], "blocked_access")

    def test_unknown_signal_is_unknown_not_normal_queue(self):
        def scene(t):
            return [("a", "car", estimate(-9.6, -1.6, EAST), None)]

        frame = run(scene, until=8.0, signals={"lanes": {"west-in": [{"state": "red", "from": 0, "to": 1}]}})
        self.assertEqual(states(frame)["a"], "unknown")
        self.assertEqual(codes(frame)["a"], "signal_unknown")

    def test_hidden_lane_ahead_is_unknown(self):
        def scene(t):
            return [("a", "car", estimate(1.6, -27.0, NORTH), None)]

        frame = run(scene, until=8.0, visible=lambda point: point[1] < -20)
        self.assertEqual(states(frame)["a"], "unknown")
        self.assertEqual(codes(frame)["a"], "lane_hidden")

    def test_stop_in_protected_zone_is_blocked_access(self):
        def scene(t):
            return [("van", "van", estimate(1.6, -17.2, NORTH), None), ("f", "car", estimate(1.6, -24.4, NORTH), None)]

        frame = run(scene, until=8.0)
        self.assertEqual(states(frame), {"van": "blocked_access", "f": "queued_behind_obstruction"})

    def test_emergency_vehicle_in_zone_is_still_blocked_access_and_marked_likely_permitted(self):
        def scene(t):
            return [("amb", "ambulance", estimate(-1.6, -13.2, SOUTH), "emergency")]

        frame = run(scene, until=8.0)
        row = frame["vehicles"][0]
        self.assertEqual(row["state"], "blocked_access")
        self.assertIn("likely permitted", row["reason"])
        self.assertEqual(row["emergency"], "emergency")

    def test_state_changes_only_after_hysteresis(self):
        def scene(t):
            speed = 6.0 if t < 3.0 else 0.0
            return [("a", "car", estimate(1.6, -27.0, NORTH, speed=speed), None)]

        frame = run(scene, until=3.8)
        self.assertEqual(states(frame)["a"], "moving")  # stopped 0.8 s: not stopped yet
        frame = run(scene, until=10.0)
        self.assertEqual(states(frame)["a"], "obstruction")

    def test_spillback_head_inherits_the_downstream_queue(self):
        def scene(t):
            return [("broken", "car", estimate(-1.6, -31.0, SOUTH), None),
                    ("q1", "car", estimate(-1.6, -24.1, SOUTH), None),
                    ("q2", "car", estimate(-1.6, -17.2, SOUTH), None),
                    ("q3", "car", estimate(-1.6, -10.3, SOUTH), None),
                    ("waiting", "car", estimate(9.6, 1.6, math.pi), None)]

        frame = run(scene, until=10.0)
        result = states(frame)
        self.assertEqual(result["broken"], "obstruction")
        self.assertEqual(result["q3"], "queued_behind_obstruction")
        self.assertEqual(result["waiting"], "queued_behind_obstruction")
        self.assertEqual(codes(frame)["waiting"], "spillback")

    def test_moving_vehicle_and_missing_estimate(self):
        def scene(t):
            return [("m", "car", estimate(-20 + 6 * t, -1.6, EAST, speed=6.0), None),
                    ("gone", "car", {"status": "insufficient", "reason": "stale"}, None)]

        frame = run(scene, until=2.0)
        self.assertEqual(states(frame), {"m": "moving", "gone": "unknown"})
        self.assertEqual(codes(frame)["gone"], "no_estimate")

    def test_events_record_the_obstruction_and_its_queue(self):
        def scene(t):
            rows = [("broken", "car", estimate(1.6, -27.0, NORTH, speed=0.0 if t < 20 else 5.0), None)]
            if t >= 4:
                rows.append(("f1", "car", estimate(1.6, -33.9, NORTH), None))
            return rows

        rule = rules.QueueRule(lane_module.LaneGeometry(LANES), [ZONE])
        frames = [rule.step([rules.Vehicle(*item) for item in scene(t)], t) for t in rules.steps(0, 24)]
        events = rules.events_from_frames(frames)
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["vehicle_id"], "broken")
        self.assertEqual(event["queue_behind"], ["f1"])
        self.assertIsNotNone(event["clearance"]["observed_clear_from_t"])
        self.assertGreaterEqual(event["clearance"]["observed_clear_from_t"], 20.0)
