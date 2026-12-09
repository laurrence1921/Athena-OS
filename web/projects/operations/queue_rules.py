"""Junction Zero phase 05: why each stopped vehicle is stopped (pure functions).

Inputs, at each evaluation time ``t`` on the common clock:

* each vehicle's phase 04 motion estimate (:mod:`projects.operations.trajectories`); the queue rule never
  estimates speed again;
* the lane geometry (:mod:`projects.operations.lanes`), the protected zones, and the signal state of each
  approach read from the scenario record;
* which road points the cameras can see (the calibrations' valid regions).

Definitions:

* **Stopped**: the phase 04 estimate is not moving (speed below 0.5 m/s, or within two standard deviations of
  zero) for at least ``stopped_seconds``.
* **Queue**: two or more stopped vehicles in one lane, each within ``queue_gap_m`` (front to rear) of the vehicle
  ahead. The **head** is the first vehicle in the travel direction. A single stopped vehicle is classified the
  same way as a head; it is not reported as a queue.

Head classification, in this order:

1. in a protected zone and stopped for ``obstruction_seconds``: ``blocked_access`` (the phase 01 rule);
2. within ``stop_line_m`` of a stop line while the signal is red or amber: ``normal_queue``;
   the same with an unknown signal: ``unknown``;
3. within ``slow_ahead_m`` of a moving or slow vehicle ahead in its lane: ``normal_queue`` (slow traffic);
4. at a stop line with a downstream lane queued back to the junction: the state of that queue (spillback);
5. the lane ahead clear and visible for ``clear_ahead_m`` and stopped for more than ``obstruction_seconds``:
   ``obstruction``;
6. otherwise ``unknown``, with the reason (lane ahead not visible, or stopped too briefly to decide).

Vehicles behind an ``obstruction`` or ``blocked_access`` head are ``queued_behind_obstruction``; behind a
``normal_queue`` head, ``normal_queue``; behind an ``unknown`` head, ``unknown``. A vehicle with no estimate or
no lane is ``unknown``. A displayed state changes only after the new state has held for ``hysteresis_seconds``.

The rule says why a vehicle appears stopped from positions alone. It cannot see a mechanical failure, a driver's
intent, or a permit. An operator decides whether a stop is permitted.
"""

from __future__ import annotations

import math

from . import conflict_rules
from .lanes import LaneGeometry

RULE_VERSION = "junction-queue-3"
# queue-3: a vehicle with no motion estimate for a moment keeps its last estimate (moved on at its last velocity) for
# HOLD_SECONDS, so a gap in the detections does not drop it from its queue or reset its stopped time.
HOLD_SECONDS = 1.5
STOPPED_SECONDS = 1.0
QUEUE_GAP = 8.0
STOP_LINE = 5.0
SLOW_AHEAD = 8.0
CLEAR_AHEAD = 20.0
OBSTRUCTION_SECONDS = 5.0
HYSTERESIS_SECONDS = 1.0
EVALUATION_STEP = 0.2
VISIBILITY_SAMPLE = 2.0

MOVING = "moving"
NORMAL_QUEUE = "normal_queue"
QUEUED_BEHIND = "queued_behind_obstruction"
OBSTRUCTION = "obstruction"
BLOCKED_ACCESS = "blocked_access"
UNKNOWN = "unknown"
STATES = (MOVING, NORMAL_QUEUE, QUEUED_BEHIND, OBSTRUCTION, BLOCKED_ACCESS, UNKNOWN)
STATE_LABELS = {
    MOVING: "Moving",
    NORMAL_QUEUE: "Normal queue",
    QUEUED_BEHIND: "Queued behind obstruction",
    OBSTRUCTION: "Obstruction",
    BLOCKED_ACCESS: "Blocked access",
    UNKNOWN: "Unknown",
}
STOPPING_STATES = (OBSTRUCTION, BLOCKED_ACCESS, QUEUED_BEHIND)

