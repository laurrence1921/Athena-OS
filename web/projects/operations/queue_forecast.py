"""Junction Zero phase 06: queue growth forecasts and spillback warnings (pure functions).

Inputs are the phase 05 queue frames (:mod:`projects.operations.queue_rules`): each frame lists every stopped
group of vehicles per lane with its members, head state and rear position. A forecast never changes a measured
state.

For each queue (followed across frames by lane and shared members, so it survives a change of head):

1. Count **arrivals** (vehicles that join) and **departures** (vehicles that leave from the head).
2. Estimate both rates over the last ``rate_window_seconds``. The forecast needs ``min_observation_seconds`` of
   continuous observation and ``min_events`` events, otherwise it is ``insufficient``. The forming of the queue
   (its first vehicle stopping) counts as an event but not as an arrival.
3. Net growth = arrival rate - departure rate (vehicles per second), converted to metres per second with the
   mean queued vehicle length plus the mean gap.
4. The time until the queue rear reaches each protected zone and the junction box upstream of it, with a range
   from the Poisson count error of the two rates.
5. Zero or negative growth is ``not growing``; a time over ``max_forecast_seconds`` is ``over 120 s``.

A spillback warning starts when the time to a protected zone is under ``warn_seconds`` for ``warn_hold_seconds``
and ends when it is over ``clear_seconds`` or the queue shortens, for ``clear_hold_seconds``.

A forecast is an estimate for review. Arrivals are not predicted from upstream traffic; the rate assumes the
recent past continues.
"""

from __future__ import annotations

import math

from .lanes import LaneGeometry

RULE_VERSION = "junction-queue-forecast-2"
RATE_WINDOW = 30.0
MIN_OBSERVATION = 10.0
MIN_EVENTS = 2
DEFAULT_GAP = 2.5
MAX_FORECAST = 120.0
WARN_SECONDS = 30.0
WARN_HOLD = 2.0
CLEAR_SECONDS = 45.0
CLEAR_HOLD = 3.0
# forecast-2: a member that briefly has no motion estimate (or a queue that is missing for a frame) is held for
# HOLD_SECONDS before it counts as lost, so a gap in the detections does not reset a building queue.
HOLD_SECONDS = 1.5
LINEAGE_GAP = HOLD_SECONDS

NOTE = (
    "A queue forecast assumes the arrivals and departures of the last 30 s continue. It is an estimate for review, "
    "not a measurement, and it never changes a measured state."
)


def parameters() -> dict:
    return {
        "rule_version": RULE_VERSION,
        "rate_window_seconds": RATE_WINDOW,
        "min_observation_seconds": MIN_OBSERVATION,
        "min_events": MIN_EVENTS,
        "default_gap_m": DEFAULT_GAP,
        "max_forecast_seconds": MAX_FORECAST,
        "hold_seconds": HOLD_SECONDS,
        "warn_seconds": WARN_SECONDS,
        "warn_hold_seconds": WARN_HOLD,
        "clear_seconds": CLEAR_SECONDS,
        "clear_hold_seconds": CLEAR_HOLD,
        "uncertainty": "Poisson count error of the arrival and departure counts (one standard deviation)",
    }


def _r(value, digits=3):
    if value is None:
        return None
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


def targets_for(lane, rear_s: float, zones: list[dict], geometry: LaneGeometry) -> list[dict]:
    """Places upstream of the queue rear that the queue would reach by growing: protected zones on the lane, and
    the junction box when the lane starts at the junction. ``distance_m`` is 0 when the rear is already there."""
    out = []
    for zone in zones:
        interval = lane.interval_in_rect(zone)
        if interval is None:
            continue
        s0, s1 = interval
        if s0 >= rear_s:
            continue  # the zone is ahead of the queue rear, not upstream of it
        out.append({"target": zone["id"], "name": zone.get("name") or zone["id"], "kind": "protected_zone",
                    "distance_m": _r(max(0.0, rear_s - s1))})
    if geometry.in_junction(lane.start):
        out.append({"target": "junction", "name": "Junction box", "kind": "junction", "distance_m": _r(max(0.0, rear_s))})
    return out


