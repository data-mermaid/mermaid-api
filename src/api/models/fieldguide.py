import os

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.files.storage import FileSystemStorage
from django.db import models, transaction
from storages.backends.s3 import S3Storage

from .base import BaseModel

FIELDGUIDE_PREFIX = "fieldguide"
PUBLIC_BUCKET_ENVIRONMENTS = ("dev", "prod")


def fieldguide_image_prefix():
    """e.g. "fieldguide/prod/": the environment keeps dev and prod files apart in any bucket."""
    return f"{FIELDGUIDE_PREFIX}/{settings.ENVIRONMENT}/"


def select_fieldguide_image_storage():
    """dev/prod: the public bucket, served via its CloudFront domain (the bucket blocks direct
    public access). Anywhere else: local file system under MEDIA_ROOT, same layout."""
    prefix = fieldguide_image_prefix()
    if settings.ENVIRONMENT not in PUBLIC_BUCKET_ENVIRONMENTS:
        return FileSystemStorage(
            location=os.path.join(settings.MEDIA_ROOT, prefix),
            base_url=f"{settings.MEDIA_URL}{prefix}",
        )
    return S3Storage(
        bucket_name=settings.PUBLIC_BUCKET,
        access_key=settings.AWS_ACCESS_KEY_ID,
        secret_key=settings.AWS_SECRET_ACCESS_KEY,
        location=prefix,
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
    FUZZY = "fuzzy"  # spelling differs from the source's name (TAXAMATCH phonetic/near match)
    MATCH_TYPES = (
        (EXACT, "exact"),
        (ACCEPTED_SYNONYM, "accepted synonym"),
        (FUZZY, "fuzzy"),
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
    # Source details shown to reviewers: title, description, dimensions, depicted taxa,
    # preview_url (the source's own display-size image, used until files are downloaded), ...
    metadata = models.JSONField(default=dict, blank=True)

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

    @property
    def is_publishable(self):
        """Open licence that hasn't been withdrawn upstream: safe to approve and download."""
        from ..fieldguide.licences import is_open_licence_name

        meta = self.metadata or {}
        return is_open_licence_name(self.licence) and not meta.get("licence_withdrawn_on")

    @property
    def preview_url(self):
        f = self.image_screen or self.image
        return f.url if f else (self.metadata or {}).get("preview_url") or self.original_url

    def delete_files(self, save=True):
        """Remove stored files (e.g. on reject) so they stop being publicly served.

        The fields clear now; the files are deleted only once the transaction commits, so a
        rollback doesn't leave rows pointing at deleted files.
        """
        for field in ("image", "image_screen"):
            f = getattr(self, field)
            if f:
                storage, name = f.storage, f.name
                transaction.on_commit(lambda s=storage, n=name: s.delete(n))
                setattr(self, field, "")
        if save:
            self.content_hash = ""
            self.save(update_fields=["image", "image_screen", "content_hash", "updated_on"])
