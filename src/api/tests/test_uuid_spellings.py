"""The same UUID can be spelled several ways (uppercase, no hyphens). Client-supplied ids must
behave the same whichever valid spelling is used, and malformed ids must not crash."""

import uuid
from copy import deepcopy
from unittest.mock import patch

import pytest
from django.urls import reverse

from api.models import (
    FISHBELT_PROTOCOL,
    Annotation,
    CollectRecord,
    GrowthForm,
    InvertSpecies,
    Point,
)
from api.resources.collect_record import CollectRecordSerializer
from api.submission.validations import ERROR, OK, WARN
from api.submission.validations.validators import (
    AllEqualValidator,
    BiomassValidator,
    DifferentInvertTransectWidthValidator,
    DuplicateValidator,
    FishFamilySubsetValidator,
    FishSizeValidator,
    InvertSizeValidator,
)
from api.utils.project import copy_project_and_resources, create_collecting_summary
from .test_project import mock_demo_project

SPELLINGS = [
    pytest.param(str, id="canonical"),
    pytest.param(lambda pk: str(pk).upper(), id="uppercase"),
    pytest.param(lambda pk: str(pk).replace("-", ""), id="no-hyphens"),
]
MALFORMED = ["nope", 123, {"id": 1}, [1]]


def _biomass_validator():
    return BiomassValidator(
        observations_path="data.obs_belt_fishes",
        len_surveyed_path="data.fishbelt_transect.len_surveyed",
        width_path="data.fishbelt_transect.width",
        obs_fish_attribute_path="fish_attribute",
        obs_count_path="count",
        obs_size_path="size",
    )


def _fish_size_validator():
    return FishSizeValidator(
        observations_path="data.obs_belt_fishes",
        observation_fish_attribute_path="fish_attribute",
        observation_size_path="size",
        fishbelt_transect_path="data.fishbelt_transect",
    )


def _fish_family_validator():
    return FishFamilySubsetValidator(
        observations_path="data.obs_belt_fishes", project_path="project"
    )


def _invert_size_validator():
    return InvertSizeValidator(
        observations_path="data.obs_belt_inverts",
        observation_attribute_path="invert_attribute",
        observation_size_path="size",
        beltinvert_transect_path="data.beltinvert_transect",
    )


def _fish_record(collect_record, fish_attribute, **obs):
    # The serializer returns the instance's own data dict, so copy it before changing it.
    record = deepcopy(CollectRecordSerializer(instance=collect_record).data)
    record["data"]["obs_belt_fishes"] = [
        {"id": "obs1", "fish_attribute": fish_attribute, "count": 10, "size": 17.5, **obs}
    ]
    return record


@pytest.mark.parametrize("spell", SPELLINGS)
def test_biomass(valid_collect_record, fish_species1, spell):
    # An unmatched fish attribute has no biomass, which reads as low density.
    record = _fish_record(valid_collect_record, spell(fish_species1.pk), count=999999)
    result = _biomass_validator()(record)
    assert (result.status, result.code) == (WARN, BiomassValidator.HIGH_DENSITY)


@pytest.mark.parametrize("spell", SPELLINGS)
def test_fish_size(valid_collect_record, fish_species1, spell):
    record = _fish_record(valid_collect_record, spell(fish_species1.pk), size=20000)
    (result,) = _fish_size_validator()(record)
    assert (result.status, result.code) == (WARN, FishSizeValidator.MAX_FISH_SIZE)


@pytest.mark.parametrize("spell_subset", SPELLINGS)
@pytest.mark.parametrize("spell", SPELLINGS)
def test_fish_family_subset(valid_collect_record, project1, fish_species1, spell, spell_subset):
    project1.data = {
        "settings": {"fishFamilySubset": [spell_subset(fish_species1.genus.family_id)]}
    }
    project1.save()
    record = _fish_record(valid_collect_record, spell(fish_species1.pk))
    (result,) = _fish_family_validator()(record)
    assert result.status == OK


def test_fish_family_subset_malformed_entry_does_not_match(valid_collect_record, project1):
    project1.data = {"settings": {"fishFamilySubset": ["nope"]}}
    project1.save()
    record = _fish_record(valid_collect_record, str(uuid.uuid4()))
    (result,) = _fish_family_validator()(record)
    assert (result.status, result.code) == (WARN, FishFamilySubsetValidator.INVALID_FISH_FAMILY)


@pytest.mark.parametrize("spell", SPELLINGS)
def test_invert_size(valid_collect_record, invert_genus_1, spell):
    record = CollectRecordSerializer(instance=valid_collect_record).data
    species = InvertSpecies.objects.create(name="purpuratus", genus=invert_genus_1, max_length=10)
    record["data"]["obs_belt_inverts"] = [
        {"id": "obs1", "invert_attribute": spell(species.pk), "size": 1000}
    ]
    (result,) = _invert_size_validator()(record)
    assert (result.status, result.code) == (WARN, InvertSizeValidator.SIZE_EXCEEDS_MAXIMUM)


