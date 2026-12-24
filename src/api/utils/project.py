import copy
import logging
import re
import threading
import time
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from functools import partial

import botocore.exceptions
from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from ..models import (
    BLEACHINGQC_PROTOCOL,
    PROTOCOL_MAP,
    BeltFish,
    BeltInvert,
    BenthicLIT,
    BenthicPhotoQuadratTransect,
    BenthicPIT,
    BenthicTransect,
    BleachingQuadratCollection,
    CollectRecord,
    FishBeltTransect,
    HabitatComplexity,
    InvertBeltTransect,
    Management,
    ObsBeltFish,
    ObsBeltInvert,
    ObsBenthicLIT,
    ObsBenthicPhotoQuadrat,
    ObsBenthicPIT,
    ObsColoniesBleached,
    Observer,
    ObsHabitatComplexity,
    ObsQuadratBenthicPercent,
    Project,
    ProjectProfile,
    QuadratCollection,
    QuadratTransect,
    SampleEvent,
    Site,
    TransectMethod,
)
from ..models.classification import (
    Annotation,
    ClassificationStatus,
    Image,
    Point,
    get_image_bucket,
    get_image_storage_config,
)
from . import (
    delete_instance_and_related_objects,
    get_subclasses,
    get_value,
    s3 as s3_utils,
    to_uuid,
)
from .classification import create_annotations_files_job
from .email import emails_with_accounts, mermaid_email
from .image_migration import get_project_image_ids
from .notification import suppress_all_notifications
from .q import submit_job

logger = logging.getLogger(__name__)

UUID_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)


class ImageCopyError(Exception):
    """Raised when source image files cannot be found in S3 during project copy."""

    pass


def _generate_new_image_path(old_path, new_image_id):
    # Replace the UUID in the filename portion with the new image ID
    parts = old_path.rsplit("/", 1)
    if len(parts) == 2:
        directory, filename = parts
        new_filename = UUID_PATTERN.sub(str(new_image_id), filename, count=1)
        return f"{directory}/{new_filename}"
    else:
        return UUID_PATTERN.sub(str(new_image_id), old_path, count=1)


def _delete_image_files(items, context):
    """Delete (storage_config, path) items with one client and batched requests per bucket.

    Failures are logged, not raised. Returns the number of files not deleted.
    """
    num_failed = 0
    keys_by_target = defaultdict(list)
    for config, path in items:
        target = (config["bucket"], config["access_key"], config["secret_key"])
        keys_by_target[target].append(f"{config['s3_path']}{path}")

    for (bucket, access_key, secret_key), keys in keys_by_target.items():
        try:
            errors = s3_utils.delete_files(
                bucket, keys, aws_access_key_id=access_key, aws_secret_access_key=secret_key
            )
        except Exception:
            logger.error(
                f"Failed to delete {len(keys)} S3 files from {bucket} during {context}",
                exc_info=True,
            )
            num_failed += len(keys)
            continue
        num_failed += len(errors)
        for error in errors:
            logger.error(
                f"Failed to delete S3 file {error.get('Key')} during {context}: "
                f"{error.get('Message')}"
            )
        logger.info(f"Deleted {len(keys) - len(errors)} of {len(keys)} S3 files from {bucket}")
    return num_failed


class S3CopyTracker:
    """
    Prevents orphaned S3 files when a database transaction fails after
    S3 files have been copied. It tracks all copied files and provides a cleanup
    method to delete them if needed.
    """

    def __init__(self):
        self.copied_files = []
        self._clients = {}
        self._lock = threading.Lock()

    def _get_client(self, access_key, secret_key):
        # Normalize None to actual defaults so identical credentials share one client
        cache_key = s3_utils.resolve_credentials(access_key, secret_key)
        actual_key, actual_secret = cache_key
        with self._lock:
            if cache_key not in self._clients:
                self._clients[cache_key] = s3_utils.get_client(actual_key, actual_secret)
            return self._clients[cache_key]

    def copy_file(
        self, source_path, new_image_id, source_bucket=None, source_config=None, dest_config=None
    ):
        if not source_path:
            return None

        new_path = _generate_new_image_path(source_path, new_image_id)

        if dest_config is None:
            dest_config = get_image_storage_config()
        if source_config is None:
            source_config = dest_config
        if source_bucket is None:
            source_bucket = source_config["bucket"]

        if not source_bucket or not dest_config.get("bucket"):
            # S3 not configured (e.g. local development); skip copy
            return None

        source_key = f"{source_config['s3_path']}{source_path}"
        dest_key = f"{dest_config['s3_path']}{new_path}"

        # Use server-side copy when credentials match (same account); otherwise
        # fall back to get+put via move_file_cross_account (cross-account, e.g.
        # when migrating images between project statuses).
        try:
            if s3_utils.same_credentials(source_config, dest_config):
                client = self._get_client(
                    dest_config.get("access_key"), dest_config.get("secret_key")
                )
                s3_utils.copy_object_server_side(
                    source_bucket=source_bucket,
                    source_key=source_key,
                    dest_bucket=dest_config["bucket"],
                    dest_key=dest_key,
                    client=client,
                )
            else:
                s3_utils.move_file_cross_account(
                    source_bucket=source_bucket,
                    source_key=source_key,
                    source_access_key=source_config["access_key"],
                    source_secret_key=source_config["secret_key"],
                    dest_bucket=dest_config["bucket"],
                    dest_key=dest_key,
                    dest_access_key=dest_config["access_key"],
                    dest_secret_key=dest_config["secret_key"],
                    delete_source=False,
                    source_client=self._get_client(
                        source_config["access_key"], source_config["secret_key"]
                    ),
                    dest_client=self._get_client(
                        dest_config["access_key"], dest_config["secret_key"]
                    ),
                )
        except botocore.exceptions.ClientError as e:
            if e.response["Error"]["Code"] == "NoSuchKey":
                raise ImageCopyError(
                    f"Source image file not found: {source_key} in bucket {source_bucket}"
                ) from e
            raise
        with self._lock:
            self.copied_files.append((dest_config, new_path))
        return new_path

    def cleanup(self):
        _delete_image_files(self.copied_files, "cleanup of copied files")


