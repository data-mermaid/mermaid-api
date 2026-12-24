import datetime
import hashlib
import logging
import math
import os
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from django.conf import settings
from django.contrib.gis.geos import Point as GEOSPoint
from django.core.files.base import ContentFile, File
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.db.models.fields.files import ImageFieldFile
from django.utils import timezone
from PIL import ExifTags, Image as PILImage, ImageMath, JpegImagePlugin
from PIL.ExifTags import GPSTAGS, TAGS

from ..models import (
    Annotation,
    ClassificationStatus,
    Classifier,
    CollectRecord,
    Image,
    ObsBenthicPhotoQuadrat,
    Point,
    Project,
    Region,
    Site,
)
from ..models.classification import parse_bagf_label
from .inference import classify_via_lambda
from .q import submit_image_job, submit_job
from .s3 import upload_file

logger = logging.getLogger(__name__)

ANNOTATIONS_PARQUET_FILE_NAME = "mermaid_confirmed_annotations.parquet"


def _get_file_for_reading(image_fieldfile: ImageFieldFile):
    """
    Return a readable file object from an ImageFieldFile, regardless of whether
    it's already open, in-memory, or needs reopening from storage.
    """
    try:
        file_obj = image_fieldfile.file
        file_obj.seek(0)
        return file_obj
    except ValueError:
        # File is closed and can't be reopened in-memory — fetch from storage
        image_fieldfile.open("rb")
        return image_fieldfile.file


def check_if_valid_image(instance):
    file_obj = _get_file_for_reading(instance.image)

    try:
        with PILImage.open(file_obj) as img:
            img.verify()
            w, h = img.size
            if settings.MAX_IMAGE_PIXELS < w * h:
                raise ValueError(f"Maximum number of pixels is {settings.MAX_IMAGE_PIXELS}.")
            # Every upload is stored as JPEG, which can't encode a side longer than this.
            if max(w, h) > MAX_JPEG_DIMENSION:
                raise ValueError(f"Maximum width and height is {MAX_JPEG_DIMENSION} pixels.")
        return
    except (OSError, AttributeError, TypeError, SyntaxError):
        raise ValueError("Invalid image.")


def create_image_name(image: Image) -> str:
    name = str(image.id)
    image_name = image.image.name
    image_ext = os.path.splitext(image_name)[1]

    return f"{name}{image_ext}"


def create_image_checksum(image: ImageFieldFile, image_buf: BytesIO | None = None) -> str:
    if image_buf is not None:
        image_buf.seek(0)
        file_hash = hashlib.sha256()
        while chunk := image_buf.read(8192):
            file_hash.update(chunk)
        return file_hash.hexdigest()

    if not image.closed:
        image.close()
    image.open("rb")
    image.seek(0)

    file_hash = hashlib.sha256()
    for chunk in image.chunks(chunk_size=8192):
        file_hash.update(chunk)

    image.close()
    return file_hash.hexdigest()


def create_thumbnail(image_instance: Image, image_buf: BytesIO | None = None) -> ContentFile:
    size = (500, 500)

    if image_buf is not None:
        image_buf.seek(0)
        img = PILImage.open(image_buf)
        img.load()
    else:
        with image_instance.image.open("rb") as f:
            img = PILImage.open(f)
            img.load()

    save_kwargs = {}
    if img.format == "JPEG":
        # Use the stored image's settings: full colour detail and colour profile only
        # when the stored image has them. Read the sampling before resizing.
        full_chroma = JpegImagePlugin.get_sampling(img) == 0
        save_kwargs = _jpeg_save_kwargs(full_chroma, img.info.get("icc_profile"))

    img.thumbnail(size, PILImage.Resampling.LANCZOS)

    base, ext = os.path.splitext(image_instance.name)
    thumb_name = f"{base}_thumbnail{ext}"

    thumb_io = BytesIO()
    try:
        img.save(thumb_io, img.format, **save_kwargs)
    except OSError as io_err:
        print(f"Cannot create thumbnail for [{image_instance.pk}]: {io_err}")
        raise

    return ContentFile(thumb_io.getvalue(), name=thumb_name)


