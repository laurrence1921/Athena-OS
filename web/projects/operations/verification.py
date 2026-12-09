"""Junction Zero phase 07: compare an accepted recommendation's expected outcome with later observations
(pure functions).

Results:

* ``achieved``: the outcome was observed before the deadline. Clearance review is offered; a verification result
  never closes an incident by itself.
* ``not_achieved``: the deadline passed, with observations, and the outcome was not seen. The playbook's next step
  is offered.
* ``unknown``: the evidence is stale or missing (no observation for ``stale_seconds``), so the operator is asked to
  check the footage.
* ``pending``: the deadline has not passed yet; the time left is shown.

Observations are series of ``(t, value)`` on the common clock; ``value`` None means the area was not observed then.
"""

from __future__ import annotations

RULE_VERSION = "junction-verify-1"
STALE_SECONDS = 2.0
STEP_TOLERANCE = 0.25
DEFAULT_HOLD = 5.0
ACHIEVED, NOT_ACHIEVED, UNKNOWN, PENDING = "achieved", "not_achieved", "unknown", "pending"
LABELS = {ACHIEVED: "Achieved", NOT_ACHIEVED: "Not achieved", UNKNOWN: "Unknown", PENDING: "Waiting"}

METRIC_WORDS = {
    "zone_clear": "zone clear",
    "queue_not_growing": "queue not growing",
    "queue_rear_stops_before_zone": "queue rear stopped before the zone",
    "warning_cleared": "warning ended with observed clearance",
    "none": "no action required",
}


def parameters() -> dict:
    return {"rule_version": RULE_VERSION, "stale_seconds": STALE_SECONDS, "default_hold_seconds": DEFAULT_HOLD}


def _r(value, digits=2):
    if value is None:
        return None
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


def verify(outcome: dict, accepted_t: float, as_of: float, series: list[tuple[float, object]] | None = None,
           clear_from: float | None = None) -> dict:
    """Evaluate ``outcome`` (``metric``, ``within_seconds``, optional ``hold_seconds``) for a recommendation
    accepted at ``accepted_t``, using only observations up to ``as_of``.

    ``series`` holds ``(t, ok)`` with ok True when the condition holds, False when it does not, None when the area
    is not observed. ``clear_from`` is the observed clearance time for ``warning_cleared``."""
    metric = outcome.get("metric", "none")
    within = float(outcome.get("within_seconds") or 0.0)
    hold = float(outcome.get("hold_seconds", DEFAULT_HOLD if metric in ("zone_clear", "queue_rear_stops_before_zone") else 0.0))
    deadline = accepted_t + within
    base = {
        "rule_version": RULE_VERSION,
        "metric": metric,
        "expected": outcome.get("description") or METRIC_WORDS.get(metric, metric),
        "accepted_t": _r(accepted_t, 3),
        "deadline_t": _r(deadline, 3),
        "as_of_t": _r(as_of, 3),
        "hold_seconds": hold,
    }

    def done(status, reason, **extra):
        time_left = max(0.0, deadline - as_of) if status == PENDING else None
        return {**base, "status": status, "status_label": LABELS[status], "reason": reason, "time_left_s": _r(time_left, 1), **extra}

    if metric == "none":
        return done(ACHIEVED, "no action was required", achieved_t=_r(accepted_t, 3), measured="—")
    if metric == "warning_cleared":
        if clear_from is not None and clear_from <= min(deadline, as_of) + 1e-9:
            return done(ACHIEVED, f"clearance observed from {clear_from:.1f} s", achieved_t=_r(max(clear_from, accepted_t), 3),
                        measured=f"clear from {clear_from:.1f} s")
        if as_of < deadline:
            return done(PENDING, "clearance not observed yet", measured="not clear yet")
        return done(NOT_ACHIEVED, "no observed clearance before the deadline", measured="not clear")
    rows = sorted((t, value) for t, value in (series or []) if accepted_t - 1e-9 <= t <= as_of + 1e-9)
    run_from = None
    last_observed = None
    observed_points = 0
    gaps = 0.0
    previous_t = accepted_t
    best_run = 0.0
    for t, value in rows:
        if t > deadline + 1e-9:
            break
        if t - previous_t > STEP_TOLERANCE + 1e-9:
            gaps += t - previous_t
            run_from = None
        previous_t = t
        if value is None:
            run_from = None
            continue
        observed_points += 1
        last_observed = t
        if value:
            run_from = run_from if run_from is not None else t
            best_run = max(best_run, t - run_from)
            if t - run_from >= hold - 1e-9:
                return done(ACHIEVED, f"{METRIC_WORDS.get(metric, metric)} for {hold:.0f} s from {run_from:.1f} s",
                            achieved_t=_r(t, 3), measured=f"held {t - run_from:.1f} s", observed_from_t=_r(run_from, 3))
        else:
            run_from = None
    end = min(as_of, deadline)
    stale = last_observed is None or end - last_observed > STALE_SECONDS
    measured = f"longest hold {best_run:.1f} s of {hold:.0f} s"
    if stale:
        when = "never observed" if last_observed is None else f"last observed at {last_observed:.1f} s"
        return done(UNKNOWN, f"the evidence is stale or missing ({when}); check the footage", measured=measured,
                    last_observed_t=_r(last_observed, 3))
    if as_of < deadline:
        return done(PENDING, f"{METRIC_WORDS.get(metric, metric)} not yet observed", measured=measured,
                    last_observed_t=_r(last_observed, 3))
    return done(NOT_ACHIEVED, f"the deadline passed without {METRIC_WORDS.get(metric, metric)} for {hold:.0f} s",
                measured=measured, last_observed_t=_r(last_observed, 3))
