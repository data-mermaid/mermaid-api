import pytest
from django.urls import reverse

from api.models import (
    SUPERUSER_APPROVED,
    BenthicAttribute,
    BleachingQCSUModel,
    ObsColoniesBleached,
    Project,
)
from api.reports.formatters import to_bleachingqc_percents
from api.utils.summary_cache import update_summary_cache as update_cache

# bleaching_project's hard coral colonies (quadrat_collection1), by status
HARD_CORAL_PERCENTS = {
    "normal": 5.0,
    "pale": 24.0,
    "20": 8.0,
    "50": 29.0,
    "80": 4.0,
    "100": 0.0,
    "dead": 30.0,
}
SOFT_CORAL_PERCENTS = {
    "normal": 60.0,
    "pale": 30.0,
    "20": 10.0,
    "50": 0.0,
    "80": 0.0,
    "100": 0.0,
    "dead": 0.0,
}


def _update_cache():
    for project in Project.objects.all():
        update_cache(project.pk, skip_test_project=False, skip_cached_files=True)


@pytest.fixture
def soft_coral_attribute(db):
    soft_coral = BenthicAttribute.objects.create(status=SUPERUSER_APPROVED, name="Soft coral")
    return BenthicAttribute.objects.create(
        status=SUPERUSER_APPROVED, name="Sarcophyton", parent=soft_coral
    )


@pytest.fixture
def bleachingqc_no_soft_coral(bleaching_project, quadrat_collection1):
    # 500 hard coral colonies, no soft coral
    _update_cache()
    return quadrat_collection1.sample_event


@pytest.fixture
def bleachingqc_coral_types(
    bleaching_project,
    quadrat_collection1,
    bleaching_quadrat_collection1,
    soft_coral_attribute,
    benthic_attribute_1a,
):
    # 500 hard coral, 10 soft coral and 5 macroalgae colonies
    ObsColoniesBleached.objects.create(
        bleachingquadratcollection=bleaching_quadrat_collection1,
        attribute=soft_coral_attribute,
        count_normal=6,
        count_pale=3,
        count_20=1,
    )
    ObsColoniesBleached.objects.create(
        bleachingquadratcollection=bleaching_quadrat_collection1,
        attribute=benthic_attribute_1a,
        count_normal=5,
    )
    _update_cache()
    return quadrat_collection1.sample_event


def _results(api_client, name, sample_event):
    url = reverse(name, kwargs=dict(project_pk=sample_event.site.project_id))
    response = api_client.get(url, format="json")
    assert response.status_code == 200
    return [r for r in response.json()["results"] if r["sample_event_id"] == str(sample_event.pk)]


def _summary_colonies_bleached(api_client, sample_event):
    response = api_client.get(reverse("summarysampleevent-list"), format="json")
    assert response.status_code == 200
    (record,) = [
        r for r in response.json()["results"] if r["sample_event_id"] == str(sample_event.pk)
    ]
    return record["protocols"]["colonies_bleached"]


def test_bleachingqc_su_coral_type(db_setup, api_client1, bleachingqc_coral_types):
    (su,) = _results(api_client1, "bleachingqcsmethod-sampleunit-list", bleachingqc_coral_types)

    assert su["bleaching_hard_coral_colonies"] == 500
    assert su["bleaching_soft_coral_colonies"] == 10
    assert su["percent_bleached_hard_coral"] == HARD_CORAL_PERCENTS
    assert su["percent_bleached_soft_coral"] == SOFT_CORAL_PERCENTS
    # Existing all-colonies figures still include non-coral colonies
    assert su["count_total"] == 515
    assert su["percent_bleached"] == 69.1
    assert "bleaching_status_amounts" not in su

    cached = BleachingQCSUModel.objects.get(sample_event_id=bleachingqc_coral_types.pk)
    assert cached.bleaching_status_amounts["Soft coral"] == {
        "normal": 6,
        "pale": 3,
        "20": 1,
        "50": 0,
        "80": 0,
        "100": 0,
        "dead": 0,
    }
    assert "Macroalgae" not in cached.bleaching_status_amounts


def test_bleachingqc_su_geojson_hides_status_amounts(
    db_setup, api_client1, bleachingqc_coral_types
):
    url = reverse(
        "bleachingqcsmethod-sampleunit-geojson",
        kwargs=dict(project_pk=bleachingqc_coral_types.site.project_id),
    )
    response = api_client1.get(url)
    assert response.status_code == 200
    for feature in response.json()["features"]:
        assert "bleaching_status_amounts" not in feature["properties"]


