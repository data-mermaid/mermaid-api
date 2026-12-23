import pytest

from api.models import (
    BENTHICPQT_PROTOCOL,
    Annotation,
    BenthicAttribute,
    Classifier,
    CollectRecord,
    Image,
    Point,
    Region,
)
from api.resources.collect_record import CollectRecordSerializer
from api.submission.validations import OK, WARN
from api.submission.validations.validators import (
    AnnotationRegionValidator,
    ImageCountValidator,
    ListAnnotationConfirmedValidator,
    ListAnnotationUnclassifiedValidator,
)


@pytest.fixture
def classifier():
    return Classifier.objects.create(
        name="Test",
        version="v1",
        config={"patch_size": 128},
    )


@pytest.fixture
def image_collect_record(project1, profile1):
    return CollectRecord.objects.create(
        project=project1,
        profile=profile1,
        data={
            "image_classification": True,
            "protocol": BENTHICPQT_PROTOCOL,
            "quadrat_transect": {"num_quadrats": 1, "num_points_per_quadrat": 2},
        },
    )


@pytest.fixture
def image_collect_record_serialized(image_collect_record):
    return CollectRecordSerializer(instance=image_collect_record).data


@pytest.fixture
def image1(image_collect_record):
    from django.core.files.uploadedfile import SimpleUploadedFile

    with open("api/tests/data/test_image.jpg", "rb") as f:
        content = f.read()

    image_file = SimpleUploadedFile(
        name="test_image.jpg", content=content, content_type="image/jpeg"
    )
    return Image.objects.create(collect_record_id=image_collect_record.pk, image=image_file)


@pytest.fixture
def image2(image_collect_record):
    from django.core.files.uploadedfile import SimpleUploadedFile

    with open("api/tests/data/test_image.jpg", "rb") as f:
        content = f.read()

    image_file = SimpleUploadedFile(
        name="test_image.jpg", content=content, content_type="image/jpeg"
    )
    return Image.objects.create(collect_record_id=image_collect_record.pk, image=image_file)


@pytest.fixture
def points(image1, image2):
    return [
        Point.objects.create(row=1, column=1, image=image1),
        Point.objects.create(row=5, column=5, image=image1),
        Point.objects.create(row=1, column=1, image=image2),
        Point.objects.create(row=5, column=5, image=image2),
    ]


@pytest.fixture
def annotations(
    classifier,
    points,
    benthic_attribute_1,
    benthic_attribute_2,
    benthic_attribute_3,
    benthic_attribute_4,
):
    return [
        Annotation.objects.create(
            point=points[0],
            benthic_attribute=benthic_attribute_1,
            classifier=classifier,
            score=0.8,
            is_confirmed=True,
            is_machine_created=True,
        ),
        Annotation.objects.create(
            point=points[1],
            benthic_attribute=benthic_attribute_2,
            classifier=classifier,
            score=0.7,
            is_confirmed=True,
            is_machine_created=True,
        ),
        Annotation.objects.create(
            point=points[2],
            benthic_attribute=benthic_attribute_3,
            classifier=classifier,
            score=0.9,
            is_confirmed=True,
            is_machine_created=True,
        ),
        Annotation.objects.create(
            point=points[3],
            benthic_attribute=benthic_attribute_4,
            classifier=classifier,
            score=0.56,
            is_confirmed=False,
            is_machine_created=True,
        ),
    ]


def test_image_count_validator(image_collect_record_serialized, annotations, image1, image2):
    # Invalid
    validator = ImageCountValidator(num_quadrats_path="data.quadrat_transect.num_quadrats")
    result = validator(image_collect_record_serialized)
    assert result.status == WARN
    assert result.code == ImageCountValidator.DIFFERENT_NUMBER_OF_IMAGES

    # Valid
    image_collect_record_serialized["data"]["quadrat_transect"]["num_quadrats"] = 2
    result = validator(image_collect_record_serialized)
    assert result.status == OK
    assert result.code is None


def test_get_rows(image_collect_record_serialized, annotations):
    validator = ListAnnotationConfirmedValidator()
    rows = validator.get_rows(image_collect_record_serialized)

    # 2 confirmed annotations on image1, 1 confirmed and 1 unconfirmed on image2.
    assert len(rows) == 4
    assert [r for r in rows if r["is_unclassified"]] == []
    assert sum(r["confirmed"] for r in rows) == 3
    assert sum(r["unconfirmed"] for r in rows) == 1


def test_get_rows_cached_per_validation_run(
    image_collect_record_serialized, annotations, django_assert_num_queries
):
    rows = ListAnnotationConfirmedValidator().get_rows(image_collect_record_serialized)

    # Another validator in the same run reuses the rows built by the first.
    with django_assert_num_queries(0):
        assert (
            ListAnnotationUnclassifiedValidator().get_rows(image_collect_record_serialized) is rows
        )


def test_get_rows_not_cached_across_validation_runs(image_collect_record, annotations):
    validator = ListAnnotationConfirmedValidator()
    rows = validator.get_rows(CollectRecordSerializer(instance=image_collect_record).data)
    refreshed_rows = validator.get_rows(CollectRecordSerializer(instance=image_collect_record).data)

    assert refreshed_rows is not rows
    assert refreshed_rows == rows


def test_annotation_region_validator(image_collect_record, annotations, site1, region1):
    distant_region = Region.objects.create(
        name="Distant region", geom="MULTIPOLYGON(((50 50,50 60,60 60,60 50,50 50)))"
    )
    image_collect_record.data["sample_event"] = {"site": str(site1.pk)}
    image_collect_record.save()
    record = CollectRecordSerializer(instance=image_collect_record).data
    validator = AnnotationRegionValidator(
        attribute_model_class=BenthicAttribute, site_path="data.sample_event.site"
    )
    attributes = BenthicAttribute.objects.filter(annotation__isnull=False).distinct()

    for attribute in attributes:
        attribute.regions.set([region1])
    assert {r.status for r in validator(record)} == {OK}

    for attribute in attributes:
        attribute.regions.set([distant_region])
    results = validator(record)
    assert AnnotationRegionValidator.NO_REGION_MATCH in {r.code for r in results}