def forecast_time(distance: float, growth: float, sigma: float, spacing: float) -> dict:
    """Central time and one-sigma range for the rear to move ``distance`` metres at ``growth`` vehicles/s."""
    if distance <= 0:
        return {"status": "reached", "seconds": 0.0, "range": [0.0, 0.0], "label": "reached"}
    if growth <= 0:
        return {"status": "not_growing", "seconds": None, "range": None, "label": "not growing"}
    central = distance / (growth * spacing)
    fast = distance / ((growth + sigma) * spacing)
    slow = distance / ((growth - sigma) * spacing) if growth - sigma > 1e-9 else math.inf
    if central > MAX_FORECAST:
        return {"status": "over_limit", "seconds": None, "range": [_r(min(fast, MAX_FORECAST), 1), None],
                "label": f"over {MAX_FORECAST:.0f} s"}
    upper = None if slow > MAX_FORECAST else _r(slow, 1)
    label = f"{central:.0f} s ({fast:.0f}–{'over ' + str(int(MAX_FORECAST)) if upper is None else f'{slow:.0f}'} s)"
    return {"status": "forecast", "seconds": _r(central, 1), "range": [_r(fast, 1), upper], "label": label}


class Lineage:
    __slots__ = ("id", "lane", "first_t", "last_t", "members", "events", "head", "lengths", "gaps", "last_queue",
                 "shortened_t", "absent")

    def __init__(self, lineage_id, queue, t):
        self.id = lineage_id
        self.lane = queue["lane"]
        self.first_t = t
        self.last_t = t
        self.members = list(queue["members"])
        self.head = queue["head"]
        # Members already there when the queue is first seen were not seen arriving: one "formed" event only.
        self.events = [{"t": t, "kind": "formed", "vehicle_id": queue["head"], "members": len(queue["members"])}]
        self.lengths = []
        self.gaps = []
        self.last_queue = queue
        self.shortened_t = None
        self.absent = {}  # member -> (time it was first missing, 'departure' or 'lost')


def _spacing(queue, lineage) -> float:
    """Mean queued vehicle length plus the gap: with n vehicles and n - 1 gaps of ``DEFAULT_GAP``,
    (length + gap) / n. A single vehicle gives its own length plus the gap."""
    count = max(1, queue["length_vehicles"])
    length = queue["length_m"] or 4.4 * count + DEFAULT_GAP * (count - 1)
    return (length + DEFAULT_GAP) / count