# GPS sub-IFD tag IDs (PIL.ExifTags.GPSTAGS)
_GPS_LATITUDE_REF = 1
_GPS_LATITUDE = 2
_GPS_LONGITUDE_REF = 3
_GPS_LONGITUDE = 4
_GPS_TIMESTAMP = 7  # (H, M, S) as rationals, UTC
_GPS_DATESTAMP = 29  # "YYYY:MM:DD"

# EXIF sub-IFD tag IDs (PIL.ExifTags.TAGS)
_DATETIME_ORIGINAL = 36867  # "YYYY:MM:DD HH:MM:SS"
_OFFSET_TIME = 36880  # "+HH:MM" — UTC offset for DateTime
_OFFSET_TIME_ORIGINAL = 36881  # "+HH:MM" — UTC offset for DateTimeOriginal

# Top-level IFD pointer tag IDs
_GPS_IFD_TAG = 0x8825  # 34853
_EXIF_IFD_TAG = 0x8769  # 34665


def _normalize_exif_value(value):
    """Convert a PIL EXIF value to a JSON-serializable Python type."""
    if isinstance(value, bytes):
        return None  # skip binary blobs (MakerNote, UserComment raw bytes, etc.)
    if isinstance(value, (int, float)):
        return value  # must come before hasattr(numerator) — Python int has .numerator
    if hasattr(value, "numerator"):  # PIL.TiffImagePlugin.IFDRational
        if hasattr(value, "denominator") and value.denominator == 0:
            return None
        return float(value)
    if isinstance(value, tuple):
        normalized = tuple(_normalize_exif_value(v) for v in value)
        return normalized if any(v is not None for v in normalized) else None
    if isinstance(value, str):
        return value.strip().replace("\u0000", "")
    return None  # skip unrecognized types (nested IFDs, custom objects, etc.)


def extract_datetime_stamp(
    exif_ifd: dict[int, Any], gps_ifd: dict[int, Any]
) -> datetime.datetime | None:
    # GPS date+time is already UTC — use it if present
    date_stamp = gps_ifd.get(_GPS_DATESTAMP)  # "YYYY:MM:DD"
    time_stamp = gps_ifd.get(_GPS_TIMESTAMP)  # (H, M, S) as IFDRationals

    if date_stamp and time_stamp and len(time_stamp) >= 3:
        try:
            y, mo, d = map(int, date_stamp.split(":"))
            h, mi, s = int(time_stamp[0]), int(time_stamp[1]), int(time_stamp[2])
            return datetime.datetime(y, mo, d, h, mi, s, tzinfo=datetime.UTC)
        except (ValueError, TypeError):
            pass

    # Fall back to EXIF datetime + UTC offset.
    # Prefer OffsetTimeOriginal (semantically paired with DateTimeOriginal) but
    # accept OffsetTime as a fallback for cameras that only write the general tag.
    date_time_str = exif_ifd.get(_DATETIME_ORIGINAL)  # "YYYY:MM:DD HH:MM:SS"
    offset_str = exif_ifd.get(_OFFSET_TIME_ORIGINAL) or exif_ifd.get(_OFFSET_TIME)  # "+HH:MM"

    if not date_time_str or offset_str is None:
        return None

    try:
        dt = datetime.datetime.strptime(date_time_str, "%Y:%m:%d %H:%M:%S")
        sign = -1 if offset_str.startswith("-") else 1
        h, m = map(int, offset_str[1:].split(":"))
        offset = datetime.timedelta(hours=sign * h, minutes=sign * m)
        return dt.replace(tzinfo=datetime.timezone(offset)).astimezone(datetime.UTC)
    except (ValueError, AttributeError):
        return None


def extract_location(gps_ifd: dict[int, Any]) -> GEOSPoint | None:
    latitude_ref = gps_ifd.get(_GPS_LATITUDE_REF)  # "N" or "S"
    latitude_dms = gps_ifd.get(_GPS_LATITUDE)  # tuple of 3 IFDRationals
    longitude_ref = gps_ifd.get(_GPS_LONGITUDE_REF)  # "E" or "W"
    longitude_dms = gps_ifd.get(_GPS_LONGITUDE)  # tuple of 3 IFDRationals

    if not all([latitude_ref, latitude_dms, longitude_ref, longitude_dms]):
        return None
    if len(latitude_dms) < 3 or len(longitude_dms) < 3:
        return None

    latitude = float(latitude_dms[0]) + float(latitude_dms[1]) / 60 + float(latitude_dms[2]) / 3600
    longitude = (
        float(longitude_dms[0]) + float(longitude_dms[1]) / 60 + float(longitude_dms[2]) / 3600
    )

    latitude *= -1 if latitude_ref == "S" else 1
    longitude *= -1 if longitude_ref == "W" else 1

    return GEOSPoint(longitude, latitude)