def _copy_image_s3(source_image, new_image_id, s3_tracker, dest_bucket=None):
    """Copy S3 files for an image. Safe to call from worker threads (no DB access).

    Returns (new_image_path, new_thumbnail_path, new_feature_vector_path).
    Raises on S3 failure.
    """
    source_bucket = source_image.image_bucket or settings.IMAGE_PROCESSING_BUCKET
    source_config = get_image_storage_config(source_bucket)
    dest_config = (
        get_image_storage_config(dest_bucket) if dest_bucket else get_image_storage_config()
    )

    # Skip annotations_file - will be regenerated
    _t_s3 = time.monotonic()
    new_image_path = s3_tracker.copy_file(
        source_image.image.name if source_image.image else None,
        new_image_id,
        source_bucket=source_bucket,
        source_config=source_config,
        dest_config=dest_config,
    )
    new_thumbnail_path = s3_tracker.copy_file(
        source_image.thumbnail.name if source_image.thumbnail else None,
        new_image_id,
        source_bucket=source_bucket,
        source_config=source_config,
        dest_config=dest_config,
    )
    new_feature_vector_path = s3_tracker.copy_file(
        source_image.feature_vector_file.name if source_image.feature_vector_file else None,
        new_image_id,
        source_bucket=source_bucket,
        source_config=source_config,
        dest_config=dest_config,
    )
    logger.warning(
        "_copy_image_s3 %s: s3_copy=%.2fs (same_creds=%s src_bucket=%s dst_bucket=%s)",
        source_image.id,
        time.monotonic() - _t_s3,
        source_config.get("access_key") == dest_config.get("access_key"),
        source_bucket,
        dest_config.get("bucket"),
    )
    return new_image_path, new_thumbnail_path, new_feature_vector_path


def _copy_image_db(
    source_image,
    new_image_id,
    new_image_path,
    new_thumbnail_path,
    new_feature_vector_path,
    dest_bucket=None,
    collect_record_id=None,
):
    """Create DB records for a copied image. Must be called from the main thread (in transaction).

    Returns the new Image instance.
    """
    source_image_id = source_image.id

    # Use the provided collect_record_id so that all images for a copied BPQ share the
    # same value, allowing the serializer to look them up.  Falls back to the new image's
    # own ID for non-BPQ copies where the linkage isn't needed.
    new_image = Image(
        id=new_image_id,
        collect_record_id=collect_record_id or new_image_id,
        image_bucket=dest_bucket or settings.IMAGE_PROCESSING_BUCKET,
        name=source_image.name,
        original_image_checksum=source_image.original_image_checksum,
        original_image_name=source_image.original_image_name,
        original_image_width=source_image.original_image_width,
        original_image_height=source_image.original_image_height,
        photo_timestamp=source_image.photo_timestamp,
        location=source_image.location,
        comments=source_image.comments,
        data=copy.deepcopy(source_image.data) if source_image.data else None,
        created_by=source_image.created_by,
        updated_by=source_image.updated_by,
    )

    if new_image_path:
        new_image.image.name = new_image_path
    if new_thumbnail_path:
        new_image.thumbnail.name = new_thumbnail_path
    if new_feature_vector_path:
        new_image.feature_vector_file.name = new_feature_vector_path

    # Set created_on so pre_image_save signal skips validation/normalization
    # (copied images are already processed; auto_now_add will override this for the DB insert)
    # Set _is_copy so post_save_classification_image skips thumbnail/checksum work
    new_image.created_on = source_image.created_on
    new_image._is_copy = True
    _t_db = time.monotonic()
    new_image.save()
    _t_image_save = time.monotonic()

    old_points = list(Point.objects.filter(image_id=source_image_id))
    if old_points:
        old_point_ids = [p.id for p in old_points]

        # Fetch all annotations for all points in one query
        annotations_by_point = defaultdict(list)
        for ann in Annotation.objects.filter(point_id__in=old_point_ids):
            annotations_by_point[ann.point_id].append(ann)

        # Build new Point objects and bulk-insert; PostgreSQL returns PKs via RETURNING
        new_points = []
        for p in old_points:
            new_p = copy.copy(p)
            new_p.id = None
            new_p.image_id = new_image.id
            new_points.append(new_p)
        created_points = Point.objects.bulk_create(new_points)

        # Build all new Annotation objects and bulk-insert in one shot
        all_new_annotations = []
        for old_p, new_p in zip(old_points, created_points):
            for ann in annotations_by_point.get(old_p.id, []):
                new_ann = copy.copy(ann)
                new_ann.id = None
                new_ann.point_id = new_p.id
                all_new_annotations.append(new_ann)
        if all_new_annotations:
            Annotation.objects.bulk_create(all_new_annotations)
    _t_points_annotations = time.monotonic()

    image_id = new_image.id
    transaction.on_commit(lambda: create_annotations_files_job([image_id]))

    # Copy the latest ClassificationStatus so the webapp knows the image has been processed
    latest_status = source_image.statuses.order_by("-created_on").first()
    if latest_status:
        ClassificationStatus.objects.create(
            image=new_image,
            status=latest_status.status,
            message=latest_status.message,
            data=copy.deepcopy(latest_status.data) if latest_status.data else None,
            created_by=latest_status.created_by,
        )
    _t_done = time.monotonic()
    logger.warning(
        "_copy_image_db %s: image_save=%.2fs points_annotations=%.2fs classification_status=%.2fs",
        source_image_id,
        _t_image_save - _t_db,
        _t_points_annotations - _t_image_save,
        _t_done - _t_points_annotations,
    )

    return new_image


