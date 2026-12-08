"""Junction Zero phase 04: road-plane motion estimates from mapped observations (pure functions).

An estimate uses only observations at or before the evaluation time ``t``. It fits a straight line in time
to one track's recent road positions (weighted least squares, weights from each observation's covariance)
and reports the position at ``t``, the velocity, and their uncertainty. One observation, a short time span,
or an old last observation gives an ``insufficient`` result with its reason instead of a velocity.

The motion model is constant velocity. It does not predict turning, braking, or driver intent.
"""

from __future__ import annotations

import bisect
import math

WINDOW_SECONDS = 1.0
MIN_OBSERVATIONS = 4
MIN_SPAN_SECONDS = 0.6
MAX_AGE_SECONDS = 0.3
STATIONARY_SPEED = 0.5
HEADING_MIN_METRES = 0.5
# Per-observation road position errors are correlated over a second (the same anchor bias in every frame),
# so the fitted line is not as certain as independent errors would claim. The velocity uncertainty is the
# larger of the fit's own value and this floor.
MIN_SPEED_SIGMA = 0.5
MIN_POSITION_SIGMA = 0.3

PARAMETERS = {
    "window_seconds": WINDOW_SECONDS,
    "min_observations": MIN_OBSERVATIONS,
    "min_span_seconds": MIN_SPAN_SECONDS,
    "max_age_seconds": MAX_AGE_SECONDS,
    "stationary_speed_mps": STATIONARY_SPEED,
    "min_speed_sigma_mps": MIN_SPEED_SIGMA,
    "min_position_sigma_m": MIN_POSITION_SIGMA,
    "model": "constant velocity",
}


def _r(value, digits=3):
    if value is None:
        return None
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


class TrackRows:
    """One camera track's accepted observations, ordered by common time."""

    __slots__ = ("key", "rows", "times")

    def __init__(self, key, rows):
        self.key = key
        self.rows = sorted(rows, key=lambda row: row["common_t"])
        self.times = [row["common_t"] for row in self.rows]

    def window(self, t, seconds=WINDOW_SECONDS):
        end = bisect.bisect_right(self.times, t + 1e-9)
        start = bisect.bisect_left(self.times, t - seconds - 1e-9)
        return self.rows[start:end]

    def heading_before(self, t):
        """Direction of the last clear movement at or before ``t`` (radians, zero along +X, counter-clockwise
        toward +Z), or None. Used to orient a stopped vehicle's envelope, however long it has stood."""
        end = bisect.bisect_right(self.times, t + 1e-9) - 1
        if end < 0:
            return None
        current = self.rows[end]
        for back in range(end - 1, -1, -1):
            past = self.rows[back]
            dx = current["road"][0] - past["road"][0]
            dz = current["road"][1] - past["road"][1]
            if math.hypot(dx, dz) >= HEADING_MIN_METRES:
                return math.atan2(dz, dx)
        return None


def _variance(row) -> float:
    (a, _), (_, d) = row["cov"]
    return max((a + d) / 2.0, 1e-4)