NOTE = (
    "Queue states explain from camera positions why a vehicle appears stopped. They cannot see a breakdown, a "
    "driver's intent, or a stop permit. An operator decides whether a stop is permitted."
)


def parameters() -> dict:
    return {
        "rule_version": RULE_VERSION,
        "stopped_seconds": STOPPED_SECONDS,
        "stopped_speed": "phase 04 estimate not moving (below 0.5 m/s, or within 2 sigma of zero)",
        "queue_gap_m": QUEUE_GAP,
        "stop_line_m": STOP_LINE,
        "slow_ahead_m": SLOW_AHEAD,
        "clear_ahead_m": CLEAR_AHEAD,
        "obstruction_seconds": OBSTRUCTION_SECONDS,
        "hysteresis_seconds": HYSTERESIS_SECONDS,
        "estimate_hold_seconds": HOLD_SECONDS,
        "evaluation_step_seconds": EVALUATION_STEP,
        "visibility_sample_m": VISIBILITY_SAMPLE,
        "envelopes_m": {label: {"length": size[0], "width": size[1]} for label, size in conflict_rules.ENVELOPES.items()},
    }


def _r(value, digits=3):
    if value is None:
        return None
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


def in_rect(point, rect: dict) -> bool:
    return (abs(point[0] - rect["x"]) <= rect["width"] / 2 + 1e-9) and (abs(point[1] - rect["z"]) <= rect["depth"] / 2 + 1e-9)


def point_in_polygon(point, polygon) -> bool:
    x, z = point
    inside = False
    for i in range(len(polygon)):
        x1, z1 = polygon[i]
        x2, z2 = polygon[(i + 1) % len(polygon)]
        if (z1 > z) != (z2 > z) and x < (x2 - x1) * (z - z1) / (z2 - z1) + x1:
            inside = not inside
    return inside


def visibility_from_regions(regions: list | None):
    """A ``visible(point)`` callback from road polygons (camera valid regions); None means everything is visible."""
    if not regions:
        return lambda point: True
    polygons = [[(float(p[0]), float(p[1])) for p in region] for region in regions if region and len(region) >= 3]
    if not polygons:
        return lambda point: True
    return lambda point: any(point_in_polygon(point, polygon) for polygon in polygons)


def signal_lookup(signals: dict | None):
    """``state(lane_id, t)`` from a scenario signal record: 'red', 'amber', 'green', 'unknown', or None for a lane
    without a signal. ``signals`` None means the junction has no signal at all."""
    if not signals:
        return lambda lane_id, t: None
    lanes = signals.get("lanes") or {}

    def state(lane_id, t):
        if lane_id not in lanes:
            return None
        for row in lanes[lane_id]:
            if row["from"] - 1e-9 <= t < row["to"] - 1e-9:
                return row["state"]
        return "unknown"

    return state


class Vehicle:
    """One vehicle's inputs at one time."""

    __slots__ = ("id", "label", "estimate", "emergency", "length", "position", "lane", "s", "lane_info",
                 "stopped_for", "stopped")

    def __init__(self, vehicle_id, label, estimate, emergency=None):
        self.id = vehicle_id
        self.label = label
        self.estimate = estimate
        self.emergency = emergency
        self.length = conflict_rules.envelope(label)[0]
        self.position = tuple(estimate["position"]) if estimate.get("status") == "ok" else None
        self.lane = None
        self.s = None
        self.lane_info = None
        self.stopped_for = 0.0
        self.stopped = False

    @property
    def front(self):
        return self.s + self.length / 2.0

    @property
    def rear(self):
        return self.s - self.length / 2.0