def orphaned_images():
    """Images that no observation, collect record or submitted sample unit uses.

    Image.collect_record_id is a plain UUID that outlives its collect record: after submit
    it matches BenthicPhotoQuadratTransect.collect_record_id instead. An image without
    confirmed annotations has no observations, so that match is its only link.
    """
    return Image.objects.filter(
        ~Exists(ObsBenthicPhotoQuadrat.objects.filter(image=OuterRef("pk"))),
        ~Exists(CollectRecord.objects.filter(pk=OuterRef("collect_record_id"))),
        ~Exists(
            BenthicPhotoQuadratTransect.objects.filter(
                collect_record_id=OuterRef("collect_record_id")
            )
        ),
    )


@transaction.atomic
def delete_collected_pqt_images(candidate_ids):
    """Job: delete those of the given Images that are no longer used, with their files.

    Files are deleted last, before the commit, and a failure raises: the rows are then
    kept, so the redelivered job or the nightly delete_orphaned_images can try again.
    Queue this with queue_image_deletion rather than calling it inside a larger
    transaction, whose rollback would restore the rows without their files.
    """
    # Lock the rows to serialize against create_classification_status(); see
    # ImageViewSet.perform_destroy.
    images = list(
        orphaned_images()
        .filter(id__in=candidate_ids)
        .order_by("id")
        .select_for_update(of=("self",))
    )
    if not images:
        return

    cleanup_items = []
    for image in images:
        config = get_image_storage_config(image.image_bucket)
        for field_name in ("image", "thumbnail", "feature_vector_file", "annotations_file"):
            field_file = getattr(image, field_name)
            if field_file and field_file.name:
                cleanup_items.append((config, field_file.name))

    # Blank file fields before deleting so the post_delete signal
    # (delete_images_on_model_delete) doesn't delete the files one by one.
    orphans = Image.objects.filter(id__in=[image.pk for image in images])
    orphans.update(image="", thumbnail="", feature_vector_file="", annotations_file="")
    orphans.delete()

    if settings.USE_S3_IMAGE_STORAGE:
        num_failed = _delete_image_files(cleanup_items, "image deletion")
        if num_failed:
            raise RuntimeError(f"Failed to delete {num_failed} image files")
    else:
        # Local files: leave the bucket alone. A local DB restored from another
        # environment holds the names of that environment's files.
        storage = FileSystemStorage()
        for _, path in cleanup_items:
            storage.delete(path)


# Keeps each job's transaction short and its message well under the SQS size limit.
IMAGE_DELETION_BATCH_SIZE = 500


def queue_image_deletion(image_ids):
    """Delete the given Images in jobs, once the current transaction commits.

    Each image cascades to dozens of point/annotation rows that are archived one by one,
    which is too slow for a request.
    """
    for start in range(0, len(image_ids), IMAGE_DELETION_BATCH_SIZE):
        batch = image_ids[start : start + IMAGE_DELETION_BATCH_SIZE]
        transaction.on_commit(
            partial(
                submit_job,
                0,
                True,
                delete_collected_pqt_images,
                # By keyword: during a deploy, a worker still on the previous version, which
                # doesn't check that the images are unused, fails on the unknown argument
                # and leaves the job for a new worker.
                candidate_ids=batch,
                # Allow a second per image, so a large batch isn't redelivered while running.
                visibility_timeout=max(settings.SQS_MESSAGE_VISIBILITY, len(batch)),
            ),
            robust=True,
        )


def _get_sample_unit_method_label(sample_unit_method, sample_unit_name):
    number_label = []
    sample_unit = getattr(sample_unit_method, sample_unit_name)
    if hasattr(sample_unit, "number") and sample_unit.number is not None:
        number_label.append(str(sample_unit.number))
    elif sample_unit_method.protocol == BLEACHINGQC_PROTOCOL:
        number_label.append("1")

    if hasattr(sample_unit, "label") and sample_unit.label.strip():
        number_label.append(sample_unit.label)

    return " ".join(number_label)


