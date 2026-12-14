import uuid
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from operator import itemgetter

from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.fields import empty
from rest_framework.serializers import ListSerializer, Serializer

from .. import utils
from ..models import CollectRecord

__all__ = ["CollectRecordCSVListSerializer", "CollectRecordCSVSerializer"]

SAMPLE_DATE_FIELD = "data__sample_event__sample_date"
MONTH_DAY_SWAP_HINT = "Are you sure month and day numbers are in the right columns?"


class CollectRecordCSVListSerializer(ListSerializer):
    obs_field_identifier = "data__obs_"
    _formatted_records = None
    _sample_events = dict()

    def __init__(self, *args, **kwargs):
        # Track original record order
        self._row_index = None
        # Row ids where month/day values look swapped (month > 12, day <= 12)
        self._possible_date_swap_row_ids = set()
        super().__init__(*args, **kwargs)

    def split_list_fields(self, field_name, data, choices=None):
        val = data.get(field_name, empty)
        if val == empty:
            return

        if choices:
            data[field_name] = [choices.get(s.strip().lower()) for s in val.split(",")]
        else:
            data[field_name] = [s.strip() for s in val.split(",")]

    def map_column_names(self, row, column_map=None):
        # column_map (csv_header -> field_name) is built once per file in
        # format_data; fall back to the (memoized) child lookup for any key
        # not in it, e.g. a row with keys the first row didn't have.
        column_map = column_map or {}
        get_schemafield = self.child.get_schemafield
        return {
            (column_map[k] if k in column_map else get_schemafield(k)[0]): v
            for k, v in row.items()
        }

    def assign_choices(self, row, choices_sets):
        # choices_sets values are pre-normalized (see get_choices_sets) so this
        # only needs to normalize the row value, not rebuild the choices dict.
        for name, field in self.child.fields.items():
            raw_val = field.get_value(row)
            choices = choices_sets.get(name)
            if choices is None:
                continue
            try:
                val = self._normalize(raw_val)
                # Fall back to the original (unnormalized) value, not the
                # lowercased/stripped one, so an unresolved value still shows
                # the user's actual input if it surfaces in an error message.
                row[name] = choices.get(val, raw_val)
            except (ValueError, TypeError):
                row[name] = None

    def get_sample_event_date(self, row):
        if "data__sample_event__sample_date__year" not in row:
            return None
        if "data__sample_event__sample_date__month" not in row:
            return None
        if "data__sample_event__sample_date__day" not in row:
            return None

        year = row["data__sample_event__sample_date__year"]
        month = row["data__sample_event__sample_date__month"]
        day = row["data__sample_event__sample_date__day"]

        if self._looks_like_month_day_swap(month, day):
            self._possible_date_swap_row_ids.add(row["id"])

        return f"{year}-{month}-{day}"

    def _looks_like_month_day_swap(self, month, day):
        # A month value >12 with a day value that would itself be a valid
        # month is a strong signal the two columns were entered swapped.
        try:
            month_int = int(month)
            day_int = int(day)
        except (TypeError, ValueError):
            return False
        return month_int > 12 and 1 <= day_int <= 12

    def remove_extra_data(self, row):
        field_names = set(self.child.fields.keys())
        row_keys = set(row.keys())
        diff_keys = row_keys.difference(field_names)

        for name in diff_keys:
            del row[name]

    def _normalize(self, val):
        if isinstance(val, str):
            return val.strip().lower()
        return val

    def _get_reverse_choices(self, field):
        return dict((v, k) for k, v in field.choices.items())

    def _normalize_choices(self, choices):
        return {self._normalize(label): value for label, value in choices.items()}

    def get_choices_sets(self):
        choices = dict()
        for name, field in self.child.fields.items():
            if hasattr(field, "choices"):
                choices[name] = self._normalize_choices(self._get_reverse_choices(field))
            elif hasattr(self.child, "project_choices") and name in self.child.project_choices:
                choices[name] = self._normalize_choices(self.child.project_choices[name])

        return choices

    def sort_records(self, data):
        if hasattr(self.child, "ordering_field") is False or self.child.ordering_field is None:
            return data

        return sorted(data, key=lambda item: item.get(self.child.ordering_field))

    def format_data(self, data):
        assert (
            hasattr(self.child, "protocol") and self.child.protocol is not None
        ), "protocol is required serializer property"

        assert (
            hasattr(self.child, "error_row_offset") is True
            or isinstance(self.child.error_row_offset, int) is False
        ), "error_row_offset is must be an int"

        if hasattr(self.child, "error_row_offset"):
            error_row_offset = self.child.error_row_offset
        else:
            error_row_offset = 1

        fmt_rows = []
        # Handle multiple-select project choices separately
        choices_sets = {k: v for k, v in self.get_choices_sets().items() if k != "data__observers"}
        protocol = self.child.protocol
        self._row_index = dict()

        # Convert data to a list if it's an iterator (e.g., csv.DictReader)
        data_list = list(data) if not isinstance(data, list) else data

        header_map = {}
        # Create header_map for child serializers that need to access original column names
        # This maps field names to original CSV column headers
        # column_map is the forward mapping (CSV column header -> field name),
        # resolved once here instead of once per cell in map_column_names.
        column_map = {}
        if data_list:
            first_row = data_list[0]
            for csv_header in first_row.keys():
                field_name = self.child.get_schemafield(csv_header)[0]
                header_map[field_name] = csv_header
                column_map[csv_header] = field_name
        self.child.header_map = header_map

        # Store original data for child serializers that need to access it
        self.child.original_data = data_list

        for n, row in enumerate(data_list):
            fmt_row = self.map_column_names(row, column_map)
            pk = str(uuid.uuid4())
            self._row_index[pk] = n + 1 + error_row_offset
            fmt_row["id"] = pk
            fmt_row["stage"] = CollectRecord.SAVED_STAGE
            fmt_row["data__sample_event__sample_date"] = self.get_sample_event_date(fmt_row)
            fmt_row["data__protocol"] = protocol

            self.remove_extra_data(fmt_row)
            self.assign_choices(fmt_row, choices_sets)
            self.split_list_fields("data__observers", fmt_row)

            fmt_rows.append(fmt_row)

        self._formatted_records = fmt_rows
        self.child._row_index = self._row_index
        return fmt_rows

    def validate(self, data):
        # Validate common Transect level fields
        return data

    def run_validation(self, data=empty):
        return super().run_validation(data=self.format_data(data))

    @classmethod
    def create_key(cls, record, keys, delimiter="__"):
        return "::".join(
            cls._key_value(utils.get_value(record, k, delimiter=delimiter)) for k in sorted(keys)
        )

    @classmethod
    def _key_value(cls, v):
        # Order-independent, so rows with the same list values in a different order
        # (e.g. observers) get the same key
        if isinstance(v, list):
            if v and isinstance(v[0], dict):
                dictkeys = [cls.create_key(skey, skey.keys()) for skey in v]
                return ",".join(sorted(dictkeys))
            return ",".join([str(s) for s in sorted(v)])
        if isinstance(v, dict):
            return ",".join([str(v[i]) for i in sorted(v)])
        return str(v)

    def get_group_by_fields(self):
        group_fields = []
        for name, field in self.child.get_fields().items():
            if (
                field.required is True
                and name.startswith(self.obs_field_identifier) is False
                and name.lower() not in self.child.excluded_group_fields
            ):
                group_fields.append(name)
        if self.child.additional_group_fields:
            group_fields.extend(self.child.additional_group_fields)
        return group_fields

    def group_records(self, records):
        group_fields = self.get_group_by_fields()
        groups = OrderedDict()
        records = self.sort_records(records)
        for record in records:
            key = self.create_key(record, group_fields)
            obs_list = [
                utils.get_value(record, obs_field) for obs_field in self.child.observations_fields
            ]

            if key not in groups:
                for obs_field, obs in zip(self.child.observations_fields, obs_list):
                    if obs is None:
                        utils.set_value(record, obs_field, value=[])
                        continue
                    utils.set_value(record, obs_field, value=[obs])
                groups[key] = record
            else:
                for obs_field, obs in zip(self.child.observations_fields, obs_list):
                    if obs is None:
                        continue
                    utils.get_value(groups[key], obs_field).append(obs)

        return groups.values()

    def create(self, validated_data):
        records = super().create(validated_data)
        output = self.group_records(records)

        objs = [
            CollectRecord(
                id=rec["id"],
                stage=rec["stage"],
                project_id=rec["project"],
                profile_id=rec["profile"],
                data=rec["data"],
            )
            for rec in output
        ]
        collect_records = [cr.ensure_obs_ids() or cr for cr in objs]
        return CollectRecord.objects.bulk_create(collect_records)

    @property
    def formatted_errors(self):
        errors = self.errors
        format_error = self.child.format_error

        fmt_errors = []
        self._formatted_records = self._formatted_records or []
        for error, rec in zip(errors, self._formatted_records):
            if bool(error) is True:
                fmt_error = format_error(error)
                fmt_error["$row_number"] = self._row_index[rec["id"]]
                if rec["id"] in self._possible_date_swap_row_ids and SAMPLE_DATE_FIELD in fmt_error:
                    fmt_error[SAMPLE_DATE_FIELD]["description"].append(MONTH_DAY_SWAP_HINT)
                fmt_errors.append(fmt_error)

        return sorted(fmt_errors, key=itemgetter("$row_number"))