class QueueRule:
    """Stateful runner: call :meth:`step` with increasing times. Only inputs up to ``t`` are used."""

    def __init__(self, geometry: LaneGeometry, zones: list[dict], signal_state=None, visible=None):
        self.geometry = geometry
        self.zones = zones
        self.signal_state = signal_state or (lambda lane_id, t: None)
        self.visible = visible or (lambda point: True)
        self.stopped_since: dict = {}
        self.shown: dict = {}  # vehicle id -> (state, since)
        self.pending: dict = {}  # vehicle id -> (state, since)
        # queue-2: a stopped vehicle keeps the direction of its last movement and the lane it last had, while it
        # is still within that lane's edge tolerance. A car that stops in its lane stays in that lane even when
        # mapping noise puts its centre near the lane edge.
        self.moving_since: dict = {}  # vehicle id -> start of its current moving estimate
        self.last_heading: dict = {}  # vehicle id -> heading of the last movement
        self.last_lane: dict = {}  # vehicle id -> lane id
        self.first_estimate: dict = {}  # vehicle id -> time of its first estimate
        self.last_t = None

    # --- per-vehicle facts ------------------------------------------------------------------------------------

    def _prepare(self, vehicles: list[Vehicle], t: float):
        for vehicle in vehicles:
            estimate = vehicle.estimate
            if vehicle.position is None:
                self.stopped_since.pop(vehicle.id, None)
                self.moving_since.pop(vehicle.id, None)
                continue
            moving = bool(estimate.get("moving"))
            if moving:
                # queue-3: a moving estimate shorter than STOPPED_SECONDS is noise on a stopped vehicle and does not
                # restart its stopped time (it is still shown as moving while the estimate says so).
                self.moving_since.setdefault(vehicle.id, t)
                if t - self.moving_since[vehicle.id] >= STOPPED_SECONDS - 1e-9:
                    self.stopped_since.pop(vehicle.id, None)
                vehicle.stopped_for = t - self.stopped_since[vehicle.id] if vehicle.id in self.stopped_since else 0.0
            else:
                self.moving_since.pop(vehicle.id, None)
                self.stopped_since.setdefault(vehicle.id, t)
                vehicle.stopped_for = t - self.stopped_since[vehicle.id]
                vehicle.stopped = vehicle.stopped_for >= STOPPED_SECONDS - 1e-9
            heading = estimate.get("heading")
            if heading is not None:
                self.last_heading[vehicle.id] = heading
            else:
                heading = self.last_heading.get(vehicle.id)
            info = self.geometry.assign(vehicle.position, heading)
            kept = self.last_lane.get(vehicle.id)
            if (info["lane"] is None and info["code"] == "between_lanes" and kept in self.geometry.lanes
                    and self.geometry.lanes[kept].contains(vehicle.position)):
                lane = self.geometry.lanes[kept]
                info = {"lane": kept, "s": _r(lane.along(vehicle.position)), "lateral": _r(lane.lateral(vehicle.position)),
                        "kept": True}
            if info["lane"] is not None:
                self.last_lane[vehicle.id] = info["lane"]
            vehicle.lane_info = info
            if info["lane"] is not None:
                vehicle.lane = info["lane"]
                vehicle.s = self.geometry.lanes[info["lane"]].along(vehicle.position)

    def _zone_of(self, vehicle: Vehicle):
        for zone in self.zones:
            if in_rect(vehicle.position, zone):
                return zone
        return None

    # --- one time ---------------------------------------------------------------------------------------------

    def classify(self, vehicles: list[Vehicle], t: float) -> dict:
        """Raw states at ``t`` (before hysteresis) with their reasons, and the queues."""
        self._prepare(vehicles, t)
        by_lane: dict = {}
        raw: dict = {}
        for vehicle in vehicles:
            if vehicle.position is None:
                raw[vehicle.id] = (UNKNOWN, "no_estimate", f"no motion estimate: {vehicle.estimate.get('reason', 'not observed')}")
            elif vehicle.estimate.get("moving") or not vehicle.stopped:
                raw[vehicle.id] = (MOVING, "moving", "moving" if vehicle.estimate.get("moving") else
                                   f"stopped for {vehicle.stopped_for:.1f} s, under {STOPPED_SECONDS:.0f} s")
            elif vehicle.lane is None:
                raw[vehicle.id] = (UNKNOWN, vehicle.lane_info["code"], f"stopped, {vehicle.lane_info['reason']}")
            else:
                by_lane.setdefault(vehicle.lane, []).append(vehicle)
        others: dict = {}
        for vehicle in vehicles:
            if vehicle.position is not None and vehicle.lane is not None:
                others.setdefault(vehicle.lane, []).append(vehicle)
        groups: dict = {}
        for lane_id, members in by_lane.items():
            members.sort(key=lambda item: -item.s)
            lane_groups = []
            for vehicle in members:
                if lane_groups and lane_groups[-1][-1].rear - vehicle.front <= QUEUE_GAP:
                    lane_groups[-1].append(vehicle)
                else:
                    lane_groups.append([vehicle])
            groups[lane_id] = lane_groups
        heads: dict = {}
        # Lanes without downstream lanes first, so a spillback head can read the queue it is waiting behind.
        order = sorted(groups, key=lambda lane_id: len(self.geometry.lanes[lane_id].downstream))
        for lane_id in order:
            for group in groups[lane_id]:
                heads[group[0].id] = self._head_state(group[0], lane_id, others, groups, heads, t)
        queues = []
        for lane_id in order:
            lane = self.geometry.lanes[lane_id]
            for group in groups[lane_id]:
                head = group[0]
                state, code, reason = heads[head.id]
                raw[head.id] = (state, code, reason)
                follow = {OBSTRUCTION: QUEUED_BEHIND, BLOCKED_ACCESS: QUEUED_BEHIND, QUEUED_BEHIND: QUEUED_BEHIND,
                          NORMAL_QUEUE: NORMAL_QUEUE}.get(state, UNKNOWN)
                for vehicle in group[1:]:
                    raw[vehicle.id] = (follow, "behind_head", f"queued behind {head.label} ({STATE_LABELS[state].lower()})")
                rear = group[-1]
                queue = {
                    "queue_id": f"{lane_id}:{head.id}",
                    "lane": lane_id,
                    "head": head.id,
                    "members": [vehicle.id for vehicle in group],
                    "length_vehicles": len(group),
                    "length_m": _r(head.front - rear.rear),
                    "head_front_s": _r(head.front),
                    "rear_s": _r(rear.rear),
                    "head_front": [_r(v) for v in lane.point(head.front)],
                    "rear": [_r(v) for v in lane.point(rear.rear)],
                    "head_state": state,
                    "head_code": code,
                    "reason": reason,
                    "is_queue": len(group) >= 2,
                }
                queues.append(queue)
        return {"raw": raw, "queues": queues}

    def _head_state(self, head: Vehicle, lane_id: str, others: dict, groups: dict, heads: dict, t: float):
        lane = self.geometry.lanes[lane_id]
        zone = self._zone_of(head)
        if zone is not None and head.stopped_for >= OBSTRUCTION_SECONDS - 1e-9:
            reason = f"stopped {head.stopped_for:.1f} s in {zone.get('name') or zone['id']}"
            if head.emergency == "emergency":
                reason += "; emergency vehicle (detected), likely permitted"
            return (BLOCKED_ACCESS, "in_protected_zone", reason)
        to_stop_line = lane.length - head.front if lane.stop_line else math.inf
        if to_stop_line <= STOP_LINE:
            signal = self.signal_state(lane.signal_group or lane.id, t) if lane.signal_group else None
            if signal in ("red", "amber"):
                return (NORMAL_QUEUE, "red_signal", f"{to_stop_line:.1f} m from the stop line, signal {signal}")
            if signal == "unknown":
                return (UNKNOWN, "signal_unknown", "at the stop line and the signal state is unknown")
        for vehicle in others.get(lane_id, []):
            if vehicle is head or vehicle.stopped:
                continue
            gap = vehicle.rear - head.front
            if -1.0 <= gap <= SLOW_AHEAD:
                return (NORMAL_QUEUE, "slow_ahead", f"{max(gap, 0.0):.1f} m behind a moving vehicle")
        if to_stop_line <= STOP_LINE:
            for downstream_id in lane.downstream:
                for group in groups.get(downstream_id, []):
                    if group[-1].rear <= QUEUE_GAP:
                        state = heads.get(group[0].id, (UNKNOWN,))[0]
                        if state in STOPPING_STATES:
                            return (QUEUED_BEHIND, "spillback", f"waiting at the stop line; {downstream_id} is queued back to the junction behind an obstruction")
                        if state == NORMAL_QUEUE:
                            return (NORMAL_QUEUE, "spillback", f"waiting at the stop line; {downstream_id} is queued back to the junction")
                        return (UNKNOWN, "spillback", f"waiting at the stop line; {downstream_id} is queued back to the junction for an unknown reason")
        blocker, hidden = self._ahead(head, lane, others)
        if blocker is not None and not blocker.stopped:
            return (NORMAL_QUEUE, "traffic_ahead", f"giving way to {blocker.label} moving ahead")
        if blocker is not None:
            return (UNKNOWN, "stopped_vehicle_ahead", f"stopped with {blocker.label} ahead outside the queue gap")
        if hidden:
            return (UNKNOWN, "lane_hidden", "the lane ahead is not visible to the cameras")
        if head.stopped_for > OBSTRUCTION_SECONDS + 1e-9:
            return (OBSTRUCTION, "clear_lane_ahead", f"stopped {head.stopped_for:.1f} s with {CLEAR_AHEAD:.0f} m of clear lane ahead")
        return (UNKNOWN, "stopped_briefly", f"stopped {head.stopped_for:.1f} s with the lane clear; not yet {OBSTRUCTION_SECONDS:.0f} s")

    def _ahead(self, head: Vehicle, lane, others: dict):
        """The nearest vehicle in the clear-ahead region (any lane state), and whether part of it is hidden."""
        start, end = head.front, head.front + CLEAR_AHEAD
        blocker = None
        for lane_vehicles in others.values():
            for vehicle in lane_vehicles:
                if vehicle is head:
                    continue
                s = lane.along(vehicle.position)
                if abs(lane.lateral(vehicle.position)) > lane.width / 2 + 0.5:
                    continue
                if start < s - vehicle.length / 2.0 <= end or start < s + vehicle.length / 2.0 <= end:
                    if blocker is None or s < lane.along(blocker.position):
                        blocker = vehicle
        hidden = False
        steps = int(CLEAR_AHEAD / VISIBILITY_SAMPLE)
        for index in range(1, steps + 1):
            if not self.visible(lane.point(start + index * VISIBILITY_SAMPLE)):
                hidden = True
                break
        return blocker, hidden

    def step(self, vehicles: list[Vehicle], t: float) -> dict:
        """States at ``t`` after hysteresis: a state is shown once it has held for ``hysteresis_seconds``."""
        result = self.classify(vehicles, t)
        present = set()
        rows = []
        for vehicle in vehicles:
            present.add(vehicle.id)
            state, code, reason = result["raw"][vehicle.id]
            shown = self.shown.get(vehicle.id)
            if shown is None or (shown[0] == UNKNOWN and self.first_estimate.get(vehicle.id) is None and code != "no_estimate"):
                # A vehicle's first state after it first gets an estimate is shown at once: hysteresis guards
                # against flicker between states, not against the first observation (queue-2).
                self.shown[vehicle.id] = (state, t)
                self.pending.pop(vehicle.id, None)
                if code != "no_estimate":
                    self.first_estimate[vehicle.id] = t
            elif shown[0] != state:
                pending = self.pending.get(vehicle.id)
                if pending is None or pending[0] != state:
                    self.pending[vehicle.id] = (state, t)
                elif t - pending[1] >= HYSTERESIS_SECONDS - 1e-9:
                    self.shown[vehicle.id] = (state, pending[1])
                    self.pending.pop(vehicle.id, None)
            else:
                self.pending.pop(vehicle.id, None)
            display = self.shown[vehicle.id][0]
            row = {
                "vehicle_id": vehicle.id,
                "label": vehicle.label,
                "state": display,
                "state_label": STATE_LABELS[display],
                "state_since": _r(self.shown[vehicle.id][1], 3),
                "raw_state": state,
                "code": code,
                "reason": reason,
                "lane": vehicle.lane,
                "position": [_r(v) for v in vehicle.position] if vehicle.position else None,
                "stopped_for_s": _r(vehicle.stopped_for, 2) if vehicle.position is not None and not vehicle.estimate.get("moving") else 0.0,
                "emergency": vehicle.emergency,
                "length_m": vehicle.length,
                "motion": ({key: vehicle.estimate.get(key) for key in (
                    "speed_mps", "heading", "moving", "velocity", "sigma_position_m", "sigma_velocity_mps")}
                    if vehicle.position is not None else None),
            }
            if display != state:
                row["pending_state"] = state
            rows.append(row)
        for vehicle_id in list(self.shown):
            if vehicle_id not in present:
                self.shown.pop(vehicle_id)
                self.pending.pop(vehicle_id, None)
                self.stopped_since.pop(vehicle_id, None)
                self.first_estimate.pop(vehicle_id, None)
                self.last_heading.pop(vehicle_id, None)
                self.moving_since.pop(vehicle_id, None)
                self.last_lane.pop(vehicle_id, None)
        shown_states = {row["vehicle_id"]: row["state"] for row in rows}
        for queue in result["queues"]:
            queue["head_state_shown"] = shown_states.get(queue["head"], queue["head_state"])
        rows.sort(key=lambda row: row["vehicle_id"])
        self.last_t = t
        return {"t": _r(t, 3), "vehicles": rows, "queues": result["queues"]}


