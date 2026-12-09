"""Junction Zero phase 06: run queue forecasts, zone risk and emergency arrival over a phase 05 queue analysis.

Pure: the result depends only on the stored queue frames, the phase 04 entities (for braking fits), the lane
geometry, the zones and the junction configuration. Every frame uses only inputs at or before its time.
"""

from __future__ import annotations

from . import access_risk, queue_forecast
from .lanes import LaneGeometry

TIMELINE_KEYS = ("t", "forecasts", "zones", "arrivals", "stops")


def parameters() -> dict:
    return {"queue_forecast": queue_forecast.parameters(), "access_risk": access_risk.parameters()}


def entity_rows(entities) -> dict:
    """Vehicle id -> the observations of its single best camera track (most rows), for braking fits.
    Mixing cameras would add their position biases to the acceleration."""
    out = {}
    for entity in entities:
        best = max((track for _, track in entity.tracks), key=lambda track: len(track.rows), default=None)
        if best is not None:
            out[entity.id] = best.rows
    return out


def analyse(frames: list[dict], entities, geometry: LaneGeometry, zones: list[dict], configuration: dict | None = None) -> dict:
    configuration = configuration or {}
    destination = configuration.get("emergency_destination_lanes") or []
    forecaster = queue_forecast.Forecaster(geometry, zones)
    risk = access_risk.RiskTracker(zones)
    arrivals = access_risk.ArrivalTracker()
    rows_by_vehicle = entity_rows(entities)
    timeline = []
    last_t = None
    for frame in frames:
        t = frame["t"]
        last_t = t
        step = forecaster.step(frame)
        vehicles = []
        for row in frame["vehicles"]:
            motion = row.get("motion") or {}
            estimate = ({"status": "ok", "position": row["position"], **motion} if row.get("position") and motion else {"status": "none"})
            vehicles.append({**row, "estimate": estimate, "length": row.get("length_m", 4.4)})
        causes, stops = access_risk.zone_causes(zones, vehicles, step["forecasts"], rows_by_vehicle, geometry, t)
        blocked = access_risk.blocked_zones(zones, frame["vehicles"])
        zone_states = risk.step(t, causes, blocked)
        estimates, candidates = access_risk.emergency_candidates(vehicles, zone_states, geometry, zones, destination, t)
        active = arrivals.step(t, candidates)
        timeline.append({
            "t": t,
            "forecasts": step["forecasts"],
            "spillback_warnings": [item["queue_id"] + ":" + item["zone_id"] for item in step["spillback_warnings"]],
            "zones": list(zone_states.values()),
            "arrivals": estimates,
            "emergency_warnings": [item["vehicle_id"] + ":" + item["zone_id"] for item in active],
            "stops": stops,
        })
    end = last_t if last_t is not None else 0.0
    spillback = forecaster.finish(end)
    risks = risk.finish(end)
    emergency = arrivals.finish(end)
    insufficient = sum(1 for frame in timeline for item in frame["forecasts"] if item["status"] == "insufficient")
    forecasts = sum(len(frame["forecasts"]) for frame in timeline)
    return {
        "timeline": timeline,
        "spillback_warnings": spillback,
        "risks": risks,
        "emergency_warnings": emergency,
        "stats": {
            "forecast_evaluations": forecasts,
            "insufficient": insufficient,
            "spillback_warnings": len(spillback),
            "risk_episodes": len(risks),
            "emergency_warnings": len(emergency),
            "unknown_paths": sum(1 for frame in timeline for item in frame["arrivals"] if item.get("code") == "ambiguous_path"),
        },
    }


def frame_at(timeline: list[dict], t: float) -> dict | None:
    best = None
    for frame in timeline:
        if frame["t"] <= t + 1e-9:
            best = frame
        else:
            break
    return best
