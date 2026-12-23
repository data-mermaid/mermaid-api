import csv
import datetime
import io
import os

import pytest
from rest_framework.exceptions import ValidationError

from api.ingest import utils
from api.ingest.benthiclit_serializer import BenthicLITCSVSerializer
from api.ingest.benthicpit_serializer import BenthicPITCSVSerializer
from api.ingest.benthicpqt_serializer import BenthicPhotoQTCSVSerializer
from api.ingest.fishbelt_serializer import FishBeltCSVSerializer
from api.ingest.habitatcomplexity_serializer import HabitatComplexityCSVSerializer
from api.ingest.macroinvertebrate_serializer import MacroInvertebrateCSVSerializer
from api.ingest.serializers import CollectRecordCSVSerializer
from api.models import (
    BENTHICLIT_PROTOCOL,
    BENTHICPIT_PROTOCOL,
    BENTHICPQT_PROTOCOL,
    BLEACHING_STATUS_FULLY_BLEACHED,
    BLEACHING_STATUS_NORMAL,
    BLEACHING_STATUS_PALE,
    BLEACHING_STATUS_PARTIALLY_BLEACHED,
    BLEACHINGQC_PROTOCOL,
    FISHBELT_PROTOCOL,
    HABITATCOMPLEXITY_PROTOCOL,
    MACROINVERTEBRATE_PROTOCOL,
    Profile,
)
from api.resources.collect_record import CollectRecordSerializer
from api.submission.validations.validators import IncludeBleachingValidator
from api.submission.validations.validators.base import OK

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
csv_data_dir = os.path.join(BASE_DIR, "tests/ingest_data/")


@pytest.fixture
def fishbelt_file(db):
    return open(os.path.join(csv_data_dir, "fishbelt.csv"))


@pytest.fixture
def fishbelt_month_day_swap_file(db):
    file = open(os.path.join(csv_data_dir, "fishbelt_month_day_swap.csv"))
    yield file
    file.close()


@pytest.fixture
def benthicpit_file(db):
    return open(os.path.join(csv_data_dir, "benthicpit.csv"))


@pytest.fixture
def benthiclit_file(db):
    return open(os.path.join(csv_data_dir, "benthiclit.csv"))


@pytest.fixture
def habitatcomplexity_file(db):
    return open(os.path.join(csv_data_dir, "habitatcomplexity.csv"))


@pytest.fixture
def bleaching_file(db):
    return open(os.path.join(csv_data_dir, "bleaching.csv"))


@pytest.fixture
def benthicpqt_file(db):
    return open(os.path.join(csv_data_dir, "benthicpqt.csv"))


def test_fishbelt_ingest(
    db_setup,
    fishbelt_file,
    project1,
    profile1,
    base_project,
    all_test_fish_attributes,
    belt_transect_width_5m,
    fish_size_bin_1,
    tide2,
    current2,
    site1,
    site2,
    management1,
    fish_species3,
    fish_species4,
    reef_slope1,
    relative_depth1,
    visibility1,
):
    new_records, _ = utils.ingest(
        protocol=FISHBELT_PROTOCOL,
        datafile=fishbelt_file,
        project_id=project1.pk,
        profile_id=profile1.pk,
        request=None,
        dry_run=False,
        clear_existing=False,
        bulk_validation=False,
        bulk_submission=False,
        validation_suppressants=None,
        serializer_class=None,
    )

    assert new_records is not None and len(new_records) == 2

    new_record = new_records[0]
    sample_event = new_record.data.get("sample_event")
    fishbelt_transect = new_record.data.get("fishbelt_transect")
    observations = new_record.data["obs_belt_fishes"]

    assert new_record.project == project1
    assert new_record.profile == profile1

    assert fishbelt_transect.get("current") == str(current2.id)
    assert fishbelt_transect.get("tide") == str(tide2.id)
    assert fishbelt_transect.get("width") == str(belt_transect_width_5m.id)
    assert fishbelt_transect.get("depth") == 10
    assert fishbelt_transect.get("reef_slope") == str(reef_slope1.id)
    assert fishbelt_transect.get("visibility") == str(visibility1.id)
    assert fishbelt_transect.get("relative_depth") == str(relative_depth1.id)
    assert fishbelt_transect.get("notes") == "SU notes"
    assert str(fishbelt_transect.get("sample_time")) == "11:00:00"

    assert sample_event.get("site") == str(site1.id)
    assert sample_event.get("management") == str(management1.id)
    assert str(sample_event.get("sample_date")) == "2015-12-03"

    assert len(observations) == 6
    assert observations[2].get("size") == 20
    assert observations[2].get("count") == 1
    assert observations[2].get("fish_attribute") == str(fish_species3.id)

    assert new_records[1].data["obs_belt_fishes"][2]["fish_attribute"] == str(fish_species4.id)


