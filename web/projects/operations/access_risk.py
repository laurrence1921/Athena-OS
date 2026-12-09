"""Junction Zero phase 06: protected zones at risk before they are blocked, and emergency vehicle arrival
(pure functions).

**At risk** (``junction-access-risk-1``). A protected zone is at risk when one of these causes holds:

* ``braking_into_zone``: a vehicle is decelerating and its stopping point lies in the zone. Deceleration comes from
  a constant-acceleration fit to the last 1.0 s of positions along the direction of travel, with the phase 04
  evidence limits. A stopping point with uncertainty over ``max_stop_sigma_m`` is ``unknown``.
* ``spillback_forecast``: a phase 06 queue forecast reaches the zone within ``spillback_seconds``.
* ``obstruction_queue_growing``: a phase 05 ``obstruction`` queue upstream of the zone is growing toward it.

The state starts after ``start_seconds`` with a cause and ends after ``end_seconds`` without one. A zone that is
blocked (a phase 05 ``blocked_access`` vehicle in it) is ``blocked``, not at risk.

**Emergency arrival** (``junction-emergency-arrival-1``). For each moving emergency vehicle, the time it reaches each
protected zone on its path, from the phase 04 constant-velocity estimate and its uncertainty. When the path leaves
the current lane at a junction, the next lane is known only from the junction configuration's declared emergency
destination; otherwise the path is ``unknown`` (ambiguous). An ``emergency_access_conflict`` warning starts when the
zone is blocked or at risk and the arrival is within ``arrival_seconds``.

Both are estimates for review. They do not predict driver intent or control traffic.
"""

from __future__ import annotations

import math

from . import trajectories
from .lanes import LaneGeometry
from .queue_rules import BLOCKED_ACCESS, OBSTRUCTION, in_rect

RISK_VERSION = "junction-access-risk-1"
ARRIVAL_VERSION = "junction-emergency-arrival-1"
FIT_WINDOW = 1.0
MIN_DECELERATION = 0.5
MIN_SPEED = 1.0
MAX_STOP_SIGMA = 5.0
SPILLBACK_SECONDS = 30.0
START_SECONDS = 1.0
END_SECONDS = 2.0
ARRIVAL_SECONDS = 30.0
ARRIVAL_START = 0.6
ARRIVAL_END = 2.0
ARRIVAL_SIGMAS = 2.0

NOTE = (
    "At risk and arrival times are estimates from the last second of camera positions and recent queue growth. "
    "They warn early for review; they do not mean the access will be blocked."
)


def parameters() -> dict:
    return {
        "risk_version": RISK_VERSION,
        "arrival_version": ARRIVAL_VERSION,
        "fit_window_seconds": FIT_WINDOW,
        "fit_model": "constant acceleration along the direction of travel",
        "min_deceleration_mps2": MIN_DECELERATION,
        "min_speed_mps": MIN_SPEED,
        "max_stop_sigma_m": MAX_STOP_SIGMA,
        "spillback_seconds": SPILLBACK_SECONDS,
        "start_seconds": START_SECONDS,
        "end_seconds": END_SECONDS,
        "arrival_seconds": ARRIVAL_SECONDS,
        "arrival_start_seconds": ARRIVAL_START,
        "arrival_end_seconds": ARRIVAL_END,
        "arrival_range_sigmas": ARRIVAL_SIGMAS,
        "evidence_limits": {key: trajectories.PARAMETERS[key] for key in ("min_observations", "min_span_seconds", "max_age_seconds")},
    }


def _r(value, digits=3):
    if value is None:
        return None
    if isinstance(value, float) and math.isinf(value):
        return None
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


# --- deceleration and stopping point ------------------------------------------------------------------------------