# --- over a recording -------------------------------------------------------------------------------------------


def steps(start: float, end: float, step: float = EVALUATION_STEP):
    count = int(math.floor((end - start) / step + 1e-9))
    for index in range(count + 1):
        yield round(start + index * step, 6)


def vehicles_at(entities, t: float, emergency: dict | None = None) -> list[Vehicle]:
    """The rule inputs at ``t`` from phase 04 entities (observed within the last second)."""
    emergency = emergency or {}
    present = [entity for entity in entities if entity.start is not None and entity.start <= t + 1e-9 and t - entity.end <= 1.0]
    out = []
    for entity in present:
        estimate = conflict_rules.vehicle_estimate(entity, t)
        out.append(Vehicle(entity.id, entity.label, estimate, emergency.get(entity.id, {}).get("status")))
    return out


def hold_estimates(vehicles: list[Vehicle], held: dict, t: float) -> list[Vehicle]:
    """Replace a missing estimate by the vehicle's last good one for up to ``HOLD_SECONDS``. ``held`` is the state."""
    out = []
    for vehicle in vehicles:
        estimate = vehicle.estimate
        if estimate.get("status") == "ok":
            held[vehicle.id] = (t, estimate)
        elif vehicle.id in held and t - held[vehicle.id][0] <= HOLD_SECONDS + 1e-9:
            seen_t, last = held[vehicle.id]
            dx, dz = (last.get("velocity") or (0.0, 0.0)) if last.get("moving") else (0.0, 0.0)
            position = [last["position"][0] + dx * (t - seen_t), last["position"][1] + dz * (t - seen_t)]
            vehicle = Vehicle(vehicle.id, vehicle.label, {**last, "position": position, "held_s": round(t - seen_t, 2)},
                              vehicle.emergency)
        out.append(vehicle)
    return out