def estimate(track: TrackRows, t: float) -> dict:
    """The motion estimate of one track at ``t``: ``{"status": "ok", ...}`` or ``{"status": "insufficient",
    "reason": ...}``. Positions in metres, velocity in m/s, both in the road frame."""
    rows = track.window(t)
    if not rows:
        return {"status": "insufficient", "code": "not_observed", "reason": "not observed in the last second"}
    age = t - rows[-1]["common_t"]
    if age > MAX_AGE_SECONDS:
        return {"status": "insufficient", "code": "stale", "reason": f"last observed {age:.1f} s ago", "age_s": _r(age)}
    if len(rows) < MIN_OBSERVATIONS:
        return {"status": "insufficient", "code": "few_observations", "reason": f"only {len(rows)} observations in the last second"}
    span = rows[-1]["common_t"] - rows[0]["common_t"]
    if span < MIN_SPAN_SECONDS:
        return {"status": "insufficient", "code": "short_span", "reason": f"observations span only {span:.1f} s"}
    weights = [1.0 / _variance(row) for row in rows]
    total = sum(weights)
    tm = sum(w * (row["common_t"] - t) for w, row in zip(weights, rows)) / total
    stt = sum(w * ((row["common_t"] - t) - tm) ** 2 for w, row in zip(weights, rows))
    if stt <= 1e-9:
        return {"status": "insufficient", "code": "short_span", "reason": "observations at one time only"}
    fit = []
    residual = 0.0
    for axis in (0, 1):
        ym = sum(w * row["road"][axis] for w, row in zip(weights, rows)) / total
        slope = sum(w * ((row["common_t"] - t) - tm) * (row["road"][axis] - ym) for w, row in zip(weights, rows)) / stt
        intercept = ym - slope * tm
        fit.append((intercept, slope))
        residual += sum(
            w * (row["road"][axis] - (intercept + slope * (row["common_t"] - t))) ** 2 for w, row in zip(weights, rows)
        )
    # Scale the formal errors by the observed scatter when it is larger than the stated covariance.
    dof = max(2 * len(rows) - 4, 1)
    scale = max(residual / dof, 1.0)
    sigma_v = max(math.sqrt(scale / stt), MIN_SPEED_SIGMA)
    sigma_p = max(math.sqrt(scale * (1.0 / total + tm * tm / stt)), MIN_POSITION_SIGMA)
    position = [fit[0][0], fit[1][0]]
    velocity = [fit[0][1], fit[1][1]]
    speed = math.hypot(*velocity)
    moving = speed >= max(STATIONARY_SPEED, 2.0 * sigma_v)
    heading = math.atan2(velocity[1], velocity[0]) if moving else track.heading_before(t)
    return {
        "status": "ok",
        "position": [_r(position[0]), _r(position[1])],
        "velocity": [_r(velocity[0]), _r(velocity[1])] if moving else [0.0, 0.0],
        "measured_velocity": [_r(velocity[0]), _r(velocity[1])],
        "speed_mps": _r(speed),
        "moving": moving,
        "heading": _r(heading, 4) if heading is not None else None,
        "sigma_position_m": _r(sigma_p),
        "sigma_velocity_mps": _r(sigma_v),
        "interval": [_r(rows[0]["common_t"], 3), _r(rows[-1]["common_t"], 3)],
        "observations": len(rows),
        "age_s": _r(age),
    }


def fuse(estimates: list[dict]) -> dict:
    """Combine estimates of one vehicle from several cameras (inverse-variance weights).

    Any insufficient member makes no difference while one member is sufficient; with none, the first reason
    is kept."""
    good = [item for item in estimates if item["status"] == "ok"]
    if not good:
        return estimates[0] if estimates else {"status": "insufficient", "code": "not_observed", "reason": "not observed"}
    if len(good) == 1:
        return dict(good[0], cameras=1)
    wp = [1.0 / item["sigma_position_m"] ** 2 for item in good]
    wv = [1.0 / item["sigma_velocity_mps"] ** 2 for item in good]
    position = [sum(w * item["position"][axis] for w, item in zip(wp, good)) / sum(wp) for axis in (0, 1)]
    velocity = [sum(w * item["measured_velocity"][axis] for w, item in zip(wv, good)) / sum(wv) for axis in (0, 1)]
    sigma_v = max(math.sqrt(1.0 / sum(wv)), MIN_SPEED_SIGMA)
    speed = math.hypot(*velocity)
    moving = speed >= max(STATIONARY_SPEED, 2.0 * sigma_v)
    headings = [item["heading"] for item in good if item["heading"] is not None]
    heading = math.atan2(velocity[1], velocity[0]) if moving else (headings[0] if headings else None)
    return {
        "status": "ok",
        "position": [_r(position[0]), _r(position[1])],
        "velocity": [_r(velocity[0]), _r(velocity[1])] if moving else [0.0, 0.0],
        "measured_velocity": [_r(velocity[0]), _r(velocity[1])],
        "speed_mps": _r(speed),
        "moving": moving,
        "heading": _r(heading, 4) if heading is not None else None,
        "sigma_position_m": _r(max(math.sqrt(1.0 / sum(wp)), MIN_POSITION_SIGMA)),
        "sigma_velocity_mps": _r(sigma_v),
        "interval": [min(item["interval"][0] for item in good), max(item["interval"][1] for item in good)],
        "observations": sum(item["observations"] for item in good),
        "age_s": min(item["age_s"] for item in good),
        "cameras": len(good),
    }


def predict(estimate_: dict, dt: float) -> tuple[list[float], float]:
    """Position after ``dt`` seconds under constant velocity, and its one-sigma radius."""
    x, z = estimate_["position"]
    vx, vz = estimate_["velocity"]
    sigma = math.hypot(estimate_["sigma_position_m"], estimate_["sigma_velocity_mps"] * dt)
    return [x + vx * dt, z + vz * dt], sigma