def test_fishbelt_ingest_missing_site_and_management(
    db_setup,
    fishbelt_file,
    project1,
    profile1,
    project_profile1,
    all_test_fish_attributes,
    belt_transect_width_5m,
    fish_size_bin_1,
    tide2,
    current2,
    fish_species3,
    fish_species4,
    reef_slope1,
    relative_depth1,
    visibility1,
):
    # Note: unlike test_fishbelt_ingest, this test deliberately avoids the
    # base_project fixture (which creates site1/site2/management1/management2),
    # so the site/management names referenced in fishbelt_file don't exist in
    # project1. project_profile1 is still needed so the observer email check passes.
    new_records, ingest_output = utils.ingest(
        protocol=FISHBELT_PROTOCOL,
        datafile=fishbelt_file,
        project_id=project1.pk,
        profile_id=profile1.pk,
        request=None,
        dry_run=False,
        clear_existing=False,
        bulk_validation=False,
        bulk_submission=False,
        validation_suppressants=None,
        serializer_class=None,
    )

    assert new_records is None
    assert "errors" in ingest_output

    errors = ingest_output["errors"]
    assert len(errors) > 0
    error_fields = {field for error in errors for field in error}
    assert "data__sample_event__site" in error_fields
    assert "data__sample_event__management" in error_fields


def test_fishbelt_ingest_month_day_swap_hint(
    db_setup,
    fishbelt_month_day_swap_file,
    project1,
    profile1,
    base_project,
    all_test_fish_attributes,
    belt_transect_width_5m,
    fish_size_bin_1,
    tide2,
    current2,
    site1,
    management1,
    fish_species3,
    fish_species4,
    reef_slope1,
    relative_depth1,
    visibility1,
):
    # Month=14, Day=5: month is out of range but the day value would itself
    # be a valid month, so this should surface the month/day swap hint
    # alongside the standard date format error.
    new_records, ingest_output = utils.ingest(
        protocol=FISHBELT_PROTOCOL,
        datafile=fishbelt_month_day_swap_file,
        project_id=project1.pk,
        profile_id=profile1.pk,
        request=None,
        dry_run=False,
        clear_existing=False,
        bulk_validation=False,
        bulk_submission=False,
        validation_suppressants=None,
        serializer_class=None,
    )

    assert new_records is None
    assert "errors" in ingest_output

    errors = ingest_output["errors"]
    assert len(errors) == 1
    date_error = errors[0]["data__sample_event__sample_date"]
    assert (
        "Are you sure month and day numbers are in the right columns?" in date_error["description"]
    )


def _repeated_fishbelt_csv(num_rows):
    with open(os.path.join(csv_data_dir, "fishbelt.csv")) as f:
        header = f.readline()
        row = f.readline()
    return io.StringIO(header + row * num_rows)