def test_bleachingqc_se_coral_type(db_setup, api_client1, bleachingqc_coral_types):
    (se,) = _results(api_client1, "bleachingqcsmethod-sampleevent-list", bleachingqc_coral_types)

    assert se["bleaching_hard_coral_sample_unit_count"] == 1
    assert se["bleaching_soft_coral_sample_unit_count"] == 1
    assert se["bleaching_hard_coral_colonies"] == 500
    assert se["bleaching_soft_coral_colonies"] == 10
    assert se["percent_bleached_hard_coral"] == HARD_CORAL_PERCENTS
    assert se["percent_bleached_soft_coral"] == SOFT_CORAL_PERCENTS
    assert "bleaching_sample_unit_count" not in se
    assert "bleached" not in se["percent_bleached_hard_coral"]


def test_bleachingqc_se_no_soft_coral(db_setup, api_client1, bleachingqc_no_soft_coral):
    (se,) = _results(api_client1, "bleachingqcsmethod-sampleevent-list", bleachingqc_no_soft_coral)

    assert se["bleaching_hard_coral_colonies"] == 500
    assert se["bleaching_soft_coral_sample_unit_count"] == 0
    assert se["bleaching_soft_coral_colonies"] is None
    assert se["percent_bleached_soft_coral"] is None
    # Existing all-colonies figures (see test_bleachingqc_se_view)
    assert se["count_total_avg"] == 500
    assert se["percent_bleached_avg"] == 71.0


def test_summary_sample_event_colonies_bleached_coral_type(
    db_setup, api_client1, bleachingqc_coral_types
):
    colonies_bleached = _summary_colonies_bleached(api_client1, bleachingqc_coral_types)

    assert colonies_bleached["bleaching_hard_coral_sample_unit_count"] == 1
    assert colonies_bleached["bleaching_soft_coral_sample_unit_count"] == 1
    assert colonies_bleached["bleaching_hard_coral_colonies"] == 500
    assert colonies_bleached["bleaching_soft_coral_colonies"] == 10
    assert colonies_bleached["percent_bleached_hard_coral"] == HARD_CORAL_PERCENTS
    assert colonies_bleached["percent_bleached_soft_coral"] == SOFT_CORAL_PERCENTS
    assert colonies_bleached["count_total_avg"] == 515


def test_summary_sample_event_colonies_bleached_no_soft_coral(
    db_setup, api_client1, bleachingqc_no_soft_coral
):
    colonies_bleached = _summary_colonies_bleached(api_client1, bleachingqc_no_soft_coral)

    assert colonies_bleached["bleaching_hard_coral_colonies"] == 500
    # Same as PIT/LIT: the count is 0, the totals and percents are left out
    assert colonies_bleached["bleaching_soft_coral_sample_unit_count"] == 0
    assert "bleaching_soft_coral_colonies" not in colonies_bleached
    assert "percent_bleached_soft_coral" not in colonies_bleached
    assert colonies_bleached["percent_bleached_avg"] == 71.0


def test_summary_sample_event_colonies_bleached_coral_type_private(
    db_setup, api_client1, project1, bleaching_project, quadrat_collection1
):
    project1.data_policy_bleachingqc = Project.PRIVATE
    project1.save()
    _update_cache()

    colonies_bleached = _summary_colonies_bleached(api_client1, quadrat_collection1.sample_event)

    assert colonies_bleached["sample_unit_count"] == 1
    for field in (
        "bleaching_hard_coral_sample_unit_count",
        "bleaching_soft_coral_sample_unit_count",
        "bleaching_hard_coral_colonies",
        "bleaching_soft_coral_colonies",
        "percent_bleached_hard_coral",
        "percent_bleached_soft_coral",
    ):
        assert field not in colonies_bleached


def test_to_bleachingqc_percents():
    value = {"pale": 30.0, "20": 10.0, "normal": 60.0}

    result = to_bleachingqc_percents(value, None, None, None)

    assert list(result) == ["normal", "pale", "20", "50", "80", "100", "dead"]
    assert result["normal"] == 60.0
    assert result["dead"] is None
    assert to_bleachingqc_percents(None, None, None, None)["normal"] is None


def test_to_bleachingqc_percents_display_labels():
    class Serializer:
        show_display_fields = True

    result = to_bleachingqc_percents({"20": 10.0}, None, None, Serializer())

    assert list(result) == [
        "normal",
        "pale",
        "0-20% bleached",
        "20-50% bleached",
        "50-80% bleached",
        "80-100% bleached",
        "recently dead",
    ]
    assert result["0-20% bleached"] == 10.0