def _create_submitted_sample_unit_method_summary(model_cls, project):
    DEFAULT_UPDATED_BY = "N/A"
    summary = defaultdict(dict)
    protocol = model_cls.protocol
    sample_unit_name = model_cls.sample_unit_field()

    if sample_unit_name is None:
        return summary

    qry_filter = {f"{sample_unit_name}__sample_event__site__project_id": project}
    queryset = model_cls.objects.select_related(
        f"{sample_unit_name}",
        f"{sample_unit_name}__sample_event",
        f"{sample_unit_name}__sample_event__site",
        f"{sample_unit_name}__sample_event__management",
        f"{sample_unit_name}__updated_by",
    ).prefetch_related("observers__profile")
    queryset = queryset.filter(**qry_filter)

    # full_name can COUNT the profile's authusers (nameless profiles); once per profile per protocol
    names = {}

    def profile_name(profile):
        if profile.pk not in names:
            names[profile.pk] = profile.full_name
        return names[profile.pk]

    for record in queryset:
        sample_unit = getattr(record, sample_unit_name)
        sample_event = sample_unit.sample_event
        site = sample_event.site
        management = sample_event.management
        site_id = str(site.pk)
        label = _get_sample_unit_method_label(record, sample_unit_name)
        updated_by = DEFAULT_UPDATED_BY
        if sample_unit.updated_by:
            updated_by = profile_name(sample_unit.updated_by)
        observers = [profile_name(o.profile) for o in record.observers.all()]

        if site_id not in summary:
            summary[site_id] = {"site_name": "", "sample_unit_methods": {protocol: []}}

        summary[site_id]["site_name"] = site.name
        summary[site_id]["sample_unit_methods"][protocol].append(
            {
                "id": f"{record.pk}",
                "sample_date": sample_event.sample_date,
                "label": label,
                "management": {
                    "id": management.id,
                    "name": management.name,
                },
                "updated_by": updated_by,
                "observers": observers,
            }
        )

    for site_id in summary:
        s = sorted(
            summary[site_id]["sample_unit_methods"][protocol],
            key=lambda e: f'{e["label"]}:-:{e["sample_date"]}',
        )
        summary[site_id]["sample_unit_methods"][protocol] = s

    return summary


def create_submitted_summary(project):
    summary = {}
    protocols = []
    sample_unit_methods = get_subclasses(TransectMethod)
    for sample_unit_method in sample_unit_methods:
        sample_unit_method_summary = _create_submitted_sample_unit_method_summary(
            sample_unit_method, project
        )

        if not sample_unit_method_summary:
            continue

        protocols.append(sample_unit_method.protocol)
        for site_id in sample_unit_method_summary:
            if site_id not in summary:
                summary[site_id] = sample_unit_method_summary[site_id]
            else:
                summary[site_id]["sample_unit_methods"].update(
                    sample_unit_method_summary[site_id]["sample_unit_methods"]
                )

    return protocols, summary


def _get_collect_record_label(collect_record):
    number_label = []
    sample_unit = collect_record.sample_unit
    number = sample_unit.get("number")
    if collect_record.protocol == BLEACHINGQC_PROTOCOL and number is None:
        number = 1
    label = sample_unit.get("label") or ""
    if number is not None:
        number_label.append(str(number))

    if label.strip():
        number_label.append(label)

    return " ".join(number_label)


def create_collecting_summary(project):
    DEFAULT_SITE_ID = "__null__"
    DEFAULT_MR_ID = "__null__"
    DEFAULT_OBSERVER_NAME = "unnamed observer"
    summary = {}
    collect_records = CollectRecord.objects.select_related("profile").filter(project=project)

    site_ids = []
    mr_ids = []
    for collect_record in collect_records:
        site_id = to_uuid(get_value(collect_record.data or {}, "sample_event.site", "."))
        if site_id is None:
            continue
        site_ids.append(site_id)
        mr_id = to_uuid(get_value(collect_record.data or {}, "sample_event.management", "."))
        if mr_id is None:
            continue
        mr_ids.append(mr_id)

    sites = Site.objects.filter(id__in=set(site_ids))
    site_lookup = {s.pk: s.name for s in sites}
    managements = Management.objects.filter(id__in=set(mr_ids))
    mr_lookup = {mr.pk: mr.name for mr in managements}

    protocols = {}

    for collect_record in collect_records:
        data = collect_record.data or {}
        protocol = get_value(data, "protocol")

        if protocol not in PROTOCOL_MAP:
            continue

        protocols[protocol] = None

        profile = collect_record.profile
        site_id = to_uuid(get_value(data, "sample_event.site", "."))
        site_name = site_lookup.get(site_id) or DEFAULT_SITE_ID
        # The summary is JSON, so its keys are strings.
        site_id = str(site_id) if site_id in site_lookup else DEFAULT_SITE_ID
        mr_id = to_uuid(get_value(data, "sample_event.management", "."))

        profile_id = str(profile.pk)

        if site_id not in summary:
            summary[site_id] = {
                "site_name": site_name,
                "sample_unit_methods": {protocol: {"profile_summary": {}}},
            }

        if protocol not in summary[site_id]["sample_unit_methods"]:
            summary[site_id]["sample_unit_methods"][protocol] = {"profile_summary": {}}

        if profile_id not in summary[site_id]["sample_unit_methods"][protocol]["profile_summary"]:
            summary[site_id]["sample_unit_methods"][protocol]["profile_summary"][profile_id] = {
                "profile_name": profile.full_name,
                "collect_records": [],
            }

        label = _get_collect_record_label(collect_record)
        sample_date = get_value(data, "sample_event__sample_date")
        mr = mr_lookup.get(mr_id) or DEFAULT_MR_ID
        observers = get_value(data, "observers") or []
        observer_names = [o.get("profile_name") or DEFAULT_OBSERVER_NAME for o in observers]

        summary[site_id]["sample_unit_methods"][protocol]["profile_summary"][profile_id][
            "collect_records"
        ].append(
            {
                "name": label,
                "sample_date": sample_date,
                "management_name": mr,
                "observers": observer_names,
            }
        )

    return list(protocols), summary


