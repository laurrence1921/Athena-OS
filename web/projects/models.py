from __future__ import annotations

import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

MODALITY_CHOICES = [
    ("image", "Image"),
    ("video", "Video"),
    ("audio", "Audio"),
    ("speech", "Speech"),
    ("text", "Text / documents"),
    ("table", "Tables"),
    ("time_series", "Time series"),
    ("depth", "Depth"),
    ("point_cloud", "Point cloud"),
    ("custom", "Custom modality"),
]


class Project(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    modality = models.CharField(max_length=32, choices=MODALITY_CHOICES)
    custom_modality = models.CharField(max_length=80, blank=True)
    task = models.CharField(max_length=120)
    # The recipe key the project was created with (see projects.tasks). Null for projects made
    # before recipes existed and for callers that did not pick one; ``task`` above stays the
    # human-readable text. Read-only after creation.
    recipe = models.CharField(max_length=64, null=True, blank=True)
    labels = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self) -> str:
        return self.name


class Asset(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="assets")
    filename = models.CharField(max_length=255)
    storage_key = models.CharField(max_length=500, unique=True)
    content_type = models.CharField(max_length=32)
    sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveBigIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    # Modality-specific facts the plugin's validate_upload found (duration and sample rate for
    # audio, a column summary for tables, ...). Images keep width/height as columns and store
    # nothing here. Served merged into the asset list response.
    metadata = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "id")

    def __str__(self) -> str:
        return self.filename


class AssetAnnotation(models.Model):
    """A generic annotation on one asset, for modalities whose labels are not boxes.

    Mirrors BoxAnnotation's semantics: ``origin`` manual/model, ``status`` accepted/suggested,
    write-once data (edited data replaces the row through the same PATCH review flow the box
    endpoints use), and suggested rows never count as ground truth. Image projects keep using
    BoxAnnotation exactly as before; ``kind`` is the recipe's ``annotation_kind`` slug and
    ``data`` is whatever the modality plugin's ``validate_annotation`` normalized.
    """

    ORIGIN_MANUAL, ORIGIN_MODEL = "manual", "model"
    ORIGIN_CHOICES = [(ORIGIN_MANUAL, "Entered by a person"), (ORIGIN_MODEL, "Proposed by a model")]
    STATUS_ACCEPTED, STATUS_SUGGESTED = "accepted", "suggested"
    STATUS_CHOICES = [(STATUS_ACCEPTED, "Accepted"), (STATUS_SUGGESTED, "Needs review")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="asset_annotations")
    kind = models.CharField(max_length=64)
    data = models.JSONField()
    origin = models.CharField(max_length=16, choices=ORIGIN_CHOICES, default=ORIGIN_MANUAL)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_ACCEPTED)
    confidence = models.FloatField(null=True, blank=True)
    model_name = models.CharField(max_length=200, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    # Who entered a manual annotation. Never exposed in the annotation API.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(origin="model") | models.Q(status="accepted"),
                name="assetannotation_manual_is_accepted",
            ),
        )

    def __str__(self) -> str:
        return f"{self.kind}:{self.asset_id}"


class AutoLabelJob(models.Model):
    """A queued request to propose boxes for one image or a whole project."""

    QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED = (
        "queued",
        "running",
        "succeeded",
        "failed",
        "cancelled",
    )
    STATUS_CHOICES = [
        (QUEUED, "Queued"),
        (RUNNING, "Running"),
        (SUCCEEDED, "Finished"),
        (FAILED, "Failed"),
        (CANCELLED, "Cancelled"),
    ]
    ACTIVE_STATUSES = (QUEUED, RUNNING)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="autolabel_jobs")
    asset = models.ForeignKey(Asset, null=True, blank=True, on_delete=models.CASCADE, related_name="autolabel_jobs")
    only_unlabeled = models.BooleanField(default=True)
    min_confidence = models.FloatField(default=0.45)
    max_boxes = models.PositiveSmallIntegerField(default=20)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=QUEUED)
    cancel_requested = models.BooleanField(default=False)
    model_name = models.CharField(max_length=200, blank=True)
    total_assets = models.PositiveIntegerField(default=0)
    processed_assets = models.PositiveIntegerField(default=0)
    boxes_proposed = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = (
            models.UniqueConstraint(
                fields=("project",),
                condition=models.Q(status__in=("queued", "running")),
                name="autolabeljob_one_active_per_project",
            ),
        )

    def __str__(self) -> str:
        return f"{self.project_id}:{self.status}"


# Edge-flush boxes (x + width == 1) are valid, but SQLite evaluates the bounds checks in floating point,
# where 1 - width can land a hair below x. Allow a slack far below the stored precision (8 decimals),
# so rounding never refuses a flush box while a box one stored step past the edge is still refused.
BOX_EDGE_LIMIT = Decimal("1.000000001")


class BoxAnnotation(models.Model):
    ORIGIN_MANUAL, ORIGIN_MODEL = "manual", "model"
    ORIGIN_CHOICES = [(ORIGIN_MANUAL, "Drawn by a person"), (ORIGIN_MODEL, "Proposed by a model")]
    STATUS_ACCEPTED, STATUS_SUGGESTED = "accepted", "suggested"
    STATUS_CHOICES = [(STATUS_ACCEPTED, "Accepted"), (STATUS_SUGGESTED, "Needs review")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="annotations")
    label = models.CharField(max_length=120)
    origin = models.CharField(max_length=16, choices=ORIGIN_CHOICES, default=ORIGIN_MANUAL)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_ACCEPTED)
    confidence = models.FloatField(null=True, blank=True)
    model_name = models.CharField(max_length=200, blank=True)
    job = models.ForeignKey(AutoLabelJob, null=True, blank=True, on_delete=models.SET_NULL, related_name="annotations")
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    # Who drew a manual box. Never exposed in the annotation API; exports carry it only as an opaque id.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    x = models.DecimalField(max_digits=12, decimal_places=8)
    y = models.DecimalField(max_digits=12, decimal_places=8)
    width = models.DecimalField(max_digits=12, decimal_places=8)
    height = models.DecimalField(max_digits=12, decimal_places=8)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(origin="model") | models.Q(status="accepted"),
                name="boxannotation_manual_is_accepted",
            ),
            models.CheckConstraint(
                condition=models.Q(x__gte=0) & models.Q(x__lte=models.Value(BOX_EDGE_LIMIT) - models.F("width")),
                name="boxannotation_x_bounds",
            ),
            models.CheckConstraint(
                condition=models.Q(y__gte=0) & models.Q(y__lte=models.Value(BOX_EDGE_LIMIT) - models.F("height")),
                name="boxannotation_y_bounds",
            ),
            models.CheckConstraint(
                condition=models.Q(width__gt=0) & models.Q(width__lte=1),
                name="boxannotation_positive_width",
            ),
            models.CheckConstraint(
                condition=models.Q(height__gt=0) & models.Q(height__lte=1),
                name="boxannotation_positive_height",
            ),
        )

    def __str__(self) -> str:
        return self.label


class _FrozenQuerySet(models.QuerySet):
    """Dataset snapshots are write-once: bulk updates are refused as well as ``save()``."""

    def update(self, **kwargs):
        raise ValueError("Dataset versions are immutable; create a new version instead.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValueError("Dataset versions are immutable; create a new version instead.")

    def delete(self):
        raise ValueError("Dataset versions cannot be deleted one by one; delete the project instead.")


class _FrozenModel(models.Model):
    objects = _FrozenQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Dataset versions are immutable; create a new version instead.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Dataset versions cannot be deleted one by one; delete the project instead.")


class DatasetVersion(_FrozenModel):
    """An immutable, numbered snapshot of the reviewed (accepted) boxes in a project."""

    READY = "ready"
    STATUS_CHOICES = [(READY, "Ready")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="dataset_versions")
    version = models.PositiveIntegerField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Set explicitly (not auto_now_add) because the timestamp is part of the hashed manifest.
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    label_names = models.JSONField(default=list)
    image_count = models.PositiveIntegerField(default=0)
    box_count = models.PositiveIntegerField(default=0)
    excluded_suggested_count = models.PositiveIntegerField(default=0)
    excluded_image_count = models.PositiveIntegerField(default=0)
    split_config = models.JSONField(default=dict)
    manifest = models.JSONField(default=dict)
    manifest_sha256 = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=READY)
    # The ONE field of a frozen version that may change after creation (see ``mark_incomplete``).
    # Empty means complete. Once non-empty it is never cleared: it records, append-only, that
    # pictures were permanently deleted from the project after this version was frozen.
    # It is not part of the manifest, so the manifest stays verifiable against its checksum.
    incomplete_reason = models.TextField(blank=True, default="")

    MUTABLE_FIELDS = ("incomplete_reason",)

    class Meta:
        ordering = ("-version",)
        constraints = (models.UniqueConstraint(fields=("project", "version"), name="datasetversion_unique_number"),)

    def __str__(self) -> str:
        return f"{self.project_id} v{self.version}"

    @property
    def is_incomplete(self) -> bool:
        return bool(self.incomplete_reason)

    @classmethod
    def mark_incomplete(cls, version_id, note: str) -> None:
        """Append ``note`` to the version's incomplete reason. The only sanctioned write to a frozen row.

        It goes through a plain ``QuerySet`` on purpose (the model's own manager refuses every
        update) and touches only ``incomplete_reason``; nothing can clear or rewrite earlier text.
        """
        from django.db import transaction

        plain = models.QuerySet(model=cls)
        with transaction.atomic():
            current = plain.select_for_update().filter(pk=version_id).values_list("incomplete_reason", flat=True).get()
            plain.filter(pk=version_id).update(incomplete_reason=f"{current}\n{note}" if current else note)