def braking_estimate(rows: list[dict], t: float, heading: float) -> dict:
    """Constant-acceleration fit of positions along ``heading`` over the last second before ``t``.

    Returns ``{"status": "ok", "speed", "acceleration", "sigma_speed", "sigma_acceleration"}`` or ``insufficient``."""
    window = [row for row in rows if t - FIT_WINDOW - 1e-9 <= row["common_t"] <= t + 1e-9]
    if len(window) < trajectories.MIN_OBSERVATIONS:
        return {"status": "insufficient", "reason": "too few observations"}
    if t - window[-1]["common_t"] > trajectories.MAX_AGE_SECONDS:
        return {"status": "insufficient", "reason": "stale"}
    if window[-1]["common_t"] - window[0]["common_t"] < trajectories.MIN_SPAN_SECONDS:
        return {"status": "insufficient", "reason": "short span"}
    ux, uz = math.cos(heading), math.sin(heading)
    xs = [row["common_t"] - t for row in window]
    ys = [row["road"][0] * ux + row["road"][1] * uz for row in window]
    n = len(xs)
    # Least squares for y = a + b x + c x^2 (normal equations).
    s = [sum(x ** k for x in xs) for k in range(5)]
    sy = [sum(y * x ** k for x, y in zip(xs, ys)) for k in range(3)]
    matrix = [[s[0], s[1], s[2]], [s[1], s[2], s[3]], [s[2], s[3], s[4]]]
    solution = _solve(matrix, sy)
    if solution is None:
        return {"status": "insufficient", "reason": "degenerate fit"}
    a, b, c = solution
    residual = sum((y - (a + b * x + c * x * x)) ** 2 for x, y in zip(xs, ys))
    variance = max(residual / max(n - 3, 1), trajectories.MIN_POSITION_SIGMA ** 2 * 0.25)
    inverse = _inverse(matrix)
    sigma_b = math.sqrt(max(variance * inverse[1][1], 0.0)) if inverse else math.inf
    sigma_c = math.sqrt(max(variance * inverse[2][2], 0.0)) if inverse else math.inf
    return {"status": "ok", "speed": b, "acceleration": 2.0 * c, "sigma_speed": sigma_b, "sigma_acceleration": 2.0 * sigma_c,
            "observations": n, "interval": [window[0]["common_t"], window[-1]["common_t"]]}


def _solve(matrix, vector):
    inverse = _inverse(matrix)
    if inverse is None:
        return None
    return [sum(inverse[i][j] * vector[j] for j in range(3)) for i in range(3)]