def test_fishbelt_ingest_schema_lookups_do_not_scale_with_rows(
    db_setup,
    project1,
    profile1,
    base_project,
    all_test_fish_attributes,
    belt_transect_width_5m,
    fish_size_bin_1,
    tide2,
    current2,
    site1,
    site2,
    management1,
    fish_species3,
    fish_species4,
    reef_slope1,
    relative_depth1,
    visibility1,
    monkeypatch,
):
    # Regression test for incident #61: resolving CSV headers to schema fields
    # used to rebuild the base serializer for every cell (rows x columns).
    counts = {"base_init": 0, "get_schemafields": 0}

    original_init = CollectRecordCSVSerializer.__init__
    original_get_schemafields = CollectRecordCSVSerializer.get_schemafields

    def counting_init(self, *args, **kwargs):
        if type(self) is CollectRecordCSVSerializer:
            counts["base_init"] += 1
        original_init(self, *args, **kwargs)

    def counting_get_schemafields(self):
        counts["get_schemafields"] += 1
        return original_get_schemafields(self)

    monkeypatch.setattr(CollectRecordCSVSerializer, "__init__", counting_init)
    monkeypatch.setattr(CollectRecordCSVSerializer, "get_schemafields", counting_get_schemafields)
    monkeypatch.setattr(CollectRecordCSVSerializer, "_base_field_names_cache", {})

    def run_ingest(num_rows):
        counts["base_init"] = 0
        counts["get_schemafields"] = 0
        new_records, output = utils.ingest(
            protocol=FISHBELT_PROTOCOL,
            datafile=_repeated_fishbelt_csv(num_rows),
            project_id=project1.pk,
            profile_id=profile1.pk,
            request=None,
            dry_run=True,
            clear_existing=False,
            bulk_validation=False,
            bulk_submission=False,
            validation_suppressants=None,
            serializer_class=None,
        )
        assert "errors" not in output
        assert new_records is not None and len(new_records) == 1
        assert len(new_records[0].data["obs_belt_fishes"]) == num_rows
        return dict(counts)

    small_counts = run_ingest(2)
    large_counts = run_ingest(3000)

    # Base serializer field names are cached per class: built at most once.
    assert large_counts["base_init"] <= 1
    # Schema lookups are bounded by the number of distinct headers, not rows.
    assert large_counts["get_schemafields"] == small_counts["get_schemafields"]
    assert large_counts["get_schemafields"] < 100


def test_benthicpit_ingest(
    db_setup,
    benthicpit_file,
    project1,
    profile1,
    base_project,
    all_test_benthic_attributes,
    tide1,
    tide2,
    relative_depth1,
    benthic_attribute_2a1,
    growth_form1,
    site1,
    management1,
):
    new_records, _ = utils.ingest(
        protocol=BENTHICPIT_PROTOCOL,
        datafile=benthicpit_file,
        project_id=project1.pk,
        profile_id=profile1.pk,
        request=None,
        dry_run=False,
        clear_existing=False,
        bulk_validation=False,
        bulk_submission=False,
        validation_suppressants=None,
        serializer_class=None,
    )

    assert new_records is not None and len(new_records) == 2

    new_record = new_records[1]
    sample_event = new_record.data.get("sample_event")
    benthic_transect = new_record.data.get("benthic_transect")
    observations = new_record.data["obs_benthic_pits"]

    assert new_record.project == project1
    assert new_record.profile == profile1

    assert benthic_transect.get("depth") == 8.0
    assert benthic_transect.get("tide") == str(tide1.id)
    assert benthic_transect.get("relative_depth") == str(relative_depth1.id)
    assert benthic_transect.get("notes") == "SU notes"

    assert sample_event.get("site") == str(site1.id)
    assert sample_event.get("management") == str(management1.id)
    assert str(sample_event.get("sample_date")) == "2011-03-31"

    assert len(observations) == 3
    assert observations[0].get("attribute") == str(benthic_attribute_2a1.id)
    assert observations[0].get("growth_form") == str(growth_form1.id)

    assert new_record.data.get("include_bleaching") is True
    assert observations[0].get("bleaching_status") == BLEACHING_STATUS_PALE
    assert observations[1].get("bleaching_status") == BLEACHING_STATUS_NORMAL
    assert observations[2].get("bleaching_status") is None

    assert new_records[0].data.get("include_bleaching") is False
    assert all(
        obs.get("bleaching_status") is None for obs in new_records[0].data["obs_benthic_pits"]
    )


def _benthicpit_csv_with_include_bleaching(values_by_row):
    """benthicpit.csv with the Include bleaching value replaced on the given data rows (0-based)."""
    return _benthicpit_csv_with(
        {n: {"Include bleaching": value} for n, value in values_by_row.items()}
    )


def _benthicpit_csv_with(columns_by_row):
    """benthicpit.csv with column values replaced on the given data rows (0-based)."""
    with open(os.path.join(csv_data_dir, "benthicpit.csv")) as f:
        rows = list(csv.DictReader(f))
    for n, columns in columns_by_row.items():
        rows[n].update(columns)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=rows[0].keys())
    writer.writeheader()
    writer.writerows(rows)
    out.seek(0)
    return out