class DatasetImage(_FrozenModel):
    """One image frozen into a version. ``asset`` may go null if the source image is deleted later."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    version = models.ForeignKey(DatasetVersion, on_delete=models.CASCADE, related_name="images")
    asset = models.ForeignKey(Asset, null=True, on_delete=models.SET_NULL, related_name="+")
    asset_uuid = models.UUIDField()
    filename = models.CharField(max_length=255)
    storage_key = models.CharField(max_length=500)
    content_type = models.CharField(max_length=32)
    sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveBigIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    split = models.CharField(max_length=8)

    class Meta:
        ordering = ("sha256", "asset_uuid")


class DatasetEntry(_FrozenModel):
    """One non-image asset frozen into a version, with its accepted annotation verbatim.

    The generic-modality twin of :class:`DatasetImage` + :class:`DatasetBox` in one row: a modality
    whose labels are not boxes (a sound clip's class, a form field's transcript, ...) freezes one
    entry per asset, carrying the plugin-normalized annotation ``data`` and its primary ``label``
    (the project label the annotation names, or "" when the data has no single label). Image
    projects never write these rows.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    version = models.ForeignKey(DatasetVersion, on_delete=models.CASCADE, related_name="entries")
    asset = models.ForeignKey(Asset, null=True, on_delete=models.SET_NULL, related_name="+")
    asset_uuid = models.UUIDField()
    filename = models.CharField(max_length=255)
    storage_key = models.CharField(max_length=500)
    sha256 = models.CharField(max_length=64)
    split = models.CharField(max_length=8)
    label = models.CharField(max_length=120, blank=True, default="")
    annotation = models.JSONField()

    class Meta:
        ordering = ("sha256", "asset_uuid")


class DatasetBox(_FrozenModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    image = models.ForeignKey(DatasetImage, on_delete=models.CASCADE, related_name="boxes")
    source_annotation_id = models.UUIDField()
    label = models.CharField(max_length=120)
    origin = models.CharField(max_length=16)
    model_name = models.CharField(max_length=200, blank=True)
    confidence = models.FloatField(null=True, blank=True)
    # Plain integers (not FKs): the snapshot must survive user deletion and stays opaque in exports.
    created_by_id_snapshot = models.IntegerField(null=True, blank=True)
    reviewed_by_id_snapshot = models.IntegerField(null=True, blank=True)
    x = models.DecimalField(max_digits=12, decimal_places=8)
    y = models.DecimalField(max_digits=12, decimal_places=8)
    width = models.DecimalField(max_digits=12, decimal_places=8)
    height = models.DecimalField(max_digits=12, decimal_places=8)

    class Meta:
        ordering = ("source_annotation_id",)


# --- Training runs, model versions and the audit trail ----------------------------------


class _GuardedQuerySet(models.QuerySet):
    """Refuses bulk updates that touch a model's ``IMMUTABLE_FIELDS``."""

    def update(self, **kwargs):
        touched = set(kwargs) & set(getattr(self.model, "IMMUTABLE_FIELDS", ()))
        if touched:
            raise ValueError(f"{self.model.__name__} fields are immutable: {', '.join(sorted(touched))}.")
        return super().update(**kwargs)


class _GuardedModel(models.Model):
    """Rows that change state over time, but whose defining facts are write-once."""

    IMMUTABLE_FIELDS: tuple[str, ...] = ()
    objects = _GuardedQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding and self.IMMUTABLE_FIELDS:
            attnames = [self._meta.get_field(name).attname for name in self.IMMUTABLE_FIELDS]
            stored = type(self).objects.filter(pk=self.pk).values(*attnames).first()
            if stored is not None and any(stored[name] != getattr(self, name) for name in attnames):
                raise ValueError(f"{type(self).__name__} is immutable in: {', '.join(self.IMMUTABLE_FIELDS)}.")
        super().save(*args, **kwargs)


class _AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValueError("This record is append-only and cannot be changed.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValueError("This record is append-only and cannot be changed.")

    def delete(self):
        raise ValueError("This record is append-only and cannot be deleted.")

    def _raw_delete(self, using):
        # The fast path under delete() and cascades: it would empty the table without calling delete().
        raise ValueError("This record is append-only and cannot be deleted.")

    def bulk_create(self, objs, *args, update_conflicts=False, **kwargs):
        # Adding rows is the point; an upsert would rewrite one that exists.
        if update_conflicts:
            raise ValueError("This record is append-only and cannot be changed.")
        return super().bulk_create(objs, *args, update_conflicts=update_conflicts, **kwargs)


class _AppendOnlyModel(models.Model):
    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("This record is append-only and cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("This record is append-only and cannot be deleted.")


class TrainingRun(_GuardedModel):
    """One request to train a model on one frozen dataset version."""

    QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED = "queued", "running", "succeeded", "failed", "cancelled"
    STATUS_CHOICES = [
        (QUEUED, "Queued"),
        (RUNNING, "Running"),
        (SUCCEEDED, "Finished"),
        (FAILED, "Failed"),
        (CANCELLED, "Cancelled"),
    ]
    ACTIVE_STATUSES = (QUEUED, RUNNING)
    IMMUTABLE_FIELDS = ("project", "dataset_version", "backend", "config", "config_sha256", "dataset_manifest_sha256")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="training_runs")
    dataset_version = models.ForeignKey(DatasetVersion, on_delete=models.RESTRICT, related_name="training_runs")
    dataset_manifest_sha256 = models.CharField(max_length=64)
    backend = models.CharField(max_length=80)
    # What was being learned: the recipe key (see projects.tasks). Null means the vision recipe
    # ("vision-detection"), which every run created before recipes existed belongs to.
    task = models.CharField(max_length=64, null=True, blank=True)
    # The annotation style the run's labels use ("boxes" for vision, ...). Same defaulting rule.
    annotation_kind = models.CharField(max_length=64, null=True, blank=True)
    config = models.JSONField(default=dict)
    config_sha256 = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=QUEUED)
    cancel_requested = models.BooleanField(default=False)
    progress = models.FloatField(default=0.0)
    logs = models.TextField(blank=True)
    error = models.TextField(blank=True)
    metrics = models.JSONField(default=dict)
    runtime_info = models.JSONField(default=dict)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = (
            models.UniqueConstraint(
                fields=("project",),
                condition=models.Q(status__in=("queued", "running")),
                name="trainingrun_one_active_per_project",
            ),
        )

    def __str__(self) -> str:
        return f"{self.project_id}:{self.backend}:{self.status}"


class ModelVersion(_GuardedModel):
    """A trained (or imported) model. ``stage`` only moves forward through human-confirmed steps."""

    CANDIDATE, STAGED, APPROVED, RETIRED = "candidate", "staged", "approved", "retired"
    STAGE_CHOICES = [
        (CANDIDATE, "Candidate"),
        (STAGED, "Staged for review"),
        (APPROVED, "Approved"),
        (RETIRED, "Retired"),
    ]
    IMMUTABLE_FIELDS = (
        "project",
        "training_run",
        "backend",
        "version",
        "artifact_path",
        "artifact_sha256",
        "artifact_size_bytes",
        "label_names",
        "evaluation",
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="model_versions")
    version = models.PositiveIntegerField()
    training_run = models.ForeignKey(
        TrainingRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="model_versions"
    )
    backend = models.CharField(max_length=80)
    # The recipe key this model was trained for (see projects.tasks). Null = the vision recipe.
    task = models.CharField(max_length=64, null=True, blank=True)
    # Relative to the data home; never shown to API clients.
    artifact_path = models.CharField(max_length=500)
    artifact_sha256 = models.CharField(max_length=64)
    artifact_size_bytes = models.PositiveBigIntegerField(default=0)
    label_names = models.JSONField(default=list)
    # Modality-defined JSON: the evaluation evidence the recipe's backend recorded (for vision,
    # the box-detection report built by projects.training.report; another modality stores its
    # own numbers, with "available" plus a plain-language "reason" when there are none). Readers
    # must treat it as opaque and use defensive access; results pages fall back to plain
    # "see the evaluation report" answers for shapes they do not understand.
    evaluation = models.JSONField(default=dict)
    stage = models.CharField(max_length=16, choices=STAGE_CHOICES, default=CANDIDATE)
    staged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    staged_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_note = models.TextField(blank=True)
    retired_at = models.DateTimeField(null=True, blank=True)
    previous_approved = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="superseded_by"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version",)
        constraints = (
            models.UniqueConstraint(fields=("project", "version"), name="modelversion_unique_number"),
            models.UniqueConstraint(
                fields=("project",),
                condition=models.Q(stage="approved"),
                name="modelversion_one_approved_per_project",
            ),
        )

    def __str__(self) -> str:
        return f"{self.project_id} model v{self.version} ({self.stage})"


class ModelEvent(_AppendOnlyModel):
    """Audit row for run creation/outcome and every model stage transition. Never edited or deleted."""

    id = models.BigAutoField(primary_key=True)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="model_events")
    model_version = models.ForeignKey(ModelVersion, null=True, on_delete=models.CASCADE, related_name="events")
    training_run = models.ForeignKey(TrainingRun, null=True, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=32)
    from_state = models.CharField(max_length=16, blank=True)
    to_state = models.CharField(max_length=16, blank=True)
    note = models.TextField(blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    actor_id_snapshot = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ("id",)


# --- Inference apps, observations and operator feedback ------------------------------------


class InferenceApp(models.Model):
    """An operator-configured screen that runs one *approved* model version on uploaded images."""

    ACTIVE, ARCHIVED = "active", "archived"
    STATUS_CHOICES = [(ACTIVE, "Active"), (ARCHIVED, "Archived")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="inference_apps")
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=80, unique=True)
    model_version = models.ForeignKey(ModelVersion, on_delete=models.RESTRICT, related_name="inference_apps")
    config = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=ACTIVE)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")

    def __str__(self) -> str:
        return self.slug


class ObservationRecord(_GuardedModel):
    """One uploaded image and what one exact model version predicted for it."""

    QUEUED, RUNNING, SUCCEEDED, FAILED = "queued", "running", "succeeded", "failed"
    STATUS_CHOICES = [(QUEUED, "Queued"), (RUNNING, "Running"), (SUCCEEDED, "Finished"), (FAILED, "Failed")]
    IMMUTABLE_FIELDS = (
        "app",
        "model_version",
        "image_key",
        "image_sha256",
        "content_type",
        "size_bytes",
        "width",
        "height",
        "config_snapshot",
        "created_by",
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    app = models.ForeignKey(InferenceApp, on_delete=models.CASCADE, related_name="observations")
    model_version = models.ForeignKey(ModelVersion, on_delete=models.RESTRICT, related_name="observations")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=QUEUED)
    image_key = models.CharField(max_length=500)
    image_sha256 = models.CharField(max_length=64)
    filename = models.CharField(max_length=255, blank=True)
    content_type = models.CharField(max_length=32)
    size_bytes = models.PositiveBigIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    # The app configuration in force when the image was submitted; results are always read against it.
    config_snapshot = models.JSONField(default=dict)
    predictions = models.JSONField(default=list)
    error = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self) -> str:
        return f"{self.app_id}:{self.status}"


