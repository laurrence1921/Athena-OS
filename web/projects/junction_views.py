"""The read-only Junction Zero example workspace."""

from __future__ import annotations

from django import forms
from django.http import Http404, HttpRequest
from django.shortcuts import redirect, render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from .junction_data import DEFAULT_SCENARIO, example_scene, simulation_scenarios, sumo_scene
from .junction_pitch_demo import CLEAR_DEFAULT, CLEAR_MAX, CLEAR_MIN, STOP_DEFAULT, STOP_MAX, STOP_MIN, pitch_run
from .permissions import access
from .vision_pages import landing_or_home


class PitchRulesForm(forms.Form):
    stop_seconds = forms.IntegerField(
        label="Blocked-access dwell (s)", min_value=STOP_MIN, max_value=STOP_MAX, initial=STOP_DEFAULT,
        help_text="How long a stopped vehicle must occupy the protected lane before Athena raises an alert.",
    )
    clear_seconds = forms.IntegerField(
        label="Clearance hold (s)", min_value=CLEAR_MIN, max_value=CLEAR_MAX, initial=CLEAR_DEFAULT,
        help_text="How long the lane must stay clear before the operator can verify the response.",
    )


@require_http_methods(["GET", "HEAD"])
@ensure_csrf_cookie
def home(request: HttpRequest):
    """A signed-in person opens on Junction Zero. The public page stays for visitors who are not signed in."""
    if request.user.is_authenticated:
        return redirect("junction-page")
    return landing_or_home(request)


home.athena_access = {"GET": "view"}


@access()
@require_http_methods(["GET", "HEAD"])
@ensure_csrf_cookie
def junction_page(request: HttpRequest):
    """Display an illustrative scene without creating an operation or incident."""
    return render(
        request,
        "projects/junction.html",
        {"nav": "junction", "scene_data": example_scene()},
    )


@access()
@require_http_methods(["GET", "HEAD"])
def junction_pitch(request: HttpRequest):
    form = PitchRulesForm(request.GET or None)
    rules_applied = form.is_bound and form.is_valid()
    params = form.cleaned_data if rules_applied else {"stop_seconds": STOP_DEFAULT, "clear_seconds": CLEAR_DEFAULT}
    run = pitch_run(**params)
    return render(request, "projects/junction_pitch.html", {
        "stages": run["stages"], "run": run, "rules": form, "rules_applied": rules_applied,
    })


@access()
@require_http_methods(["GET", "HEAD"])
@ensure_csrf_cookie
def junction_simulation(request: HttpRequest):
    """Run a browser-only demonstration without writing incident records."""
    selected_scenario = request.GET.get("scenario", DEFAULT_SCENARIO)
    try:
        scene = sumo_scene(selected_scenario)
    except (OSError, ValueError):
        raise Http404("The selected simulation scenario is not available.") from None
    return render(
        request,
        "projects/junction.html",
        {
            "nav": "junction-simulation",
            "scene_data": scene,
            "simulation_enabled": True,
            "scenario_choices": simulation_scenarios(),
            "selected_scenario": selected_scenario,
            "sumo_enabled": True,
        },
    )