def _inverse(m):
    det = (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
           - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
           + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    if abs(det) < 1e-12:
        return None
    adj = [
        [m[1][1] * m[2][2] - m[1][2] * m[2][1], m[0][2] * m[2][1] - m[0][1] * m[2][2], m[0][1] * m[1][2] - m[0][2] * m[1][1]],
        [m[1][2] * m[2][0] - m[1][0] * m[2][2], m[0][0] * m[2][2] - m[0][2] * m[2][0], m[0][2] * m[1][0] - m[0][0] * m[1][2]],
        [m[1][0] * m[2][1] - m[1][1] * m[2][0], m[0][1] * m[2][0] - m[0][0] * m[2][1], m[0][0] * m[1][1] - m[0][1] * m[1][0]],
    ]
    return [[value / det for value in row] for row in adj]


def stopping_point(position, heading, fit: dict) -> dict:
    """Where a decelerating vehicle stops, with a one-sigma distance error."""
    speed, deceleration = fit["speed"], -fit["acceleration"]
    if speed < MIN_SPEED or deceleration < MIN_DECELERATION:
        return {"status": "not_braking"}
    distance = speed * speed / (2.0 * deceleration)
    sigma = math.hypot(speed / deceleration * fit["sigma_speed"],
                       speed * speed / (2.0 * deceleration * deceleration) * fit["sigma_acceleration"])
    point = (position[0] + math.cos(heading) * distance, position[1] + math.sin(heading) * distance)
    result = {"status": "ok", "point": [_r(point[0]), _r(point[1])], "distance_m": _r(distance), "sigma_m": _r(sigma),
              "speed_mps": _r(speed), "deceleration_mps2": _r(deceleration)}
    if sigma > MAX_STOP_SIGMA:
        return {**result, "status": "unknown", "reason": f"stopping point uncertain by {sigma:.0f} m"}
    return result


# --- zone states ----------------------------------------------------------------------------------------------------


class RiskTracker:
    """Stateful per-zone at-risk state with start and end hysteresis."""

    def __init__(self, zones: list[dict]):
        self.zones = zones
        self.state = {zone["id"]: {"risk_since": None, "at_risk_from": None, "quiet_since": None, "causes": [],
                                    "blocked": False} for zone in zones}
        self.episodes: list = []
        self.open: dict = {}

    def step(self, t: float, causes_by_zone: dict, blocked_by_zone: dict) -> dict:
        out = {}
        for zone in self.zones:
            zone_id = zone["id"]
            item = self.state[zone_id]
            causes = causes_by_zone.get(zone_id, [])
            blocked = blocked_by_zone.get(zone_id, [])
            if causes:
                item["risk_since"] = item["risk_since"] if item["risk_since"] is not None else t
                item["quiet_since"] = None
                if item["at_risk_from"] is None and t - item["risk_since"] >= START_SECONDS - 1e-9:
                    item["at_risk_from"] = t
                    episode = {"zone_id": zone_id, "zone_name": zone.get("name") or zone_id, "start_t": _r(t, 3),
                               "first_cause_t": _r(item["risk_since"], 3), "causes": causes, "blocked_t": None}
                    self.open[zone_id] = episode
                    self.episodes.append(episode)
            else:
                item["risk_since"] = None
                if item["at_risk_from"] is not None:
                    item["quiet_since"] = item["quiet_since"] if item["quiet_since"] is not None else t
                    if t - item["quiet_since"] >= END_SECONDS - 1e-9:
                        item["at_risk_from"] = None
                        episode = self.open.pop(zone_id, None)
                        if episode is not None:
                            episode["end_t"] = _r(t, 3)
            episode = self.open.get(zone_id)
            if blocked and episode is not None and episode["blocked_t"] is None:
                episode["blocked_t"] = _r(t, 3)
                episode["blocked_by"] = blocked
                episode["lead_time_s"] = _r(t - episode["start_t"], 2)
            if episode is not None:
                for cause in causes:
                    if cause["cause"] not in {c["cause"] for c in episode["causes"]}:
                        episode["causes"].append(cause)
            state = "blocked" if blocked else "at_risk" if item["at_risk_from"] is not None else "clear"
            out[zone_id] = {"zone_id": zone_id, "state": state, "causes": causes, "blocked_by": blocked,
                            "at_risk_since": _r(item["at_risk_from"], 3)}
            item["blocked"] = bool(blocked)
        return out

    def finish(self, t: float) -> list[dict]:
        for episode in self.open.values():
            episode.setdefault("end_t", _r(t, 3))
            episode["ended_by"] = "recording end"
        self.open = {}
        for number, episode in enumerate(self.episodes, start=1):
            episode["risk_id"] = f"r{number}"
        return self.episodes


def zone_causes(zones, vehicles, forecasts, entities_rows: dict, geometry: LaneGeometry, t: float) -> tuple[dict, list]:
    """Causes per zone at ``t``. ``vehicles``: phase 05 rows with their phase 04 estimates attached as
    ``estimate``; ``forecasts``: the phase 06 queue forecasts at ``t``; ``entities_rows``: vehicle id -> rows."""
    causes: dict = {}
    stops = []
    for vehicle in vehicles:
        estimate = vehicle.get("estimate") or {}
        if estimate.get("status") != "ok" or not estimate.get("moving"):
            continue
        rows = entities_rows.get(vehicle["vehicle_id"]) or []
        fit = braking_estimate(rows, t, estimate["heading"])
        if fit["status"] != "ok":
            continue
        stop = stopping_point(estimate["position"], estimate["heading"], fit)
        if stop["status"] == "not_braking":
            continue
        stop["vehicle_id"] = vehicle["vehicle_id"]
        stop["label"] = vehicle["label"]
        stops.append(stop)
        if stop["status"] != "ok":
            continue
        for zone in zones:
            if in_rect(stop["point"], zone) and not in_rect(estimate["position"], zone):
                causes.setdefault(zone["id"], []).append({
                    "cause": "braking_into_zone",
                    "vehicle_id": vehicle["vehicle_id"],
                    "reason": (f"{vehicle['label']} is braking at {stop['deceleration_mps2']:.1f} m/s² and would stop "
                               f"in the zone ({stop['distance_m']:.0f} ± {stop['sigma_m']:.1f} m ahead)"),
                    "stopping_point": stop["point"],
                    "sigma_m": stop["sigma_m"],
                })
    for forecast in forecasts:
        if forecast["status"] not in ("growing",):
            continue
        for target in forecast["targets"]:
            if target["kind"] != "protected_zone":
                continue
            seconds = target.get("seconds")
            obstruction = forecast["head_state"] == OBSTRUCTION
            if target["status"] == "forecast" and seconds is not None and seconds < SPILLBACK_SECONDS:
                causes.setdefault(target["target"], []).append({
                    "cause": "spillback_forecast", "queue_id": forecast["queue_id"],
                    "reason": f"the queue on {forecast['lane']} reaches the zone in about {target['label']}",
                    "seconds": seconds, "range": target["range"],
                })
            elif obstruction and target["status"] in ("forecast", "over_limit"):
                causes.setdefault(target["target"], []).append({
                    "cause": "obstruction_queue_growing", "queue_id": forecast["queue_id"],
                    "reason": f"the queue behind an obstruction on {forecast['lane']} is growing toward the zone ({target['label']})",
                    "seconds": seconds, "range": target["range"],
                })
    return causes, stops


def blocked_zones(zones, vehicles) -> dict:
    out: dict = {}
    for vehicle in vehicles:
        if vehicle["state"] != BLOCKED_ACCESS or not vehicle.get("position"):
            continue
        for zone in zones:
            if in_rect(vehicle["position"], zone):
                out.setdefault(zone["id"], []).append(vehicle["vehicle_id"])
    return out


# --- emergency arrival --------------------------------------------------------------------------------------------


def emergency_path(lane_id: str, front_s: float, geometry: LaneGeometry, zones: list[dict], destination_lanes) -> dict:
    """Distances along the vehicle's path to each protected zone it would reach."""
    lane = geometry.lanes[lane_id]
    reached = []
    for zone in zones:
        interval = lane.interval_in_rect(zone)
        if interval is not None and interval[1] > front_s:
            reached.append({"zone_id": zone["id"], "zone_name": zone.get("name") or zone["id"],
                            "distance_m": max(0.0, interval[0] - front_s), "via": [lane_id]})
    if reached:
        return {"status": "ok", "zones": reached, "assumption": None}
    if not lane.downstream:
        return {"status": "ok", "zones": [], "assumption": None}
    reaching = []
    for downstream_id in lane.downstream:
        downstream = geometry.lanes.get(downstream_id)
        if downstream is None:
            continue
        for zone in zones:
            interval = downstream.interval_in_rect(zone)
            if interval is not None:
                crossing = math.dist(lane.end, downstream.start)
                reaching.append({"zone_id": zone["id"], "zone_name": zone.get("name") or zone["id"],
                                 "distance_m": (lane.length - front_s) + crossing + interval[0],
                                 "via": [lane_id, downstream_id]})
    if not reaching:
        return {"status": "ok", "zones": [], "assumption": None}
    declared = [item for item in reaching if item["via"][-1] in (destination_lanes or ())]
    if declared:
        return {"status": "ok", "zones": declared,
                "assumption": f"assumed to turn into {declared[0]['via'][-1]}: the junction's declared emergency destination"}
    return {"status": "unknown", "code": "ambiguous_path",
            "reason": "the path at the junction is ambiguous; the vehicle may not turn toward the zone", "zones": []}


def arrival(estimate: dict, distance: float) -> dict:
    speed = estimate["speed_mps"]
    sigma = estimate["sigma_velocity_mps"]
    central = distance / speed
    fast = distance / (speed + ARRIVAL_SIGMAS * sigma)
    slow_speed = speed - ARRIVAL_SIGMAS * sigma
    slow = distance / slow_speed if slow_speed > 0.2 else None
    return {"seconds": _r(central, 1), "range": [_r(fast, 1), _r(slow, 1) if slow is not None else None]}


class ArrivalTracker:
    """Emergency access conflict warnings with start and end hysteresis, one per (vehicle, zone)."""

    def __init__(self):
        self.items: dict = {}
        self.closed: list = []

    def step(self, t: float, candidates: list[dict]):
        seen = set()
        for candidate in candidates:
            key = (candidate["vehicle_id"], candidate["zone_id"])
            seen.add(key)
            item = self.items.setdefault(key, {"since": None, "raised": None, "quiet": None, "first": None, "last": None})
            item["quiet"] = None
            item["since"] = item["since"] if item["since"] is not None else t
            if item["raised"] is None and t - item["since"] >= ARRIVAL_START - 1e-9:
                item["raised"] = t
                item["first"] = candidate
            if item["raised"] is not None:
                item["last"] = candidate
        for key, item in list(self.items.items()):
            if key in seen:
                continue
            item["since"] = None
            if item["raised"] is None:
                del self.items[key]
                continue
            item["quiet"] = item["quiet"] if item["quiet"] is not None else t
            if t - item["quiet"] >= ARRIVAL_END - 1e-9:
                self._close(key, item, t)
        return [self._view(key, item) for key, item in self.items.items() if item["raised"] is not None]

    def _view(self, key, item) -> dict:
        first = item["first"]
        return {
            "vehicle_id": key[0],
            "zone_id": key[1],
            "zone_name": first["zone_name"],
            "label": first["label"],
            "raised_t": _r(item["raised"], 3),
            "zone_state_at_raise": first["zone_state"],
            "arrival_at_raise": first["arrival"],
            "predicted_arrival_t": _r(item["raised"] + first["arrival"]["seconds"], 2),
            "assumption": first.get("assumption"),
            "evidence": first,
            "last": item["last"],
        }

    def _close(self, key, item, t):
        view = self._view(key, item)
        view["end_t"] = _r(t, 3)
        self.closed.append(view)
        del self.items[key]

    def finish(self, t: float) -> list[dict]:
        for key, item in list(self.items.items()):
            if item["raised"] is not None:
                self._close(key, item, t)
        warnings = sorted(self.closed, key=lambda item: (item["raised_t"], item["vehicle_id"]))
        for number, warning in enumerate(warnings, start=1):
            warning["warning_id"] = f"e{number}"
        return warnings


def emergency_candidates(vehicles, zone_states, geometry, zones, destination_lanes, t) -> tuple[list, list]:
    """Arrival estimates of moving emergency vehicles, and the warning candidates among them."""
    estimates, candidates = [], []
    for vehicle in vehicles:
        estimate = vehicle.get("estimate") or {}
        if vehicle.get("emergency") != "emergency" or estimate.get("status") != "ok" or not estimate.get("moving"):
            continue
        if estimate["speed_mps"] < MIN_SPEED or vehicle.get("lane") is None:
            estimates.append({"vehicle_id": vehicle["vehicle_id"], "status": "unknown",
                              "reason": "not on a mapped lane" if vehicle.get("lane") is None else "moving too slowly"})
            continue
        lane = geometry.lanes[vehicle["lane"]]
        front = lane.along(estimate["position"]) + vehicle.get("length", 6.0) / 2.0
        path = emergency_path(vehicle["lane"], front, geometry, zones, destination_lanes)
        if path["status"] != "ok":
            estimates.append({"vehicle_id": vehicle["vehicle_id"], "status": "unknown", "code": path["code"],
                              "reason": path["reason"]})
            continue
        for item in path["zones"]:
            timing = arrival(estimate, item["distance_m"])
            state = zone_states.get(item["zone_id"], {}).get("state", "clear")
            record = {"vehicle_id": vehicle["vehicle_id"], "label": vehicle["label"], "status": "ok",
                      "zone_id": item["zone_id"], "zone_name": item["zone_name"], "distance_m": _r(item["distance_m"], 1),
                      "speed_mps": estimate["speed_mps"], "arrival": timing, "zone_state": state, "via": item["via"],
                      "assumption": path["assumption"], "position": estimate["position"]}
            estimates.append(record)
            if state in ("blocked", "at_risk") and timing["seconds"] is not None and timing["seconds"] <= ARRIVAL_SECONDS:
                candidates.append(record)
    return estimates, candidates
