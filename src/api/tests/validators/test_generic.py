import pytest

from api.resources.collect_record import CollectRecordSerializer
from api.submission.validations import ERROR, OK, WARN
from api.submission.validations.validators import (
    AllEqualValidator,
    DuplicateValidator,
    ListPositiveIntegerValidator,
    ListRequiredValidator,
    PositiveIntegerValidator,
    RequiredValidator,
)


def _get_validator():
    return RequiredValidator(
        path="data.sample_event.site",
    )


def _get_list_required_validator():
    return ListRequiredValidator(
        list_path="data.obs_belt_fishes",
        path="fish_attribute",
        name_prefix="fish_attribute",
    )


def _get_all_equal_validator():
    return AllEqualValidator(path="data.obs_belt_fishes", ignore_keys=["id"])


def test_required_validator_ok(valid_collect_record):
    validator = _get_validator()
    record = CollectRecordSerializer(instance=valid_collect_record).data
    result = validator(record)
    assert result.status == OK


def test_required_validator_invalid(valid_collect_record):
    validator = _get_validator()
    record = CollectRecordSerializer(instance=valid_collect_record).data

    record["data"]["sample_event"]["site"] = ""

    result = validator(record)
    assert result.status == ERROR


def test_list_required_validator_ok(valid_collect_record):
    validator = _get_list_required_validator()
    record = CollectRecordSerializer(instance=valid_collect_record).data
    results = validator(record)
    for result in results:
        assert result.status == OK


def test_list_required_validator_invalid(valid_collect_record):
    validator = _get_list_required_validator()
    record = CollectRecordSerializer(instance=valid_collect_record).data

    record["data"]["obs_belt_fishes"][1]["fish_attribute"] = ""
    record["data"]["obs_belt_fishes"][2]["fish_attribute"] = None

    results = validator(record)

    assert results[1].status == ERROR
    assert results[1].code == ListRequiredValidator.REQUIRED
    assert results[2].status == ERROR
    assert results[2].code == ListRequiredValidator.REQUIRED


def test_all_equal_validator_ok(valid_collect_record):
    validator = _get_all_equal_validator()
    record = CollectRecordSerializer(instance=valid_collect_record).data
    result = validator(record)
    assert result.status == OK


def test_required_validator_invalid2(valid_collect_record):
    validator = _get_all_equal_validator()
    record = CollectRecordSerializer(instance=valid_collect_record).data

    for obs in record["data"]["obs_belt_fishes"]:
        obs["fish_attribute"] = "1"
        obs["count"] = "1"
        obs["size"] = "1"

    result = validator(record)
    assert result.status == WARN


def test_duplicate_validator_ok(valid_bleaching_qc_collect_record):
    validator = DuplicateValidator(
        list_path="data.obs_quadrat_benthic_percent",
        key_paths=["quadrat_number"],
    )
    record = CollectRecordSerializer(instance=valid_bleaching_qc_collect_record).data
    result = validator(record)
    assert result.status == OK

    validator = DuplicateValidator(
        list_path="data.obs_colonies_bleached",
        key_paths=["attribute", "growth_form"],
    )
    record = CollectRecordSerializer(instance=valid_bleaching_qc_collect_record).data
    result = validator(record)
    assert result.status == OK


def test_duplicate_validator_invalid(valid_bleaching_qc_collect_record):
    record = valid_bleaching_qc_collect_record

    validator = DuplicateValidator(
        list_path="data.obs_quadrat_benthic_percent",
        key_paths=["quadrat_number"],
    )
    record.data["obs_quadrat_benthic_percent"][0]["quadrat_number"] = 1
    record.data["obs_quadrat_benthic_percent"][1]["quadrat_number"] = 1
    result = validator(CollectRecordSerializer(instance=record).data)

    assert result.status == ERROR
    assert result.code == DuplicateValidator.DUPLICATE_VALUES

    validator = DuplicateValidator(
        list_path="data.obs_colonies_bleached",
        key_paths=["attribute", "growth_form"],
    )

    obs_colonies_bleached = record.data["obs_colonies_bleached"][0]
    record.data["obs_colonies_bleached"][1]["attribute"] = obs_colonies_bleached["attribute"]
    record.data["obs_colonies_bleached"][1]["growth_form"] = obs_colonies_bleached["growth_form"]
    result = validator(CollectRecordSerializer(instance=record).data)

    assert result.status == ERROR
    assert result.code == DuplicateValidator.DUPLICATE_VALUES


def test_list_positive_integer_validator_ok(valid_bleaching_qc_collect_record):
    validator = ListPositiveIntegerValidator(
        list_path="data.obs_quadrat_benthic_percent",
        key_path="quadrat_number",
    )
    record = CollectRecordSerializer(instance=valid_bleaching_qc_collect_record).data
    results = validator(record)
    for result in results:
        assert result.status == OK


