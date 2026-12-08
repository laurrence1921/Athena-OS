"""Remove recording files whose blocked-access incidents are all finished and past evidence retention.

A recording file is removed only when:

* every access incident on the recording is dismissed or closed (an open incident is active evidence);
* nothing else uses the recording (training frames, learning examples, a running or queued
  execution, or a finished execution that is not a blocked-access run);
* every execution with incidents on it pinned a policy with ``evidence_retention_days``; the
  longest of those applies; and
* the newest incident action is older than that retention.

The recording row, the incidents, their detector evidence and their history are kept. Each
incident gets one ``media_expired`` history entry (no actor; state unchanged; revision + 1).
Running the command again changes nothing.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from projects.models import (
    AccessIncident,
    AccessIncidentAction,
    OperationExecution,
    OperationSourceRecording,
    PolicyVersion,
)
from projects.operations.recordings import queue_cleanup


def pinned_retention_days(execution) -> int | None:
    """``evidence_retention_days`` from the execution bundle's pinned policy, or ``None``."""
    pin = ((execution.bundle.snapshot or {}).get("component_pins") or {}).get("policy") or {}
    configuration = pin.get("configuration") if isinstance(pin.get("configuration"), dict) else None
    if configuration is None and pin.get("id"):
        try:
            row = PolicyVersion.objects.filter(id=uuid.UUID(str(pin["id"]))).first()
        except (ValueError, TypeError, AttributeError):
            row = None
        configuration = row.configuration if row is not None and isinstance(row.configuration, dict) else None
    days = (configuration or {}).get("evidence_retention_days")
    return days if type(days) is int and days > 0 else None


def other_use(recording) -> str | None:
    """Why a non-access use keeps this recording, or ``None``."""
    if recording.training_frames.exists():
        return "training frames use it"
    if recording.learning_examples.exists():
        return "learning examples use it"
    executions = OperationExecution.objects.filter(recording=recording)
    if executions.filter(status__in=(OperationExecution.QUEUED, OperationExecution.RUNNING)).exists():
        return "an execution is still queued or running on it"
    if executions.filter(status=OperationExecution.SUCCEEDED).filter(
        ~Q(result__has_key="access") & Q(access_incidents__isnull=True)
    ).exists():
        return "a finished execution that is not a blocked-access run uses it"
    return None


class Command(BaseCommand):
    help = "Remove recording files whose access incidents are all finished and older than the evidence retention."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report what would happen. Change nothing.")
        parser.add_argument("--now", help="Use this ISO 8601 time with a time zone as the current time.")

    def handle(self, *args, **options):
        now = self._now(options.get("now"))
        dry_run = bool(options.get("dry_run"))
        expired = skipped = 0
        recordings = OperationSourceRecording.objects.filter(access_incidents__isnull=False).distinct().order_by("created_at", "id")
        for recording in recordings:
            outcome = self._expire(recording, now, dry_run)
            label = f"Recording {recording.id} ({recording.filename})"
            if outcome.startswith("skip:"):
                skipped += 1
                self.stdout.write(f"{label}: kept, because {outcome[5:]}.")
            else:
                expired += 1
                self.stdout.write(f"{label}: {outcome}.")
        prefix = "Dry run. Would remove" if dry_run else "Removed"
        self.stdout.write(f"{prefix} {expired} recording file(s). Kept {skipped}.")

    def _now(self, value):
        if not value:
            return timezone.now()
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as error:
            raise CommandError("Give --now as an ISO 8601 time, for example 2027-01-31T12:00:00+00:00.") from error
        if parsed.tzinfo is None:
            raise CommandError("Give --now with a time zone, for example 2027-01-31T12:00:00+00:00.")
        return parsed

    def _expire(self, recording, now, dry_run) -> str:
        incidents = list(
            AccessIncident.objects.filter(recording=recording).select_related("execution__bundle").order_by("created_at", "id")
        )
        if any(incident.state in AccessIncident.OPEN_STATES for incident in incidents):
            return "skip:it has an open incident (active evidence)"
        already = set(
            AccessIncidentAction.objects.filter(
                incident__in=incidents, action=AccessIncidentAction.MEDIA_EXPIRED
            ).values_list("incident_id", flat=True)
        )
        pending = [incident for incident in incidents if incident.pk not in already]
        if not pending:
            return "skip:its file was already removed"
        reason = other_use(recording)
        if reason:
            return f"skip:{reason}"
        days = []
        for execution in {incident.execution_id: incident.execution for incident in incidents}.values():
            value = pinned_retention_days(execution)
            if value is None:
                return f"skip:execution {execution.id} pinned no evidence retention policy"
            days.append(value)
        retention = max(days)
        newest = max(incident.last_action_at for incident in incidents)
        if now - newest < timedelta(days=retention):
            return f"skip:the newest action ({newest.date().isoformat()}) is within the {retention}-day retention"
        if dry_run:
            return f"would remove the file under the {retention}-day retention ({len(pending)} incident(s))"
        with transaction.atomic():
            rows = list(AccessIncident.objects.select_for_update().filter(pk__in=[i.pk for i in pending]))
            if any(row.state in AccessIncident.OPEN_STATES for row in rows):
                return "skip:it has an open incident (active evidence)"
            acted_at = timezone.now()
            for row in rows:
                if row.actions.filter(action=AccessIncidentAction.MEDIA_EXPIRED).exists():
                    continue
                row.revision += 1
                row.last_action_at = acted_at
                row.save(update_fields=("revision", "last_action_at", "updated_at"))
                AccessIncidentAction.objects.create(
                    incident=row,
                    action=AccessIncidentAction.MEDIA_EXPIRED,
                    from_state=row.state,
                    to_state=row.state,
                    revision=row.revision,
                    actor=None,
                    acted_at=acted_at,
                    payload={"retention_days": retention, "recording_id": str(recording.id)},
                )
            if recording.storage_key:
                queue_cleanup(recording.storage_key)
        return f"file removed under the {retention}-day retention ({len(rows)} incident(s) marked)"