NORMALIZED_IMAGE_EXT = "jpg"
# quality=75 is Pillow's default.
NORMALIZED_JPEG_SAVE_KWARGS = {"quality": 75}
# Largest width or height libjpeg can write (JPEG_MAX_DIMENSION; the format allows 65535).
MAX_JPEG_DIMENSION = 65500
# Source formats (as detected by Pillow) that are already JPEG-compressed. Every other
# format may have full colour detail to keep, so it is saved with subsampling=0 (4:4:4)
# instead of Pillow's default 4:2:0, since colour matters for coral classification
# (e.g. bleaching), and its ICC profile is carried over.
JPEG_IMAGE_FORMATS = {"JPEG", "MPO"}
# JPEG has no alpha, so transparent and partially transparent pixels are blended onto this.
NORMALIZED_IMAGE_BACKGROUND = (255, 255, 255, 255)


def _full_scale_value(image: PILImage.Image) -> float:
    # The sample value that maps to white. 16-bit data has a fixed range. 32-bit and
    # float data do not, so use the smallest common range that holds the brightest
    # pixel: 0-1 (float), 0-255, 0-65535, or else the brightest pixel itself.
    if image.mode.startswith("I;16"):
        return 65535
    high = image.getextrema()[1]
    if image.mode == "F" and high <= 1:
        return 1
    if high <= 255:
        return 255
    if high <= 65535:
        return 65535
    return high


def _scale_to_8bit(image: PILImage.Image) -> PILImage.Image:
    # Pillow's I;16/I/F -> L/RGB conversion clips at 255 rather than scaling, which
    # turns nearly every value white (or black, for 0-1 float data), so scale the
    # full range of the data onto 0-255 first. Values below 0 become black.
    wide = image if image.mode in ("I", "F") else image.convert("I")
    # The original mode, since converting to "I" loses that the data is 16-bit.
    full_scale = _full_scale_value(image)
    if full_scale == 255:
        scaled = wide.convert("L")
    else:
        scaled = wide.point(lambda v: v * (255 / full_scale)).convert("L")
    scaled.info.pop("transparency", None)

    # A tRNS colour key is a high-bit-depth value that no scaled pixel can match, so
    # turn it into an alpha band from the unscaled data before it is lost.
    key = image.info.get("transparency")
    if isinstance(key, int):
        mask = ImageMath.lambda_eval(lambda a: (a["w"] != key) * 255, w=wide).convert("L")
        scaled.putalpha(mask)
    return scaled


def _has_transparent_pixels(image: PILImage.Image) -> bool:
    # An alpha band is often fully opaque (e.g. RGBA exports of photos). Compositing
    # those makes several full-size copies for no change, so check the band first.
    if "A" in image.getbands():
        return image.getchannel("A").getextrema()[0] < 255
    # Palette or colour-key (tRNS) transparency.
    return image.has_transparency_data


# EXIF Orientation value -> counter-clockwise rotation that makes the image upright.
_ORIENTATION_ROTATIONS = {3: 180, 6: 270, 8: 90}


def _exif_rotation(image: PILImage.Image) -> int:
    try:
        orientation = image.getexif().get(ExifTags.Base.Orientation)
    except (AttributeError, KeyError, IndexError, SyntaxError, ValueError):
        return 0
    return _ORIENTATION_ROTATIONS.get(orientation, 0)


def _is_rgb_icc_profile(icc_profile: bytes | None) -> bool:
    # Bytes 16-20 of an ICC header are the data colour space signature.
    return bool(icc_profile) and icc_profile[16:20] == b"RGB "