def _copy_related_objects(queryset, new_project, track_ids=False):
    """
    If track_ids=True, returns a dict mapping old IDs to new IDs.
    If track_ids=False, uses bulk_create for performance.
    """
    if track_ids:
        id_map = {}
        for obj in queryset:
            old_id = str(obj.id)
            new_obj = copy.copy(obj)
            new_obj.id = None
            new_obj.project = new_project
            new_obj.save()
            id_map[old_id] = str(new_obj.id)
        return id_map
    else:
        objects = []
        for obj in queryset:
            new_obj = copy.copy(obj)
            new_obj.id = None
            new_obj.project = new_project
            objects.append(new_obj)
        if objects:
            type(objects[0]).objects.bulk_create(objects)
        return {}


@transaction.atomic()
def copy_project_and_resources(owner_profile, new_project_name, original_project):
    is_demo = str(original_project.pk) == str(settings.DEMO_PROJECT_ID)

    new_project = Project.objects.get(id=original_project.pk)
    new_project.id = None
    new_project.name = new_project_name
    new_project.created_by = owner_profile
    new_project.updated_by = owner_profile
    if is_demo:
        new_project.is_demo = True
    new_project.save()

    new_project.tags.add(*original_project.tags.all())

    ProjectProfile.objects.create(
        role=ProjectProfile.ADMIN, project=new_project, profile=owner_profile
    )

    project_profiles = []
    for pp in original_project.profiles.filter(~Q(profile=owner_profile)):
        pp.id = None
        pp.project = new_project
        project_profiles.append(pp)
    ProjectProfile.objects.bulk_create(project_profiles)

    site_id_map = _copy_related_objects(
        original_project.sites.all(), new_project, track_ids=is_demo
    )
    management_id_map = _copy_related_objects(
        original_project.management_set.all(), new_project, track_ids=is_demo
    )

    if is_demo:
        original_project_fresh = Project.objects.get(id=settings.DEMO_PROJECT_ID)
        dest_bucket = get_image_bucket(new_project)
        s3_tracker = S3CopyTracker()
        _t_copy_start = time.monotonic()
        try:
            copy_project_data(
                original_project=original_project_fresh,
                new_project=new_project,
                site_id_map=site_id_map,
                management_id_map=management_id_map,
                s3_tracker=s3_tracker,
                dest_bucket=dest_bucket,
            )
        except Exception:
            # S3 files were copied but DB will rollback - clean up S3 files
            logger.error("Project copy failed, cleaning up S3 files")
            s3_tracker.cleanup()
            raise
        logger.warning(
            "copy_project_and_resources total=%.2fs new_project=%s",
            time.monotonic() - _t_copy_start,
            new_project.pk,
        )

    return new_project


def copy_project_data(
    original_project, new_project, site_id_map, management_id_map, s3_tracker, dest_bucket=None
):
    t0 = time.monotonic()
    _copy_collect_records(original_project, new_project, site_id_map, management_id_map)
    t1 = time.monotonic()
    _copy_submitted_data(site_id_map, management_id_map, s3_tracker, dest_bucket=dest_bucket)
    t2 = time.monotonic()
    logger.warning(
        "copy_project_data timing: collect_records=%.2fs submitted_data=%.2fs total=%.2fs",
        t1 - t0,
        t2 - t1,
        t2 - t0,
    )


def _copy_collect_records(original_project, new_project, site_id_map, management_id_map):
    for cr in original_project.collect_records.all():
        new_data = copy.deepcopy(cr.data) if cr.data else {}

        if new_data.get("sample_event"):
            old_site = to_uuid(new_data["sample_event"].get("site"))
            if str(old_site) in site_id_map:
                new_data["sample_event"]["site"] = site_id_map[str(old_site)]

            old_mgmt = to_uuid(new_data["sample_event"].get("management"))
            if str(old_mgmt) in management_id_map:
                new_data["sample_event"]["management"] = management_id_map[str(old_mgmt)]

        # Preserve original observers - don't replace them

        CollectRecord.objects.create(
            project=new_project,
            profile=cr.profile,
            data=new_data,
            validations=copy.deepcopy(cr.validations) if cr.validations else None,
            stage=cr.stage,
            created_by=cr.created_by,
            updated_by=cr.updated_by,
        )