class Forecaster:
    """Stateful: call :meth:`step` with each phase 05 frame in time order."""

    def __init__(self, geometry: LaneGeometry, zones: list[dict]):
        self.geometry = geometry
        self.zones = zones
        self.lineages: dict = {}
        self.counter = 0
        self.warnings: dict = {}  # (lineage, target) -> state
        self.closed: list = []

    def _match(self, queues, t):
        claimed = set()
        assignment = {}
        for queue in sorted(queues, key=lambda item: -item["length_vehicles"]):
            best, overlap = None, 0
            for lineage in self.lineages.values():
                if lineage.id in claimed or lineage.lane != queue["lane"] or t - lineage.last_t > LINEAGE_GAP + 1e-9:
                    continue
                shared = len(set(lineage.members) & set(queue["members"]))
                if shared > overlap:
                    best, overlap = lineage, shared
            if best is None:
                self.counter += 1
                best = Lineage(f"q{self.counter}", queue, t)
                self.lineages[best.id] = best
            else:
                previous = best.members
                current = set(queue["members"])
                for member in [m for m in best.absent if m in current]:
                    del best.absent[member]  # back within the hold: neither lost nor a new arrival
                joined = [m for m in queue["members"] if m not in previous and m not in best.absent]
                left_set = {m for m in previous if m not in current}
                for index, member in enumerate(previous):
                    if member not in left_set or member in best.absent:
                        continue
                    # Leaving from the front is a departure; a member lost behind a vehicle still there is a lost track.
                    kind = "departure" if all(ahead in left_set for ahead in previous[:index]) else "lost"
                    best.absent[member] = (t, kind)
                for member, (since, kind) in list(best.absent.items()):
                    if t - since >= HOLD_SECONDS - 1e-9:
                        best.events.append({"t": since, "kind": kind, "vehicle_id": member})
                        del best.absent[member]
                        best.shortened_t = t
                for member in joined:
                    best.events.append({"t": t, "kind": "arrival", "vehicle_id": member})
                best.members = list(queue["members"])
                best.head = queue["head"]
            best.last_t = t
            best.last_queue = queue
            claimed.add(best.id)
            assignment[queue["queue_id"]] = best
        for lineage_id in [key for key, item in self.lineages.items() if t - item.last_t > LINEAGE_GAP + 1e-9]:
            del self.lineages[lineage_id]
        return assignment

    def forecast(self, lineage: Lineage, queue: dict, t: float) -> dict:
        lane = self.geometry.lanes[queue["lane"]]
        observed = t - lineage.first_t
        window_start = max(lineage.first_t, t - RATE_WINDOW)
        window = max(t - window_start, 1e-9)
        recent = [event for event in lineage.events if event["t"] >= window_start - 1e-9]
        arrivals = sum(1 for event in recent if event["kind"] == "arrival")
        departures = sum(1 for event in recent if event["kind"] == "departure")
        events = sum(1 for event in lineage.events if event["kind"] in ("formed", "arrival", "departure"))
        base = {
            "queue_id": lineage.id,
            "lane": queue["lane"],
            "head": queue["head"],
            "head_state": queue.get("head_state_shown", queue["head_state"]),
            "length_vehicles": queue["length_vehicles"],
            "length_m": queue["length_m"],
            "rear": queue["rear"],
            "rear_s": queue["rear_s"],
            "observed_s": _r(observed, 1),
            "input_interval": [_r(window_start, 2), _r(t, 2)],
            "arrivals": arrivals,
            "departures": departures,
            "events": events,
        }
        if observed < MIN_OBSERVATION - 1e-9 or events < MIN_EVENTS:
            why = (f"observed for only {observed:.0f} s" if observed < MIN_OBSERVATION - 1e-9
                   else f"only {events} queue event{'s' if events != 1 else ''}")
            return {**base, "status": "insufficient", "reason": f"{why}; needs {MIN_OBSERVATION:.0f} s and {MIN_EVENTS} events",
                    "targets": []}
        arrival_rate, departure_rate = arrivals / window, departures / window
        sigma = math.sqrt(arrivals + departures) / window
        growth = arrival_rate - departure_rate
        spacing = _spacing(queue, lineage)
        targets = []
        for target in targets_for(lane, queue["rear_s"], self.zones, self.geometry):
            targets.append({**target, **forecast_time(target["distance_m"], growth, sigma, spacing)})
        status = "growing" if growth > 0 else "not_growing"
        reason = (f"{arrivals} joined and {departures} left in the last {window:.0f} s"
                  + (f"; the rear moves back about {growth * spacing:.2f} m/s" if growth > 0 else ""))
        return {
            **base,
            "status": status,
            "reason": reason,
            "arrival_rate_vps": _r(arrival_rate, 4),
            "departure_rate_vps": _r(departure_rate, 4),
            "growth_vps": _r(growth, 4),
            "growth_sigma_vps": _r(sigma, 4),
            "spacing_m": _r(spacing, 2),
            "growth_mps": _r(growth * spacing, 3),
            "targets": targets,
        }

    def step(self, frame: dict) -> dict:
        t = frame["t"]
        queues = frame["queues"]
        assignment = self._match(queues, t)
        forecasts = []
        for queue in queues:
            lineage = assignment[queue["queue_id"]]
            forecasts.append(self.forecast(lineage, queue, t))
        self._warnings(forecasts, t)
        active = [self._warning_view(item) for item in self.warnings.values() if item["raised_t"] is not None]
        return {"t": t, "forecasts": forecasts, "spillback_warnings": active}

    def _warnings(self, forecasts, t):
        seen = set()
        for forecast in forecasts:
            for target in forecast["targets"]:
                if target["kind"] != "protected_zone":
                    continue
                key = (forecast["queue_id"], target["target"])
                seen.add(key)
                item = self.warnings.setdefault(key, {"queue_id": forecast["queue_id"], "zone_id": target["target"],
                                                     "zone_name": target["name"], "lane": forecast["lane"],
                                                     "below_since": None, "raised_t": None, "clear_since": None,
                                                     "first": None, "last": None, "min_seconds": None,
                                                     "unseen_since": None})
                seconds = target.get("seconds")
                below = target["status"] == "reached" or (seconds is not None and seconds < WARN_SECONDS)
                above = (target["status"] in ("not_growing", "over_limit")
                         or (seconds is not None and seconds > CLEAR_SECONDS))
                lineage = self.lineages.get(forecast["queue_id"])
                shortened = lineage is not None and lineage.shortened_t is not None and t - lineage.shortened_t < CLEAR_HOLD
                if item["raised_t"] is None:
                    if below:
                        item["below_since"] = item["below_since"] if item["below_since"] is not None else t
                        if t - item["below_since"] >= WARN_HOLD - 1e-9:
                            item["raised_t"] = t
                            item["first"] = {"t": t, "forecast": forecast, "target": target}
                    else:
                        item["below_since"] = None
                if item["raised_t"] is not None:
                    item["last"] = {"t": t, "forecast": forecast, "target": target}
                    if seconds is not None or target["status"] == "reached":
                        value = 0.0 if target["status"] == "reached" else seconds
                        item["min_seconds"] = value if item["min_seconds"] is None else min(item["min_seconds"], value)
                    if target["status"] == "reached" and item.get("reached_t") is None:
                        item["reached_t"] = t
                    if above or shortened:
                        item["clear_since"] = item["clear_since"] if item["clear_since"] is not None else t
                        if t - item["clear_since"] >= CLEAR_HOLD - 1e-9:
                            self._close(item, t, "the forecast is over 45 s or the queue shortened")
                    else:
                        item["clear_since"] = None
        for key, item in list(self.warnings.items()):
            if key in seen:
                item["unseen_since"] = None
                continue
            item["unseen_since"] = item["unseen_since"] if item["unseen_since"] is not None else t
            if t - item["unseen_since"] < HOLD_SECONDS - 1e-9:
                continue
            if item["raised_t"] is not None:
                self._close(item, t, "the queue is no longer observed")
            else:
                del self.warnings[key]

    def _close(self, item, t, reason):
        warning = self._warning_view(item)
        warning["end_t"] = _r(t, 3)
        warning["end_reason"] = reason
        self.closed.append(warning)
        del self.warnings[(item["queue_id"], item["zone_id"])]

    def _warning_view(self, item) -> dict:
        first = item["first"]
        target = first["target"]
        return {
            "queue_id": item["queue_id"],
            "lane": item["lane"],
            "zone_id": item["zone_id"],
            "zone_name": item["zone_name"],
            "raised_t": _r(item["raised_t"], 3),
            "forecast_at_raise": {
                "seconds": target.get("seconds"),
                "range": target.get("range"),
                "label": target.get("label"),
                "predicted_reach_t": _r(item["raised_t"] + target["seconds"], 2) if target.get("seconds") is not None else _r(item["raised_t"], 2),
            },
            "inputs": {key: first["forecast"].get(key) for key in (
                "head", "head_state", "length_vehicles", "length_m", "rear", "input_interval", "arrivals", "departures",
                "arrival_rate_vps", "departure_rate_vps", "growth_vps", "growth_sigma_vps", "spacing_m")},
            "reached_t": _r(item.get("reached_t"), 3),
            "min_seconds": _r(item["min_seconds"], 1),
            "last_t": _r(item["last"]["t"], 3) if item["last"] else None,
        }

    def finish(self, t: float) -> list[dict]:
        for item in list(self.warnings.values()):
            if item["raised_t"] is not None:
                self._close(item, t, "the recording ended during the warning")
        warnings = sorted(self.closed, key=lambda item: (item["raised_t"], item["queue_id"]))
        for number, warning in enumerate(warnings, start=1):
            warning["warning_id"] = f"s{number}"
        return warnings