def _jpeg_save_kwargs(full_chroma: bool, icc_profile: bytes | None = None) -> dict:
    # Save settings for every JPEG written: the stored image and its thumbnail.
    save_kwargs = dict(NORMALIZED_JPEG_SAVE_KWARGS)
    if full_chroma:
        save_kwargs["subsampling"] = 0
        # Pillow drops the ICC profile on save unless it is passed explicitly. Keep
        # it only when it describes RGB data, so it still matches the pixels after
        # the RGB conversion; a CMYK/grey profile would not.
        if _is_rgb_icc_profile(icc_profile):
            save_kwargs["icc_profile"] = icc_profile
    return save_kwargs


def save_normalized_imagefile(instance: Image):
    file_obj = _get_file_for_reading(instance.image)

    with PILImage.open(file_obj) as image_file:
        save_kwargs = _jpeg_save_kwargs(
            full_chroma=image_file.format not in JPEG_IMAGE_FORMATS,
            icc_profile=image_file.info.get("icc_profile"),
        )

        # Read before the conversions below, which don't keep EXIF.
        rotation = _exif_rotation(image_file)

        # More than 8 bits per sample: 16-bit, 32-bit integer or 32-bit float.
        if image_file.mode.startswith("I;16") or image_file.mode in ("I", "F"):
            image_file = _scale_to_8bit(image_file)

        # A plain convert("RGB") would drop alpha and expose the hidden colour under
        # transparent pixels, so composite anything with transparency (alpha band,
        # palette or colour-key tRNS) onto the background first.
        if _has_transparent_pixels(image_file):
            rgba = image_file.convert("RGBA")
            background = PILImage.new("RGBA", rgba.size, NORMALIZED_IMAGE_BACKGROUND)
            image_file = PILImage.alpha_composite(background, rgba)

        # JPEG has no alpha channel or palette/16-bit modes, so flatten to RGB first.
        if image_file.mode != "RGB":
            image_file = image_file.convert("RGB")

        # Rotate after flattening to RGB, so transparency never has to survive a rotation.
        if rotation:
            image_file = image_file.rotate(rotation, expand=True)

        # Every upload is stored as JPEG regardless of the source format.
        # Saving the orientated image back to the image record
        # strips out the EXIF data, which is intentional.
        img_content = BytesIO()
        image_file.save(img_content, format="JPEG", **save_kwargs)

        # Wrap the BytesIO directly (no copy) and stash it for post_save so
        # thumbnail creation and checksum can read from the buffer already in
        # memory instead of fetching the file back from S3.
        img_content.seek(0)
        instance.image = File(img_content, name=instance.image.name)
        instance._normalized_image_buf = img_content


def store_exif(instance: Image) -> None:
    file_obj = _get_file_for_reading(instance.image)

    with PILImage.open(file_obj) as img:
        exif = img.getexif()

    if not exif:
        return

    gps_ifd = exif.get_ifd(_GPS_IFD_TAG)
    exif_ifd = exif.get_ifd(_EXIF_IFD_TAG)

    # Build a flat dict of all EXIF tags using PIL string names, skipping IFD pointers.
    # We iterate three sources in order: IFD0 (top-level) → GPS sub-IFD → EXIF sub-IFD.
    # If the same tag name appears in more than one IFD (e.g. "DateTime" can exist in
    # both IFD0 and the EXIF sub-IFD), the later source wins.  Sub-IFD values are more
    # specific (DateTimeOriginal vs DateTime) so this ordering is intentional.
    ifd_pointer_tags = {_GPS_IFD_TAG, _EXIF_IFD_TAG}
    exif_details = {}

    for tag_id, value in exif.items():
        if tag_id in ifd_pointer_tags:
            continue
        v = _normalize_exif_value(value)
        if v is not None:
            exif_details[TAGS.get(tag_id, str(tag_id))] = v

    for tag_id, value in gps_ifd.items():
        v = _normalize_exif_value(value)
        if v is not None:
            exif_details[GPSTAGS.get(tag_id, str(tag_id))] = v

    for tag_id, value in exif_ifd.items():
        v = _normalize_exif_value(value)
        if v is not None:
            exif_details[TAGS.get(tag_id, str(tag_id))] = v

    instance.data = instance.data or {}
    instance.data["exif"] = exif_details
    instance.location = extract_location(gps_ifd)
    instance.photo_timestamp = extract_datetime_stamp(exif_ifd, gps_ifd)