def _copy_submitted_data(site_id_map, management_id_map, s3_tracker, dest_bucket=None):
    old_site_ids = [uuid.UUID(k) for k in site_id_map.keys()]
    sample_event_id_map = {}

    for se in SampleEvent.objects.filter(site_id__in=old_site_ids):
        old_se_id = str(se.id)
        old_se_created_by = se.created_by
        old_se_updated_by = se.updated_by

        new_site_id = site_id_map.get(str(se.site_id))
        if new_site_id is None:
            logger.error(f"SampleEvent {old_se_id}: site_id {se.site_id} not found in site_id_map")
            raise ValueError(f"SampleEvent {old_se_id} references unmapped site {se.site_id}")

        new_management_id = management_id_map.get(str(se.management_id))
        if new_management_id is None:
            logger.error(
                f"SampleEvent {old_se_id}: management_id {se.management_id} "
                f"not found in management_id_map"
            )
            raise ValueError(
                f"SampleEvent {old_se_id} references unmapped management {se.management_id}"
            )

        se.id = None
        se.site_id = uuid.UUID(new_site_id)
        se.management_id = uuid.UUID(new_management_id)
        se.created_by = old_se_created_by
        se.updated_by = old_se_updated_by
        se.save()
        sample_event_id_map[old_se_id] = str(se.id)

    _copy_benthic_transects(sample_event_id_map)
    _copy_fish_belt_transects(sample_event_id_map)
    _copy_invert_belt_transects(sample_event_id_map)
    _copy_quadrat_collections(sample_event_id_map)
    _copy_quadrat_transects(sample_event_id_map, s3_tracker, dest_bucket=dest_bucket)


def _copy_benthic_transects(sample_event_id_map):
    """Copy BenthicTransect hierarchy (BenthicLIT, BenthicPIT, HabitatComplexity)."""
    old_se_ids = [uuid.UUID(k) for k in sample_event_id_map.keys()]

    for bt in BenthicTransect.objects.filter(sample_event_id__in=old_se_ids):
        old_bt_id = bt.id
        old_bt_created_by = bt.created_by
        old_bt_updated_by = bt.updated_by
        bt.id = None
        bt.sample_event_id = uuid.UUID(sample_event_id_map[str(bt.sample_event_id)])
        bt.collect_record_id = None
        bt.created_by = old_bt_created_by
        bt.updated_by = old_bt_updated_by
        bt.save()

        for lit in BenthicLIT.objects.filter(transect_id=old_bt_id):
            _copy_transect_method(lit, bt.id, ObsBenthicLIT, "benthiclit")

        for pit in BenthicPIT.objects.filter(transect_id=old_bt_id):
            _copy_transect_method(pit, bt.id, ObsBenthicPIT, "benthicpit")

        for hc in HabitatComplexity.objects.filter(transect_id=old_bt_id):
            _copy_transect_method(hc, bt.id, ObsHabitatComplexity, "habitatcomplexity")


def _copy_fish_belt_transects(sample_event_id_map):
    """Copy FishBeltTransect hierarchy (BeltFish)."""
    old_se_ids = [uuid.UUID(k) for k in sample_event_id_map.keys()]

    for fbt in FishBeltTransect.objects.filter(sample_event_id__in=old_se_ids):
        old_fbt_id = fbt.id
        old_fbt_created_by = fbt.created_by
        old_fbt_updated_by = fbt.updated_by
        fbt.id = None
        fbt.sample_event_id = uuid.UUID(sample_event_id_map[str(fbt.sample_event_id)])
        fbt.collect_record_id = None
        fbt.created_by = old_fbt_created_by
        fbt.updated_by = old_fbt_updated_by
        fbt.save()

        for bf in BeltFish.objects.filter(transect_id=old_fbt_id):
            _copy_transect_method(bf, fbt.id, ObsBeltFish, "beltfish")


def _copy_invert_belt_transects(sample_event_id_map):
    """Copy InvertBeltTransect hierarchy (BeltInvert)."""
    old_se_ids = [uuid.UUID(k) for k in sample_event_id_map.keys()]

    for ibt in InvertBeltTransect.objects.filter(sample_event_id__in=old_se_ids):
        old_ibt_id = ibt.id
        old_ibt_created_by = ibt.created_by
        old_ibt_updated_by = ibt.updated_by
        ibt.id = None
        ibt.sample_event_id = uuid.UUID(sample_event_id_map[str(ibt.sample_event_id)])
        ibt.collect_record_id = None
        ibt.created_by = old_ibt_created_by
        ibt.updated_by = old_ibt_updated_by
        ibt.save()

        for bi in BeltInvert.objects.filter(transect_id=old_ibt_id):
            _copy_transect_method(bi, ibt.id, ObsBeltInvert, "beltinvert")