def events_from_frames(frames: list[dict]) -> list[dict]:
    """Obstruction episodes: a vehicle shown as ``obstruction`` until it is shown otherwise or disappears.

    Each event keeps the head, its lane, the queue behind it over time, and when the obstruction was observed to
    end (the head shown moving), or ``None`` when the recording ended or the head was lost first."""
    open_: dict = {}
    events = []
    for frame in frames:
        t = frame["t"]
        by_vehicle = {row["vehicle_id"]: row for row in frame["vehicles"]}
        queues = {queue["head"]: queue for queue in frame["queues"]}
        for row in frame["vehicles"]:
            if row["state"] == OBSTRUCTION and row["vehicle_id"] not in open_:
                open_[row["vehicle_id"]] = {
                    "vehicle_id": row["vehicle_id"],
                    "label": row["label"],
                    "lane": row["lane"],
                    "first_stopped_t": _r(t - (row["stopped_for_s"] or 0.0), 3),
                    "start_t": row["state_since"],
                    "raised_t": t,
                    "position": row["position"],
                    "reason": row["reason"],
                    "max_queue": 1,
                    "queue_behind": [],
                    "last_seen_t": t,
                }
        for vehicle_id, event in list(open_.items()):
            row = by_vehicle.get(vehicle_id)
            if row is None or row["state"] != OBSTRUCTION:
                event["end_t"] = t if row is not None else event["last_seen_t"]
                event["clearance"] = {
                    "observed_clear_from_t": row["state_since"] if row is not None and row["state"] == MOVING else None,
                    "reason": ("the vehicle was observed moving" if row is not None and row["state"] == MOVING
                               else "the vehicle is no longer observed" if row is None
                               else f"the vehicle is now {STATE_LABELS[row['state']].lower()}"),
                    "observed_until_t": event["last_seen_t"],
                }
                events.append(event)
                del open_[vehicle_id]
                continue
            event["last_seen_t"] = t
            queue = queues.get(vehicle_id)
            if queue is not None:
                behind = [member for member in queue["members"][1:]]
                if len(queue["members"]) > event["max_queue"]:
                    event["max_queue"] = len(queue["members"])
                    event["max_queue_t"] = t
                    event["max_queue_length_m"] = queue["length_m"]
                for member in behind:
                    if member not in event["queue_behind"]:
                        event["queue_behind"].append(member)
    for event in open_.values():
        event["end_t"] = event["last_seen_t"]
        event["clearance"] = {"observed_clear_from_t": None, "reason": "the recording ended during the obstruction",
                              "observed_until_t": event["last_seen_t"]}
        events.append(event)
    events.sort(key=lambda item: (item["start_t"], item["vehicle_id"]))
    for number, event in enumerate(events, start=1):
        event["event_id"] = f"o{number}"
    return events


