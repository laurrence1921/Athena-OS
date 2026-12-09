"""Load the five Junction Zero brief scenarios into the current ATHENA_DATA_HOME.

Creates (or reuses) a demo user, copies the simulated clips from ``media/clips/`` into the media layout the app
reads, and loads ``projects/fixtures/junction_demo.json``: the two-camera match sets, calibrations, queue and
forecast analyses, access incidents with their review history, recommendations, decisions and verifications that
the operator dashboard and incident review show. Nothing is processed: no PyTorch, FFmpeg or long pipeline run.

Safe to run again: rows are updated in place and files already present are kept. ``--reset`` first removes the
demo rows (never the demo user or other data) and re-copies the clips.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import serializers
from django.core.files.base import File
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

DEFAULT_FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "junction_demo.json"
DEFAULT_CLIPS = Path(settings.BASE_DIR).parent / "media" / "clips"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Command(BaseCommand):
    help = "Load the five Junction Zero demo scenarios and a demo user into the current ATHENA_DATA_HOME."

    def add_arguments(self, parser):
        parser.add_argument("--username", default="junction-demo", help="Demo user name (default: junction-demo).")
        parser.add_argument("--password", help="Password for the demo user. Without it a random one is generated "
                                               "and printed once when the user is created.")
        parser.add_argument("--reset", action="store_true", help="Remove the demo rows first, then load them again.")
        parser.add_argument("--clips", default=str(DEFAULT_CLIPS), help="Folder with the recorded clips "
                                                                       "(default: media/clips in the repository).")
        parser.add_argument("--fixture", default=str(DEFAULT_FIXTURE), help=argparse_help_fixture())

    def handle(self, *args, **options):
        fixture = Path(options["fixture"])
        clips = Path(options["clips"])
        if not fixture.is_file():
            raise CommandError(f"Fixture not found: {fixture}")
        if not clips.is_dir():
            raise CommandError(f"Clips folder not found: {clips} (run from a full clone, or pass --clips).")
        payload = json.loads(fixture.read_text(encoding="utf-8"))
        records = payload["records"]
        placeholder = payload["user_placeholder"]

        user, password = self._demo_user(options["username"], options["password"])
        if options["reset"]:
            self._reset(records)
        copied = self._copy_media(records, clips)
        with transaction.atomic():
            self._load(records, placeholder, user.pk)
            connection.check_constraints()
        self.stdout.write(self.style.SUCCESS(
            f"Loaded {len(records)} rows ({len(payload['scenarios'])} scenarios, {copied} video files copied)."))
        if password:
            self.stdout.write(f"Demo user: {user.get_username()}   password (shown once): {password}")
        elif options["password"]:
            self.stdout.write(f"Demo user: {user.get_username()} (password as given)")
        else:
            self.stdout.write(f"Demo user: {user.get_username()} (existing password unchanged)")
        self.stdout.write("Sign in at /login/, then open /junction/recorded and /junction/feeds.")

    def _demo_user(self, username, password):
        User = get_user_model()
        user = User.objects.filter(**{User.USERNAME_FIELD: username}).first()
        shown = None
        if user is None:
            shown = None if password else secrets.token_urlsafe(12)  # only a generated password is ever printed
            user = User.objects.create_user(**{User.USERNAME_FIELD: username}, password=password or shown)
            self.stdout.write(f"Created user {username}.")
        elif password:
            user.set_password(password)
            user.save(update_fields=["password"])
        return user, shown

    def _load(self, records, placeholder, user_pk):
        user_label = get_user_model()._meta.label_lower
        from django.apps import apps

        user_fields = {}
        for record in records:
            model = apps.get_model(record["model"])
            names = user_fields.get(model)
            if names is None:
                names = user_fields[model] = [
                    f.name for f in model._meta.concrete_fields
                    if f.is_relation and f.related_model is not None and f.related_model._meta.label_lower == user_label
                ]
            for name in names:
                if record["fields"].get(name) == placeholder:
                    record["fields"][name] = user_pk
        # DeserializedObject.save() writes the row as stored (raw), so frozen, guarded and append-only rows that
        # exist already are updated in place and every original timestamp is kept.
        for item in serializers.deserialize("python", records):
            item.save()

    def _reset(self, records):
        from django.apps import apps

        by_model = {}
        for record in records:
            by_model.setdefault(record["model"], []).append(record["pk"])
        with transaction.atomic(), connection.cursor() as cursor:
            quote = connection.ops.quote_name
            for label in reversed(list(by_model)):
                model = apps.get_model(label)
                pk_field = model._meta.pk
                ids = [pk_field.get_db_prep_value(pk_field.to_python(pk), connection) for pk in by_model[label]]
                for start in range(0, len(ids), 500):
                    chunk = ids[start:start + 500]
                    marks = ",".join(["%s"] * len(chunk))
                    for field in model._meta.many_to_many:
                        through = field.remote_field.through._meta
                        cursor.execute(f"DELETE FROM {quote(through.db_table)} WHERE "
                                       f"{quote(field.m2m_column_name())} IN ({marks})", chunk)
                    cursor.execute(f"DELETE FROM {quote(model._meta.db_table)} WHERE "
                                   f"{quote(pk_field.column)} IN ({marks})", chunk)
        self.stdout.write("Removed the demo rows.")

    def _copy_media(self, records, clips: Path) -> int:
        copied = 0
        for record in records:
            if record["model"] != "projects.operationsourcerecording":
                continue
            fields = record["fields"]
            source = clips / fields["filename"]
            if not source.is_file():
                raise CommandError(f"Missing clip {source.name} in {clips}.")
            key = fields["storage_key"]
            if default_storage.exists(key):
                if default_storage.size(key) == fields["size_bytes"]:
                    continue
                default_storage.delete(key)
            if _sha256(source) != fields["sha256"]:
                raise CommandError(f"{source.name} does not match the checksum the demo data was built from.")
            with source.open("rb") as handle:
                saved = default_storage.save(key, File(handle))
            if saved != key:
                raise CommandError(f"Storage saved {key} as {saved}.")
            copied += 1
        return copied


def argparse_help_fixture() -> str:
    return "Fixture JSON (default: projects/fixtures/junction_demo.json)."
