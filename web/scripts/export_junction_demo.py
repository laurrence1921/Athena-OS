"""Export the five Junction Zero brief scenarios from a processed Athena database into a compact fixture.

This is the maintainer tool behind ``python manage.py load_junction_demo``. It reads a COPY of a database that
the evaluation pipeline filled (never point it at a live one), follows every foreign key of the five match sets,
keeps the newest queue and forecast analyses, the access incidents of those recordings and their whole review
history, and writes ``web/projects/fixtures/junction_demo.json``. Users become a placeholder (the loader maps
them to the demo user), training data and frame caches are left out, and no absolute path is written.

Usage (from ``web/``)::

    ATHENA_DB_PATH=/path/to/copy.sqlite3 ATHENA_DATA_HOME=/path/to/scratch DJANGO_DEBUG=1 \\
        python scripts/export_junction_demo.py [--out projects/fixtures/junction_demo.json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WEB))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "athena_web.settings")
os.environ.setdefault("DJANGO_DEBUG", "1")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.core import serializers  # noqa: E402

from projects import models as m  # noqa: E402

# Match set id -> the brief scenario it carries.
SCENARIOS = {
    "401521f7-bff1-4241-915f-9fd7691711d5": "normal-traffic",
    "34bf8a71-eaef-4ca4-8649-05f195114478": "growing-queue",
    "5101949a-6216-46bc-bafc-4d6881f056e5": "blocked-access",
    "74bfd2b5-e822-4822-bba6-28b065fde2b2": "ambulance-blocked",
    "c15a0628-4abd-467b-bd14-d85ae7742851": "junction-zero-full",
}
USER_PLACEHOLDER = "@demo-user"
# Nullable links to these are cut instead of followed (training data stays out of the fixture).
CUT = (m.TrainingRun,)
# Model load order: parents before children.
ORDER = [
    m.Project, m.ModelVersion, m.Site, m.OperationSource, m.SourceViewVersion, m.OperationSourceRecording,
    m.Operation, m.GeometryVersion, m.RecipeVersion, m.PolicyVersion, m.OperationModelBinding,
    m.OperationScreenVersion, m.OperationDraft, m.OperationReleaseBundle, m.OperationExecution,
    m.RoadLayoutVersion, m.CameraCalibrationVersion, m.SourceClockAlignment, m.MappedObservationSet,
    m.CameraMatchSet, m.LaneGeometryVersion, m.JunctionConfigurationVersion, m.QueueAnalysis, m.ForecastAnalysis,
    m.ConflictAnalysis, m.AccessIncident, m.AccessIncidentAction, m.AccessIncidentObservation,
    m.IncidentSuggestion, m.IncidentRecommendation, m.RecommendationDecision, m.RecommendationVerification,
]


class Collector:
    def __init__(self):
        self.rows: dict[type, dict] = {}

    def add(self, obj):
        bucket = self.rows.setdefault(type(obj), {})
        if obj.pk in bucket:
            return
        bucket[obj.pk] = obj
        for field in obj._meta.concrete_fields:
            if not field.is_relation or field.related_model is None:
                continue
            target = field.related_model
            if target is settings.AUTH_USER_MODEL or target._meta.label_lower == settings.AUTH_USER_MODEL.lower():
                continue
            value = getattr(obj, field.name)
            if value is None:
                continue
            if target in CUT and field.null:
                continue
            self.add(value)
        for field in obj._meta.many_to_many:
            for related in getattr(obj, field.name).all():
                self.add(related)


def collect():
    c = Collector()
    for match_id in SCENARIOS:
        match_set = m.CameraMatchSet.objects.get(pk=match_id)
        c.add(match_set)
        queue = m.QueueAnalysis.objects.filter(match_set=match_set).order_by("-created_at").first()
        forecast = (m.ForecastAnalysis.objects.filter(queue_analysis__match_set=match_set)
                    .order_by("-created_at").first())
        for row in (queue, forecast):
            if row is not None:
                c.add(row)
        for row in m.ConflictAnalysis.objects.filter(match_set=match_set).order_by("-created_at")[:1]:
            c.add(row)
        for mapped in list(match_set.mapped_sets.all()):
            for incident in m.AccessIncident.objects.filter(execution=mapped.execution_id):
                c.add(incident)
                for related in (incident.actions, incident.observations, incident.suggestions,
                                incident.recommendations):
                    for row in related.all():
                        c.add(row)
                for recommendation in incident.recommendations.all():
                    for decision in recommendation.decisions.all():
                        c.add(decision)
                        for verification in decision.verifications.all():
                            c.add(verification)
    return c


def dump(c: Collector) -> list[dict]:
    user_label = settings.AUTH_USER_MODEL.lower()
    records = []
    for model in ORDER:
        bucket = c.rows.get(model, {})
        for obj in sorted(bucket.values(), key=lambda o: str(o.pk)):
            record = json.loads(serializers.serialize("json", [obj]))[0]
            for field in model._meta.concrete_fields:
                if field.is_relation and field.related_model is not None:
                    label = field.related_model._meta.label_lower
                    value = record["fields"].get(field.name)
                    if label == user_label and value is not None:
                        record["fields"][field.name] = USER_PLACEHOLDER
                    elif field.related_model in CUT and field.null:
                        record["fields"][field.name] = None
            for field in model._meta.concrete_fields:
                value = getattr(obj, field.name)
                if field.get_internal_type() == "DateTimeField" and value is not None:
                    record["fields"][field.name] = value.isoformat()  # the JSON encoder would cut microseconds
            if model is m.OperationExecution:
                record["fields"].update(lease_owner="", lease_expires_at=None)
            records.append(record)
    missing = set(c.rows) - set(ORDER)
    if missing:
        raise SystemExit(f"Models collected but not in ORDER: {sorted(x.__name__ for x in missing)}")
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", default=str(WEB / "projects" / "fixtures" / "junction_demo.json"))
    args = parser.parse_args()
    c = collect()
    records = dump(c)
    payload = {
        "format": 1,
        "scenarios": SCENARIOS,
        "user_placeholder": USER_PLACEHOLDER,
        "records": records,
    }
    text = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    for needle in (str(Path.home()), "/Users/", "C:\\\\Users", "junction-phase01-operator", "pbkdf2"):
        if needle in text:
            raise SystemExit(f"Refusing to write: found {needle!r} in the fixture.")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    counts = {model.__name__: len(c.rows.get(model, {})) for model in ORDER}
    print(f"wrote {out} ({out.stat().st_size / 1e6:.2f} MB)")
    print(json.dumps(counts, indent=1))


if __name__ == "__main__":
    main()