class FeedbackRecord(_AppendOnlyModel):
    """A person's verdict on one prediction (or a missed object). Immutable; never touches the model."""

    TRUE_POSITIVE, FALSE_POSITIVE, FALSE_NEGATIVE = "true_positive", "false_positive", "false_negative"
    VERDICT_CHOICES = [
        (TRUE_POSITIVE, "Correct detection"),
        (FALSE_POSITIVE, "Wrong detection"),
        (FALSE_NEGATIVE, "Missed object"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    observation = models.ForeignKey(ObservationRecord, on_delete=models.CASCADE, related_name="feedback")
    # None means "the model missed this" (verdict false_negative).
    prediction_index = models.PositiveIntegerField(null=True, blank=True)
    label = models.CharField(max_length=120, blank=True)
    box = models.JSONField(null=True, blank=True)
    verdict = models.CharField(max_length=16, choices=VERDICT_CHOICES)
    note = models.TextField(blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    decided_by_snapshot = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ("created_at", "id")


class ReviewDecision(_AppendOnlyModel):
    """A person's overall decision about one observation (confirm / reject / needs a second look)."""

    CONFIRM, REJECT, SECOND_LOOK = "confirm", "reject", "needs_second_look"
    DECISION_CHOICES = [(CONFIRM, "Confirm"), (REJECT, "Reject"), (SECOND_LOOK, "Needs a second look")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    observation = models.ForeignKey(ObservationRecord, on_delete=models.CASCADE, related_name="decisions")
    decision = models.CharField(max_length=24, choices=DECISION_CHOICES)
    note = models.TextField(blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    decided_by_snapshot = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ("created_at", "id")


class FeedbackImport(_AppendOnlyModel):
    """The record that one check-screen observation was copied into the project as a reviewable picture.

    One row per observation, ever (the unique constraint is what makes importing idempotent and safe against
    two people pressing the button at once). Never edited or deleted. It is the provenance of the picture and
    its Needs-review boxes: observation -> model version (id and artifact checksum) -> picture -> boxes.

    The picture and the model are kept as plain text as well as links: if the picture is deleted later the
    link goes empty (like ``DatasetImage.asset``) and the text still says what it was. Nothing here points at
    a model version, run or dataset with a real foreign key, so this table can never hold one back.
    People appear as an opaque ``u<id>`` plus the role they held, never as a name.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="feedback_imports")
    observation = models.ForeignKey(ObservationRecord, on_delete=models.CASCADE, related_name="feedback_imports")
    observation_ref = models.CharField(max_length=36)
    asset = models.ForeignKey(Asset, null=True, blank=True, on_delete=models.SET_NULL, related_name="feedback_imports")
    asset_ref = models.CharField(max_length=36, blank=True)
    model_version_ref = models.CharField(max_length=36)
    model_version_number = models.PositiveIntegerField()
    artifact_sha256 = models.CharField(max_length=64)
    image_sha256 = models.CharField(max_length=64)
    # How many detections the operator called right / wrong and how many missed objects they reported.
    kinds = models.JSONField(default=dict)
    boxes_created = models.PositiveIntegerField(default=0)
    missed_without_box = models.PositiveIntegerField(default=0)
    # Boxes that were not made, and why: [{"reason": "label_not_in_project", "label": ..., "kind": ...}, ...]
    skipped = models.JSONField(default=list)
    # Ids (as text) of the Needs-review boxes made; they may be edited or removed later, the ids stay.
    annotation_ids = models.JSONField(default=list)
    imported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    imported_by_ref = models.CharField(max_length=24, blank=True)  # "u3"
    imported_by_role = models.CharField(max_length=16, blank=True)  # the role held at the time
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = (models.UniqueConstraint(fields=("observation",), name="feedbackimport_one_per_observation"),)

    def __str__(self) -> str:
        return f"{self.observation_ref} -> {self.asset_ref or 'removed picture'}"


# --- Dataset export audit ------------------------------------------------------------------


class ExportEvent(_AppendOnlyModel):
    """One row per dataset export attempt, successful or not. Never edited or deleted."""

    id = models.BigAutoField(primary_key=True)
    version = models.ForeignKey(DatasetVersion, on_delete=models.CASCADE, related_name="export_events")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    user_id_snapshot = models.IntegerField(null=True, blank=True)
    format = models.CharField(max_length=16, blank=True)
    # Bytes actually streamed to the client (0 when refused before streaming started).
    bytes_sent = models.PositiveBigIntegerField(default=0)
    success = models.BooleanField(default=False)
    status_code = models.PositiveSmallIntegerField(default=200)
    error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ("-id",)

    def __str__(self) -> str:
        return f"{self.version_id} {self.format} {'ok' if self.success else 'failed'}"


# --- Access roles: per-project assignments and the record of every change -------------------

ROLE_CHOICES = [
    ("viewer", "Viewer"),
    ("labeler", "Labeler"),
    ("trainer", "Trainer"),
    ("approver", "Approver"),
]


class ProjectRole(models.Model):
    """A role given to one person on one project. It replaces their console-wide role *for that project*."""

    id = models.BigAutoField(primary_key=True)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="role_assignments")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="athena_project_roles")
    role = models.CharField(max_length=16, choices=ROLE_CHOICES)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("project_id", "user_id")
        constraints = (
            models.UniqueConstraint(fields=("project", "user"), name="projectrole_one_per_person_and_project"),
        )

    def __str__(self) -> str:
        return f"{self.user_id}:{self.project_id}:{self.role}"


class RoleChange(_AppendOnlyModel):
    """One row for every change of who holds which role. Never edited or deleted.

    Names are not stored: people are kept as an opaque id (``u3``) and a link that is cleared if the
    account is deleted, projects as an id and the name they had at the time.
    """

    CONSOLE, PROJECT = "console", "project"
    SCOPE_CHOICES = [(CONSOLE, "Whole console"), (PROJECT, "One project")]
    VIA_SCREEN, VIA_COMMAND, VIA_OTHER = "screen", "command", "other"
    VIA_CHOICES = [
        (VIA_SCREEN, "Access screen"),
        (VIA_COMMAND, "athena_roles command"),
        (VIA_OTHER, "Another tool"),
    ]

    id = models.BigAutoField(primary_key=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False, db_index=True)
    scope = models.CharField(max_length=8, choices=SCOPE_CHOICES)
    via = models.CharField(max_length=8, choices=VIA_CHOICES)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    actor_ref = models.CharField(max_length=24, blank=True)  # "u3", or "" when no signed-in person did it
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    user_ref = models.CharField(max_length=24)
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    project_ref = models.CharField(max_length=36, blank=True)
    project_name = models.CharField(max_length=120, blank=True)
    before = models.CharField(max_length=16, blank=True)  # "" = no role of this kind
    after = models.CharField(max_length=16, blank=True)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ("-id",)
        indexes = (models.Index(fields=("project_ref", "-id")), models.Index(fields=("user_ref", "-id")))

    def __str__(self) -> str:
        return f"{self.user_ref} {self.scope} {self.before or '-'} -> {self.after or '-'}"


class ConsoleSetting(models.Model):
    """A console-wide switch an administrator can change without touching the server's environment.

    One row per setting, ``key`` being the name. No row means "never set in the console": the environment (or
    the built-in default) decides. Only :mod:`projects.console_settings` writes here, and every change it makes
    also writes a :class:`ConsoleSettingEvent`.
    """

    key = models.CharField(max_length=64, primary_key=True)
    value = models.CharField(max_length=16)  # "on" or "off"
    updated_at = models.DateTimeField(default=timezone.now)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ("key",)

    def __str__(self) -> str:
        return f"{self.key}={self.value}"


class ConsoleSettingEvent(_AppendOnlyModel):
    """One row for every change of a console setting. Never edited or deleted.

    Like :class:`RoleChange`, no names are stored: the person is an opaque id (``u3``) plus the role they
    held at the time, with a link that is cleared if the account is deleted.
    """

    id = models.BigAutoField(primary_key=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False, db_index=True)
    key = models.CharField(max_length=64)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    actor_ref = models.CharField(max_length=24, blank=True)  # "u3"
    actor_role = models.CharField(max_length=16, blank=True)  # "administrator" (a superuser) at the time
    before = models.CharField(max_length=16)  # what was in force: "on" or "off"
    before_source = models.CharField(max_length=16)  # where that came from: "console", "environment" or "default"
    after = models.CharField(max_length=16)
    terms_acknowledged = models.BooleanField(default=False)  # the licence tick, when turning something on
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ("-id",)
        indexes = (models.Index(fields=("key", "-id")),)

    def __str__(self) -> str:
        return f"{self.key} {self.before} -> {self.after}"


class AIConnection(models.Model):
    """A person's own vision-language model: any OpenAI-compatible endpoint. One per person.

    With ``use_own`` off (or no row at all) that person's inspections use the built-in model from ``settings.VISION``.
    The API key is stored encrypted (``projects.vision.secrets``) and is never sent back to a browser.
    """

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ai_connection")
    use_own = models.BooleanField(default=False)
    label = models.CharField(max_length=80, blank=True)
    base_url = models.CharField(max_length=300, blank=True)
    model = models.CharField(max_length=160, blank=True)
    api_key_encrypted = models.TextField(blank=True)
    key_hint = models.CharField(max_length=8, blank=True)
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"{self.user_id} {self.base_url} {self.model}"


class Site(models.Model):
    """A user's private operational location; this stores no source credentials."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="operation_sites")
    name = models.CharField(max_length=120)
    timezone_name = models.CharField(max_length=64, default="UTC")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("name", "id")


class OperationSource(models.Model):
    """Private source metadata scoped to a site; connection and secret data are out of scope."""

    KIND_CHOICES = (
        ("recorded_video", "Recorded video"),
        ("camera", "Camera"),
        ("image_collection", "Image collection"),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="sources")
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=32, choices=KIND_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("name", "id")


class SourceViewEstimate(models.Model):
    """The user-entered object-size estimate for one source's view (T12).

    How tall a person stands in the picture depends on scene depth no recording
    can reveal, so this is deliberately an *estimate the person who knows the
    view enters* — never something Athena claims to measure. Stored per source
    (editable, current-value, unlike the frozen view versions) with optional
    notes; view-health verdicts check it against plain limits and always show
    it as "entered by you".
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.ForeignKey(OperationSource, on_delete=models.CASCADE, related_name="view_estimates")
    # Typical person height as a share of the picture height, 1–100 percent.
    person_height_percent = models.FloatField(
        help_text="How tall a person stands in this view, as a share of the picture height "
        "(a user-entered estimate; Athena cannot measure it)."
    )
    notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-updated_at", "-id")
        constraints = (
            models.CheckConstraint(
                condition=Q(person_height_percent__gte=1) & Q(person_height_percent__lte=100),
                name="sourceviewestimate_percent_range",
            ),
        )


class SourceScaleReference(models.Model):
    """The versioned linear scale reference for one source-view version (T16).

    Two calibration points plus a real-world distance, stored against the exact
    immutable ``SourceViewVersion`` they were measured on, with their provenance
    (how the person measured it). The pixels-per-unit is derived on read from
    the view version's dimensions — never stored apart from them.

    Deliberately an approximation, and the limit travels with the number: a
    linear scale assumes the measured plane is roughly perpendicular to the
    camera and is only valid near the reference line. A perspective homography
    is out of scope. Rows follow the immutable-version pattern: changing a
    reference means recording a new one against the new view version.
    """

    UNIT_CHOICES = (
        ("m", "Metres"),
        ("cm", "Centimetres"),
        ("ft", "Feet"),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source_view_version = models.ForeignKey(
        "SourceViewVersion", on_delete=models.CASCADE, related_name="scale_references"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    point_a = models.JSONField(help_text="First calibration point, normalized [x, y] in 0-1.")
    point_b = models.JSONField(help_text="Second calibration point, normalized [x, y] in 0-1.")
    real_world_distance = models.FloatField(help_text="The real-world distance between the two points.")
    real_world_unit = models.CharField(max_length=8, choices=UNIT_CHOICES)
    provenance = models.CharField(max_length=500, help_text="How the reference was measured, in the measurer's words.")
    reference_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")


class Operation(models.Model):
    """A private operation explicitly bound to one site and one source."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="operations")
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name="operations")
    source = models.ForeignKey(OperationSource, on_delete=models.PROTECT, related_name="operations")
    name = models.CharField(max_length=120)
    is_private = models.BooleanField(default=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")


class SourceViewVersion(_FrozenModel):
    """Immutable capture orientation and dimensions for an operation source."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.ForeignKey(OperationSource, on_delete=models.PROTECT, related_name="view_versions")
    version = models.PositiveIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    configuration = models.JSONField()
    configuration_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version", "-id")
        constraints = (models.UniqueConstraint(fields=("source", "version"), name="sourceviewversion_unique_number"),)


class GeometryVersion(_FrozenModel):
    """Immutable operation geometry pinned to the exact source-view version it uses."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="geometry_versions")
    source_view_version = models.ForeignKey(
        SourceViewVersion, on_delete=models.PROTECT, related_name="geometry_versions"
    )
    version = models.PositiveIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    geometry = models.JSONField()
    geometry_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version", "-id")
        constraints = (models.UniqueConstraint(fields=("operation", "version"), name="geometryversion_unique_number"),)


class RecipeVersion(_FrozenModel):
    """Immutable versioned declaration of one recipe's executable rule parameters."""

    SUPPORTED_KEYS = ("people_counting", "vehicle_access")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="recipe_versions")
    recipe_key = models.CharField(max_length=64)
    version = models.PositiveIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    configuration = models.JSONField()
    configuration_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version", "-id")
        constraints = (models.UniqueConstraint(fields=("operation", "version"), name="recipeversion_unique_number"),)


class PolicyVersion(_FrozenModel):
    """Immutable versioned operation policy: retention and coverage thresholds."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="policy_versions")
    version = models.PositiveIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    configuration = models.JSONField()
    configuration_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version", "-id")
        constraints = (models.UniqueConstraint(fields=("operation", "version"), name="policyversion_unique_number"),)


class OperationModelBinding(_FrozenModel):
    """Immutable, server-verified binding of an operation to one exact model version.

    The binding record is the operation's model pin: it stores which model version was
    checked, the compatibility checks the server performed, and their results. It does
    not make the model run; nothing executes an operation yet.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="model_bindings")
    version = models.PositiveIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    model_version = models.ForeignKey("ModelVersion", on_delete=models.PROTECT, related_name="operation_bindings")
    compatibility = models.JSONField()
    compatibility_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version", "-id")
        constraints = (
            models.UniqueConstraint(fields=("operation", "version"), name="operationmodelbinding_unique_number"),
        )


class OperationScreenVersion(_FrozenModel):
    """Immutable versioned operation board layout; validated configuration only."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="screen_versions")
    version = models.PositiveIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    configuration = models.JSONField()
    configuration_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version", "-id")
        constraints = (
            models.UniqueConstraint(fields=("operation", "version"), name="operationscreenversion_unique_number"),
        )


class OperationReleaseBundle(_AppendOnlyModel):
    """Append-only release bundle assembled from one draft revision's verified pins.

    A bundle is a release candidate, not a publication: no endpoint activates or
    deactivates it. It stores its own full snapshot and digest, so later edits to the
    draft or its components cannot alter it. The PROTECT foreign keys intentionally
    refuse deleting a draft or operation that a bundle was built from.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="release_bundles")
    draft = models.ForeignKey("OperationDraft", on_delete=models.PROTECT, related_name="release_bundles")
    draft_revision = models.PositiveIntegerField()
    number = models.PositiveIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    snapshot = models.JSONField()
    snapshot_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-number", "-id")
        constraints = (
            models.UniqueConstraint(fields=("operation", "number"), name="operationreleasebundle_unique_number"),
        )


class OperationDraft(models.Model):
    """Private unpublished configuration, optionally bound to an operation; it does not produce results."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="operation_drafts")
    operation = models.ForeignKey("Operation", null=True, blank=True, on_delete=models.PROTECT, related_name="drafts")
    name = models.CharField(max_length=120)
    line = models.JSONField(null=True, blank=True)
    # Named four-corner bays (T17). Each bay carries a stable UUID chosen once at
    # creation, so a rename keeps its identity and history; the name is display text.
    bays = models.JSONField(
        default=list,
        blank=True,
        help_text="Named four-corner bays, each with a stable ID so renaming keeps its identity.",
    )
    reference_events = models.JSONField(default=list)
    # The component versions this draft currently builds on. Pins are recorded per revision
    # into the draft-version snapshot; they are configuration references, not a release.
    geometry_version = models.ForeignKey(
        GeometryVersion, null=True, blank=True, on_delete=models.PROTECT, related_name="drafts"
    )
    recipe_version = models.ForeignKey(
        RecipeVersion, null=True, blank=True, on_delete=models.PROTECT, related_name="drafts"
    )
    policy_version = models.ForeignKey(
        PolicyVersion, null=True, blank=True, on_delete=models.PROTECT, related_name="drafts"
    )
    model_binding = models.ForeignKey(
        OperationModelBinding, null=True, blank=True, on_delete=models.PROTECT, related_name="drafts"
    )
    screen_version = models.ForeignKey(
        OperationScreenVersion, null=True, blank=True, on_delete=models.PROTECT, related_name="drafts"
    )
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-updated_at", "-id")


class OperationDraftVersion(_GuardedModel):
    """Immutable snapshot of one saved draft revision; deleting the draft erases its snapshots too."""

    IMMUTABLE_FIELDS = ("draft", "revision", "created_by", "snapshot", "snapshot_sha256", "created_at")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    draft = models.ForeignKey(OperationDraft, on_delete=models.CASCADE, related_name="versions")
    revision = models.PositiveIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    snapshot = models.JSONField()
    snapshot_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-revision", "-id")
        constraints = (
            models.UniqueConstraint(fields=("draft", "revision"), name="operationdraftversion_unique_revision"),
        )


class OperationSourceRecording(models.Model):
    """A durable, whole-file recorded-video import attached to one source.

    Unlike a draft's throwaway test recording, this is durable source material:
    the file is preserved as-is (never reduced to sampled stills), and the row
    records its checksum, dimensions, duration, the container's own creation
    time when present, and the moment Athena ingested it. Nothing here decodes
    the recording into events; that is later, separate work.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.ForeignKey(OperationSource, on_delete=models.CASCADE, related_name="recordings")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    storage_key = models.CharField(max_length=500)
    filename = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    duration_seconds = models.FloatField()
    # The recording's own clock: MP4 creation_time when the container carries it (UTC), else null.
    captured_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")


class OperationExecution(models.Model):
    """One durable request to execute one release bundle against one source recording (T19).

    The web process only queues this row; worker processes claim it through a lease
    (``lease_owner`` plus ``lease_expires_at``) and run it outside any HTTP request. Every
    state change is a committed database write, so the row survives web exits, worker
    restarts and database restarts. Provenance columns freeze what will be executed: the
    bundle's own snapshot digest and the recording digest are copied at enqueue, so later
    edits cannot change what a queued execution references.
    """

    QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED = "queued", "running", "succeeded", "failed", "cancelled"
    STATUS_CHOICES = [
        (QUEUED, "Queued"),
        (RUNNING, "Running"),
        (SUCCEEDED, "Succeeded"),
        (FAILED, "Failed"),
        (CANCELLED, "Cancelled"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    bundle = models.ForeignKey(OperationReleaseBundle, on_delete=models.PROTECT, related_name="executions")
    recording = models.ForeignKey(
        OperationSourceRecording, on_delete=models.PROTECT, related_name="executions"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    # Provenance frozen at enqueue: the bundle's own snapshot digest and the recording's digest.
    bundle_sha256 = models.CharField(max_length=64)
    recording_sha256 = models.CharField(max_length=64)
    pins = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=QUEUED)
    cancel_requested = models.BooleanField(default=False)
    result = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    # The lease: which worker holds this execution, and until when. Null when queued or finished.
    lease_owner = models.CharField(max_length=120, blank=True, default="")
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    # T24 (bounded slice): durable stage progress. Empty for legacy/queued rows; never
    # evidence of full footage coverage or resumable inference — see executions.checkpoint_progress.
    progress_checkpoint = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = (models.Index(fields=("status", "created_at")),)

    def __str__(self) -> str:
        return f"{self.bundle_id}:{self.status}"


class OperationEvent(_AppendOnlyModel):
    """One committed operation event in the durable ledger (T23).

    The ledger is the single place operation events are committed: an immutable,
    append-only row per event, keyed by the execution that produced it plus a
    content-addressed identity (SHA-256 over the execution id, source, kind,
    session, timestamp and the payload's canonical JSON). A retry or replay that
    recomputes the same event finds the same identity and commits nothing new;
    two different payloads claiming the same event slot (same execution, source,
    kind, session and timestamp) are refused by the database, never merged.

    Pinned-version provenance is copied onto every row exactly as the execution
    froze it at enqueue (T19), so events stay queryable by release bundle
    digest, recording digest and geometry version even after the components
    move on: ``OperationEvent.objects.filter(recording_sha256=..., kind=...)``.

    What this model deliberately does NOT do: it stores no aggregates (counts
    are rebuilt from raw events by :mod:`projects.operations.ledger`), and its
    identity is scoped to one execution — the same real-world crossing executed
    by two different executions produces two rows, by design.
    """

    #: A recorded human reference crossing replayed from the release bundle.
    KIND_REFERENCE = "reference_crossing"
    #: A crossing derived from detector output (written by T25's episode work).
    KIND_DETECTOR = "detector_crossing"
    KIND_CHOICES = [
        (KIND_REFERENCE, "Reference crossing"),
        (KIND_DETECTOR, "Detector crossing"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    execution = models.ForeignKey(OperationExecution, on_delete=models.PROTECT, related_name="events")
    # Content-addressed identity over execution id, source, kind, session, timestamp and payload.
    identity_sha256 = models.CharField(max_length=64)
    kind = models.CharField(max_length=32, choices=KIND_CHOICES)
    # Which stream the event came from: the execution's recording ("recording:<id>"), a camera key, ...
    source = models.CharField(max_length=200)
    # T20 session number (1..N); 0 means "the whole recording", used by reference
    # events, which a human recorded against the recording as a whole rather
    # than against one timeline session.
    session = models.PositiveIntegerField()
    # The event's source timestamp, quantized to microseconds and zero-padded to
    # a fixed width so the string column sorts in true time order.
    timestamp = models.CharField(max_length=32)
    payload = models.JSONField()
    payload_sha256 = models.CharField(max_length=64)
    # Pinned versions, copied from the execution at commit time.
    bundle_sha256 = models.CharField(max_length=64)
    recording_sha256 = models.CharField(max_length=64)
    geometry_sha256 = models.CharField(max_length=64, blank=True, default="")
    committed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("session", "timestamp", "identity_sha256")
        constraints = (
            models.UniqueConstraint(fields=("execution", "identity_sha256"), name="operationevent_unique_identity"),
            models.UniqueConstraint(
                fields=("execution", "source", "kind", "session", "timestamp"),
                name="operationevent_unique_slot",
            ),
        )
        indexes = (
            models.Index(fields=("execution", "kind", "session")),
            models.Index(fields=("recording_sha256", "kind")),
            models.Index(fields=("geometry_sha256",)),
        )

    def __str__(self) -> str:
        return f"{self.kind}:{self.identity_sha256[:12]}"


class OperationLearningExample(models.Model):
    """One event-linked learning example or verified negative for an operation (T33).

    Examples are the deliberate bridge from diagnosis (T32) into review queues (T34)
    and dataset splits (T35). Every row keeps recording/time/site provenance and only
    authorized evidence references (no raw media bytes, no credentials). Selections are
    content-addressed so capture retries and re-diagnoses do not invent duplicates.
    Explicitly verified negatives (empty entrance, empty bay) are first-class rows —
    never inferred merely from a silent frame.
    """

    POLARITY_POSITIVE, POLARITY_NEGATIVE = "positive", "negative"
    POLARITY_CHOICES = [
        (POLARITY_POSITIVE, "Positive (object/event present)"),
        (POLARITY_NEGATIVE, "Negative (verified empty / false alarm)"),
    ]

    KIND_MISS = "miss"
    KIND_EXTRA = "extra"
    KIND_MATCHED = "matched"
    KIND_VERIFIED_NEGATIVE = "verified_negative"
    KIND_OPERATOR = "operator"
    KIND_CHOICES = [
        (KIND_MISS, "Missed detection / event"),
        (KIND_EXTRA, "Extra / false positive"),
        (KIND_MATCHED, "Matched (optional keep)"),
        (KIND_VERIFIED_NEGATIVE, "Verified negative"),
        (KIND_OPERATOR, "Operator selection"),
    ]

    STATUS_CANDIDATE, STATUS_VERIFIED, STATUS_REJECTED = "candidate", "verified", "rejected"
    STATUS_CHOICES = [
        (STATUS_CANDIDATE, "Candidate"),
        (STATUS_VERIFIED, "Verified"),
        (STATUS_REJECTED, "Rejected"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(Operation, on_delete=models.CASCADE, related_name="learning_examples")
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name="learning_examples")
    execution = models.ForeignKey(
        OperationExecution,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="learning_examples",
    )
    event = models.ForeignKey(
        OperationEvent,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="learning_examples",
    )
    recording = models.ForeignKey(
        "OperationSourceRecording",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="learning_examples",
    )
    # Provenance frozen at capture — later source edits do not rewrite history.
    recording_sha256 = models.CharField(max_length=64)
    bundle_sha256 = models.CharField(max_length=64, blank=True, default="")
    time_pts = models.FloatField(help_text="Seconds into the recording (source timeline).")
    # T20 session identity is frozen on the example itself; event joins are optional.
    session = models.PositiveIntegerField(default=0)
    polarity = models.CharField(max_length=16, choices=POLARITY_CHOICES)
    selection_kind = models.CharField(max_length=32, choices=KIND_CHOICES)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_CANDIDATE)
    # Content-addressed identity for dedupe within one operation.
    content_sha256 = models.CharField(max_length=64)
    # Authorized evidence only: frame refs, event identity keys, diagnosis reasons — never secrets.
    evidence = models.JSONField(default=dict, blank=True)
    event_identity = models.JSONField(default=dict, blank=True)
    note = models.CharField(max_length=500, blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = (
            models.UniqueConstraint(
                fields=("operation", "content_sha256"),
                name="operationlearningexample_unique_content",
            ),
        )
        indexes = (
            models.Index(fields=("operation", "status", "polarity")),
            models.Index(fields=("recording_sha256", "time_pts")),
            models.Index(fields=("site", "created_at")),
        )

    def __str__(self) -> str:
        return f"{self.polarity}:{self.selection_kind}:{self.content_sha256[:12]}"


class OperationTrainingFrame(models.Model):
    """A decoded, private still tied to its exact source bytes and reviewed example (T37)."""

    STATUS_CANDIDATE, STATUS_VERIFIED, STATUS_REJECTED = "candidate", "verified", "rejected"
    STATUS_CHOICES = [
        (STATUS_CANDIDATE, "Needs review"),
        (STATUS_VERIFIED, "Verified"),
        (STATUS_REJECTED, "Rejected"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(Operation, on_delete=models.CASCADE, related_name="training_frames")
    example = models.OneToOneField(
        OperationLearningExample, on_delete=models.PROTECT, related_name="training_frame"
    )
    recording = models.ForeignKey(
        OperationSourceRecording, on_delete=models.PROTECT, related_name="training_frames"
    )
    recording_sha256 = models.CharField(max_length=64)
    time_pts = models.FloatField()
    session = models.PositiveIntegerField()
    storage_key = models.CharField(max_length=500)
    frame_sha256 = models.CharField(max_length=64)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_CANDIDATE)
    verified_empty = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("time_pts", "id")
        constraints = (
            models.UniqueConstraint(fields=("recording", "frame_sha256", "example"), name="operationtrainingframe_source_identity"),
        )
        indexes = (models.Index(fields=("operation", "status", "session")),)

    def __str__(self) -> str:
        return f"{self.recording_sha256[:12]}@{self.time_pts:.6f}s"


class OperationTrainingBox(models.Model):
    """One normalized, reviewer-authored detector box on an operation training frame."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    frame = models.ForeignKey(OperationTrainingFrame, on_delete=models.CASCADE, related_name="boxes")
    label = models.CharField(max_length=100)
    x = models.FloatField()
    y = models.FloatField()
    width = models.FloatField()
    height = models.FloatField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("label", "y", "x", "id")
        constraints = (
            models.CheckConstraint(condition=Q(x__gte=0, y__gte=0, width__gt=0, height__gt=0), name="operationtrainingbox_nonnegative"),
            models.CheckConstraint(condition=Q(x__lte=1, y__lte=1, width__lte=1, height__lte=1), name="operationtrainingbox_unit_range"),
        )

    def __str__(self) -> str:
        return f"{self.label}@{self.x:.3f},{self.y:.3f}"


class OperationRecording(models.Model):
    """One private test recording attached to an unpublished draft."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    draft = models.OneToOneField(OperationDraft, on_delete=models.CASCADE, related_name="recording")
    storage_key = models.CharField(max_length=500)
    filename = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    duration_seconds = models.FloatField()
    created_at = models.DateTimeField(auto_now_add=True)


class OperationRecordingCleanup(models.Model):
    """Durable deletion retry when a private recording cannot be removed immediately."""

    storage_key = models.CharField(max_length=500, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Inspection(models.Model):
    """One question asked about one to six pictures (or frames of a short video), and the model's answer."""

    STATUS_QUEUED, STATUS_RUNNING, STATUS_DONE, STATUS_FAILED = "queued", "running", "done", "failed"
    STATUS_CHOICES = [(s, s.capitalize()) for s in (STATUS_QUEUED, STATUS_RUNNING, STATUS_DONE, STATUS_FAILED)]
    ACTIVE_STATUSES = (STATUS_QUEUED, STATUS_RUNNING)
    VERDICT_CHOICES = [("clear", "All clear"), ("attention", "Needs attention"), ("critical", "Critical")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="inspections")
    template = models.CharField(max_length=40)
    title = models.CharField(max_length=120)
    instructions = models.TextField(blank=True)
    source = models.CharField(max_length=10, default="photo")  # "photo" or "video"
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_QUEUED)
    verdict = models.CharField(max_length=10, choices=VERDICT_CHOICES, blank=True)
    result = models.JSONField(default=dict, blank=True)
    regions = models.JSONField(default=list, blank=True)
    error = models.TextField(blank=True)
    provider = models.CharField(max_length=10, blank=True)  # "builtin" or "own"
    model_label = models.CharField(max_length=200, blank=True)
    endpoint_host = models.CharField(max_length=200, blank=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    feedback = models.CharField(max_length=8, blank=True)  # "right" or "wrong"
    feedback_note = models.CharField(max_length=1000, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = (models.Index(fields=("created_by", "-created_at")),)

    def __str__(self) -> str:
        return self.title


class InspectionImage(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    inspection = models.ForeignKey(Inspection, on_delete=models.CASCADE, related_name="images")
    position = models.PositiveSmallIntegerField()
    filename = models.CharField(max_length=255)
    storage_key = models.CharField(max_length=500)
    content_type = models.CharField(max_length=40)
    sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    frame_time = models.FloatField(null=True, blank=True)  # seconds into the video, for frames taken from one

    class Meta:
        ordering = ("position",)
        constraints = (models.UniqueConstraint(fields=("inspection", "position"), name="inspection_image_position"),)


class SourceCredential(models.Model):
    """One encrypted credential attached to an operation source (T11).

    The secret is Fernet-encrypted with the key file under the private data home
    (``projects.credentials``) and is never returned by any API. Read paths expose
    only whether a credential is set, a non-secret hint, and when it was last
    rotated. Rotation replaces the ciphertext in place — there is deliberately no
    history table that could resurrect an old secret.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.OneToOneField(OperationSource, on_delete=models.CASCADE, related_name="credential")
    secret_encrypted = models.TextField()
    key_hint = models.CharField(max_length=8, blank=True)
    set_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at",)

    def __str__(self) -> str:
        return f"credential for {self.source_id}"


class OperationTrainingJob(_GuardedModel):
    """Guided operation fine-tuning job linking reviewed splits, compatible model, and config lineage (T36).

    Immutable lineage fields freeze the exact T35 split manifest digest, base model artifact
    digest, and validated training config digest at job creation. Progress, cancellation, and
    retry state transition cleanly without mutating active release bundles.
    """

    QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED = "queued", "running", "succeeded", "failed", "cancelled"
    STATUS_CHOICES = [
        (QUEUED, "Queued"),
        (RUNNING, "Running"),
        (SUCCEEDED, "Succeeded"),
        (FAILED, "Failed"),
        (CANCELLED, "Cancelled"),
    ]
    ACTIVE_STATUSES = (QUEUED, RUNNING)
    TERMINAL_STATUSES = (SUCCEEDED, FAILED, CANCELLED)
    IMMUTABLE_FIELDS = (
        "operation",
        "base_model_version",
        "base_model_artifact_sha256",
        "grouping",
        "split_config",
        "split_manifest_sha256",
        "split_manifest",
        "dataset_storage_key",
        "dataset_sha256",
        "dataset_manifest_sha256",
        "dataset_manifest",
        "backend",
        "config",
        "config_sha256",
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="training_jobs")
    draft = models.ForeignKey(
        OperationDraft, null=True, blank=True, on_delete=models.SET_NULL, related_name="training_jobs"
    )
    base_model_version = models.ForeignKey(
        ModelVersion, on_delete=models.PROTECT, related_name="operation_teaching_jobs"
    )
    base_model_artifact_sha256 = models.CharField(max_length=64)
    result_model_version = models.ForeignKey(
        ModelVersion, null=True, blank=True, on_delete=models.SET_NULL, related_name="derived_operation_teaching_jobs"
    )
    retried_from = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="retries"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")

    grouping = models.CharField(max_length=32, default="by_recording")
    split_config = models.JSONField(default=dict)
    split_manifest_sha256 = models.CharField(max_length=64)
    split_manifest = models.JSONField(default=dict)
    verified_example_count = models.PositiveIntegerField(default=0)
    dataset_storage_key = models.CharField(max_length=500, blank=True, default="")
    dataset_sha256 = models.CharField(max_length=64, blank=True, default="")
    dataset_manifest_sha256 = models.CharField(max_length=64, blank=True, default="")
    dataset_manifest = models.JSONField(default=dict)

    backend = models.CharField(max_length=80, default="torchvision-fasterrcnn")
    config = models.JSONField(default=dict)
    config_sha256 = models.CharField(max_length=64)

    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=QUEUED)
    progress = models.FloatField(default=0.0)
    status_message = models.TextField(blank=True, default="")
    cancel_requested = models.BooleanField(default=False)
    error = models.TextField(blank=True, default="")
    metrics = models.JSONField(default=dict)

    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = (
            models.UniqueConstraint(
                fields=("operation",),
                condition=models.Q(status__in=("queued", "running")),
                name="operationtrainingjob_one_active_per_op",
            ),
        )

    def __str__(self) -> str:
        return f"{self.operation_id}:{self.status}:{self.split_manifest_sha256[:8]}"


class DetectorSpecificationDraft(models.Model):
    """Private, resumable discovery state; never represents a connected device."""

    EDITING = "editing"
    FINALIZED = "finalized"
    STATUS_CHOICES = [(EDITING, "Editing"), (FINALIZED, "Finalized")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="detector_discovery_drafts")
    project = models.ForeignKey("Project", null=True, blank=True, on_delete=models.SET_NULL, related_name="detector_specification_drafts")
    payload = models.JSONField(default=dict)
    project_details = models.JSONField(default=dict, blank=True)
    revision = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=EDITING)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-updated_at",)


class DetectorSpecificationRevision(models.Model):
    """Immutable user-confirmed snapshot; edits create a new discovery draft."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    draft = models.ForeignKey(DetectorSpecificationDraft, on_delete=models.PROTECT, related_name="confirmed_revisions")
    project = models.ForeignKey("Project", null=True, blank=True, on_delete=models.SET_NULL, related_name="detector_specification_revisions")
    number = models.PositiveIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    payload = models.JSONField()
    schema_version = models.CharField(max_length=16, default="1.0")
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ("-number",)
        constraints = (models.UniqueConstraint(fields=("draft", "number"), name="detector_revision_unique_number"),)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Confirmed detector specification revisions are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Confirmed detector specification revisions cannot be deleted individually.")


# --- Junction Zero phase 01: blocked-access incidents and operator review ----------------


class AccessIncident(_GuardedModel):
    """One blocked-access candidate a detector run produced, and its current review state.

    The detector facts (which execution, recording, zone, track and source times, plus the
    full candidate as ``evidence`` with its digest) are written once by
    :func:`projects.operations.access_incidents.record_candidates` and never change. Only
    ``state`` and ``revision`` move, and only through the review service, which locks the
    row and checks ``revision`` so two people cannot both decide the same incident. Every
    decision is written to the append-only :class:`AccessIncidentAction` history.

    Identity is scoped to one execution: the same stop seen by two executions of the same
    recording is two incidents; they are never merged.

    Phase 02: repeated stops in one execution, with no observed clearance between them, are one
    incident with several :class:`AccessIncidentObservation` rows. The detector facts above
    describe the FIRST observation; ``clearance`` is the clearance of the LAST observation and
    ``observation_count`` the number of observations. ``assignee`` and ``acknowledged_*`` are the
    current operator annotations; their history is in the actions.
    """

    KIND_BLOCKED_ACCESS = "blocked_access"
    KIND_POSSIBLE_CONFLICT = "possible_conflict"
    KIND_LANE_OBSTRUCTION = "lane_obstruction"
    KIND_QUEUE_SPILLBACK_RISK = "queue_spillback_risk"
    KIND_EMERGENCY_ACCESS_CONFLICT = "emergency_access_conflict"
    KIND_CHOICES = [
        (KIND_BLOCKED_ACCESS, "Blocked access"),
        (KIND_POSSIBLE_CONFLICT, "Possible conflict"),
        (KIND_LANE_OBSTRUCTION, "Lane obstruction"),
        (KIND_QUEUE_SPILLBACK_RISK, "Queue spillback risk"),
        (KIND_EMERGENCY_ACCESS_CONFLICT, "Emergency access conflict"),
    ]
    SUFFICIENT, INSUFFICIENT = "sufficient", "insufficient"
    EVIDENCE_CHOICES = [(SUFFICIENT, "Sufficient"), (INSUFFICIENT, "Insufficient")]
    NEEDS_REVIEW, CONFIRMED, DISMISSED, CLOSED = "needs_review", "confirmed", "dismissed", "closed"
    MONITORING, CLEARANCE_PENDING = "monitoring", "clearance_pending"
    STATE_CHOICES = [
        (NEEDS_REVIEW, "Needs review"),
        (CONFIRMED, "Confirmed"),
        (MONITORING, "Monitoring"),
        (CLEARANCE_PENDING, "Clearance pending"),
        (DISMISSED, "Dismissed"),
        (CLOSED, "Closed"),
    ]
    OPEN_STATES = (NEEDS_REVIEW, CONFIRMED, MONITORING, CLEARANCE_PENDING)
    TERMINAL_STATES = (DISMISSED, CLOSED)

    IMMUTABLE_FIELDS = (
        "operation",
        "execution",
        "recording",
        "identity_sha256",
        "kind",
        "evidence_status",
        "zone_id",
        "zone_name",
        "track_id",
        "label",
        "first_seen_pts",
        "stopped_since_pts",
        "candidate_pts",
        "last_observed_pts",
        "evidence",
        "evidence_sha256",
        "clearance",
        "observation_count",
        "created_at",
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="access_incidents")
    execution = models.ForeignKey(OperationExecution, on_delete=models.PROTECT, related_name="access_incidents")
    recording = models.ForeignKey(
        OperationSourceRecording, on_delete=models.PROTECT, related_name="access_incidents"
    )
    identity_sha256 = models.CharField(max_length=64)
    kind = models.CharField(max_length=32, choices=KIND_CHOICES)
    evidence_status = models.CharField(max_length=16, choices=EVIDENCE_CHOICES)
    zone_id = models.CharField(max_length=120)
    zone_name = models.CharField(max_length=200)
    track_id = models.CharField(max_length=120)
    label = models.CharField(max_length=120)
    # Recording source time in seconds (never wall-clock time).
    first_seen_pts = models.FloatField()
    stopped_since_pts = models.FloatField()
    candidate_pts = models.FloatField()
    last_observed_pts = models.FloatField()
    # The full validated candidate exactly as the detector run produced it, and its canonical digest.
    evidence = models.JSONField()
    evidence_sha256 = models.CharField(max_length=64)
    # The clearance block of the group's LAST observation (null only on rows written before phase 02).
    clearance = models.JSONField(null=True, blank=True)
    observation_count = models.PositiveIntegerField(default=1)
    state = models.CharField(max_length=24, choices=STATE_CHOICES, default=NEEDS_REVIEW)
    revision = models.PositiveIntegerField(default=1)
    # Current operator annotations (their history is in AccessIncidentAction).
    assignee = models.CharField(max_length=120, blank=True, default="")
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Server time of the latest history entry.
    last_action_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at", "candidate_pts", "id")
        constraints = (
            models.UniqueConstraint(fields=("execution", "identity_sha256"), name="accessincident_unique_identity"),
            models.CheckConstraint(
                condition=Q(
                    state__in=("needs_review", "confirmed", "monitoring", "clearance_pending", "dismissed", "closed")
                ),
                name="accessincident_known_state",
            ),
        )
        indexes = (models.Index(fields=("operation", "state")), models.Index(fields=("recording", "state")))

    @property
    def is_open(self) -> bool:
        return self.state in self.OPEN_STATES

    def current_clearance(self) -> dict:
        """The clearance the operator decides against: the last observation's, else the evidence's."""
        if isinstance(self.clearance, dict):
            return self.clearance
        return (self.evidence or {}).get("clearance") or {}

    def __str__(self) -> str:
        return f"{self.kind}:{self.state}:{self.identity_sha256[:12]}"


class AccessIncidentAction(_AppendOnlyModel):
    """One append-only entry in an incident's history: the detector recording it, or a person deciding.

    ``acted_at`` is server time of the decision; ``source_pts`` is the recording source time the
    person said they reviewed (null when not given). The two clocks are never mixed.
    ``actor`` is null only for system entries: ``recorded`` (the detector run) and
    ``media_expired`` (the retention command).
    """

    RECORDED, CONFIRM, DISMISS, CONFIRM_CLEARANCE = "recorded", "confirm", "dismiss", "confirm_clearance"
    KEEP_IN_REVIEW, RECORD_RESPONSE = "keep_in_review", "record_response"
    MARK_CLEARANCE_PENDING, RESUME_MONITORING = "mark_clearance_pending", "resume_monitoring"
    ACKNOWLEDGE, ASSIGN, NOTE, MEDIA_EXPIRED = "acknowledge", "assign", "note", "media_expired"
    VERIFICATION = "verification"
    ACTION_CHOICES = [
        (RECORDED, "Recorded by detector run"),
        (CONFIRM, "Confirmed"),
        (DISMISS, "Dismissed"),
        (KEEP_IN_REVIEW, "Kept in review"),
        (RECORD_RESPONSE, "Response recorded"),
        (MARK_CLEARANCE_PENDING, "Marked clearance pending"),
        (RESUME_MONITORING, "Monitoring resumed"),
        (CONFIRM_CLEARANCE, "Clearance confirmed"),
        (ACKNOWLEDGE, "Acknowledged"),
        (ASSIGN, "Assignment changed"),
        (NOTE, "Note added"),
        (MEDIA_EXPIRED, "Recording file removed under retention"),
        (VERIFICATION, "Outcome verified"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    incident = models.ForeignKey(AccessIncident, on_delete=models.PROTECT, related_name="actions")
    action = models.CharField(max_length=32, choices=ACTION_CHOICES)
    from_state = models.CharField(max_length=24, blank=True, default="")
    to_state = models.CharField(max_length=24)
    # The incident revision this entry produced.
    revision = models.PositiveIntegerField()
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    acted_at = models.DateTimeField(default=timezone.now)
    source_pts = models.FloatField(null=True, blank=True)
    reason = models.TextField(blank=True, default="")
    payload = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("incident", "revision", "acted_at", "id")
        constraints = (
            models.UniqueConstraint(fields=("incident", "revision"), name="accessincidentaction_unique_revision"),
        )

    def __str__(self) -> str:
        return f"{self.incident_id}:{self.revision}:{self.action}"


class AccessIncidentObservation(_AppendOnlyModel):
    """One detector candidate grouped into an incident (Junction Zero phase 02). Written once, never changed.

    ``sequence`` is 0 for the candidate that opened the incident. ``evidence`` is the full validated
    candidate and ``evidence_sha256`` its canonical digest; ``(execution, identity_sha256)`` is unique,
    so the same candidate is never recorded twice.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    incident = models.ForeignKey(AccessIncident, on_delete=models.PROTECT, related_name="observations")
    execution = models.ForeignKey(OperationExecution, on_delete=models.PROTECT, related_name="+")
    identity_sha256 = models.CharField(max_length=64)
    sequence = models.PositiveIntegerField()
    evidence = models.JSONField()
    evidence_sha256 = models.CharField(max_length=64)
    stopped_since_pts = models.FloatField()
    candidate_pts = models.FloatField()
    last_observed_pts = models.FloatField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("incident", "sequence")
        constraints = (
            models.UniqueConstraint(
                fields=("execution", "identity_sha256"), name="accessincidentobservation_unique_identity"
            ),
            models.UniqueConstraint(fields=("incident", "sequence"), name="accessincidentobservation_unique_sequence"),
        )

    def __str__(self) -> str:
        return f"{self.incident_id}:{self.sequence}"


# --- Junction Zero phase 03: road layout, camera calibration, common clock, mapping, matching ------------------------


class RoadLayoutVersion(_FrozenModel):
    """One immutable version of a site's road layout in the shared road frame (metres, X/Z ground plane, Y up).

    ``layout`` holds roads, zones, buildings and cameras as the phase 00 scene uses them; ``landmarks`` are the
    ground-plane points an operator can find in a camera picture (``[{id, name, road: [x, z]}]``). The display
    camera position of the page is NOT part of a layout: rotating the view never changes physical coordinates.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name="road_layout_versions")
    version = models.PositiveIntegerField()
    coordinate_system = models.JSONField()
    layout = models.JSONField()
    landmarks = models.JSONField()
    layout_sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version", "-id")
        constraints = (models.UniqueConstraint(fields=("site", "version"), name="roadlayoutversion_unique_number"),)


class CameraCalibrationVersion(_FrozenModel):
    """One immutable image-to-road homography for one exact source view and one layout version.

    Fitted from reference points (``use: "fit"``) by the normalized DLT and measured at independent check
    points (``use: "check"``) and by leave-one-out. ``status`` is ``needs_review`` when the fit could not be
    measured or is too far off; such a calibration is never used for mapping. A new view version of the
    source (moved or materially changed camera) needs a new calibration.
    """

    VALID, NEEDS_REVIEW = "valid", "needs_review"
    STATUS_CHOICES = [(VALID, "Valid"), (NEEDS_REVIEW, "Needs review")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.ForeignKey(OperationSource, on_delete=models.PROTECT, related_name="calibration_versions")
    source_view_version = models.ForeignKey(
        SourceViewVersion, on_delete=models.PROTECT, related_name="calibration_versions"
    )
    layout_version = models.ForeignKey(
        RoadLayoutVersion, on_delete=models.PROTECT, related_name="calibration_versions"
    )
    version = models.PositiveIntegerField()
    reference_points = models.JSONField()
    homography = models.JSONField()
    inverse = models.JSONField()
    fit = models.JSONField()
    check_result = models.JSONField()  # served as "check"; a field cannot be called check() in Django
    leave_one_out = models.JSONField()
    valid_region_image = models.JSONField()
    valid_region_road = models.JSONField()
    horizon = models.JSONField()
    status = models.CharField(max_length=16, choices=STATUS_CHOICES)
    review_reason = models.TextField(blank=True, default="")
    configuration_sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version", "-id")
        constraints = (
            models.UniqueConstraint(fields=("source", "version"), name="cameracalibrationversion_unique_number"),
            models.CheckConstraint(
                condition=Q(status__in=("valid", "needs_review")), name="cameracalibrationversion_known_status"
            ),
        )


class SourceClockAlignment(_FrozenModel):
    """How one recording's source time maps to a common clock: ``common_t = pts + offset_seconds``.

    Immutable; the newest ``version`` of a recording is the active one and older ones are kept.
    ``source_records`` says what the offset came from; ``residual_error_seconds`` is the remaining timing error.
    Equal local timestamps alone never prove that two cameras observed the same event.
    """

    REFERENCE = "reference"
    CONTAINER_CREATION_TIME = "container_creation_time"
    MANUAL_SYNC_EVENT = "manual_sync_event"
    TRACK_ALIGNMENT = "track_alignment"
    METHOD_CHOICES = [
        (REFERENCE, "Reference recording"),
        (CONTAINER_CREATION_TIME, "Container creation time"),
        (MANUAL_SYNC_EVENT, "Manual sync event"),
        (TRACK_ALIGNMENT, "Track alignment"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recording = models.ForeignKey(
        OperationSourceRecording, on_delete=models.PROTECT, related_name="clock_alignments"
    )
    version = models.PositiveIntegerField()
    clock_label = models.CharField(max_length=120)
    offset_seconds = models.FloatField()
    method = models.CharField(max_length=32, choices=METHOD_CHOICES)
    source_records = models.JSONField()
    residual_error_seconds = models.FloatField()
    alignment_sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version", "-id")
        constraints = (
            models.UniqueConstraint(fields=("recording", "version"), name="sourceclockalignment_unique_number"),
            models.CheckConstraint(
                condition=Q(method__in=("reference", "container_creation_time", "manual_sync_event", "track_alignment")),
                name="sourceclockalignment_known_method",
            ),
        )


class MappedObservationSet(_FrozenModel):
    """One run's tracked detections mapped onto the road with one calibration and one clock alignment.

    Written once; mapping the same (execution, calibration, alignment) again returns this row.
    ``observations`` are the accepted positions, ``rejected`` the ones refused with their reason.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    execution = models.ForeignKey(OperationExecution, on_delete=models.PROTECT, related_name="mapped_observation_sets")
    calibration = models.ForeignKey(
        CameraCalibrationVersion, on_delete=models.PROTECT, related_name="mapped_observation_sets"
    )
    alignment = models.ForeignKey(SourceClockAlignment, on_delete=models.PROTECT, related_name="mapped_observation_sets")
    observations = models.JSONField()
    rejected = models.JSONField()
    stats = models.JSONField()
    observations_sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = (
            models.UniqueConstraint(
                fields=("execution", "calibration", "alignment"), name="mappedobservationset_unique_inputs"
            ),
        )


class CameraMatchSet(_FrozenModel):
    """Cross-camera association of mapped tracks on one layout. A match is an estimate, not an identity."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name="camera_match_sets")
    layout_version = models.ForeignKey(RoadLayoutVersion, on_delete=models.PROTECT, related_name="camera_match_sets")
    name = models.CharField(max_length=120)
    mapped_sets = models.ManyToManyField(MappedObservationSet, related_name="match_sets")
    mapped_set_ids = models.JSONField()
    parameters = models.JSONField()
    groups = models.JSONField()
    uncertain = models.JSONField()
    unmatched = models.JSONField()
    stats = models.JSONField()
    sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")


class ConflictAnalysis(_FrozenModel):
    """Junction Zero phase 04: possible vehicle conflicts found in one match set by one rule version.

    The analysis is a pure function of the match set's mapped observations and the stored parameters, so it can be
    repeated. Each warning keeps its input interval, positions, motion assumptions, thresholds and uncertainty.
    Warnings become ``possible_conflict`` incidents that use the phase 02 review, response and clearance process.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name="conflict_analyses")
    match_set = models.ForeignKey(CameraMatchSet, on_delete=models.PROTECT, related_name="conflict_analyses")
    rule_version = models.CharField(max_length=64)
    parameters = models.JSONField()
    warnings = models.JSONField()
    timeline = models.JSONField()
    stats = models.JSONField()
    sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = (
            models.UniqueConstraint(
                fields=("match_set", "rule_version", "created_by"), name="conflictanalysis_unique_rule_per_set"
            ),
        )


# --- Junction Zero phases 05-07: context, forecasts and decisions --------------------------------------------------


class LaneGeometryVersion(_FrozenModel):
    """One immutable version of a site's lanes in the road frame (phase 05): centre lines, widths, travel
    directions, stop lines and downstream lanes. Rules read it like a calibration; a change is a new version."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name="lane_geometry_versions")
    version = models.PositiveIntegerField()
    geometry = models.JSONField()
    geometry_sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version", "-id")
        constraints = (models.UniqueConstraint(fields=("site", "version"), name="lanegeometryversion_unique_number"),)


class JunctionConfigurationVersion(_FrozenModel):
    """One immutable version of a junction's capabilities (phase 07): the interventions available there, such as a
    variable message sign or a tow service, and the declared emergency destination. Declared, not connected."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name="junction_configuration_versions")
    version = models.PositiveIntegerField()
    configuration = models.JSONField()
    configuration_sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version", "-id")
        constraints = (
            models.UniqueConstraint(fields=("site", "version"), name="junctionconfigurationversion_unique_number"),
        )


class QueueAnalysis(_FrozenModel):
    """Phase 05: each vehicle's queue state over one match set, from phase 04 estimates, one lane geometry version,
    the signal record and the emergency vehicle classification. ``inputs`` holds the zones, signal record, camera
    visibility regions and thresholds exactly as used; ``frames`` the states at each evaluation time."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name="queue_analyses")
    match_set = models.ForeignKey(CameraMatchSet, on_delete=models.PROTECT, related_name="queue_analyses")
    lane_geometry = models.ForeignKey(LaneGeometryVersion, on_delete=models.PROTECT, related_name="queue_analyses")
    rule_version = models.CharField(max_length=64)
    parameters = models.JSONField()
    inputs = models.JSONField()
    inputs_sha256 = models.CharField(max_length=64)
    emergency = models.JSONField()
    frames = models.JSONField()
    events = models.JSONField()
    stats = models.JSONField()
    sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = (
            models.UniqueConstraint(
                fields=("match_set", "rule_version", "lane_geometry", "inputs_sha256", "created_by"),
                name="queueanalysis_unique_inputs",
            ),
        )


class ForecastAnalysis(_FrozenModel):
    """Phase 06: queue forecasts, zones at risk and emergency arrival over one queue analysis. A forecast never
    changes a measured state."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name="forecast_analyses")
    queue_analysis = models.ForeignKey(QueueAnalysis, on_delete=models.PROTECT, related_name="forecasts")
    configuration = models.ForeignKey(
        JunctionConfigurationVersion, on_delete=models.PROTECT, related_name="forecast_analyses"
    )
    rule_version = models.CharField(max_length=120)
    parameters = models.JSONField()
    timeline = models.JSONField()
    spillback_warnings = models.JSONField()
    risks = models.JSONField()
    emergency_warnings = models.JSONField()
    stats = models.JSONField()
    sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = (
            models.UniqueConstraint(
                fields=("queue_analysis", "rule_version", "configuration", "created_by"),
                name="forecastanalysis_unique_inputs",
            ),
        )


class IncidentSuggestion(_AppendOnlyModel):
    """Phase 05: a rule's suggestion about an incident, such as "likely permitted: emergency vehicle". Written once.
    It is never applied: the operator's decision is a separate history entry that may refer to it."""

    LIKELY_PERMITTED = "likely_permitted"
    KIND_CHOICES = [(LIKELY_PERMITTED, "Likely permitted: emergency vehicle")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    incident = models.ForeignKey(AccessIncident, on_delete=models.PROTECT, related_name="suggestions")
    kind = models.CharField(max_length=32, choices=KIND_CHOICES)
    rule_version = models.CharField(max_length=64)
    suggested_action = models.CharField(max_length=32)
    reason = models.TextField()
    evidence = models.JSONField()
    analysis_id = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("incident", "created_at", "id")
        constraints = (
            models.UniqueConstraint(fields=("incident", "kind", "rule_version"), name="incidentsuggestion_unique_kind"),
        )


class IncidentRecommendation(_AppendOnlyModel):
    """Phase 07: one playbook entry considered for one incident, with its status (recommended, unavailable or
    unsafe), reason, inputs and expected outcome. ``batch`` groups the entries of one recommendation run; the
    newest batch is current. ``created_at`` is the processing time."""

    RECOMMENDED, UNAVAILABLE, UNSAFE = "recommended", "unavailable", "unsafe"
    STATUS_CHOICES = [(RECOMMENDED, "Recommended"), (UNAVAILABLE, "Not available"), (UNSAFE, "Unsafe")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    incident = models.ForeignKey(AccessIncident, on_delete=models.PROTECT, related_name="recommendations")
    batch = models.UUIDField()
    rule_version = models.CharField(max_length=64)
    playbook_version = models.CharField(max_length=64)
    playbook_sha256 = models.CharField(max_length=64)
    configuration = models.ForeignKey(
        JunctionConfigurationVersion, on_delete=models.PROTECT, related_name="recommendations"
    )
    entry_id = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES)
    rank = models.PositiveIntegerField(null=True, blank=True)
    reason = models.TextField()
    entry = models.JSONField()
    inputs = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("incident", "-created_at", "rank", "entry_id")
        constraints = (
            models.UniqueConstraint(fields=("incident", "batch", "entry_id"), name="incidentrecommendation_unique_entry"),
        )


class RecommendationDecision(_AppendOnlyModel):
    """Phase 07: an operator's accept, change or reject of one recommendation. ``source_pts`` is the recording time
    the operator reviewed, ``acted_at`` the server time of the decision; the deadline runs from ``source_pts``.
    An accepted or changed recommendation is applied only through the phase 02 action in ``action``."""

    ACCEPT, CHANGE, REJECT = "accept", "change", "reject"
    DECISION_CHOICES = [(ACCEPT, "Accepted"), (CHANGE, "Changed and accepted"), (REJECT, "Rejected")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recommendation = models.ForeignKey(IncidentRecommendation, on_delete=models.PROTECT, related_name="decisions")
    decision = models.CharField(max_length=16, choices=DECISION_CHOICES)
    reason = models.TextField(blank=True, default="")
    intervention = models.TextField(blank=True, default="")
    action = models.ForeignKey(
        AccessIncidentAction, null=True, blank=True, on_delete=models.PROTECT, related_name="recommendation_decisions"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    acted_at = models.DateTimeField(default=timezone.now)
    source_pts = models.FloatField(null=True, blank=True)
    deadline_pts = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ("recommendation", "acted_at", "id")


class RecommendationVerification(_AppendOnlyModel):
    """Phase 07: one comparison of an accepted recommendation's expected outcome with the observations up to
    ``as_of_pts``. Also written to the incident history (``action``). Never closes an incident by itself."""

    ACHIEVED, NOT_ACHIEVED, UNKNOWN, PENDING = "achieved", "not_achieved", "unknown", "pending"
    STATUS_CHOICES = [(ACHIEVED, "Achieved"), (NOT_ACHIEVED, "Not achieved"), (UNKNOWN, "Unknown"), (PENDING, "Waiting")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    decision = models.ForeignKey(RecommendationDecision, on_delete=models.PROTECT, related_name="verifications")
    rule_version = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES)
    result = models.JSONField()
    as_of_pts = models.FloatField()
    action = models.ForeignKey(
        AccessIncidentAction, null=True, blank=True, on_delete=models.PROTECT, related_name="verifications"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("decision", "created_at", "id")