@pytest.mark.parametrize("malformed", MALFORMED)
def test_malformed_attribute_is_treated_as_unknown(valid_collect_record, project4, malformed):
    unknown = _fish_record(valid_collect_record, str(uuid.uuid4()))
    record = _fish_record(valid_collect_record, malformed)
    for r in (unknown, record):
        r["project"] = str(project4.pk)
        r["data"]["obs_belt_inverts"] = [
            {"invert_attribute": r["data"]["obs_belt_fishes"][0]["fish_attribute"], "size": 5}
        ]
    for validator in (
        _biomass_validator(),
        _fish_size_validator(),
        _fish_family_validator(),
        _invert_size_validator(),
    ):
        assert validator(record) == validator(unknown)


@pytest.mark.parametrize("spell", SPELLINGS)
def test_duplicate_values(benthic_attribute_1, spell):
    pk = benthic_attribute_1.pk
    record = {"data": {"obs": [{"id": 1, "attribute": str(pk)}, {"id": 2, "attribute": spell(pk)}]}}
    result = DuplicateValidator(list_path="data.obs", key_paths=["attribute"])(record)
    assert (result.status, result.code) == (ERROR, DuplicateValidator.DUPLICATE_VALUES)


@pytest.mark.parametrize("spell", SPELLINGS)
def test_all_equal(benthic_attribute_1, spell):
    pk = benthic_attribute_1.pk
    record = {
        "data": {
            "obs": [
                {"id": 1, "attribute": str(pk), "count": 10},
                {"id": 2, "attribute": spell(pk), "count": 10},
            ]
        }
    }
    result = AllEqualValidator(path="data.obs", ignore_keys=["id"])(record)
    assert (result.status, result.code) == (WARN, AllEqualValidator.ALL_EQUAL)


def test_all_equal_keeps_number_and_string_distinct():
    record = {"data": {"obs": [{"id": 1, "count": 10}, {"id": 2, "count": "10"}]}}
    result = AllEqualValidator(path="data.obs", ignore_keys=["id"])(record)
    assert result.status == OK


@pytest.mark.parametrize("spell", SPELLINGS)
def test_collecting_summary(project1, profile1, site1, management1, spell):
    CollectRecord.objects.create(
        project=project1,
        profile=profile1,
        data={
            "protocol": FISHBELT_PROTOCOL,
            "sample_event": {"site": spell(site1.pk), "management": spell(management1.pk)},
        },
    )
    _, summary = create_collecting_summary(project1)
    assert list(summary) == [str(site1.pk)]
    profiles = summary[str(site1.pk)]["sample_unit_methods"][FISHBELT_PROTOCOL]["profile_summary"]
    (collect_record,) = profiles[str(profile1.pk)]["collect_records"]
    assert collect_record["management_name"] == management1.name


@pytest.mark.parametrize("malformed", MALFORMED)
def test_collecting_summary_malformed(project1, profile1, malformed):
    CollectRecord.objects.create(
        project=project1,
        profile=profile1,
        data={
            "protocol": FISHBELT_PROTOCOL,
            "sample_event": {"site": malformed, "management": malformed},
        },
    )
    _, summary = create_collecting_summary(project1)
    assert list(summary) == ["__null__"]


@pytest.mark.parametrize("spell", SPELLINGS)
def test_copied_collect_record_points_at_new_project(
    project1, project_profile1, site1, management1, collect_record4, spell
):
    collect_record4.data["sample_event"].update(
        site=spell(site1.pk), management=spell(management1.pk)
    )
    collect_record4.save()
    with mock_demo_project(project1):
        new_project = copy_project_and_resources(project_profile1.profile, "demo copy", project1)
    sample_event = new_project.collect_records.get().data["sample_event"]
    assert new_project.sites.filter(pk=sample_event["site"]).exists()
    assert new_project.management_set.filter(pk=sample_event["management"]).exists()


@pytest.mark.parametrize("spell", SPELLINGS)
def test_image_patch_keeps_user_annotation(
    db_setup, api_client1, project1, image, benthic_attribute_1, spell
):
    point = Point.objects.create(image=image, row=0, column=0)
    annotation = Annotation.objects.create(
        point=point,
        benthic_attribute=benthic_attribute_1,
        score=100,
        is_confirmed=False,
        is_machine_created=False,
    )
    payload = {
        "points": [
            {
                "id": spell(point.pk),
                "annotations": [
                    {
                        "id": spell(annotation.pk),
                        "benthic_attribute": spell(benthic_attribute_1.pk),
                        "is_confirmed": False,
                    }
                ],
            }
        ]
    }
    url = reverse("image-detail", kwargs={"project_pk": str(project1.pk), "pk": str(image.pk)})
    response = api_client1.patch(url, payload, format="json")
    assert response.status_code == 200, response.content
    assert list(point.annotations.values_list("pk", "updated_on")) == [
        (annotation.pk, annotation.updated_on)
    ]