def create_classification_status(image, status, message=None):
    """Return False if the image row no longer exists, True otherwise.

    True does not guarantee the row was written: any other write error is logged and
    swallowed so a transient DB fault never stops classification.
    """
    try:
        with transaction.atomic():
            # Lock and verify image exists
            if not Image.objects.filter(id=image.pk).select_for_update().exists():
                logger.warning(f"Image {image.pk} was deleted, skipping status update")
                return False
            ClassificationStatus.objects.create(image=image, status=status, message=message)
    except IntegrityError:
        # Image was deleted after check but before create
        logger.warning(f"Image {image.pk} was deleted during status update")
        return False
    except Exception as err:
        logger.warning(f"Writing classification status Image {image.pk}, status: {status}: {err}")
    return True


def generate_points(image: Image, num_points: int, margin: tuple[int, int] = (0, 0)):
    assert len(margin) == 2

    if image.original_image_height and image.original_image_width:
        h = image.original_image_height
        w = image.original_image_width
    else:
        h = image.image.height
        w = image.image.width

    points_per_side = math.ceil(math.sqrt(num_points)) + 1
    shift_y = (h - 2 * margin[0]) / points_per_side
    shift_x = (w - 2 * margin[1]) / points_per_side

    points_per_side -= 1

    start_x = margin[1] + shift_x
    start_y = margin[0] + shift_y
    coords = []
    for y in range(points_per_side):
        cur_y = int(start_y + (shift_y * y))
        for x in range(points_per_side):
            coords.append((cur_y, int(start_x + (shift_x * x))))

    return coords


@transaction.atomic
def _write_classification_results(image, point_predictions, classifier_record):
    # Lock the image row, as create_classification_status does: a concurrent delete
    # otherwise breaks the Point foreign key part way through bulk_create.
    if not Image.objects.filter(id=image.pk).select_for_update().exists():
        logger.warning(f"Image {image.pk} was deleted, skipping classification results")
        return

    # A confirmed annotation, or an unconfirmed but human-authored one, marks a
    # human's work on this point — never destroy either under a redelivered job.
    if (
        Point.objects.filter(image=image)
        .filter(Q(annotations__is_confirmed=True) | Q(annotations__is_machine_created=False))
        .exists()
    ):
        logger.info("Image %s has reviewed points; skipping re-classification", image.pk)
        return

    # SQS redelivers, and (image, row, column) carries no unique constraint, so a
    # second delivery of the same job would otherwise double every point.
    Point.objects.filter(image=image).delete()

    _annotations = []
    _points = []
    created_on = timezone.now()

    for row, col, scores in point_predictions:
        point = Point(
            row=row,
            column=col,
            image=image,
            created_on=created_on,
            updated_on=created_on,
        )
        _points.append(point)
        for label, score in scores[0:3]:
            ba_id, gf_id = parse_bagf_label(label)
            if score >= settings.CLASSIFIED_THRESHOLD and ba_id:
                _annotations.append(
                    Annotation(
                        point=point,
                        classifier=classifier_record,
                        benthic_attribute_id=ba_id,
                        growth_form_id=gf_id,
                        score=score * 100,
                        is_confirmed=score >= settings.AUTOCONFIRM_THRESHOLD,
                        created_on=created_on,
                        updated_on=created_on,
                        is_machine_created=True,
                    )
                )

    Point.objects.bulk_create(_points)
    Annotation.objects.bulk_create(_annotations)


