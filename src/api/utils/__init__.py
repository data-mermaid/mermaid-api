import math
import numbers
import re
import subprocess
import unicodedata
import uuid
from gzip import GzipFile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from django.conf import settings
from django.contrib.admin.utils import NestedObjects
from django.core.exceptions import (
    ObjectDoesNotExist,
    SuspiciousFileOperation,
    ValidationError,
)
from django.db import IntegrityError, router
from django.db.models.deletion import ProtectedError
from django.db.models.fields.related import OneToOneRel
from django.utils import timezone
from django.utils.text import get_valid_filename
from django.utils.translation import gettext_lazy as _


class Testing:
    def __enter__(self):
        self._previous = settings.TESTING
        settings.TESTING = True

    def __exit__(self, *args, **kwargs):
        settings.TESTING = self._previous


def safe_get_valid_filename(name, default="untitled"):
    """Like django.utils.text.get_valid_filename, but falls back to `default`
    instead of raising SuspiciousFileOperation when the name can't be turned
    into a safe filename (e.g. names that are empty or made up entirely of
    characters that get stripped down to '', '.' or '..')."""
    try:
        return get_valid_filename(name)
    except SuspiciousFileOperation:
        return default


def normalize_email(email):
    """Strip invisible format characters (e.g. U+2060 WORD JOINER, zero-width
    spaces, BOM) and whitespace that sneak in via copy/paste, with NFKC
    normalization (folds full-width '＠' etc. to ASCII). NFKC runs before
    stripping, since it can expand characters into sequences containing spaces
    (e.g. '´' -> ' ́'), and again after, to recompose anything a removed
    character separated; the result is idempotent. Case is preserved."""
    if email is None:
        return None
    email = unicodedata.normalize("NFKC", str(email))
    stripped = "".join(
        ch for ch in email if not ch.isspace() and unicodedata.category(ch) not in ("Cf", "Cc")
    )
    return unicodedata.normalize("NFKC", stripped)


def is_match(string, match_patterns):
    for match_pattern in match_patterns:
        if re.search(match_pattern, string) is not None:
            return True
    return False


def get_or_create_safeish(model_cls, **kwargs):
    try:
        return model_cls.objects.get(**kwargs), False
    except ObjectDoesNotExist:
        try:
            return model_cls.objects.create(**kwargs), True
        except IntegrityError:
            return get_or_create_safeish(model_cls, **kwargs)


def calc_biomass_density(
    count,
    size,
    transect_len_surveyed,
    transect_width,
    constant_a,
    constant_b,
    constant_c,
):
    if (
        count is None
        or size is None
        or transect_len_surveyed is None
        or transect_width is None
        or constant_a is None
        or constant_b is None
        or constant_c is None
    ):
        return None

    constant_a = float(constant_a)
    constant_b = float(constant_b)
    constant_c = float(constant_c)

    size = float(size)

    # kg
    biomass = count * constant_a * math.pow((size * constant_c), constant_b) / 1000.0

    # m2 to hectares
    area = transect_len_surveyed * transect_width / 10000.0
    if area == 0:
        return None

    return biomass / area  # kg/ha


def get_subclasses(cls):
    for subclass in cls.__subclasses__():
        if subclass._meta.abstract:
            yield from get_subclasses(subclass)
            continue
        if subclass.__subclasses__():
            yield from get_subclasses(subclass)

        yield subclass


def get_related_transect_methods(model):
    related_objects = [f for f in model._meta.get_fields() if isinstance(f, OneToOneRel)]

    return [
        getattr(model, ro.related_name) for ro in related_objects if hasattr(model, ro.name or "")
    ]


def get_protected_related_objects(instance):
    using = router.db_for_write(instance)
    collector = NestedObjects(using=using)
    collector.collect([instance])
    return collector.protected


def delete_instance_and_related_objects(instance):
    protected_objs = get_protected_related_objects(instance)

    for obj in protected_objs:
        try:
            obj.delete()
        except ProtectedError:
            delete_instance_and_related_objects(obj)

    try:
        instance.delete()
    except ProtectedError:
        delete_instance_and_related_objects(instance)


def get_sample_unit_number(instance):
    self_number = ""
    self_label = ""
    if hasattr(instance, "number"):
        self_number = instance.number or ""
    if hasattr(instance, "label"):
        self_label = instance.label or ""
    if self_number == "":
        self_number = self_label
    elif self_label != "":
        self_number = f"{self_number} {self_label}"

    return self_number


def safe_sum(*args):
    return sum([v for v in args if isinstance(v, numbers.Number)])


def safe_division(numerator, denominator):
    if isinstance(numerator, numbers.Number) and isinstance(denominator, numbers.Number):
        return numerator * 1.0 / denominator
    return None