def _ingest_benthicpit(datafile, project1, profile1):
    return utils.ingest(
        protocol=BENTHICPIT_PROTOCOL,
        datafile=datafile,
        project_id=project1.pk,
        profile_id=profile1.pk,
        request=None,
        dry_run=False,
        clear_existing=False,
        bulk_validation=False,
        bulk_submission=False,
        validation_suppressants=None,
        serializer_class=None,
    )


@pytest.mark.parametrize("blank", ["", "  "])
def test_benthicpit_ingest_blank_include_bleaching(
    db_setup,
    project1,
    profile1,
    base_project,
    all_test_benthic_attributes,
    tide1,
    tide2,
    relative_depth1,
    benthic_attribute_2a1,
    growth_form1,
    site1,
    management1,
    blank,
):
    datafile = _benthicpit_csv_with_include_bleaching({24: blank, 25: blank, 26: blank})
    new_records, output = _ingest_benthicpit(datafile, project1, profile1)

    assert new_records is not None, output
    assert len(new_records) == 2
    blank_record = new_records[1]
    assert blank_record.data["include_bleaching"] is False

    validator = IncludeBleachingValidator(include_bleaching_path="data.include_bleaching")
    assert validator(CollectRecordSerializer(blank_record).data).status == OK


def test_benthicpit_ingest_bleaching_status_labels(
    db_setup,
    project1,
    profile1,
    base_project,
    all_test_benthic_attributes,
    tide1,
    tide2,
    relative_depth1,
    benthic_attribute_2a1,
    growth_form1,
    site1,
    management1,
):
    # Display labels match case-insensitively; underscore data keys are not ingest values
    datafile = _benthicpit_csv_with({24: {"Bleaching status": "partially BLEACHED"}})
    new_records, _ = _ingest_benthicpit(datafile, project1, profile1)
    assert new_records is not None
    observations = new_records[1].data["obs_benthic_pits"]
    assert observations[0].get("bleaching_status") == BLEACHING_STATUS_PARTIALLY_BLEACHED

    datafile = _benthicpit_csv_with({24: {"Bleaching status": "partially_bleached"}})
    new_records, output = _ingest_benthicpit(datafile, project1, profile1)
    assert new_records is None
    assert [e["$row_number"] for e in output["errors"]] == [26]
    assert "data__obs_benthic_pits__bleaching_status" in output["errors"][0]


def test_bleaching_ingest(
    db_setup,
    bleaching_file,
    project1,
    profile1,
    base_project,
    all_test_benthic_attributes,
    tide1,
    visibility1,
    current3,
    relative_depth1,
    benthic_attribute_2,
    benthic_attribute_2a1,
    growth_form4,
    site1,
    management1,
):
    new_records, _ = utils.ingest(
        protocol=BLEACHINGQC_PROTOCOL,
        datafile=bleaching_file,
        project_id=project1.pk,
        profile_id=profile1.pk,
        request=None,
        dry_run=False,
        clear_existing=False,
        bulk_validation=False,
        bulk_submission=False,
        validation_suppressants=None,
        serializer_class=None,
    )

    assert new_records is not None and len(new_records) == 1

    new_record = new_records[0]
    sample_event = new_record.data.get("sample_event")
    quadrat_collection = new_record.data.get("quadrat_collection")
    obs_colonies_bleached = new_record.data["obs_colonies_bleached"]

    assert new_record.project == project1
    assert new_record.profile == profile1

    assert quadrat_collection.get("tide") == str(tide1.id)
    assert quadrat_collection.get("depth") == 1.0
    assert quadrat_collection.get("quadrat_size") == 1
    assert quadrat_collection.get("visibility") == str(visibility1.id)
    assert quadrat_collection.get("current") == str(current3.id)
    assert quadrat_collection.get("relative_depth") == str(relative_depth1.id)
    assert quadrat_collection.get("notes") == "SU notes"

    assert sample_event.get("site") == str(site1.id)
    assert sample_event.get("management") == str(management1.id)
    assert str(sample_event.get("sample_date")) == "2020-05-20"

    assert len(obs_colonies_bleached) == 2
    assert obs_colonies_bleached[0]["attribute"] == str(benthic_attribute_2a1.id)
    assert obs_colonies_bleached[0]["growth_form"] == str(growth_form4.id)
    assert obs_colonies_bleached[1]["attribute"] == str(benthic_attribute_2.id)

    obs_quadrat_benthic_percent = new_record.data["obs_quadrat_benthic_percent"]
    assert len(obs_quadrat_benthic_percent) == 4
    assert obs_quadrat_benthic_percent[3]["quadrat_number"] == 4
    assert obs_quadrat_benthic_percent[3]["percent_hard"] == 87
    assert obs_quadrat_benthic_percent[3]["percent_soft"] is None
    assert obs_quadrat_benthic_percent[3]["percent_algae"] == 13


