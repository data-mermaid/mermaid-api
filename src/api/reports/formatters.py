from api.models import (
    BLEACHING_STATUS_CHOICES,
    BLEACHING_STATUS_KEYS,
    BLEACHINGQC_STATUS_KEYS,
    ObsColoniesBleached,
    Project,
)

DATA_POLICIES = dict(Project.DATA_POLICIES)
BLEACHING_STATUS_LABELS = dict(BLEACHING_STATUS_CHOICES)
# Separator for multi-value fields in tabular exports; values (e.g. tag names) may contain commas
MULTI_VALUE_SEPARATOR = "; "


def handle_none(default_val=None):
    def decorator(func):
        def wrapper(*args, **kwargs):
            if args[0] is None:
                return default_val

            return func(*args, **kwargs)

        return wrapper

    return decorator


@handle_none()
def to_str(value, field, row, serializer_instance):
    return str(value)


@handle_none()
def to_float(value, field, row, serializer_instance):
    return float(value)


@handle_none()
def to_latitude(value, field, row, serializer_instance):
    return value.y


@handle_none()
def to_longitude(value, field, row, serializer_instance):
    return value.x


@handle_none()
def to_year(value, field, row, serializer_instance):
    return value.year


@handle_none()
def to_month(value, field, row, serializer_instance):
    return value.month


@handle_none()
def to_day(value, field, row, serializer_instance):
    return value.day


@handle_none()
def to_join_list(value, field, row, serializer_instance):
    return MULTI_VALUE_SEPARATOR.join(value)


@handle_none()
def to_governance(value, field, row, serializer_instance):
    return MULTI_VALUE_SEPARATOR.join(value)


@handle_none()
def to_names(value, field, row, serializer_instance):
    vals = [v["name"] for v in value]
    return MULTI_VALUE_SEPARATOR.join(vals)


@handle_none()
def to_life_history(value, field, row, serializer_instance):
    if value is None:
        return None

    proportion = None
    for lh in value:
        if "name" in lh and "proportion" in lh and lh["name"] == field.key:
            proportion = lh["proportion"]
            break
    return proportion


@handle_none()
def to_protocol_value(value, field, row, serializer_instance):
    if (
        not hasattr(field, "protocol")
        or not hasattr(field, "key")
        or field.protocol not in value
        or field.key not in value[field.protocol]
    ):
        return None

    returnval = value[field.protocol][field.key]
    if isinstance(returnval, dict):
        returnval = ", ".join([f"{key}: {val}" for key, val in returnval.items()])
    return returnval


@handle_none()
def to_colonies_bleached(value, field, row, serializer_instance):
    if "colonies_bleached" not in value:
        return None

    field.key = "count_genera_avg"
    count_genera_avg = to_protocol_value(value, field, row, serializer_instance)
    field.key = "percent_normal_avg"
    percent_normal_avg = to_protocol_value(value, field, row, serializer_instance)
    field.key = "percent_pale_avg"
    percent_pale_avg = to_protocol_value(value, field, row, serializer_instance)
    field.key = "percent_bleached_avg"
    percent_bleached_avg = to_protocol_value(value, field, row, serializer_instance)

    return (
        f"Average genera count: {count_genera_avg}, Average normal %: {percent_normal_avg}, "
        f"Average pale %: {percent_pale_avg}, Average bleached %: {percent_bleached_avg}"
    )


@handle_none()
def to_percent_cover(value, field, row, serializer_instance):
    if "quadrat_benthic_percent" not in value:
        return None

    field.key = "percent_hard_avg_avg"
    percent_hard_avg_avg = to_protocol_value(value, field, row, serializer_instance)
    field.key = "percent_soft_avg_avg"
    percent_soft_avg_avg = to_protocol_value(value, field, row, serializer_instance)
    field.key = "percent_algae_avg_avg"
    percent_algae_avg_avg = to_protocol_value(value, field, row, serializer_instance)
    field.key = "quadrat_count_avg"
    quadrat_count_avg = to_protocol_value(value, field, row, serializer_instance)

    return (
        f"Average quadrat count: {quadrat_count_avg}, Average hard coral %: {percent_hard_avg_avg}, "
        f"Average soft coral %: {percent_soft_avg_avg}, Average macroalgae %: {percent_algae_avg_avg}"
    )


def to_bleaching_percents(value, field, row, serializer_instance):
    value = value or {}
    display = getattr(serializer_instance, "show_display_fields", False)
    return {
        (BLEACHING_STATUS_LABELS[status] if display else key): value.get(key)
        for status, key in BLEACHING_STATUS_KEYS
    }


def to_bleachingqc_percents(value, field, row, serializer_instance):
    value = value or {}
    display = getattr(serializer_instance, "show_display_fields", False)
    return {
        (
            ObsColoniesBleached._meta.get_field(count_field).verbose_name if display else key
        ): value.get(key)
        for key, count_field in BLEACHINGQC_STATUS_KEYS
    }


def to_yesno(value, field, row, serializer_instance):
    return "Yes" if value else "No"


def to_data_policy(value, field, row, serializer_instance):
    return DATA_POLICIES.get(value, "Unknown")
