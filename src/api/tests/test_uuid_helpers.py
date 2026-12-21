import argparse
import uuid

import pytest
from rest_framework.exceptions import ParseError

from api.exceptions import check_uuid
from api.models import FISHBELT_PROTOCOL, CollectRecord
from api.submission.validations.utils import valid_id
from api.submission.validations.validators.benthic_attribute import normalize_attribute_id
from api.utils import is_uuid, normalize_uuid, to_uuid
from api.utils.project import create_collecting_summary
from tools.management.commands.check_gfcr_data import Command as CheckGFCRDataCommand
from tools.metrics import tag_project_id

UUID_STR = "6f5ab8f1-3f2c-4d5e-9a0b-1c2d3e4f5a6b"
UUID_OBJ = uuid.UUID(UUID_STR)

VALID_INPUTS = [
    pytest.param(UUID_OBJ, id="uuid-instance"),
    pytest.param(UUID_STR, id="lower"),
    pytest.param(UUID_STR.upper(), id="upper"),
    pytest.param(UUID_STR.replace("-", ""), id="no-hyphens"),
    pytest.param("{" + UUID_STR + "}", id="braces"),
    pytest.param("urn:uuid:" + UUID_STR, id="urn"),
]

INVALID_STRING_INPUTS = [
    pytest.param("", id="empty"),
    pytest.param("nope", id="nope"),
]

NON_STRING_INPUTS = [
    pytest.param(None, id="none"),
    pytest.param(123, id="int"),
    pytest.param({}, id="dict"),
    pytest.param([], id="list"),
]

INVALID_INPUTS = INVALID_STRING_INPUTS + NON_STRING_INPUTS


@pytest.mark.parametrize("value", VALID_INPUTS)
def test_to_uuid_valid(value):
    assert to_uuid(value) == UUID_OBJ
    assert isinstance(to_uuid(value), uuid.UUID)


def test_to_uuid_returns_same_instance():
    assert to_uuid(UUID_OBJ) is UUID_OBJ


@pytest.mark.parametrize("value", INVALID_INPUTS)
def test_to_uuid_invalid(value):
    assert to_uuid(value) is None


@pytest.mark.parametrize("value", VALID_INPUTS)
def test_is_uuid_valid(value):
    assert is_uuid(value) is True


@pytest.mark.parametrize("value", INVALID_INPUTS)
def test_is_uuid_invalid(value):
    # Non-string input used to raise AttributeError (int, dict, list).
    assert is_uuid(value) is False


@pytest.mark.parametrize("value", VALID_INPUTS)
def test_check_uuid_returns_input_unchanged(value):
    assert check_uuid(value) is value


@pytest.mark.parametrize("value", INVALID_INPUTS)
def test_check_uuid_invalid_raises_parse_error(value):
    with pytest.raises(ParseError) as exc_info:
        check_uuid(value)
    assert str(exc_info.value.detail) == f"'{value}' is not a valid uuid"


@pytest.mark.parametrize("value", VALID_INPUTS)
def test_valid_id_returns_input_unchanged(value):
    assert valid_id(value) is value


@pytest.mark.parametrize("value", INVALID_INPUTS)
def test_valid_id_invalid(value):
    assert valid_id(value) is None


@pytest.mark.parametrize("value", VALID_INPUTS)
def test_normalize_attribute_id_valid(value):
    assert normalize_attribute_id(value) == UUID_STR


@pytest.mark.parametrize("value", INVALID_INPUTS)
def test_normalize_attribute_id_invalid(value):
    assert normalize_attribute_id(value) is None


@pytest.mark.parametrize("value", VALID_INPUTS)
def test_normalize_uuid_valid(value):
    assert normalize_uuid(value) == UUID_STR


@pytest.mark.parametrize("value", INVALID_INPUTS)
def test_normalize_uuid_invalid_keeps_its_form(value):
    # The cross-project guards compare these, so invalid ids must stay distinct, not become None.
    assert normalize_uuid(value) == (None if value is None else str(value))


def _gfcr_uuid_type():
    parser = argparse.ArgumentParser()
    CheckGFCRDataCommand().add_arguments(parser)
    action = next(a for a in parser._actions if a.dest == "project_id")
    return action.type


def test_check_gfcr_data_project_id_valid():
    assert _gfcr_uuid_type()(UUID_STR.upper()) == UUID_OBJ


@pytest.mark.parametrize("value", INVALID_STRING_INPUTS)
def test_check_gfcr_data_project_id_invalid(value):
    with pytest.raises(argparse.ArgumentTypeError):
        _gfcr_uuid_type()(value)


class _LogEvent:
    def __init__(self, path):
        self.event = {"path": path}
        self.meta = {}


@pytest.mark.parametrize(
    "path,expected",
    [
        (f"/v1/projects/{UUID_STR}/sites/", UUID_STR),
        (f"/v1/projects/{UUID_STR.upper()}/", UUID_STR.upper()),
        ("/v1/projects/nope/", None),
        ("/v1/projects/", None),
        ("/v1/", None),
    ],
)
def test_tag_project_id(path, expected):
    log_event = tag_project_id(_LogEvent(path))
    assert log_event.meta["project_id"] == expected


def test_create_collecting_summary_skips_non_string_site(project1, profile1, site1, management1):
    CollectRecord.objects.create(
        project=project1,
        profile=profile1,
        data={
            "protocol": FISHBELT_PROTOCOL,
            "sample_event": {"site": 123, "management": str(management1.pk)},
        },
    )
    CollectRecord.objects.create(
        project=project1,
        profile=profile1,
        data={
            "protocol": FISHBELT_PROTOCOL,
            "sample_event": {"site": str(site1.pk), "management": "nope"},
        },
    )

    protocols, summary = create_collecting_summary(project1)

    assert protocols == [FISHBELT_PROTOCOL]
    # The int site is not looked up; the record falls under the null site bucket.
    assert summary["__null__"]["site_name"] == "__null__"
    assert summary[str(site1.pk)]["site_name"] == site1.name
