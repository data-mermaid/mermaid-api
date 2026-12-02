from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.files.storage import FileSystemStorage
from django.db import models
from storages.backends.s3 import S3Storage

from .base import BaseModel

FIELDGUIDE_S3_PATH = "fieldguide/"


def select_fieldguide_image_storage():
    """Public bucket, served via its CloudFront domain (the bucket blocks direct public access)."""
    if not settings.USE_S3_IMAGE_STORAGE:
        return FileSystemStorage()
    return S3Storage(
        bucket_name=settings.PUBLIC_BUCKET,
        access_key=settings.AWS_ACCESS_KEY_ID,
        secret_key=settings.AWS_SECRET_ACCESS_KEY,
        location=FIELDGUIDE_S3_PATH,
        custom_domain=settings.PUBLIC_BUCKET,
        querystring_auth=False,
        file_overwrite=False,
    )


class ExternalSource(models.TextChoices):
    WORMS = "worms", "WoRMS"
    FISHBASE = "fishbase", "FishBase"


class AttributeGenericMixin(models.Model):
    """Generic link to any attribute model (BenthicAttribute, GrowthForm, FishSpecies, ...)."""

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.UUIDField()
    attribute = GenericForeignKey("content_type", "object_id")

    class Meta:
        abstract = True


class AttributeExternalRef(AttributeGenericMixin, BaseModel):
    EXACT = "exact"
    ACCEPTED_SYNONYM = "accepted_synonym"
    BROADER_TAXON = "broader_taxon"
    MULTIPLE = "multiple"
    NONE = "none"
    MATCH_TYPES = (
        (EXACT, "exact"),
        (ACCEPTED_SYNONYM, "accepted synonym"),
        (BROADER_TAXON, "broader taxon"),
        (MULTIPLE, "multiple"),
        (NONE, "none"),
    )

    AUTO = "auto"
    VERIFIED = "verified"
    REJECTED = "rejected"
    STATUSES = ((AUTO, "auto"), (VERIFIED, "verified"), (REJECTED, "rejected"))

    source = models.CharField(max_length=20, choices=ExternalSource.choices)
    external_id = models.CharField(max_length=100, blank=True)
    external_name = models.CharField(max_length=255, blank=True)
    match_type = models.CharField(max_length=20, choices=MATCH_TYPES)
    status = models.CharField(max_length=20, choices=STATUSES, default=AUTO)
    verified_by = models.ForeignKey(
        "Profile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_external_refs",
    )
    verified_on = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    last_synced = models.DateTimeField(null=True, blank=True)
    cached_payload = models.JSONField(default=dict, blank=True)
    # Upstream data that differs from a verified ref: {external_id, match_type, payload, detected_on}.
    # Non-null means a reviewer needs to accept or discard it.
    pending_changes = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = "attribute_external_ref"
        constraints = [
            models.UniqueConstraint(
                fields=["content_type", "object_id", "source"],
                name="attribute_external_ref_unique_source",
            )
        ]
        indexes = [models.Index(fields=["content_type", "object_id"])]

    def __str__(self):
        return f"{self.attribute} [{self.source}:{self.external_id or '-'}]"


class ExternalImage(AttributeGenericMixin, BaseModel):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    STATUSES = ((PENDING, "pending"), (APPROVED, "approved"), (REJECTED, "rejected"))

    source = models.CharField(max_length=20, choices=ExternalSource.choices)
    source_page_url = models.URLField(max_length=1024)
    original_url = models.URLField(max_length=1024)
    image = models.ImageField(
        upload_to="", storage=select_fieldguide_image_storage, max_length=255, blank=True
    )
    image_screen = models.ImageField(
        upload_to="", storage=select_fieldguide_image_storage, max_length=255, blank=True
    )
    author = models.CharField(max_length=255, blank=True)
    licence = models.CharField(max_length=100, blank=True)
    credit = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUSES, default=PENDING)
    content_hash = models.CharField(max_length=64, blank=True, db_index=True)

    class Meta:
        db_table = "external_image"
        constraints = [
            models.UniqueConstraint(
                fields=["content_type", "object_id", "original_url"],
                name="external_image_unique_url",
            )
        ]
        indexes = [models.Index(fields=["content_type", "object_id"])]

    def __str__(self):
        return f"{self.attribute} [{self.source}] {self.original_url}"