def get_value(dictionary, keys, delimiter="__"):
    if isinstance(keys, str):
        keys = keys.split(delimiter)
    if not keys or dictionary is None:
        return dictionary
    key = keys[0]
    if isinstance(dictionary, list):
        if not (isinstance(key, str) and key.isdigit()):
            return None
        index = int(key)
        if index >= len(dictionary):
            return None
        return get_value(dictionary[index], keys[1:])
    if not isinstance(dictionary, dict):
        return None
    return get_value(dictionary.get(key), keys[1:])


def set_value(dic, keys, value, delimiter="__"):
    if isinstance(keys, str):
        keys = keys.split(delimiter)

    for key in keys[:-1]:
        dic = dic.setdefault(key, {})
    dic[keys[-1]] = value


def truthy(val):
    return val in ("t", "T", "true", "True", True, 1)


def create_iso_date_string(delimiter="-", include_time=False):
    now = timezone.now()
    date_format = f"%y{delimiter}%m{delimiter}%d"
    if include_time:
        milliseconds = int(now.microsecond / 1000)
        date_format += f"_%H%M%S_{milliseconds:03d}"
    return now.strftime(date_format)


def create_timestamp(ttl=0):
    return timezone.now().timestamp() + ttl


def expired_timestamp(timestamp):
    tstamp = timestamp or create_timestamp()
    return create_timestamp() >= tstamp


def cast_float(val):
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def cast_int(val):
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def run_subprocess(command, std_input=None, to_file=None):
    proc: subprocess.CompletedProcess = None
    try:
        proc = subprocess.run(command, input=std_input, check=True, capture_output=True)

    except subprocess.CalledProcessError as e:
        print(e.stderr.decode("UTF-8", errors="replace"))
        raise e

    # print things like NOTICEs and WARNINGs
    if proc.stderr:
        print(proc.stderr.decode("UTF-8", errors="replace"))

    if to_file is not None:
        with open(to_file, "w", encoding="UTF-8") as f:
            f.write("DATA: \n")
            f.write(proc.stdout.decode("UTF-8", errors="replace"))
            f.write("ERR: \n")
            f.write(proc.stderr.decode("UTF-8", errors="replace"))


# source: https://stackoverflow.com/a/70310511/15624918
def combine_into(d, combined):
    for k, v in d.items():
        if isinstance(v, dict):
            combine_into(v, combined.setdefault(k, {}))
        else:
            combined[k] = v


def to_uuid(value):
    """Return value as a uuid.UUID, or None if it isn't a valid UUID.

    Only strings and UUID instances are accepted; anything else (int, dict, list, None) gives None.
    """
    if isinstance(value, uuid.UUID):
        return value
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def uuid_str_or_none(value):
    """Canonical (lowercase) string form of a UUID, or None if value isn't a valid UUID."""
    u = to_uuid(value)
    return str(u) if u else None


def is_uuid(val):
    return to_uuid(val) is not None


def normalize_uuid(value):
    """Canonical UUID string so equivalent spellings (e.g. uppercase) compare
    equal; None and non-UUID values keep their form."""
    if value is None:
        return None
    value = str(value)
    u = to_uuid(value)
    return str(u) if u else value


def delete_file(file_path):
    path = Path(file_path)
    try:
        if path.exists():
            Path(file_path).unlink()
    except Exception as e:
        print(f"Error deleting file: {e}")
        return False
    return True


def zip_file(file_path, zip_name):
    zip_file_path = file_path.with_name(f"{zip_name}.zip")
    with ZipFile(zip_file_path, "w", compression=ZIP_DEFLATED) as z:
        z.write(file_path, arcname=file_path.name)

    return zip_file_path


def gzip_file(file_path, gzip_name):
    gzip_file_path = Path(file_path).with_name(f"{gzip_name}.gz")
    with GzipFile(gzip_file_path, mode="w", compresslevel=5) as gz:
        with open(file_path, "rb") as f:
            gz.write(f.read())

    return gzip_file_path


def validate_max_year(value):
    current_year = timezone.now().year
    if value > current_year:
        raise ValidationError(
            _("%(value)s is in the future"),
            params={"value": value},
        )


def get_extent(extent):
    if not extent:
        return None

    # If extent is a string like 'BOX(xmin ymin,xmax ymax)'
    if isinstance(extent, str) and extent.startswith("BOX("):
        match = re.match(r"BOX\(([-\d.]+) ([-\d.]+),([-\d.]+) ([-\d.]+)\)", extent)
        if not match:
            return None
        xmin, ymin, xmax, ymax = map(float, match.groups())
    elif isinstance(extent, (tuple, list)) and len(extent) == 4:
        xmin, ymin, xmax, ymax = map(float, extent)
    else:
        return None

    return {
        "xmin": round(xmin, 3),
        "ymin": round(ymin, 3),
        "xmax": round(xmax, 3),
        "ymax": round(ymax, 3),
    }