def _copy_quadrat_collections(sample_event_id_map):
    """Copy QuadratCollection hierarchy (BleachingQuadratCollection)."""
    old_se_ids = [uuid.UUID(k) for k in sample_event_id_map.keys()]

    for qc in QuadratCollection.objects.filter(sample_event_id__in=old_se_ids):
        old_qc_id = qc.id
        old_qc_created_by = qc.created_by
        old_qc_updated_by = qc.updated_by
        qc.id = None
        qc.sample_event_id = uuid.UUID(sample_event_id_map[str(qc.sample_event_id)])
        qc.collect_record_id = None
        qc.created_by = old_qc_created_by
        qc.updated_by = old_qc_updated_by
        qc.save()

        for bqc in BleachingQuadratCollection.objects.filter(quadrat_id=old_qc_id):
            old_bqc_id = bqc.id
            old_bqc_created_by = bqc.created_by
            old_bqc_updated_by = bqc.updated_by
            bqc.pk = None
            bqc.id = None
            # Clear the parent pointer for multi-table inheritance
            bqc.transectmethod_ptr_id = None
            bqc.quadrat_id = qc.id
            bqc.collect_record_id = None
            bqc.created_by = old_bqc_created_by
            bqc.updated_by = old_bqc_updated_by
            bqc.save()

            _copy_observations(
                ObsColoniesBleached,
                "bleachingquadratcollection_id",
                old_bqc_id,
                bqc.id,
            )
            _copy_observations(
                ObsQuadratBenthicPercent,
                "bleachingquadratcollection_id",
                old_bqc_id,
                bqc.id,
            )
            _copy_observers(old_bqc_id, bqc.id)


def _copy_quadrat_transects(sample_event_id_map, s3_tracker, dest_bucket=None):
    """Copy QuadratTransect hierarchy (BenthicPhotoQuadratTransect) with images."""
    old_se_ids = [uuid.UUID(k) for k in sample_event_id_map.keys()]

    for qt in QuadratTransect.objects.filter(sample_event_id__in=old_se_ids):
        old_qt_id = qt.id
        old_qt_created_by = qt.created_by
        old_qt_updated_by = qt.updated_by
        qt.id = None
        qt.sample_event_id = uuid.UUID(sample_event_id_map[str(qt.sample_event_id)])
        qt.collect_record_id = None
        qt.created_by = old_qt_created_by
        qt.updated_by = old_qt_updated_by
        qt.save()

        for bpqt in BenthicPhotoQuadratTransect.objects.filter(quadrat_transect_id=old_qt_id):
            old_bpqt_id = bpqt.id
            old_bpqt_created_by = bpqt.created_by
            old_bpqt_updated_by = bpqt.updated_by
            # Generate a synthetic collect_record_id so that the serializer can
            # look up copied images via Image.collect_record_id == bpqt.collect_record_id.
            synthetic_cr_id = uuid.uuid4()
            bpqt.pk = None
            bpqt.id = None
            # Clear the parent pointer for multi-table inheritance
            bpqt.transectmethod_ptr_id = None
            bpqt.quadrat_transect_id = qt.id
            bpqt.collect_record_id = synthetic_cr_id
            bpqt.created_by = old_bpqt_created_by
            bpqt.updated_by = old_bpqt_updated_by
            bpqt.save()

            # Collect observations and unique images for this bpqt
            obs_list = list(
                ObsBenthicPhotoQuadrat.objects.select_related("image").filter(
                    benthic_photo_quadrat_transect_id=old_bpqt_id
                )
            )
            # Map old_image_id -> (source_image, new_image_id) for unique images only
            copy_plans = {}
            for obs in obs_list:
                if obs.image_id and obs.image_id not in copy_plans:
                    copy_plans[obs.image_id] = (obs.image, uuid.uuid4())

            # Phase 1: copy S3 files for all unique images in parallel
            _t_s3_start = time.monotonic()
            s3_results = {}  # old_image_id -> (new_image_path, new_thumbnail_path, new_feature_vector_path)
            if copy_plans:
                with ThreadPoolExecutor(max_workers=min(len(copy_plans), 20)) as executor:
                    futures = {
                        executor.submit(
                            _copy_image_s3, source_image, new_image_id, s3_tracker, dest_bucket
                        ): old_image_id
                        for old_image_id, (source_image, new_image_id) in copy_plans.items()
                    }
                    for future in as_completed(futures):
                        old_image_id = futures[future]
                        s3_results[old_image_id] = future.result()  # re-raises on error
            t_image_copy = time.monotonic() - _t_s3_start

            # Phase 2: create DB records for all copied images (main thread, in transaction)
            _t_db_start = time.monotonic()
            image_id_map = {}  # old_image_id -> new_image.id
            for old_image_id, (source_image, new_image_id) in copy_plans.items():
                new_image = _copy_image_db(
                    source_image,
                    new_image_id,
                    *s3_results[old_image_id],
                    dest_bucket=dest_bucket,
                    collect_record_id=synthetic_cr_id,
                )
                image_id_map[old_image_id] = new_image.id
            t_image_db = time.monotonic() - _t_db_start

            # Phase 3: bulk-insert observations
            obs_count = len(obs_list)
            new_obs_list = []
            for obs in obs_list:
                obs.id = None
                obs.benthic_photo_quadrat_transect_id = bpqt.id
                obs.image_id = image_id_map.get(obs.image_id) if obs.image_id else None
                new_obs_list.append(obs)
            _t = time.monotonic()
            ObsBenthicPhotoQuadrat.objects.bulk_create(new_obs_list)
            t_obs_save = time.monotonic() - _t

            logger.warning(
                "_copy_quadrat_transects bpqt=%s: s3_parallel=%.2fs image_db=%.2fs obs_bulk=%.2fs "
                "(%d unique images, %d obs)",
                old_bpqt_id,
                t_image_copy,
                t_image_db,
                t_obs_save,
                len(image_id_map),
                obs_count,
            )
            _copy_observers(old_bpqt_id, bpqt.id)