def test_benthiclit_ingest(
    db_setup,
    benthiclit_file,
    project1,
    profile1,
    base_project,
    all_test_benthic_attributes,
    site1,
    site2,
    management1,
    management2,
    relative_depth1,
    relative_depth2,
    reef_slope2,
    reef_slope3,
    visibility1,
    visibility2,
    current1,
    current2,
    tide1,
    tide2,
    benthic_attribute_1a,
    benthic_attribute_2a1,
    benthic_attribute_2b1,
    benthic_attribute_3,
    benthic_attribute_4,
    benthic_attribute_2b,
    growth_form3,
    growth_form4,
):
    new_records, _ = utils.ingest(
        protocol=BENTHICLIT_PROTOCOL,
        datafile=benthiclit_file,
        project_id=project1.pk,
        profile_id=profile1.pk,
        request=None,
        dry_run=False,
        clear_existing=False,
        bulk_validation=False,
        bulk_submission=False,
        validation_suppressants=None,
        serializer_class=None,
    )

    assert new_records is not None and len(new_records) == 2

    new_record = new_records[1]
    sample_event = new_record.data.get("sample_event")
    benthic_transect = new_record.data.get("benthic_transect")
    observations = new_record.data["obs_benthic_lits"]

    assert new_record.project == project1
    assert new_record.profile == profile1
    assert str(new_record.data.get("observers")[0]["profile"]) == str(profile1.id)

    assert benthic_transect.get("depth") == 5.0
    assert benthic_transect.get("tide") == str(tide2.id)
    assert benthic_transect.get("relative_depth") == str(relative_depth2.id)
    assert benthic_transect.get("sample_time") == datetime.time(8, 0)
    assert benthic_transect.get("number") == 2
    assert benthic_transect.get("reef_slope") == str(reef_slope3.id)
    assert benthic_transect.get("notes") == "SU notes"

    assert sample_event.get("site") == str(site2.id)
    assert sample_event.get("management") == str(management2.id)
    assert str(sample_event.get("sample_date")) == "2020-02-22"

    assert len(observations) == 5
    assert observations[0].get("attribute") == str(benthic_attribute_3.id)
    assert observations[0].get("growth_form") is None
    assert observations[0].get("length") == 322

    assert new_record.data.get("include_bleaching") is True
    assert observations[0].get("bleaching_status") is None
    assert observations[2].get("bleaching_status") == BLEACHING_STATUS_FULLY_BLEACHED
    assert observations[3].get("bleaching_status") == BLEACHING_STATUS_NORMAL

    assert new_records[0].data.get("include_bleaching") is False
    assert all(
        obs.get("bleaching_status") is None for obs in new_records[0].data["obs_benthic_lits"]
    )


@pytest.mark.parametrize("blank", ["", "  "])
def test_benthiclit_ingest_blank_include_bleaching(
    db_setup,
    project1,
    profile1,
    base_project,
    all_test_benthic_attributes,
    site1,
    site2,
    management1,
    management2,
    relative_depth1,
    relative_depth2,
    reef_slope2,
    reef_slope3,
    visibility1,
    visibility2,
    current1,
    current2,
    tide1,
    tide2,
    benthic_attribute_1a,
    benthic_attribute_2a1,
    benthic_attribute_2b1,
    benthic_attribute_3,
    benthic_attribute_4,
    benthic_attribute_2b,
    growth_form3,
    growth_form4,
    blank,
):
    # A blank cell takes the field default (No)
    with open(os.path.join(csv_data_dir, "benthiclit.csv")) as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        row["Include bleaching"] = blank
        row["Bleaching status"] = ""
    datafile = io.StringIO()
    writer = csv.DictWriter(datafile, fieldnames=rows[0].keys())
    writer.writeheader()
    writer.writerows(rows)
    datafile.seek(0)

    new_records, output = utils.ingest(
        protocol=BENTHICLIT_PROTOCOL,
        datafile=datafile,
        project_id=project1.pk,
        profile_id=profile1.pk,
    )

    assert new_records is not None, output
    assert new_records
    assert all(record.data["include_bleaching"] is False for record in new_records)


