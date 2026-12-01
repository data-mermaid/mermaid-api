import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from .base import ERROR, OK, WARN, BaseValidator, validate_list, validator_result


class RequiredValidator(BaseValidator):
    REQUIRED = "required"

    def __init__(self, path, **kwargs):
        self.path = path
        super().__init__(**kwargs)

    @validator_result
    def __call__(self, collect_record, **kwargs):
        val = self.get_value(collect_record, self.path)
        if val != 0 and (not val or val == ""):
            return ERROR, self.REQUIRED
        return OK


class ListRequiredValidator(BaseValidator):
    REQUIRED = "required"

    def __init__(self, list_path, path, **kwargs):
        self.list_path = list_path
        self.path = path
        self.unique_identifier_label = kwargs.get("unique_identifier_label") or "id"
        self.unique_identifier_key = kwargs.get("unique_identifier_key") or "id"
        super().__init__(**kwargs)

    @validate_list
    def __call__(self, collect_record, **kwargs):
        records = self.get_value(collect_record, self.list_path)
        validator = RequiredValidator(self.path)
        return validator, records


class AllEqualValidator(BaseValidator):
    ALL_EQUAL = "all_equal"

    def __init__(self, path, ignore_keys=None, **kwargs):
        self.path = path
        self.ignore_keys = ignore_keys
        super().__init__(**kwargs)

    def _to_json(self, d):
        self.ignore_keys = self.ignore_keys or []
        return json.dumps({k: v for k, v in d.items() if k not in self.ignore_keys}, sort_keys=True)

    @validator_result
    def __call__(self, collect_record, **kwargs):
        values = self.get_value(collect_record, self.path) or []

        if len(values) < 2:
            return OK

        items = [self._to_json(v) for v in values]
        check_item = items.pop()

        for item in items:
            if item != check_item:
                return OK

        return WARN, self.ALL_EQUAL


class DuplicateValidator(BaseValidator):
    DUPLICATE_VALUES = "duplicate_values"

    def __init__(self, list_path, key_paths, blank_values=(), **kwargs):
        self.list_path = list_path
        self.key_paths = key_paths
        # Extra placeholders treated as blank, e.g. the webapp shows "-" for every interval
        # when interval size is 0.
        self.blank_values = blank_values
        self.unique_identifier_label = kwargs.get("unique_identifier_label") or "id"
        self.unique_identifier_key = kwargs.get("unique_identifier_key") or "id"
        super().__init__(**kwargs)

    def _key_part(self, value):
        text = "" if value is None else str(value).strip()
        if text in self.blank_values:
            return ""
        # Numbers compare by value, so 5, 5.0 and "5.0" are the same key.
        try:
            number = Decimal(text)
        except InvalidOperation:
            return text
        return number if number.is_finite() else text

    @validator_result
    def __call__(self, collect_record, **kwargs):
        records = self.get_value(collect_record, self.list_path) or []

        if len(records) < 2:
            return OK

        duplicate_tracker = defaultdict(list)

        for n, record in enumerate(records):
            key = tuple(self._key_part(self.get_value(record, kp)) for kp in self.key_paths)
            # Rows whose key values are all blank have nothing to compare.
            if all(part == "" for part in key):
                continue
            uid = record.get(self.unique_identifier_key)

            duplicate_tracker[key].append({"id": uid, "index": n})

        duplicates = [r for r in duplicate_tracker.values() if len(r) > 1]
        if not duplicates:
            return OK

        return ERROR, self.DUPLICATE_VALUES, {"duplicates": duplicates}


class PositiveIntegerValidator(BaseValidator):
    NOT_POSITIVE_INTEGER = "not_positive_integer"

    def __init__(self, key_path, allow_zero=False, **kwargs):
        self.key_path = key_path
        self.allow_zero = allow_zero
        super().__init__(**kwargs)

    @validator_result
    def __call__(self, collect_record, **kwargs):
        val = self.get_value(collect_record, self.key_path)
        min_val = 0 if self.allow_zero else 1

        # bool is an int subclass; True/False are not valid numbers here
        if isinstance(val, bool) or not isinstance(val, int) or val < min_val:
            return ERROR, self.NOT_POSITIVE_INTEGER

        return OK


class ListPositiveIntegerValidator(BaseValidator):
    def __init__(self, list_path, key_path, allow_zero=False, **kwargs):
        self.list_path = list_path
        self.key_path = key_path
        self.allow_zero = allow_zero
        self.unique_identifier_label = kwargs.get("unique_identifier_label")
        self.unique_identifier_key = kwargs.get("unique_identifier_key")

        super().__init__(**kwargs)

    @validate_list
    def __call__(self, collect_record, **kwargs):
        records = self.get_value(collect_record, self.list_path)
        validator = PositiveIntegerValidator(self.key_path, allow_zero=self.allow_zero)
        return validator, records