class CollectRecordCSVSerializer(Serializer):
    protocol = None
    sample_unit = None
    observations_fields = None
    error_row_offset = 1

    # By Default:
    # - required fields are used
    # - "id" is excluded
    # - "observations_fields" fields are ignored
    additional_group_fields = []
    excluded_group_fields = ["id"]

    # Inheritors can declare 'composite' fields, which map from the actual field name
    # to a list of suffixes corresponding in the same order to comma-separated labels
    # stored in the field's `label` field. Example:
    #     composite_fields = {"data__sample_event__sample_date": ["year", "month", "day"]}
    composite_fields = []

    # PROJECT RELATED CHOICES
    project_choices = {
        "data__sample_event__site": None,
        "data__sample_event__management": None,
        "data__observers": None,
    }

    # Fields common to all ingestion serializers, excluded from schema definition.
    # All fields declared in inheritors will be used for schema generation and validation;
    # the order of those field declarations is preserved in csv headers and json schema lists.
    id = serializers.UUIDField(format="hex_verbose")
    stage = serializers.IntegerField()
    project = serializers.UUIDField(format="hex_verbose")
    profile = serializers.UUIDField(format="hex_verbose")
    data__protocol = serializers.CharField(required=True, allow_blank=False)

    class Meta:
        list_serializer_class = CollectRecordCSVListSerializer

    def __init__(self, data=None, instance=None, project_choices=None, **kwargs):
        if instance is not None:
            raise NotImplementedError("instance argument not implemented")
        if isinstance(data, Mapping):
            self.original_data = data.copy()
        elif isinstance(data, Sequence) and isinstance(data, str) is False:
            self.original_data = [d for d in data]
        else:
            self.original_data = None

        if project_choices:
            self.project_choices = project_choices

        super().__init__(instance=None, data=data, **kwargs)

    @classmethod
    def many_init(cls, *args, **kwargs):
        if "data" in kwargs and isinstance(kwargs["data"], (dict, OrderedDict)):
            kwargs["data"] = [kwargs["data"]]
        return super().many_init(*args, **kwargs)

    def get_initial(self):
        if not isinstance(self.original_data, Mapping):
            return OrderedDict()

        return OrderedDict(
            [
                (field_name, field.get_value(self.original_data))
                for field_name, field in self.fields.items()
                if (field.get_value(self.original_data) == empty) and not field.read_only
            ]
        )

    def clean(self, data):
        for name, field in self.fields.items():
            if field.default is empty or getattr(field, "allow_blank", True) is not False:
                continue
            value = data.get(name)
            if isinstance(value, str) and value.strip() == "":
                del data[name]
        return data

    def run_validation(self, data=empty):
        if data is not empty:
            data = self.clean(data)
        return super().run_validation(data)

    def validate_data__observers(self, val):
        project_profiles = self.project_choices.get("data__observers")
        val = val or []
        for email in val:
            if email.lower() not in project_profiles:
                raise ValidationError(f"{email} doesn't exist")
        return val

    _valid_project_choice_ids = None

    def _validate_project_choice(self, choices_key, val, label):
        # assign_choices() resolves a matching name to its id; if it didn't
        # match, val is still the raw name from the CSV. Valid ids are cached
        # on the instance since this runs once per row but project_choices
        # itself is fixed for the lifetime of this (per-request) serializer.
        if self._valid_project_choice_ids is None:
            self._valid_project_choice_ids = {}
        valid_ids = self._valid_project_choice_ids.get(choices_key)
        if valid_ids is None:
            valid_ids = set((self.project_choices.get(choices_key) or {}).values())
            self._valid_project_choice_ids[choices_key] = valid_ids
        if val not in valid_ids:
            raise ValidationError(f'{label} "{val}" does not exist in this project')
        return val

    def validate_data__sample_event__site(self, val):
        return self._validate_project_choice("data__sample_event__site", val, "Site")

    def validate_data__sample_event__management(self, val):
        return self._validate_project_choice("data__sample_event__management", val, "Management")

    def validate(self, data):
        # Validate common Transect level fields
        return super().validate(data)

    def create_path(self, field_path, node, val):
        path = field_path.pop(0)
        if path not in node:
            if len(field_path) >= 1:
                node[path] = dict()
                self.create_path(field_path, node[path], val)
            else:
                node[path] = val
        else:
            if len(field_path) >= 1:
                self.create_path(field_path, node[path], val)
            else:
                node[path] = val
        return node

    def create(self, validated_data):
        output = validated_data.copy()
        for name, field in self.fields.items():
            if self.skip_field(output, name) is True:
                continue
            field_path = field.field_name.split("__")
            val = validated_data.get(name)
            output = self.create_path(field_path, output, val)

        # Need to serialize observers after validation to avoid
        # unique id errors
        project_profiles = self.project_choices.get("data__observers")
        ob_emails = output["data"]["observers"]
        output["data"]["observers"] = [
            project_profiles[ob_email.lower()]
            for ob_email in ob_emails
            if ob_email.lower() in project_profiles
        ]

        return output

    # Field names of each inheritor's base serializer, keyed by base class.
    # Declared fields are fixed per class, so building the base serializer
    # once per process is enough.
    _base_field_names_cache = {}
    # Per-instance caches; see get_schemafields and get_schemafield.
    _schemafields = None
    _schemafield_memo = None

    @classmethod
    def get_base_field_names(cls):
        base_cls = cls.__mro__[1]
        field_names = CollectRecordCSVSerializer._base_field_names_cache.get(base_cls)
        if field_names is None:
            field_names = frozenset(base_cls().fields.keys())
            CollectRecordCSVSerializer._base_field_names_cache[base_cls] = field_names
        return field_names

    def get_schemafields(self):
        if self._schemafields is None:
            base_csv_serializer_fields = self.get_base_field_names()
            self._schemafields = {
                k: v for k, v in self.fields.items() if k not in base_csv_serializer_fields
            }
        return self._schemafields

    def get_field_labels(self, field):
        return [f"{label} *" if field.required else label for label in field.label.split(",")]

    def get_schema_labels(self):
        schema_labels = []
        for fieldname, field in self.get_schemafields().items():
            labels = self.get_field_labels(field)
            schema_labels.extend(labels)
        return schema_labels

    def get_schemafield_name(self, field, header):
        fieldname = getattr(field, "field_name", "unknown_field")
        if fieldname in self.composite_fields:
            suffix = "__"
            for n, label in enumerate(self.get_field_labels(field)):
                if label in header:
                    suffix = f"{suffix}{self.composite_fields[field.field_name][n]}"
            fieldname = f"{fieldname}{suffix}"
        return fieldname

    def get_schemafield(self, label):
        # Called for every CSV header and every error key; the result only
        # depends on the label, so memoize it per instance.
        if self._schemafield_memo is None:
            self._schemafield_memo = {}
        if label not in self._schemafield_memo:
            self._schemafield_memo[label] = self._get_schemafield(label)
        return self._schemafield_memo[label]

    def _get_schemafield(self, label):
        schema_fields = self.get_schemafields()
        for fieldname, field in schema_fields.items():
            if label.strip() in self.get_field_labels(field):
                fieldname = self.get_schemafield_name(field, label)
                return fieldname, field
        return label, None

    def format_error(self, record_errors):
        fmt_errs = dict()
        for k, v in record_errors.items():
            fieldname, field = self.get_schemafield(k)
            fmt_errs[fieldname] = {"description": v}
        return fmt_errs

    @property
    def formatted_errors(self):
        errors = self.errors
        return self.format_error(errors)

    def skip_field(self, data, field):
        return False