@pytest.mark.parametrize("malformed", MALFORMED + [None])
def test_missing_collect_records_malformed_id(db_setup, api_client1, project1, malformed):
    url = reverse("collectrecords-missing", args=[str(project1.pk)])
    assert api_client1.post(url, {"id": [malformed]}, format="json").status_code == 400


def test_image_patch_rejects_invalid_growth_form_on_unchanged_annotation(
    db_setup, api_client1, project1, image, benthic_attribute_1
):
    # An invalid growth form must not be mistaken for the stored "no growth form".
    point = Point.objects.create(image=image, row=0, column=0)
    annotation = Annotation.objects.create(
        point=point, benthic_attribute=benthic_attribute_1, score=100, is_machine_created=False
    )
    anno_data = {
        "id": str(annotation.pk),
        "benthic_attribute": str(benthic_attribute_1.pk),
        "growth_form": "nope",
        "is_confirmed": annotation.is_confirmed,
    }
    payload = {"points": [{"id": str(point.pk), "annotations": [anno_data]}]}
    url = reverse("image-detail", kwargs={"project_pk": str(project1.pk), "pk": str(image.pk)})
    response = api_client1.patch(url, payload, format="json")
    assert response.status_code == 400
    assert "growth_form" in response.json()


def test_image_patch_does_not_match_integer_growth_form(
    db_setup, api_client1, project1, image, benthic_attribute_1
):
    # The digits of this integer spell the stored id, but as a UUID it is a different value.
    growth_form = GrowthForm.objects.create(
        id="11111111-1111-4111-8111-111111111111", name="Integer-like"
    )
    point = Point.objects.create(image=image, row=0, column=0)
    annotation = Annotation.objects.create(
        point=point,
        benthic_attribute=benthic_attribute_1,
        growth_form=growth_form,
        score=100,
        is_machine_created=False,
    )
    anno_data = {
        "id": str(annotation.pk),
        "benthic_attribute": str(benthic_attribute_1.pk),
        "growth_form": int(growth_form.id.replace("-", "")),
        "is_confirmed": annotation.is_confirmed,
    }
    payload = {"points": [{"id": str(point.pk), "annotations": [anno_data]}]}
    url = reverse("image-detail", kwargs={"project_pk": str(project1.pk), "pk": str(image.pk)})
    response = api_client1.patch(url, payload, format="json")
    assert response.status_code == 400
    assert "growth_form" in response.json()


@pytest.mark.parametrize("spell", SPELLINGS)
def test_copy_demo_project_id(db_setup, api_client1, project1, project_profile1, project4, spell):
    # profile1 is not a member of project4, so the copy only works if it is seen as the demo project.
    with patch("api.resources.project.settings") as mock_settings:
        mock_settings.DEMO_PROJECT_ID = str(project4.pk)
        response = api_client1.post(
            reverse("project-copy-project"),
            {"new_project_name": "copied", "original_project_id": spell(project4.pk)},
            format="json",
        )
    assert response.status_code == 200, response.content


@pytest.mark.parametrize("spell", SPELLINGS)
def test_invert_transect_width(
    valid_collect_record,
    invert_belt_transect1,
    invert_belt_transect_width_1m,
    invert_belt_transect_width_2m,
    sample_date1,
    spell,
):
    validator = DifferentInvertTransectWidthValidator(
        site_path="data.sample_event.site",
        management_path="data.sample_event.management",
        sample_date_path="data.sample_event.sample_date",
        width_path="data.beltinvert_transect.width",
    )
    width_1m, width_2m = invert_belt_transect_width_1m, invert_belt_transect_width_2m
    record = CollectRecordSerializer(instance=valid_collect_record).data
    record["data"]["sample_event"]["sample_date"] = f"{sample_date1:%Y-%m-%d}"

    record["data"]["beltinvert_transect"] = {"width": spell(width_1m.pk)}
    assert validator(record).status == OK

    record["data"]["beltinvert_transect"] = {"width": spell(width_2m.pk)}
    result = validator(record)
    assert result.status == WARN
    assert result.context == {"width": str(width_2m.pk), "other_width": str(width_1m.pk)}


@pytest.mark.parametrize("spell", SPELLINGS)
def test_image_patch_rejects_repeated_machine_annotation_id(
    db_setup, api_client1, project1, image, classifier, benthic_attribute_1, spell
):
    point = Point.objects.create(image=image, row=0, column=0)
    annotation = Annotation.objects.create(
        classifier=classifier,
        point=point,
        benthic_attribute=benthic_attribute_1,
        score=80,
        is_confirmed=False,
        is_machine_created=True,
    )
    repeated = [
        {"id": str(annotation.pk), "is_confirmed": False},
        {"id": spell(annotation.pk), "is_confirmed": True},
    ]
    payload = {"points": [{"id": str(point.pk), "annotations": repeated}]}
    url = reverse("image-detail", kwargs={"project_pk": str(project1.pk), "pk": str(image.pk)})
    response = api_client1.patch(url, payload, format="json")
    assert response.status_code == 400
    assert "listed more than once" in str(response.json())
    annotation.refresh_from_db()
    assert annotation.is_confirmed is False