def _copy_transect_method(tm, new_transect_id, obs_model, obs_fk_name):
    old_tm_id = tm.id
    old_created_by = tm.created_by
    old_updated_by = tm.updated_by
    tm.pk = None
    tm.id = None
    # Clear the parent pointer for multi-table inheritance
    tm.transectmethod_ptr_id = None
    tm.transect_id = new_transect_id
    tm.collect_record_id = None
    tm.created_by = old_created_by
    tm.updated_by = old_updated_by
    tm.save()

    _copy_observations(obs_model, f"{obs_fk_name}_id", old_tm_id, tm.id)
    _copy_observers(old_tm_id, tm.id)


def _copy_observations(obs_model, fk_field, old_parent_id, new_parent_id):
    new_observations = []
    for obs in obs_model.objects.filter(**{fk_field: old_parent_id}):
        new_obs = copy.copy(obs)
        new_obs.id = None
        setattr(new_obs, fk_field, new_parent_id)
        # created_by and updated_by preserved via copy.copy
        new_observations.append(new_obs)
    if new_observations:
        obs_model.objects.bulk_create(new_observations)


def _copy_observers(old_tm_id, new_tm_id):
    """Copy ALL original observers instead of creating a single new one."""
    new_observers = []
    for obs in Observer.objects.filter(transectmethod_id=old_tm_id):
        new_obs = copy.copy(obs)
        new_obs.id = None
        new_obs.transectmethod_id = new_tm_id
        # created_by and updated_by preserved via copy.copy
        new_observers.append(new_obs)
    if new_observers:
        Observer.objects.bulk_create(new_observers)


def email_members_of_new_project(project, owner_profile):
    project_profiles = list(
        project.profiles.filter(~Q(profile=owner_profile)).select_related("profile")
    )
    linked_emails = set(emails_with_accounts([pp.profile for pp in project_profiles]))
    for project_profile in project_profiles:
        if project_profile.profile.email not in linked_emails:
            continue
        context = {
            "owner": owner_profile,
            "project": project,
            "project_profile": project_profile,
        }
        mermaid_email(
            subject="New Project",
            template="emails/added_to_project.txt",
            to=[project_profile.profile.email],
            context=context,
        )


def get_profiles(project):
    return project.profiles.order_by("profile__last_name", "profile__first_name")


def citation_retrieved_text(project_name):
    date_text = timezone.localdate().strftime("%B %-d, %Y")
    domain = settings.DEFAULT_DOMAIN_DASHBOARD
    return f"Retrieved {date_text} from {domain}?project={project_name}."


def default_citation(project, profiles=None):
    if profiles is None:
        profiles = get_profiles(project)
    admin_names = [
        p.profile.citation_name
        for p in profiles
        if p.is_admin is True and p.profile.citation_name is not None
    ]
    year = ""
    if hasattr(project, "latest_sample_date"):
        # Annotated by ProjectViewSet, with the same ordering as below.
        latest_sample_date = project.latest_sample_date
    else:
        latest_se = (
            SampleEvent.objects.filter(site__project=project).order_by("-sample_date").first()
        )
        latest_sample_date = latest_se.sample_date if latest_se else None
    if latest_sample_date:
        year = f"{latest_sample_date.year}. "
    return f"{', '.join(admin_names)}. {year}{project.name}. MERMAID."


def suggested_citation(project, profiles=None):
    if project is None:
        raise ValueError("Project cannot be None")
    if project.user_citation and project.user_citation.strip():
        return project.user_citation.strip()
    return default_citation(project, profiles)


def delete_project(pk):
    try:
        instance = Project.objects.get(id=pk)
    except Project.DoesNotExist:
        print(f"project {pk} does not exist")
        return

    with ExitStack() as stack:
        if instance.is_demo:
            stack.enter_context(suppress_all_notifications())
        with transaction.atomic():
            sid = transaction.savepoint()
            try:
                # Collect PQT image IDs before the cascade-delete removes the
                # ObsBenthicPhotoQuadrat rows that link back to them.
                pqt_image_ids = list(get_project_image_ids([instance.pk]))
                delete_instance_and_related_objects(instance)
                queue_image_deletion(pqt_image_ids)
                transaction.savepoint_commit(sid)
                print("project deleted")
            except Exception as err:
                logger.exception("Delete Project: %s", err)
                transaction.savepoint_rollback(sid)
                raise
