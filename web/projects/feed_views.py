"""Camera feeds: every simulated video in the repository's ``media/clips`` and ``media/simulated-feeds``.

The page lists the files and plays them inline. The files are served read-only from those two folders and nothing
else: the requested path is checked segment by segment, must end in ``.mp4``, and its real location (symlinks
resolved) must stay inside the folder. Byte ranges are honoured so a player can seek. In DEBUG and in production the
same view serves them (Django does not need ``runserver`` static handling); put the repository's ``media`` folder on
the server and point ``ATHENA_FEEDS_ROOT`` at it when it is not next to ``web/``.
"""

from __future__ import annotations

import os
import re
from urllib.parse import quote
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse, StreamingHttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from .permissions import access
from .source_recording_views import _bounded_chunks

FOLDERS = ("clips", "simulated-feeds")
FOLDER_TITLES = {"clips": "Brief scenarios (two cameras each)", "simulated-feeds": "More simulated feeds"}
SUFFIXES = (".mp4",)
BRIEF_STEPS = {
    "normal-traffic": "01 Normal conditions",
    "growing-queue": "02 Emerging congestion",
    "blocked-access": "03 Vehicle stalled",
    "ambulance-blocked": "04 Ambulance approaching",
    "junction-zero-full": "05 Coordinated response",
}
_NAME = re.compile(r"^(?P<scenario>.+?)\.(?P<camera>camera-[a-z0-9]+)\.(?P<variant>[a-z0-9-]+)$")


def _root() -> Path:
    return Path(settings.FEEDS_ROOT)


def _describe(relative: str, size: int) -> dict:
    stem = Path(relative).stem
    found = _NAME.match(stem)
    if found:
        scenario, camera, variant = found["scenario"], found["camera"].replace("camera-", "").capitalize(), found["variant"]
        title = f"{scenario} · {camera} camera"
        detail = f"variant {variant}"
    else:
        scenario, title, detail = stem, stem, ""
    return {
        "name": Path(relative).name,
        "title": title,
        "scenario": scenario,
        "brief_step": BRIEF_STEPS.get(scenario, ""),
        "detail": detail,
        "size_mb": f"{size / 1_000_000:.1f}",
        "url": "/junction/feeds/media/" + quote(relative),
    }


def list_feeds() -> list[dict]:
    """Groups ``[{"folder", "title", "feeds": [...]}]``, one per folder that holds a video, in a stable order."""
    root = _root()
    groups: dict[str, list[dict]] = {}
    for top in FOLDERS:
        base = root / top
        if not base.is_dir():
            continue
        for current, dirs, files in os.walk(base, followlinks=False):
            dirs.sort()
            for name in sorted(files):
                if not name.lower().endswith(SUFFIXES):
                    continue
                path = Path(current) / name
                relative = path.relative_to(root).as_posix()
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                groups.setdefault(Path(relative).parent.as_posix(), []).append(_describe(relative, size))
    ordered = []
    for folder in sorted(groups, key=lambda f: (FOLDERS.index(f.split("/")[0]), f)):
        top = folder.split("/")[0]
        title = FOLDER_TITLES[top] if folder == top else folder.split("/", 1)[1].replace("-", " ").capitalize()
        ordered.append({"folder": folder, "title": title, "top": top, "feeds": groups[folder]})
    return ordered


@access()
@require_http_methods(["GET", "HEAD"])
def feeds_page(request):
    groups = list_feeds()
    return render(request, "projects/junction_feeds.html", {
        "nav": "junction-feeds", "groups": groups, "feed_count": sum(len(g["feeds"]) for g in groups),
    })


def _resolve(media_path: str) -> Path:
    """The real file for a request path, or 404. Anything odd is a plain not-found, never an explanation."""
    if not media_path or "\0" in media_path or "\\" in media_path or ":" in media_path or media_path.startswith("/"):
        raise Http404
    parts = media_path.split("/")
    if parts[0] not in FOLDERS or any(part in ("", ".", "..") for part in parts) or not parts[-1].lower().endswith(SUFFIXES):
        raise Http404
    base = (_root() / parts[0]).resolve()
    try:
        candidate = (base.joinpath(*parts[1:])).resolve(strict=True)
        candidate.relative_to(base)
    except (OSError, ValueError):
        raise Http404 from None
    if not candidate.is_file():
        raise Http404
    return candidate


@access()
@require_http_methods(["GET", "HEAD"])
def feed_media(request, media_path: str):
    path = _resolve(media_path)
    size = path.stat().st_size
    range_header = request.headers.get("Range")
    if not range_header:
        response = FileResponse(path.open("rb"), content_type="video/mp4")
        response["Content-Length"] = str(size)
    else:
        match = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", range_header)
        if not match or not any(match.groups()):
            return _invalid_range(size)
        left, right = match.groups()
        if left:
            start = int(left)
            end = min(int(right), size - 1) if right else size - 1
        else:
            start, end = max(0, size - int(right)), size - 1
        if start >= size or start > end:
            return _invalid_range(size)
        handle = path.open("rb")
        handle.seek(start)
        response = StreamingHttpResponse(_bounded_chunks(handle, end - start + 1), status=206, content_type="video/mp4")
        response["Content-Length"] = str(end - start + 1)
        response["Content-Range"] = f"bytes {start}-{end}/{size}"
    response["Accept-Ranges"] = "bytes"
    response["Cache-Control"] = "private, max-age=300"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _invalid_range(size: int):
    response = HttpResponse(status=416)
    response["Content-Range"] = f"bytes */{size}"
    return response
