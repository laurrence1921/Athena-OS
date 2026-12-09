"""Junction Zero phase 06: queue forecasts, zone risk and emergency arrival on synthetic inputs (no database)."""

from __future__ import annotations

import json
import math
from pathlib import Path

from django.test import SimpleTestCase

from .operations import access_risk, forecast_analysis, queue_forecast
from .operations.lanes import LaneGeometry

LANES = json.loads((Path(__file__).resolve().parent / "static/projects/sumo-replays/lanes.json").read_text())
ZONE = {"id": "access-zone", "name": "Keep access clear", "x": 0, "z": -12, "width": 6.4, "depth": 13}
SOUTH = -math.pi / 2
NORTH = math.pi / 2


def queue(members, rear_s, *, lane="hospital-out", head_state="obstruction"):
    count = len(members)
    length = 4.4 * count + 2.5 * (count - 1)
    return {"queue_id": f"{lane}:{members[0]}", "lane": lane, "head": members[0], "members": list(members),
            "length_vehicles": count, "length_m": length, "rear_s": rear_s, "rear": [-1.6, -7.2 - rear_s],
            "head_state": head_state, "head_state_shown": head_state, "is_queue": count > 1}


def run_forecaster(script, until, step=0.2):
    """``script(t)`` -> list of queue dicts. Returns (last step, forecaster)."""
    forecaster = queue_forecast.Forecaster(LaneGeometry(LANES), [ZONE])
    result = None
    t = 0.0
    while t <= until + 1e-9:
        result = forecaster.step({"t": round(t, 3), "queues": script(t), "vehicles": []})
        t += step
    return result, forecaster


def zone_target(forecast):
    return next(item for item in forecast["targets"] if item["target"] == "access-zone")


