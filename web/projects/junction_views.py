"""The read-only Junction Zero example workspace."""

from __future__ import annotations

from django.http import Http404, HttpRequest
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from .junction_data import example_scene, simulation_scene, simulation_scenarios, sumo_scene
from .permissions import access


PITCH_STAGES = (
    {
        "id": "observe",
        "name": "Observe",
        "title": "Normal traffic, clear access",
        "access": "Access clear",
        "summary": "Ordinary vehicles queue while the protected approach to the emergency entrance stays open.",
        "evidence": (("General traffic", "Short queue"), ("Emergency lane", "Clear")),
    },
    {
        "id": "predict",
        "name": "Predict",
        "title": "The queue is growing",
        "access": "Access at risk",
        "summary": "The queue extends toward the hospital approach. A forecast flags the risk while the emergency lane is still clear.",
        "evidence": (("Queue trend", "Growing"), ("Emergency lane", "Clear, at risk")),
    },
    {
        "id": "detect",
        "name": "Detect",
        "title": "A stalled van blocks access",
        "access": "Access blocked",
        "summary": "A van remains stopped in the emergency lane long enough to raise an incident for review.",
        "evidence": (("Trigger", "Sustained stop"), ("Affected corridor", "Emergency lane")),
    },
    {
        "id": "assess",
        "name": "Assess",
        "title": "An ambulance is approaching",
        "access": "Access blocked",
        "summary": "The operator reviews the obstruction and checks whether a permitted diversion is available while staff address the blockage.",
        "evidence": (("Priority vehicle", "Ambulance"), ("Decision", "Review diversion")),
    },
    {
        "id": "respond",
        "name": "Respond & verify",
        "title": "Emergency access is restored",
        "access": "Clearance verified",
        "summary": "Ground staff coordinate with the driver. Once the van moves, the operator checks the cleared lane and confirms the response.",
        "evidence": (("Response", "Obstruction moved"), ("Verification", "Lane observed clear")),
    },
)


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
    return render(request, "projects/junction_pitch.html", {"stages": PITCH_STAGES})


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