def test_habitatcomplexity_ingest(
    db_setup,
    habitatcomplexity_file,
    project1,
    profile1,
    base_project,
    all_test_benthic_attributes,
    site1,
    site2,
    management1,
    management2,
    relative_depth1,
    relative_depth2,
    reef_slope2,
    reef_slope3,
    visibility1,
    visibility2,
    current1,
    current2,
    tide1,
    tide2,
    habitat_complexity_score1,
    habitat_complexity_score2,
    habitat_complexity_score3,
):
    new_records, _ = utils.ingest(
        protocol=HABITATCOMPLEXITY_PROTOCOL,
        datafile=habitatcomplexity_file,
        project_id=project1.pk,
        profile_id=profile1.pk,
        request=None,
        dry_run=False,
        clear_existing=False,
        bulk_validation=False,
        bulk_submission=False,
        validation_suppressants=None,
        serializer_class=None,
    )

    assert new_records is not None and len(new_records) == 2

    new_record = new_records[0]
    sample_event = new_record.data.get("sample_event")
    benthic_transect = new_record.data.get("benthic_transect")
    observations = new_record.data["obs_habitat_complexities"]

    assert new_record.project == project1
    assert new_record.profile == profile1
    assert str(new_record.data.get("observers")[0]["profile"]) == str(profile1.id)

    assert benthic_transect.get("depth") == 5.0
    assert benthic_transect.get("tide") == str(tide2.id)
    assert benthic_transect.get("relative_depth") == str(relative_depth2.id)
    assert benthic_transect.get("sample_time") == datetime.time(8, 0)
    assert benthic_transect.get("number") == 2
    assert benthic_transect.get("reef_slope") == str(reef_slope3.id)
    assert benthic_transect.get("notes") == "SU notes"

    assert sample_event.get("site") == str(site2.id)
    assert sample_event.get("management") == str(management2.id)
    assert str(sample_event.get("sample_date")) == "2020-02-22"

    assert len(observations) == 5
    assert observations[0].get("interval") == 0.5
    assert observations[0].get("score") == str(habitat_complexity_score3.id)


def test_benthicpqt_ingest(
    benthicpqt_file,
    project1,
    profile1,
    base_project,
    all_test_benthic_attributes,
    site1,
    site2,
    management1,
    management2,
    relative_depth1,
    relative_depth2,
    reef_slope1,
    visibility1,
    current3,
    tide1,
    tide2,
    growth_form1,
):
    new_records, _ = utils.ingest(
        protocol=BENTHICPQT_PROTOCOL,
        datafile=benthicpqt_file,
        project_id=project1.pk,
        profile_id=profile1.pk,
        request=None,
        dry_run=False,
        clear_existing=False,
        bulk_validation=False,
        bulk_submission=False,
        validation_suppressants=None,
        serializer_class=None,
    )

    assert new_records is not None and len(new_records) == 2
    new_record = new_records[0]
    obs = new_record.data["obs_benthic_photo_quadrats"]

    assert new_record.data["sample_event"]["sample_date"] == datetime.date(2009, 4, 15)
    assert new_record.data["quadrat_transect"]["depth"] == 4
    assert new_record.data["quadrat_transect"]["len_surveyed"] == 50
    assert new_record.data["quadrat_transect"]["num_quadrats"] == 7
    assert new_record.data["quadrat_transect"]["number"] == 1
    assert new_record.data["quadrat_transect"]["num_points_per_quadrat"] == 100
    assert new_record.data["quadrat_transect"]["visibility"] == str(visibility1.id)
    assert new_record.data["quadrat_transect"]["quadrat_size"] == 0.5
    assert new_record.data["quadrat_transect"]["notes"] == "SU notes"

    assert len(obs) == 24
    assert obs[-1]["num_points"] == 100
    assert sum(o.get("num_points") or 0 for o in obs) == 700
    assert obs[1]["growth_form"] == str(growth_form1.id)

    new_records[1].data["quadrat_transect"]["reef_slope"] = str(reef_slope1.id)
    new_records[1].data["quadrat_transect"]["relative_depth"] = str(relative_depth2.id)
    new_records[1].data["quadrat_transect"]["num_quadrats"] = 2


