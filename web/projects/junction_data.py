"""Versioned example data for the Junction Zero display.

This snapshot is prepared data. It contains no detections, camera calibration,
live feeds, or persisted incidents. Road dimensions use illustrative metres.
"""

from __future__ import annotations

import json
import math
from copy import deepcopy
from pathlib import Path


_SUMO_SCENARIOS = {
    "normal-traffic": "Normal traffic",
    "blocked-access": "Blocked access",
    "permitted-stop": "Permitted stop",
    "approaching-conflict": "Approaching conflict",
    "car-breakdown": "Car breakdown with traffic",
    "signal-queue": "Queue at a red signal",
    "growing-queue": "Growing queue behind a breakdown",
    "ambulance-blocked": "Ambulance at blocked access",
    "junction-zero-full": "Full demonstration: driver moves",
    "junction-zero-full-failed": "Full demonstration: driver does not move",
}
_SUMO_REPLAYS = Path(__file__).resolve().parent / "static" / "projects" / "sumo-replays"


_EXAMPLE_SCENE = {
    "schema_version": 1,
    "origin": "illustrative",
    "title": "Hospital access junction",
    "timestamp_label": "Example snapshot",
    "coordinate_system": {
        "type": "example-road-plane",
        "unit": "m",
        "axes": "X: east–west · Z: north–south · Y: height",
        "description": "Example dimensions. Not calibrated to a camera.",
    },
    "layout": {
        "id": "hospital-access-example",
        "name": "Hospital access junction",
        "bounds": {"min_x": -40, "max_x": 40, "min_z": -30, "max_z": 30},
        "roads": [
            {"id": "main-road", "x": 0, "z": 0, "width": 76, "depth": 14},
            {"id": "access-road", "x": 0, "z": -17, "width": 12, "depth": 28},
        ],
        "buildings": [
            {
                "id": "hospital", "name": "Hospital entrance", "x": -19, "z": -23,
                "width": 19, "depth": 10, "height": 7,
            },
        ],
        "zones": [
            {
                "id": "access-zone", "name": "Keep access clear", "x": 0, "z": -12,
                "width": 10, "depth": 13, "state": "protected",
                "description": "Illustrative protected access zone.",
            },
        ],
        "cameras": [
            {
                "id": "camera-west", "name": "West camera", "x": -33, "z": -10,
                "height": 7, "description": "Example camera position. No feed connected.",
            },
            {
                "id": "camera-east", "name": "East camera", "x": 29, "z": 12,
                "height": 7, "description": "Example camera position. No feed connected.",
            },
        ],
    },
    "vehicles": [
        {
            "id": "van-01", "name": "Delivery van", "kind": "van", "x": 0, "z": -12,
            "heading": 0, "length": 5, "width": 2.3, "height": 2.6,
            "description": "Example van in the protected zone.",
        },
        {
            "id": "car-01", "name": "Approaching car", "kind": "car", "x": -17, "z": 3.5,
            "heading": -1.57079632679, "length": 4.4, "width": 2, "height": 1.5,
            "description": "Illustrative position, not a prediction.",
        },
        {
            "id": "car-02", "name": "Eastbound car", "kind": "car", "x": 19, "z": -3.5,
            "heading": -1.57079632679, "length": 4.4, "width": 2, "height": 1.5,
            "description": "Illustrative position.",
        },
    ],
    "incidents": [
        {
            "id": "example-access", "name": "Blocked access example",
            "vehicle_id": "van-01", "zone_id": "access-zone", "status": "Example only",
            "description": "Illustrates a review marker. No incident was detected.",
        },
    ],
    "projected_paths": [],
}


def example_scene() -> dict:
    """Return an independent example snapshot for one request."""
    return deepcopy(_EXAMPLE_SCENE)


def simulation_scene() -> dict:
    """Describe a local scripted demonstration, with no camera observations."""
    scene = example_scene()
    scene["origin"] = "simulation"
    scene["title"] = "Hospital access simulation"
    scene["timestamp_label"] = "Simulated time"
    scene["view"] = {"zoom": 1.6, "target": {"x": 0, "z": -12}}
    scene["coordinate_system"]["description"] = "Assumed dimensions for a scripted simulation. No camera calibration."
    scene["simulation"] = {
        "source": "scripted",
        "duration_seconds": 48,
        "stop_seconds": 5,
        "clear_seconds": 3,
        "prediction_seconds": 5,
        "description": "A van stops in protected access. A car approaches, waits, and proceeds after the van reverses away.",
        "chapters": [
            {"time": 0, "label": "Arrival"},
            {"time": 12, "label": "Blocked access"},
            {"time": 19, "label": "Conflict warning"},
            {"time": 34, "label": "Clearance"},
        ],
    }
    for vehicle in scene["vehicles"]:
        vehicle["description"] = "Scripted vehicle movement. Not a camera detection."
    scene["incidents"][0].update(
        name="Simulated blocked access", status="Not raised", active=False,
        description="A local rule will flag a simulated van that stops in the protected zone.",
    )
    return scene


def simulation_scenarios() -> list[dict[str, str]]:
    """List the prepared SUMO replays available to the scenario selector."""
    return [{"id": key, "name": name} for key, name in _SUMO_SCENARIOS.items()]


def sumo_scene(scenario_id: str) -> dict:
    """Read a whitelisted replay without accepting an arbitrary file path."""
    if scenario_id not in _SUMO_SCENARIOS:
        raise ValueError("Unknown SUMO scenario.")
    scene = json.loads((_SUMO_REPLAYS / f"{scenario_id}.json").read_text(encoding="utf-8"))
    if not isinstance(scene, dict) or scene.get("origin") != "simulation":
        raise ValueError("Invalid SUMO scene.")
    simulation = scene.get("simulation")
    if not isinstance(simulation, dict):
        raise ValueError("Missing simulation metadata.")
    duration = simulation.get("duration_seconds")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0:
        raise ValueError("Invalid simulation duration.")
    chapters = simulation.get("chapters")
    if not isinstance(chapters, list):
        raise ValueError("Missing simulation chapters.")
    for chapter in chapters:
        if not isinstance(chapter, dict):
            raise ValueError("Invalid simulation chapter.")
        time = chapter.get("time")
        if isinstance(time, bool) or not isinstance(time, (int, float)) or not math.isfinite(time) or not 0 <= time <= duration:
            raise ValueError("Invalid simulation chapter time.")
        if not isinstance(chapter.get("label"), str) or not chapter["label"].strip():
            raise ValueError("Invalid simulation chapter label.")
    return scene