def _classify_image(image_record_id, num_points=None):
    image = Image.objects.get_or_none(id=image_record_id)
    if not image:
        return

    # A user can delete the image (and its S3 file) while the job sits in the queue;
    # invoking the Lambda then only produces a spurious processing_error.
    if not create_classification_status(image, ClassificationStatus.RUNNING):
        return

    try:
        classifier_record = Classifier.active()
        points = generate_points(image, num_points or settings.INFERENCE_DEFAULT_NUM_POINTS)
        result = classify_via_lambda(image, points)
        _write_classification_results(image, result.point_predictions, classifier_record)

        if result.feature_vector_name:
            # A queryset update records exactly the key the Lambda wrote: no re-upload,
            # no get_available_name suffix, and no post_save re-checksum from S3.
            updated = Image.objects.filter(pk=image.pk).update(
                feature_vector_file=result.feature_vector_name
            )
            if not updated:
                # Deleted mid-run: no row records this file, so nothing else will remove it.
                image.get_storage().delete(result.feature_vector_name)

        create_classification_status(image, ClassificationStatus.COMPLETED)
    except Exception as err:
        # The locked write waits out an in-flight delete, whose post_delete signal
        # removes the S3 file before the row delete commits. Deleted mid-run, the
        # failure is expected and retrying cannot help.
        if not create_classification_status(image, ClassificationStatus.FAILED, str(err)):
            logger.warning(f"image {image_record_id} was deleted during classification: {err}")
            return
        # [classify.processing_error] is the literal the CloudWatch metric filter in
        # iac/stacks/constructs/alerts.py matches on the image worker's log group; a
        # retryable failure already has the SQS DLQ alarm behind it, so only a
        # permanent one — with no other signal — is marked here.
        retryable = getattr(err, "retryable", False)
        if retryable:
            logger.warning(f"classifying image {image_record_id} failed, retrying: {err}")
        else:
            logger.exception(
                f"[classify.processing_error] classifying image {image_record_id} failed"
            )
        # Re-raise only a retryable failure so SQS redelivers it; the status/results
        # writes above are idempotent, so re-running this job is safe.
        if retryable:
            raise


def classify_image_job(image_record_id, num_points=None):
    return submit_image_job(
        0,
        True,
        _classify_image,
        image_record_id=image_record_id,
        num_points=num_points,
        visibility_timeout=settings.INFERENCE_JOB_VISIBILITY_TIMEOUT,
    )


def _create_annotations_files(image_ids):
    """Build/upload the confirmed-annotations CSV for each image.

    Submit deletes its CollectRecord before this job runs; an edit shortly after submit
    recreates one with the same id (see transect_method_to_collect_record). Any image
    whose collect_record_id is live was therefore edited back out of submitted state
    since this job was queued, and post_edit already cleared/will clear its file - skip
    it rather than resurrect a stale CSV for an unsubmitted record.

    Raises if any image failed, so SQS redelivers the whole batch (safe: create_annotations_file
    overwrites the same key, and an unaffected image just gets harmlessly rebuilt again).
    """
    images_by_id = Image.objects.in_bulk(image_ids)
    live_collect_record_ids = set(
        CollectRecord.objects.filter(
            id__in={image.collect_record_id for image in images_by_id.values()}
        ).values_list("id", flat=True)
    )

    failed_image_ids = []
    for image_id in image_ids:
        image = images_by_id.get(image_id)
        if image is None:
            logger.info(f"Skipping annotations file for image {image_id}: image no longer exists")
            continue
        if image.collect_record_id in live_collect_record_ids:
            logger.info(
                f"Skipping annotations file for image {image_id}: "
                "collect record was edited back out of submitted state"
            )
            continue
        try:
            image.create_annotations_file()
        except Exception:
            logger.exception(f"Failed to create annotations file for image {image_id}")
            failed_image_ids.append(image_id)

    if failed_image_ids:
        raise RuntimeError(f"Failed to create annotations files for images: {failed_image_ids}")


# Per-job visibility ceiling, well under SQS's 43200s (12h) hard limit: a batch
# needing more than this splits into multiple jobs instead of one that would tie
# up a worker slot for the maximum possible window.
_MAX_BATCH_VISIBILITY_TIMEOUT = 1800