def analyse(entities, start: float, end: float, geometry: LaneGeometry, zones: list[dict], signals=None,
            visible=None, emergency: dict | None = None) -> dict:
    rule = QueueRule(geometry, zones, signal_lookup(signals), visible)
    frames = []
    counts = {state: 0 for state in STATES}
    codes: dict = {}
    held: dict = {}
    for t in steps(start, end):
        frame = rule.step(hold_estimates(vehicles_at(entities, t, emergency), held, t), t)
        frames.append(frame)
        for row in frame["vehicles"]:
            counts[row["state"]] += 1
            if row["state"] == UNKNOWN:
                code = row["code"] if row["raw_state"] == UNKNOWN else "changing_state"
                codes[code] = codes.get(code, 0) + 1
    events = events_from_frames(frames)
    return {
        "frames": frames,
        "events": events,
        "stats": {
            "evaluation_step_seconds": EVALUATION_STEP,
            "vehicle_states": counts,
            "unknown_reasons": dict(sorted(codes.items(), key=lambda kv: -kv[1])),
            "obstructions": len(events),
            "max_queue_vehicles": max((queue["length_vehicles"] for frame in frames for queue in frame["queues"]), default=0),
        },
    }


def frame_at(frames: list[dict], t: float) -> dict | None:
    """The last stored frame at or before ``t`` (nothing after ``t``)."""
    best = None
    for frame in frames:
        if frame["t"] <= t + 1e-9:
            best = frame
        else:
            break
    return best
