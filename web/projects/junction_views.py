"""The read-only Junction Zero example workspace."""

from __future__ import annotations

from django.http import Http404, HttpRequest
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from .junction_data import example_scene, simulation_scene, simulation_scenarios, sumo_scene
from .permissions import access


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
@ensure_csrf_cookie
def junction_simulation(request: HttpRequest):
    """Run a browser-only demonstration without writing incident records."""
    selected_scenario = request.GET.get("scenario", "")
    try:
        scene = sumo_scene(selected_scenario) if selected_scenario else simulation_scene()
    except (OSError, ValueError):
        raise Http404("The selected simulation scenario is not available.") from None
    return render(
        request,
        "projects/junction.html",
        {
            "nav": "junction",
            "scene_data": scene,
            "simulation_enabled": True,
            "scenario_choices": simulation_scenarios(),
            "selected_scenario": selected_scenario,
            "sumo_enabled": bool(selected_scenario),
        },
    )
