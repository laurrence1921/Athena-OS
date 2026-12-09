"""Junction Zero phase 05: lane geometry in the road frame (pure functions).

A lane is a straight centre line from ``start`` to ``end`` in road metres (X east, Z south-negative, the phase 03
road frame), a width, and a travel direction from start to end. An approach lane has its stop line at ``end``.
``downstream`` names the lanes a vehicle can enter after the stop line.

The geometry is stored as a versioned record (:class:`projects.models.LaneGeometryVersion`), like a camera
calibration. Rules read it; they never change it.
"""

from __future__ import annotations

import math

LANES_VERSION = "junction-lanes-1"
# A vehicle centre may sit this far outside the painted lane edge (mapping error) and still be assigned to it.
EDGE_TOLERANCE = 0.5
# Moving or previously moving vehicles must point within this angle of the travel direction.
HEADING_TOLERANCE_DEGREES = 60.0
# With no usable heading, a vehicle is assigned only when it is this far inside the lane edge.
CLEARLY_INSIDE = 0.5
END_TOLERANCE = 2.0


def _r(value, digits=3):
    if value is None:
        return None
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


class Lane:
    __slots__ = ("id", "start", "end", "width", "length", "ux", "uz", "downstream", "signal_group", "stop_line",
                 "speed_limit")

    def __init__(self, data: dict):
        self.id = data["id"]
        self.start = (float(data["start"][0]), float(data["start"][1]))
        self.end = (float(data["end"][0]), float(data["end"][1]))
        self.width = float(data.get("width", 3.2))
        dx, dz = self.end[0] - self.start[0], self.end[1] - self.start[1]
        self.length = math.hypot(dx, dz)
        self.ux, self.uz = dx / self.length, dz / self.length
        self.downstream = list(data.get("downstream") or [])
        self.signal_group = data.get("signal_group")
        self.stop_line = bool(data.get("stop_line_at_end"))
        self.speed_limit = data.get("speed_limit_mps")

    @property
    def heading(self) -> float:
        return math.atan2(self.uz, self.ux)

    def along(self, point) -> float:
        """Distance from the lane start along the travel direction (may be negative or past the end)."""
        return (point[0] - self.start[0]) * self.ux + (point[1] - self.start[1]) * self.uz

    def lateral(self, point) -> float:
        """Signed distance from the centre line (positive to the left of travel)."""
        return -(point[0] - self.start[0]) * self.uz + (point[1] - self.start[1]) * self.ux

    def point(self, s: float, lateral: float = 0.0):
        return (self.start[0] + self.ux * s - self.uz * lateral, self.start[1] + self.uz * s + self.ux * lateral)

    def contains(self, point, tolerance: float = EDGE_TOLERANCE) -> bool:
        s = self.along(point)
        return -END_TOLERANCE <= s <= self.length + END_TOLERANCE and abs(self.lateral(point)) <= self.width / 2 + tolerance

    def interval_in_rect(self, rect: dict) -> tuple[float, float] | None:
        """The [s0, s1] part of the centre line inside an axis-aligned rectangle {x, z, width, depth}, or None."""
        x0, x1 = rect["x"] - rect["width"] / 2, rect["x"] + rect["width"] / 2
        z0, z1 = rect["z"] - rect["depth"] / 2, rect["z"] + rect["depth"] / 2
        lo, hi = -math.inf, math.inf
        for origin, direction, a, b in ((self.start[0], self.ux, x0, x1), (self.start[1], self.uz, z0, z1)):
            if abs(direction) < 1e-9:
                if not a <= origin <= b:
                    return None
                continue
            t0, t1 = (a - origin) / direction, (b - origin) / direction
            lo, hi = max(lo, min(t0, t1)), min(hi, max(t0, t1))
        lo, hi = max(lo, 0.0), min(hi, self.length)
        return (lo, hi) if hi > lo else None

    def to_dict(self) -> dict:
        return {"id": self.id, "start": list(self.start), "end": list(self.end), "width": self.width,
                "downstream": self.downstream, "signal_group": self.signal_group, "stop_line_at_end": self.stop_line}


class LaneGeometry:
    def __init__(self, data: dict):
        self.version = data.get("version", LANES_VERSION)
        self.lanes = {item["id"]: Lane(item) for item in data["lanes"]}
        box = data.get("junction_box")
        self.junction_box = box

    def in_junction(self, point) -> bool:
        box = self.junction_box
        return bool(box) and box["min_x"] <= point[0] <= box["max_x"] and box["min_z"] <= point[1] <= box["max_z"]

    def assign(self, position, heading) -> dict:
        """The lane of a vehicle centre: ``{"lane": id, "s": .., "lateral": ..}`` or ``{"lane": None, "code", "reason"}``.

        A vehicle between two lanes, crossing the junction, or pointing across the lanes gets no lane."""
        candidates = []
        for lane in self.lanes.values():
            if not lane.contains(position):
                continue
            lateral = lane.lateral(position)
            agreement = None
            if heading is not None:
                diff = abs((heading - lane.heading + math.pi) % (2 * math.pi) - math.pi)
                agreement = math.degrees(diff)
            candidates.append((lane, lateral, agreement))
        if not candidates:
            if self.in_junction(position):
                return {"lane": None, "code": "in_junction", "reason": "inside the junction box"}
            return {"lane": None, "code": "off_lane", "reason": "not on a mapped lane"}
        if heading is not None:
            agreeing = [item for item in candidates if item[2] is not None and item[2] <= HEADING_TOLERANCE_DEGREES]
            if not agreeing:
                return {"lane": None, "code": "between_lanes", "reason": "direction does not match the lane"}
            candidates = agreeing
        candidates.sort(key=lambda item: abs(item[1]))
        lane, lateral, _ = candidates[0]
        if len(candidates) > 1 or heading is None:
            if abs(lateral) > lane.width / 2 - CLEARLY_INSIDE:
                return {"lane": None, "code": "between_lanes", "reason": "between lanes"}
        return {"lane": lane.id, "s": _r(lane.along(position)), "lateral": _r(lateral)}


def from_record(record) -> LaneGeometry:
    """A :class:`LaneGeometry` from a stored version row or a plain dict."""
    data = getattr(record, "geometry", record)
    return LaneGeometry(data)