class QueueForecastTests(SimpleTestCase):
    def test_growing_queue_forecasts_the_zone_and_warns(self):
        def script(t):
            members = ["h"] + (["a1"] if t >= 4 else []) + (["a2"] if t >= 12 else [])
            return [queue(members, 27.0 - 6.9 * (len(members) - 1))]

        result, forecaster = run_forecaster(script, 16.0)
        forecast = result["forecasts"][0]
        self.assertEqual(forecast["status"], "growing")
        self.assertEqual((forecast["arrivals"], forecast["departures"]), (2, 0))
        target = zone_target(forecast)
        self.assertEqual(target["status"], "forecast")
        self.assertLess(target["seconds"], 30)
        self.assertLessEqual(target["range"][0], target["seconds"])
        self.assertTrue(result["spillback_warnings"])
        warnings = forecaster.finish(16.0)
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["zone_id"], "access-zone")

    def test_a_member_missing_for_a_moment_is_not_lost_or_counted_again(self):
        def script(t):
            members = ["h", "a1"] + (["a2"] if t >= 4 else [])
            if 8.0 <= t < 8.6:
                members = ["h", "a1"]  # a2 has no estimate for 0.6 s
            return [queue(members, 27.0 - 6.9 * (len(members) - 1))]

        result, forecaster = run_forecaster(script, 12.0)
        self.assertEqual(result["forecasts"][0]["arrivals"], 2)
        self.assertFalse([e for e in forecaster.lineages["q1"].events if e["kind"] == "lost"])

    def test_a_member_missing_longer_than_the_hold_is_lost(self):
        def script(t):
            members = ["h", "a1"] + (["a2"] if t >= 4 else [])
            if t >= 8.0:
                members = ["h", "a1"]
            return [queue(members, 27.0 - 6.9 * (len(members) - 1))]

        _, forecaster = run_forecaster(script, 12.0)
        lost = [e for e in forecaster.lineages["q1"].events if e["kind"] == "lost"]
        self.assertEqual([(e["vehicle_id"], e["t"]) for e in lost], [("a2", 8.0)])

    def test_a_queue_missing_for_one_frame_keeps_its_warning(self):
        def script(t):
            members = ["h"] + (["a1"] if t >= 4 else []) + (["a2"] if t >= 12 else [])
            if 16.0 <= t < 16.2:
                return []
            return [queue(members, 27.0 - 6.9 * (len(members) - 1))]

        _, forecaster = run_forecaster(script, 18.0)
        self.assertEqual(len(forecaster.finish(18.0)), 1)
        self.assertEqual(forecaster.closed[0]["end_reason"], "the recording ended during the warning")

    def test_stable_queue_is_not_growing(self):
        def script(t):
            if t < 6:
                members = ["h", "a1"]
            elif t < 12:
                members = ["a1", "a2"]  # h left from the front, a2 joined
            else:
                members = ["a2", "a3"]
            return [queue(members, 18.0)]

        result, _ = run_forecaster(script, 16.0)
        forecast = result["forecasts"][0]
        self.assertEqual(forecast["arrivals"], forecast["departures"])
        self.assertEqual(forecast["status"], "not_growing")
        self.assertEqual(zone_target(forecast)["label"], "not growing")

    def test_shrinking_queue_is_not_growing(self):
        def script(t):
            members = ["h", "a1", "a2", "a3"][int(t // 4):] if t < 12 else ["a3"]
            return [queue(members, 14.0)]

        result, _ = run_forecaster(script, 14.0)
        self.assertEqual(result["forecasts"][0]["status"], "not_growing")
        self.assertGreater(result["forecasts"][0]["departures"], 0)

    def test_too_few_events_or_too_short_is_insufficient(self):
        result, _ = run_forecaster(lambda t: [queue(["h"], 25.0)], 15.0)
        self.assertEqual(result["forecasts"][0]["status"], "insufficient")
        self.assertIn("1 queue event", result["forecasts"][0]["reason"])
        result, _ = run_forecaster(lambda t: [queue(["h"] + (["a1"] if t >= 2 else []), 18.0)], 6.0)
        self.assertEqual(result["forecasts"][0]["status"], "insufficient")
        self.assertIn("observed for only", result["forecasts"][0]["reason"])

    def test_forecast_over_120_seconds_and_reached(self):
        far = queue_forecast.forecast_time(40.0, 0.03, 0.02, 6.9)
        self.assertEqual(far["status"], "over_limit")
        self.assertEqual(far["label"], "over 120 s")
        self.assertIsNone(far["seconds"])
        self.assertEqual(queue_forecast.forecast_time(0.0, 0.1, 0.05, 6.9)["status"], "reached")
        self.assertEqual(queue_forecast.forecast_time(5.0, 0.0, 0.05, 6.9)["status"], "not_growing")

    def test_junction_box_is_a_target_for_lanes_that_start_at_the_junction(self):
        geometry = LaneGeometry(LANES)
        targets = queue_forecast.targets_for(geometry.lanes["hospital-out"], 18.0, [ZONE], geometry)
        self.assertEqual({item["target"] for item in targets}, {"access-zone", "junction"})
        targets = queue_forecast.targets_for(geometry.lanes["hospital-in"], 5.0, [ZONE], geometry)
        self.assertEqual(targets, [])


def track_rows(path, t0, t1, step=0.1):
    rows = []
    t = t0
    while t <= t1 + 1e-9:
        x, z = path(t)
        rows.append({"common_t": round(t, 3), "road": [x, z]})
        t += step
    return rows


def braking(z0, speed, decel, direction):
    def path(t):
        travelled = speed * t - 0.5 * decel * t * t if t < speed / decel else speed * speed / (2 * decel)
        return (-1.6 if direction < 0 else 1.6, z0 + direction * travelled)
    return path


class AccessRiskTests(SimpleTestCase):
    def setUp(self):
        self.geometry = LaneGeometry(LANES)

    def causes_for(self, path, t, heading, lane):
        rows = track_rows(path, 0.0, t)
        x, z = path(t)
        speed = math.dist(path(t), path(t - 0.1)) / 0.1
        vehicle = {"vehicle_id": "v", "label": "car", "state": "moving", "position": [x, z], "lane": lane,
                   "estimate": {"status": "ok", "position": [x, z], "heading": heading, "moving": True,
                                "speed_mps": speed, "sigma_velocity_mps": 0.5}}
        return access_risk.zone_causes([ZONE], [vehicle], [], {"v": rows}, self.geometry, t)

    def test_vehicle_braking_into_the_zone_puts_it_at_risk(self):
        causes, stops = self.causes_for(braking(0.0, 6.0, 2.0, -1), 1.0, SOUTH, "hospital-out")
        self.assertIn("access-zone", causes)
        self.assertEqual(causes["access-zone"][0]["cause"], "braking_into_zone")
        self.assertAlmostEqual(stops[0]["deceleration_mps2"], 2.0, places=1)

    def test_vehicle_braking_before_the_zone_is_not_a_cause(self):
        causes, stops = self.causes_for(braking(-34.0, 5.0, 3.0, 1), 1.0, NORTH, "hospital-in")
        self.assertEqual(causes, {})
        self.assertEqual(stops[0]["status"], "ok")

    def test_vehicle_passing_through_is_not_braking(self):
        causes, stops = self.causes_for(lambda t: (-1.6, -4.0 - 5.0 * t), 1.2, SOUTH, "hospital-out")
        self.assertEqual((causes, stops), ({}, []))

    def test_risk_state_needs_start_and_end_hold_and_reports_lead_time(self):
        tracker = access_risk.RiskTracker([ZONE])
        cause = {"access-zone": [{"cause": "spillback_forecast", "reason": "x"}]}
        states = []
        for index in range(60):
            t = index * 0.2
            blocked = {"access-zone": ["v1"]} if t >= 8.0 else {}
            states.append(tracker.step(t, cause if t < 9 else {}, blocked)["access-zone"]["state"])
        self.assertEqual(states[4], "clear")  # 0.8 s of cause
        self.assertEqual(states[6], "at_risk")
        self.assertEqual(states[45], "blocked")
        episode = tracker.finish(12.0)[0]
        self.assertEqual(episode["start_t"], 1.0)
        self.assertAlmostEqual(episode["lead_time_s"], 7.0, places=2)


class EmergencyArrivalTests(SimpleTestCase):
    def setUp(self):
        self.geometry = LaneGeometry(LANES)

    def ambulance(self, x, z, heading, lane, speed=6.0):
        return {"vehicle_id": "amb", "label": "ambulance", "emergency": "emergency", "lane": lane, "length": 6.0,
                "estimate": {"status": "ok", "position": [x, z], "heading": heading, "moving": True, "speed_mps": speed,
                             "sigma_velocity_mps": 0.5}}

    def test_clear_zone_gives_an_estimate_but_no_warning(self):
        estimates, candidates = access_risk.emergency_candidates(
            [self.ambulance(-1.6, -2.0, SOUTH, "hospital-out")], {"access-zone": {"state": "clear"}}, self.geometry,
            [ZONE], [], 1.0)
        self.assertEqual(candidates, [])
        self.assertEqual(estimates[0]["zone_state"], "clear")

    def test_blocked_or_at_risk_zone_gives_a_warning_with_a_time_range(self):
        for state in ("blocked", "at_risk"):
            estimates, candidates = access_risk.emergency_candidates(
                [self.ambulance(-25.0, -1.6, 0.0, "west-in")], {"access-zone": {"state": state}}, self.geometry,
                [ZONE], ["hospital-out"], 1.0)
            self.assertEqual(len(candidates), 1)
            arrival = candidates[0]["arrival"]
            self.assertLess(arrival["range"][0], arrival["seconds"])
            self.assertGreater(arrival["range"][1], arrival["seconds"])
            self.assertIn("declared emergency destination", candidates[0]["assumption"])

    def test_ambiguous_path_at_the_junction_is_unknown(self):
        estimates, candidates = access_risk.emergency_candidates(
            [self.ambulance(-25.0, -1.6, 0.0, "west-in")], {"access-zone": {"state": "blocked"}}, self.geometry,
            [ZONE], [], 1.0)
        self.assertEqual(candidates, [])
        self.assertEqual(estimates[0]["code"], "ambiguous_path")

    def test_arrival_warning_holds_and_ends(self):
        tracker = access_risk.ArrivalTracker()
        candidate = {"vehicle_id": "amb", "zone_id": "access-zone", "zone_name": "Z", "label": "ambulance",
                     "zone_state": "blocked", "arrival": {"seconds": 8.0, "range": [6.0, 11.0]}}
        for index in range(10):
            active = tracker.step(index * 0.2, [candidate])
        self.assertEqual(active[0]["raised_t"], 0.6)
        for index in range(10, 30):
            tracker.step(index * 0.2, [])
        warnings = tracker.finish(6.0)
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["predicted_arrival_t"], 8.6)


class VehicleHoldTests(SimpleTestCase):
    def test_an_emergency_vehicle_without_an_estimate_for_a_moment_still_gets_its_warning(self):
        lanes = LaneGeometry(LANES)
        motion = {"speed_mps": 8.0, "heading": SOUTH, "moving": True, "velocity": [0.0, -8.0],
                  "sigma_position_m": 0.3, "sigma_velocity_mps": 0.5}

        def row(t, observed):
            z = 40.0 - 8.0 * t
            base = {"vehicle_id": "amb", "label": "ambulance", "state": "moving", "emergency": "emergency",
                    "lane": "hospital-out", "length_m": 6.0}
            if not observed:
                return {**base, "lane": None, "position": None, "motion": None}
            return {**base, "position": [-1.6, z], "motion": motion}

        blocker = {"vehicle_id": "b", "label": "car", "state": "blocked_access", "emergency": None, "lane": "hospital-out",
                   "length_m": 4.4, "position": [-1.6, -12.0], "motion": {**motion, "speed_mps": 0.0, "moving": False,
                                                                           "velocity": [0.0, 0.0]}}
        frames = []
        for index in range(0, 41):
            t = round(index * 0.2, 3)
            # the ambulance is observed for 1 frame in 3 over a 1.0 s stretch
            observed = not (2.0 <= t <= 3.0 and index % 3)
            frames.append({"t": t, "queues": [], "vehicles": [row(t, observed), blocker]})
        result = forecast_analysis.analyse(frames, [], lanes, [ZONE], {})
        held = [frame for frame in result["timeline"] if frame["arrivals"] and frame["arrivals"][0].get("status") == "ok"]
        self.assertGreaterEqual(len(held), 30, "the arrival estimate must not drop out during the gaps")
        self.assertEqual(result["stats"]["emergency_warnings"], 1)

    def test_the_hold_is_bounded(self):
        lanes = LaneGeometry(LANES)
        motion = {"speed_mps": 8.0, "heading": SOUTH, "moving": True, "velocity": [0.0, -8.0],
                  "sigma_position_m": 0.3, "sigma_velocity_mps": 0.5}
        base = {"vehicle_id": "amb", "label": "ambulance", "state": "moving", "emergency": "emergency", "length_m": 6.0}
        frames = [{"t": 0.0, "queues": [], "vehicles": [{**base, "lane": "hospital-out", "position": [-1.6, 40.0], "motion": motion}]},
                  {"t": 1.4, "queues": [], "vehicles": [{**base, "lane": None, "position": None, "motion": None}]},
                  {"t": 1.6, "queues": [], "vehicles": [{**base, "lane": None, "position": None, "motion": None}]}]
        result = forecast_analysis.analyse(frames, [], lanes, [ZONE], {})
        status = [[a["status"] for a in frame["arrivals"]] for frame in result["timeline"]]
        self.assertEqual(status[1], ["ok"] * len(status[1]) if status[1] else [])
        self.assertEqual(status[2], [])