def test_list_positive_integer_validator_invalid(valid_bleaching_qc_collect_record):
    validator = ListPositiveIntegerValidator(
        list_path="data.obs_quadrat_benthic_percent",
        key_path="quadrat_number",
    )
    record = CollectRecordSerializer(instance=valid_bleaching_qc_collect_record).data

    record["data"]["obs_quadrat_benthic_percent"][0]["quadrat_number"] = None

    results = validator(record)
    assert results[0].status == ERROR
    assert results[0].code == PositiveIntegerValidator.NOT_POSITIVE_INTEGER

    record["data"]["obs_quadrat_benthic_percent"][0]["quadrat_number"] = -1

    results = validator(record)
    assert results[0].status == ERROR
    assert results[0].code == PositiveIntegerValidator.NOT_POSITIVE_INTEGER


@pytest.mark.parametrize(
    "value,allow_zero,expected_status",
    [
        (-1, False, ERROR),
        (0, False, ERROR),
        (1, False, OK),
        (None, False, ERROR),
        ("1", False, ERROR),
        (True, False, ERROR),
        (False, False, ERROR),
        (-1, True, ERROR),
        (0, True, OK),
        (1, True, OK),
        (True, True, ERROR),
        (False, True, ERROR),
    ],
)
def test_positive_integer_validator(value, allow_zero, expected_status):
    validator = PositiveIntegerValidator(key_path="data.transect.number", allow_zero=allow_zero)
    result = validator({"data": {"transect": {"number": value}}})

    assert result.status == expected_status
    if expected_status == ERROR:
        assert result.code == PositiveIntegerValidator.NOT_POSITIVE_INTEGER


def test_list_positive_integer_validator_allow_zero(valid_bleaching_qc_collect_record):
    record = CollectRecordSerializer(instance=valid_bleaching_qc_collect_record).data
    record["data"]["obs_quadrat_benthic_percent"][0]["quadrat_number"] = 0

    strict = ListPositiveIntegerValidator(
        list_path="data.obs_quadrat_benthic_percent", key_path="quadrat_number"
    )
    assert strict(record)[0].status == ERROR

    lenient = ListPositiveIntegerValidator(
        list_path="data.obs_quadrat_benthic_percent", key_path="quadrat_number", allow_zero=True
    )
    assert lenient(record)[0].status == OK


def _duplicate_groups(observations, key_paths, **kwargs):
    validator = DuplicateValidator(list_path="data.obs", key_paths=key_paths, **kwargs)
    result = validator({"data": {"obs": observations}})
    if result.status == OK:
        return []
    assert result.code == DuplicateValidator.DUPLICATE_VALUES
    return [[d["index"] for d in group] for group in result.context["duplicates"]]


def test_duplicate_validator_skips_blank_rows():
    observations = [{"interval": v} for v in ["-", None, "", " - ", "-"]]
    assert _duplicate_groups(observations, ["interval"], blank_values=("-",)) == []


def test_duplicate_validator_blank_rows_do_not_hide_real_duplicates():
    observations = [{"interval": v} for v in ["-", 5, None, "5", "-"]]
    assert _duplicate_groups(observations, ["interval"], blank_values=("-",)) == [[1, 3]]


def test_duplicate_validator_zero_is_a_value():
    observations = [{"interval": v} for v in [0, 0, None]]
    assert _duplicate_groups(observations, ["interval"]) == [[0, 1]]


def test_duplicate_validator_partially_blank_rows_still_compared():
    observations = [
        {"attribute": "a", "growth_form": None},
        {"attribute": "a", "growth_form": ""},
        {"attribute": None, "growth_form": None},
    ]
    assert _duplicate_groups(observations, ["attribute", "growth_form"]) == [[0, 1]]


def test_duplicate_validator_blank_values_are_opt_in():
    # "-" is a webapp placeholder only for interval protocols; elsewhere it is a value.
    observations = [{"interval": "-"}, {"interval": "-"}]
    assert _duplicate_groups(observations, ["interval"]) == [[0, 1]]


@pytest.mark.parametrize(
    "values",
    [[5, 5.0], [5, "5.0"], [0.5, "0.50"], [0, 0.0], [" 5 ", 5]],
)
def test_duplicate_validator_compares_numbers_by_value(values):
    observations = [{"interval": v} for v in values]
    assert _duplicate_groups(observations, ["interval"]) == [[0, 1]]


def test_duplicate_validator_distinct_numbers_not_duplicates():
    observations = [{"interval": v} for v in [5, 5.5, "50", "abc", "ABC"]]
    assert _duplicate_groups(observations, ["interval"]) == []


def test_duplicate_validator_keys_do_not_collide_across_columns():
    observations = [
        {"attribute": "a:::b", "growth_form": ""},
        {"attribute": "a", "growth_form": "b:::"},
    ]
    assert _duplicate_groups(observations, ["attribute", "growth_form"]) == []


def test_duplicate_validator_missing_list_is_ok():
    validator = DuplicateValidator(list_path="data.obs", key_paths=["interval"])
    assert validator({"data": {}}).status == OK


def test_all_equal_validator_missing_list_is_ok():
    validator = AllEqualValidator(path="data.obs", ignore_keys=["id"])
    assert validator({"data": {}}).status == OK