def create_annotations_files_job(image_ids):
    per_image = settings.ANNOTATIONS_FILE_JOB_SECONDS_PER_IMAGE
    max_batch_size = max(1, _MAX_BATCH_VISIBILITY_TIMEOUT // per_image)

    job_ids = []
    for start in range(0, len(image_ids), max_batch_size):
        batch = image_ids[start : start + max_batch_size]
        visibility_timeout = max(settings.SQS_MESSAGE_VISIBILITY, len(batch) * per_image)
        job_ids.append(
            submit_job(
                0,
                True,
                _create_annotations_files,
                image_ids=batch,
                visibility_timeout=visibility_timeout,
            )
        )
    return job_ids


def chunked_queryset_dataframe(qs, chunk_size=10000):
    buffer = []
    for obj in qs.iterator(chunk_size=chunk_size):
        buffer.append(obj)
        if len(buffer) >= chunk_size:
            yield pd.DataFrame(buffer)
            buffer.clear()
    if buffer:
        yield pd.DataFrame(buffer)


def get_site_regions(site_ids):
    sites = Site.objects.filter(id__in=site_ids).exclude(location__isnull=True)

    site_to_region = {}
    for site in sites:
        region = Region.objects.filter(geom__intersects=site.location).first()
        if region:
            site_to_region[str(site.id)] = {
                "region_id": str(region.id),
                "region_name": region.name,
            }
        else:
            site_to_region[str(site.id)] = {
                "region_id": None,
                "region_name": None,
            }

    return site_to_region


def _process_annotations_df(df):
    df.rename(
        columns={
            "point__image_id": "image_id",
            "point__row": "row",
            "point__column": "col",
            "benthic_attribute__name": "benthic_attribute_name",
            "growth_form__name": "growth_form_name",
        },
        inplace=True,
    )

    uuid_cols = ["id", "image_id", "point_id", "benthic_attribute_id", "growth_form_id"]
    for col in uuid_cols:
        if col in df.columns:
            df[col] = df[col].astype(str)

    image_ids = df["image_id"].unique().tolist()
    images = Image.objects.filter(id__in=image_ids)
    image_to_site = {str(image.id): str(image.site.id) for image in images if image.site}

    site_to_region = get_site_regions(image_to_site.values())

    def get_region_info(image_id):
        site_id = image_to_site.get(image_id)
        region = site_to_region.get(site_id, {"region_id": None, "region_name": None})
        return pd.Series([region["region_id"], region["region_name"]])

    df[["region_id", "region_name"]] = df["image_id"].apply(get_region_info).apply(pd.Series)

    return df


def export_annotations_to_parquet_streaming(output_path, chunk_size=10000):
    valid_image_ids = (
        Image.objects.annotate(
            has_valid_obs=Exists(
                ObsBenthicPhotoQuadrat.objects.filter(
                    image=OuterRef("pk"),
                    **{f"{ObsBenthicPhotoQuadrat.project_lookup}__status__gt": Project.TEST},
                )
            )
        )
        .filter(has_valid_obs=True)
        .values_list("id", flat=True)
    )

    qs = (
        Annotation.objects.select_related(
            "point", "point__image", "benthic_attribute", "growth_form"
        )
        .filter(
            is_confirmed=True,
            point__image_id__in=valid_image_ids,
        )
        .order_by("point__image__id", "point__row", "point__column")
        .values(
            "id",
            "point__image_id",
            "point_id",
            "point__row",
            "point__column",
            "benthic_attribute_id",
            "benthic_attribute__name",
            "growth_form_id",
            "growth_form__name",
            "updated_on",
        )
    )
    if not qs.exists():
        print("No confirmed annotations found. Nothing to export.")
        return None

    writer = None
    total = 0

    try:
        for df in chunked_queryset_dataframe(qs, chunk_size):
            df = _process_annotations_df(df)
            table = pa.Table.from_pandas(df)
            if writer is None:
                writer = pq.ParquetWriter(output_path, table.schema)
            writer.write_table(table)
            total += len(df)
    finally:
        if writer:
            writer.close()

    print(f"Exported {total} annotations to {output_path}")
    return Path(output_path)


def export_annotations_parquet(chunk_size=10000):
    with NamedTemporaryFile(mode="wb", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    try:
        output = export_annotations_to_parquet_streaming(tmp_path, chunk_size)

        if output and output.exists():
            upload_file(
                settings.IMAGE_PROCESSING_BUCKET,
                output,
                f"{settings.IMAGE_S3_PATH}{ANNOTATIONS_PARQUET_FILE_NAME}",
                content_type="application/x-parquet",
                aws_access_key_id=settings.IMAGE_BUCKET_AWS_ACCESS_KEY_ID,
                aws_secret_access_key=settings.IMAGE_BUCKET_AWS_SECRET_ACCESS_KEY,
            )

            print(
                f"Uploaded to {settings.IMAGE_PROCESSING_BUCKET}: {ANNOTATIONS_PARQUET_FILE_NAME}"
            )

    finally:
        if tmp_path.exists():
            tmp_path.unlink()
