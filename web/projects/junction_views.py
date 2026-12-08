"""The read-only Junction Zero example workspace."""

from __future__ import annotations

from django.http import HttpRequest
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from .junction_data import example_scene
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
