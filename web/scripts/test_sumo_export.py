"""Checks for the SUMO-to-scene coordinate boundary (no SUMO install needed)."""

from __future__ import annotations

import importlib.util
import math
import tempfile
import unittest
from pathlib import Path


_SPEC = importlib.util.spec_from_file_location("sumo_export", Path(__file__).with_name("generate_sumo_scenarios.py"))
export = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(export)


class VehicleCentreTests(unittest.TestCase):
    def test_cardinal_headings_move_the_front_bumper_back_to_the_vehicle_centre(self):
        cases = (
            (0, (0, 2)),
            (90, (-2, 0)),
            (180, (0, -2)),
            (270, (2, 0)),
        )
        for angle, (expected_x, expected_z) in cases:
            with self.subTest(angle=angle):
                x, z, heading = export.vehicle_centre(0, 0, angle, 4, (0, 0))
                self.assertAlmostEqual(x, expected_x)
                self.assertAlmostEqual(z, expected_z)
                self.assertAlmostEqual(heading, -math.radians(angle))

    def test_junction_origin_is_removed_before_the_scene_axis_conversion(self):
        x, z, heading = export.vehicle_centre(110, 220, 90, 4, (100, 200))
        self.assertAlmostEqual(x, 8)
        self.assertAlmostEqual(z, -20)
        self.assertAlmostEqual(heading, -math.pi / 2)


class TrackExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.routes = self.directory / "routes.xml"
        self.routes.write_text(
            '<routes><vType id="van" length="4" width="2" height="2"/>'
            '<vehicle id="van-01" type="van"/></routes>'
        )
        self.fcd = self.directory / "fcd.xml"

    def test_fcd_positions_and_velocities_have_consistent_scene_axes(self):
        self.fcd.write_text(
            '<fcd-export>'
            '<timestep time="0"><vehicle id="van-01" x="110" y="220" angle="0" speed="5"/></timestep>'
            '<timestep time="0.2"><vehicle id="van-01" x="111" y="220" angle="90" speed="5"/></timestep>'
            '</fcd-export>'
        )
        tracks, definitions = export.read_tracks(self.fcd, self.routes, (100, 200))
        self.assertEqual(definitions["van-01"]["length"], "4")
        first, second = tracks["van-01"]
        self.assertEqual((first["x"], first["z"], first["vx"], first["vz"]), (10, -18, 0, -5))
        self.assertEqual((second["x"], second["z"], second["vx"], second["vz"]), (9, -20, 5, 0))
        self.assertEqual((first["time"], second["time"]), (0, 0.2))

    def test_unknown_fcd_vehicle_is_not_silently_added_to_the_replay(self):
        self.fcd.write_text(
            '<fcd-export><timestep time="0">'
            '<vehicle id="unexpected" x="0" y="0" angle="0" speed="0"/>'
            '</timestep></fcd-export>'
        )
        with self.assertRaisesRegex(ValueError, "Unknown vehicle"):
            export.read_tracks(self.fcd, self.routes, (0, 0))

    def test_a_configured_vehicle_missing_from_the_trace_is_refused(self):
        self.fcd.write_text('<fcd-export><timestep time="0"/></fcd-export>')
        with self.assertRaisesRegex(ValueError, "Every configured vehicle"):
            export.read_tracks(self.fcd, self.routes, (0, 0))


if __name__ == "__main__":
    unittest.main()