@pytest.fixture
def macroinvertebrate_file(db):
    f = open(os.path.join(csv_data_dir, "macroinvertebrate.csv"))
    yield f
    f.close()


def test_macroinvertebrate_ingest(
    db_setup,
    macroinvertebrate_file,
    project1,
    profile1,
    base_project,
    invert_species_1,
    invert_belt_transect_width_1m,
    invert_size_bin_1,
    current1,
    tide1,
    reef_slope1,
    relative_depth1,
    visibility1,
    site1,
    site2,
    management1,
):
    new_records, _ = utils.ingest(
        protocol=MACROINVERTEBRATE_PROTOCOL,
        datafile=macroinvertebrate_file,
        project_id=project1.pk,
        profile_id=profile1.pk,
        request=None,
        dry_run=False,
        clear_existing=False,
        bulk_validation=False,
        bulk_submission=False,
        validation_suppressants=None,
        serializer_class=None,
    )

    assert new_records is not None and len(new_records) == 2

    new_record = new_records[0]
    sample_event = new_record.data.get("sample_event")
    beltinvert_transect = new_record.data.get("beltinvert_transect")
    observations = new_record.data["obs_belt_inverts"]

    assert new_record.project == project1
    assert new_record.profile == profile1

    assert beltinvert_transect.get("depth") == 5
    assert beltinvert_transect.get("width") == str(invert_belt_transect_width_1m.id)
    assert beltinvert_transect.get("size_bin") == str(invert_size_bin_1.id)
    assert beltinvert_transect.get("current") == str(current1.id)
    assert beltinvert_transect.get("tide") == str(tide1.id)
    assert beltinvert_transect.get("reef_slope") == str(reef_slope1.id)
    assert beltinvert_transect.get("visibility") == str(visibility1.id)
    assert beltinvert_transect.get("relative_depth") == str(relative_depth1.id)
    assert beltinvert_transect.get("notes") == "SU notes"
    assert str(beltinvert_transect.get("sample_time")) == "09:00:00"

    assert sample_event.get("site") == str(site1.id)
    assert sample_event.get("management") == str(management1.id)
    assert str(sample_event.get("sample_date")) == "2021-04-10"

    assert len(observations) == 6
    assert observations[0].get("invert_attribute") == str(invert_species_1.id)
    assert observations[0].get("count") == 3


def test_create_context_profile_without_authuser(db):
    # A profile an API key was issued against need never have logged in
    # through Auth0, so ingest must not require an AuthUser for it.
    profile = Profile.objects.create(email="nologin@mermaidcollect.org")

    request = utils._create_context(profile.pk)["request"]

    assert request.user.profile == profile
    assert request.META == {}


def test_create_context_profile_with_authuser(profile1):
    request = utils._create_context(profile1.pk)["request"]

    assert request.user.profile == profile1
    assert request.META["HTTP_AUTHORIZATION"].startswith("Bearer ")


@pytest.mark.parametrize(
    "serializer_class,field_name",
    [
        (BenthicPITCSVSerializer, "data__benthic_transect__number"),
        (BenthicLITCSVSerializer, "data__benthic_transect__number"),
        (HabitatComplexityCSVSerializer, "data__benthic_transect__number"),
        (BenthicPhotoQTCSVSerializer, "data__quadrat_transect__number"),
        (BenthicPhotoQTCSVSerializer, "data__quadrat_transect__num_quadrats"),
        (BenthicPhotoQTCSVSerializer, "data__quadrat_transect__num_points_per_quadrat"),
        (FishBeltCSVSerializer, "data__fishbelt_transect__number"),
        (MacroInvertebrateCSVSerializer, "data__beltinvert_transect__number"),
    ],
)
def test_ingest_fields_require_one_or_more(serializer_class, field_name):
    field = serializer_class._declared_fields[field_name]

    for value in ("-1", "0"):
        with pytest.raises(ValidationError):
            field.run_validation(value)

    assert field.run_validation("1") == 1


def test_ingest_pqt_quadrat_number_start_allows_zero():
    field = BenthicPhotoQTCSVSerializer._declared_fields[
        "data__quadrat_transect__quadrat_number_start"
    ]
    assert field.run_validation("0") == 0
