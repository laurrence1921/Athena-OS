"""Versioned example data for the Junction Zero display.

This snapshot is prepared data. It contains no detections, camera calibration,
live feeds, or persisted incidents. Road dimensions use illustrative metres.
"""

from __future__ import annotations

from copy import deepcopy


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
