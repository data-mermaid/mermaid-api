import copy
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from api.models import Annotation, CollectRecord, Image, Point
from api.resources.classification.image import ImageViewSet
from api.signals.classification import (
    create_image_annotations_files,
    delete_image_annotations_files,
)
from api.utils.classification import (
    _create_annotations_files,
    create_annotations_files_job,
)


@pytest.fixture
def point(image):
    return Point.objects.create(
        image=image,
        row=0,
        column=0,
    )


@pytest.fixture
def annotations(classifier, point, benthic_attribute_1, benthic_attribute_2, benthic_attribute_3):
    return [
        Annotation.objects.create(
            classifier=classifier,
            point=point,
            benthic_attribute=benthic_attribute_1,
            growth_form=None,
            score=4,
            is_confirmed=False,
            is_machine_created=True,
        ),
        Annotation.objects.create(
            classifier=classifier,
            point=point,
            benthic_attribute=benthic_attribute_2,
            growth_form=None,
            score=80,
            is_confirmed=True,
            is_machine_created=True,
        ),
        Annotation.objects.create(
            classifier=classifier,
            point=point,
            benthic_attribute=benthic_attribute_3,
            growth_form=None,
            score=1,
            is_confirmed=False,
            is_machine_created=True,
        ),
    ]


def test_create_user_defined_annotation(
    db_setup,
    api_client1,
    project1,
    image,
    point,
    annotations,
    benthic_attribute_4,
    growth_form1,
):
    url_kwargs = {
        "project_pk": str(project1.pk),
        "pk": str(image.pk),
    }
    url = reverse("image-detail", kwargs=url_kwargs)
    request = api_client1.get(url, format="json")
    assert request.status_code == 200

    data = request.json()
    assert data["patch_size"] == 144

    bad_data = copy.deepcopy(data)
    bad_data["points"][0]["annotations"].append(
        {
            "point": str(point.pk),
            "benthic_attribute": str(benthic_attribute_4.pk),
            "growth_form": None,
            "classifier": None,
            "is_confirmed": True,
        }
    )

    # Test two annotations with is_confirmed
    request = api_client1.patch(url, bad_data, format="json")
    assert request.status_code == 400

    good_data = copy.deepcopy(bad_data)

    # Only have one is_confirmed
    for annotation in good_data["points"][0]["annotations"]:
        annotation["is_confirmed"] = False

    good_data["points"][0]["annotations"][-1]["is_confirmed"] = True

    request = api_client1.patch(url, data, format="json")
    assert request.status_code == 200


def test_two_user_defined_annotation(
    db_setup,
    api_client1,
    project1,
    image,
    point,
    annotations,
    benthic_attribute_4,
    growth_form1,
):
    url_kwargs = {
        "project_pk": str(project1.pk),
        "pk": str(image.pk),
    }
    url = reverse("image-detail", kwargs=url_kwargs)
    request = api_client1.get(url, format="json")
    assert request.status_code == 200

    data = request.json()

    data["points"][0]["annotations"].append(
        {
            "point": str(point.pk),
            "benthic_attribute": str(benthic_attribute_4.pk),
            "growth_form": str(growth_form1.pk),
            "classifier": None,
            "is_confirmed": False,
        }
    )

    data["points"][0]["annotations"].append(
        {
            "point": str(point.pk),
            "benthic_attribute": str(benthic_attribute_4.pk),
            "growth_form": None,
            "classifier": None,
            "is_confirmed": True,
        }
    )

    request = api_client1.patch(url, data, format="json")
    data = request.json()

    assert request.status_code == 400


def test_edit_machine_annotation(
    db_setup,
    api_client1,
    project1,
    image,
    point,
    annotations,
    benthic_attribute_4,
):
    url_kwargs = {
        "project_pk": str(project1.pk),
        "pk": str(image.pk),
    }
    url = reverse("image-detail", kwargs=url_kwargs)
    request = api_client1.get(url, format="json")
    assert request.status_code == 200

    data = request.json()

    # Remove classifier
    bad_data = copy.deepcopy(data)
    bad_data["points"][0]["annotations"][0]["classifier"] = None
    request = api_client1.patch(url, bad_data, format="json")
    updated_data = request.json()

    assert request.status_code == 200
    assert updated_data["points"][0]["annotations"][0]["classifier"] is not None

    # No annotation id
    bad_data = copy.deepcopy(data)
    bad_data["points"][0]["annotations"][0]["id"] = None
    request = api_client1.patch(url, bad_data, format="json")
    updated_data = request.json()

    assert request.status_code == 400

    # Remove Point - Should be ignored because it uses parent point
    bad_data = copy.deepcopy(data)
    bad_data["points"][0]["annotations"][0]["point"] = None
    request = api_client1.patch(url, bad_data, format="json")
    updated_data = request.json()

    assert request.status_code == 200

    # Edit score - Should be ignored because it uses parent point
    bad_data = copy.deepcopy(data)
    bad_data["points"][0]["annotations"][0]["score"] = 0
    request = api_client1.patch(url, bad_data, format="json")
    updated_data = request.json()

    assert request.status_code == 200
    assert (
        updated_data["points"][0]["annotations"][0]["score"]
        == data["points"][0]["annotations"][0]["score"]
    )

    # Multiple is_confirmed
    bad_data = copy.deepcopy(data)
    bad_data["points"][0]["annotations"][0]["is_confirmed"] = True
    bad_data["points"][0]["annotations"][1]["is_confirmed"] = True
    request = api_client1.patch(url, bad_data, format="json")
    updated_data = request.json()

    assert request.status_code == 400

    # Change is_confirmed
    good_data = copy.deepcopy(data)
    anno_id_1 = good_data["points"][0]["annotations"][0]["id"]
    anno_id_2 = good_data["points"][0]["annotations"][1]["id"]
    good_data["points"][0]["annotations"][0]["is_confirmed"] = True
    good_data["points"][0]["annotations"][1]["is_confirmed"] = False
    request = api_client1.patch(url, good_data, format="json")
    updated_data = request.json()

    assert request.status_code == 200
    for anno in updated_data["points"][0]["annotations"]:
        if anno_id_1 == anno["id"]:
            assert anno["is_confirmed"] is True
        elif anno_id_2 == anno["id"]:
            assert anno["is_confirmed"] is False


def _patch_changed_user_annotations(
    api_client, url, image, num_changed, benthic_attribute, new_benthic_attribute
):
    # Each changed point edits its existing user annotation and adds a new one, so
    # both the bulk update and bulk create paths run for every size.
    num_points = 10
    Point.objects.filter(image=image).delete()
    points = Point.objects.bulk_create(
        [Point(image=image, row=i, column=i) for i in range(num_points)]
    )
    existing = Annotation.objects.bulk_create(
        [Annotation(point=pnt, benthic_attribute=benthic_attribute, score=100) for pnt in points]
    )

    payload_points = []
    for i, (pnt, anno) in enumerate(zip(points, existing)):
        anno_data = {
            "id": str(anno.pk),
            "benthic_attribute": str(benthic_attribute.pk),
            "growth_form": None,
            "is_confirmed": False,
        }
        annotations = [anno_data]
        if i < num_changed:
            anno_data["benthic_attribute"] = str(new_benthic_attribute.pk)
            anno_data["is_confirmed"] = True
            annotations.append(
                {
                    "benthic_attribute": str(new_benthic_attribute.pk),
                    "growth_form": None,
                    "is_confirmed": False,
                }
            )
        payload_points.append({"id": str(pnt.pk), "annotations": annotations})

    with CaptureQueriesContext(connection) as ctx:
        response = api_client.patch(url, {"points": payload_points}, format="json")
    assert response.status_code == 200, response.content

    changed = Annotation.objects.filter(point__image=image, benthic_attribute=new_benthic_attribute)
    assert changed.filter(id__in=[a.id for a in existing], is_confirmed=True).count() == num_changed
    assert changed.exclude(id__in=[a.id for a in existing]).count() == num_changed
    assert not changed.exclude(score=100).exists()
    return len(ctx.captured_queries)


def test_patch_user_annotations_query_count_is_constant(
    db_setup,
    api_client1,
    project1,
    image,
    benthic_attribute_1,
    benthic_attribute_4,
):
    url = reverse("image-detail", kwargs={"project_pk": str(project1.pk), "pk": str(image.pk)})

    one = _patch_changed_user_annotations(
        api_client1, url, image, 1, benthic_attribute_1, benthic_attribute_4
    )
    ten = _patch_changed_user_annotations(
        api_client1, url, image, 10, benthic_attribute_1, benthic_attribute_4
    )
    assert one == ten


def test_patch_user_annotation_unknown_benthic_attribute(
    db_setup, api_client1, project1, image, point
):
    url = reverse("image-detail", kwargs={"project_pk": str(project1.pk), "pk": str(image.pk)})
    missing_id = "00000000-0000-0000-0000-000000000000"
    payload = {
        "points": [
            {
                "id": str(point.pk),
                "annotations": [{"benthic_attribute": missing_id, "is_confirmed": True}],
            }
        ]
    }
    response = api_client1.patch(url, payload, format="json")
    assert response.status_code == 400
    assert "benthic_attribute" in response.json()
    assert not Annotation.objects.filter(point=point).exists()

    payload["points"][0]["annotations"][0]["benthic_attribute"] = "not-a-uuid"
    response = api_client1.patch(url, payload, format="json")
    assert response.status_code == 400
    assert "benthic_attribute" in response.json()


def test_patch_cannot_create_machine_annotation(
    db_setup, api_client1, project1, image, point, benthic_attribute_4
):
    url = reverse("image-detail", kwargs={"project_pk": str(project1.pk), "pk": str(image.pk)})
    payload = {
        "points": [
            {
                "id": str(point.pk),
                "annotations": [
                    {
                        "benthic_attribute": str(benthic_attribute_4.pk),
                        "is_confirmed": False,
                        "is_machine_created": True,
                    }
                ],
            }
        ]
    }
    response = api_client1.patch(url, payload, format="json")
    assert response.status_code == 400
    assert "Machine generated annotations can not be created." in response.json()
    assert not Annotation.objects.filter(point=point).exists()


def _image_url(project, image):
    return reverse("image-detail", kwargs={"project_pk": str(project.pk), "pk": str(image.pk)})


@pytest.fixture
def user_annotation(point, benthic_attribute_1):
    return Annotation.objects.create(
        point=point,
        benthic_attribute=benthic_attribute_1,
        score=100,
        is_confirmed=False,
        is_machine_created=False,
    )


@pytest.mark.parametrize("submitted_flag", [True, "false", "true"])
def test_patch_keeps_user_annotation_regardless_of_submitted_machine_flag(
    db_setup,
    api_client1,
    project1,
    image,
    point,
    user_annotation,
    benthic_attribute_4,
    submitted_flag,
):
    payload = {
        "points": [
            {
                "id": str(point.pk),
                "annotations": [
                    {
                        "id": str(user_annotation.pk),
                        "benthic_attribute": str(benthic_attribute_4.pk),
                        "is_confirmed": True,
                        "is_machine_created": submitted_flag,
                    }
                ],
            }
        ]
    }
    response = api_client1.patch(_image_url(project1, image), payload, format="json")
    assert response.status_code == 200, response.content

    user_annotation.refresh_from_db()
    assert user_annotation.benthic_attribute_id == benthic_attribute_4.pk
    assert user_annotation.is_confirmed is True
    assert user_annotation.is_machine_created is False
    assert Annotation.objects.filter(point=point).count() == 1


def test_patch_rejects_repeated_user_annotation_id(
    db_setup,
    api_client1,
    project1,
    image,
    point,
    user_annotation,
    benthic_attribute_1,
    benthic_attribute_4,
):
    payload = {
        "points": [
            {
                "id": str(point.pk),
                "annotations": [
                    {
                        "id": str(user_annotation.pk),
                        "benthic_attribute": str(benthic_attribute_4.pk),
                        "is_confirmed": False,
                    },
                    {
                        "id": str(user_annotation.pk),
                        "benthic_attribute": str(benthic_attribute_1.pk),
                        "is_confirmed": False,
                    },
                ],
            }
        ]
    }
    response = api_client1.patch(_image_url(project1, image), payload, format="json")
    assert response.status_code == 400
    assert "listed more than once" in str(response.json())

    user_annotation.refresh_from_db()
    assert user_annotation.benthic_attribute_id == benthic_attribute_1.pk


@pytest.mark.parametrize(
    "overrides,error_field",
    [
        ({"benthic_attribute": None}, "benthic_attribute"),
        ({"growth_form": "00000000-0000-0000-0000-000000000000"}, "growth_form"),
        ({"growth_form": "not-a-uuid"}, "growth_form"),
        ({"benthic_attribute": ["x"]}, "benthic_attribute"),
        ({"benthic_attribute": "nope"}, "benthic_attribute"),
        ({"is_confirmed": "maybe"}, "is_confirmed"),
    ],
)
def test_patch_user_annotation_invalid_input(
    db_setup, api_client1, project1, image, point, benthic_attribute_4, overrides, error_field
):
    annotation_data = {"benthic_attribute": str(benthic_attribute_4.pk), "is_confirmed": False}
    annotation_data.update(overrides)
    payload = {"points": [{"id": str(point.pk), "annotations": [annotation_data]}]}

    response = api_client1.patch(_image_url(project1, image), payload, format="json")
    assert response.status_code == 400
    assert error_field in response.json()
    assert not Annotation.objects.filter(point=point).exists()


def test_patch_user_annotation_sets_audit_fields(
    db_setup,
    api_client1,
    profile1,
    project1,
    image,
    point,
    classifier,
    user_annotation,
    benthic_attribute_4,
    growth_form1,
):
    Annotation.objects.filter(pk=user_annotation.pk).update(classifier=classifier, score=5)
    user_annotation.refresh_from_db()
    original_updated_on = user_annotation.updated_on

    payload = {
        "points": [
            {
                "id": str(point.pk),
                "annotations": [
                    {
                        "id": str(user_annotation.pk),
                        "benthic_attribute": str(benthic_attribute_4.pk),
                        "growth_form": str(growth_form1.pk),
                        "is_confirmed": True,
                    },
                    {"benthic_attribute": str(benthic_attribute_4.pk), "is_confirmed": False},
                ],
            }
        ]
    }
    response = api_client1.patch(_image_url(project1, image), payload, format="json")
    assert response.status_code == 200, response.content

    user_annotation.refresh_from_db()
    assert user_annotation.updated_by_id == profile1.pk
    assert user_annotation.updated_on > original_updated_on
    assert user_annotation.classifier_id is None
    assert user_annotation.score == 100
    assert user_annotation.growth_form_id == growth_form1.pk

    created = Annotation.objects.filter(point=point).exclude(pk=user_annotation.pk).get()
    assert created.created_by_id == profile1.pk
    assert created.updated_by_id == profile1.pk
    assert created.classifier_id is None
    assert created.score == 100
    assert created.is_machine_created is False


@override_settings(MAX_IMAGE_FILE_SIZE=10)
def test_upload_image_exceeding_size_limit(
    db_setup,
    api_client1,
    project1,
    valid_benthic_pq_transect_collect_record,
):
    url = reverse("image-list", kwargs={"project_pk": str(project1.pk)})
    oversized_file = SimpleUploadedFile(
        name="big.jpg", content=b"x" * 11, content_type="image/jpeg"
    )
    response = api_client1.post(
        url,
        {
            "image": oversized_file,
            "collect_record_id": str(valid_benthic_pq_transect_collect_record.pk),
        },
        format="multipart",
    )
    assert response.status_code == 400
    assert "size limit" in response.json()["error"]


def test_destroy_returns_404_when_image_deleted_before_locked_refetch(
    db_setup,
    api_client1,
    project1,
    image,
    monkeypatch,
):
    # Simulate another request deleting the image between get_object()
    # (which found it fine) and perform_destroy()'s locked re-fetch.
    original_get_object = ImageViewSet.get_object

    def fake_get_object(self):
        instance = original_get_object(self)
        Image.objects.filter(pk=instance.pk).delete()
        return instance

    monkeypatch.setattr(ImageViewSet, "get_object", fake_get_object)

    url = reverse("image-detail", kwargs={"project_pk": str(project1.pk), "pk": str(image.pk)})
    response = api_client1.delete(url, format="json")

    assert response.status_code == 404


def test_classification_status_is_none_when_no_statuses(
    db_setup,
    api_client1,
    project1,
    image,
):
    url = reverse("image-detail", kwargs={"project_pk": str(project1.pk), "pk": str(image.pk)})
    response = api_client1.get(url, format="json")
    assert response.status_code == 200
    assert response.json()["classification_status"] is None


def test_create_annotations_file_does_not_reread_image(
    db_setup, image, annotations, django_capture_on_commit_callbacks
):
    # Load fresh from the DB so there's no cached _normalized_image_buf, as on submit.
    img = Image.objects.get(pk=image.pk)
    with (
        patch("api.signals.classification.cls_utils.create_image_checksum") as checksum,
        django_capture_on_commit_callbacks(execute=True),
    ):
        img.create_annotations_file()

    checksum.assert_not_called()
    img.refresh_from_db()
    assert img.annotations_file.name == f"{img.id}_annotations.csv"
    with img.annotations_file.open("r") as f:
        lines = f.read().splitlines()
    # Header plus the one confirmed annotation
    assert len(lines) == 2


def test_create_annotations_file_overwrites_in_place(
    db_setup, image, annotations, django_capture_on_commit_callbacks
):
    img = Image.objects.get(pk=image.pk)
    with django_capture_on_commit_callbacks(execute=True):
        img.create_annotations_file()
    storage = img.annotations_file.storage

    Annotation.objects.filter(point__image=img).update(is_confirmed=True)
    with django_capture_on_commit_callbacks(execute=True):
        img.create_annotations_file()

    img.refresh_from_db()
    assert img.annotations_file.name == f"{img.id}_annotations.csv"
    with storage.open(img.annotations_file.name, "r") as f:
        assert len(f.read().splitlines()) == 4


def test_create_annotations_file_removes_differently_named_file(
    db_setup, image, annotations, django_capture_on_commit_callbacks
):
    img = Image.objects.get(pk=image.pk)
    storage = img.annotations_file.storage
    legacy_name = storage.save(f"{img.id}_annotations_legacy.csv", ContentFile("old"))
    Image.objects.filter(pk=img.pk).update(annotations_file=legacy_name)
    img = Image.objects.get(pk=image.pk)

    with django_capture_on_commit_callbacks(execute=True):
        img.create_annotations_file()

    assert storage.exists(f"{img.id}_annotations.csv")
    assert not storage.exists(legacy_name)


def test_create_annotations_file_rollback_keeps_original_file(
    db_setup, image, annotations, django_capture_on_commit_callbacks
):
    img = Image.objects.get(pk=image.pk)
    with django_capture_on_commit_callbacks(execute=True):
        img.create_annotations_file()
    original_name = img.annotations_file.name
    storage = img.annotations_file.storage
    with storage.open(original_name, "r") as f:
        original_content = f.read()

    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError), transaction.atomic():
            Annotation.objects.filter(point__image=img).update(is_confirmed=True)
            img.create_annotations_file()
            raise RuntimeError("roll back")

    img.refresh_from_db()
    assert img.annotations_file.name == original_name
    with storage.open(original_name, "r") as f:
        assert f.read() == original_content


def test_create_annotations_file_failed_first_upload_clears_reference(
    db_setup, image, annotations, django_capture_on_commit_callbacks
):
    img = Image.objects.get(pk=image.pk)
    with (
        patch.object(img.annotations_file.storage, "save", side_effect=RuntimeError("S3 down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        # The failure is handled in the on_commit callback, not raised into the caller
        with transaction.atomic():
            img.create_annotations_file()

    assert not Image.objects.get(pk=img.pk).annotations_file


@pytest.mark.parametrize("file_overwrite", [True, False], ids=["s3-like", "local"])
def test_create_annotations_file_failed_upload_keeps_existing_file(
    db_setup, image, annotations, django_capture_on_commit_callbacks, file_overwrite
):
    img = Image.objects.get(pk=image.pk)
    with django_capture_on_commit_callbacks(execute=True):
        img.create_annotations_file()
    name = img.annotations_file.name
    storage = img.annotations_file.storage
    with storage.open(name, "r") as f:
        original_content = f.read()

    Annotation.objects.filter(point__image=img).update(is_confirmed=True)
    with (
        patch.object(storage, "file_overwrite", file_overwrite, create=True),
        patch.object(storage, "save", side_effect=RuntimeError("S3 down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        img.create_annotations_file()

    assert Image.objects.get(pk=img.pk).annotations_file.name == name
    with storage.open(name, "r") as f:
        assert f.read() == original_content


def test_create_annotations_file_failed_upload_keeps_differently_named_file(
    db_setup, image, annotations, django_capture_on_commit_callbacks
):
    img = Image.objects.get(pk=image.pk)
    storage = img.annotations_file.storage
    legacy_name = storage.save(f"{img.id}_annotations_legacy.csv", ContentFile("old"))
    Image.objects.filter(pk=img.pk).update(annotations_file=legacy_name)
    img = Image.objects.get(pk=image.pk)

    with (
        patch.object(storage, "save", side_effect=RuntimeError("S3 down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        img.create_annotations_file()

    assert storage.exists(legacy_name)
    assert Image.objects.get(pk=img.pk).annotations_file.name == legacy_name


def test_create_annotations_file_regenerates_missing_thumbnail(db_setup, image, annotations):
    Image.objects.filter(pk=image.pk).update(thumbnail=None)
    img = Image.objects.get(pk=image.pk)

    img.create_annotations_file()

    img.refresh_from_db()
    assert img.thumbnail


def test_create_annotations_file_clears_file_without_confirmed_annotations(
    db_setup, image, annotations, django_capture_on_commit_callbacks
):
    img = Image.objects.get(pk=image.pk)
    with django_capture_on_commit_callbacks(execute=True):
        img.create_annotations_file()
    old_name = img.annotations_file.name
    storage = img.annotations_file.storage

    Annotation.objects.filter(point__image=img).update(is_confirmed=False)
    with (
        patch("api.signals.classification.cls_utils.create_image_checksum") as checksum,
        django_capture_on_commit_callbacks() as callbacks,
    ):
        img.create_annotations_file()

    checksum.assert_not_called()
    assert not Image.objects.get(pk=img.pk).annotations_file
    # The stored file is only removed once the row change commits.
    assert storage.exists(old_name)
    for callback in callbacks:
        callback()
    assert not storage.exists(old_name)


def test_edit_clears_annotations_file_after_commit(
    db_setup, image, annotations, django_capture_on_commit_callbacks
):
    img = Image.objects.get(pk=image.pk)
    with django_capture_on_commit_callbacks(execute=True):
        img.create_annotations_file()
    name = img.annotations_file.name
    storage = img.annotations_file.storage

    record = SimpleNamespace(id=img.collect_record_id, data={"image_classification": True})
    with django_capture_on_commit_callbacks() as callbacks:
        delete_image_annotations_files(sender=CollectRecord, instance=record)

    assert not Image.objects.get(pk=img.pk).annotations_file
    assert storage.exists(name)
    for callback in callbacks:
        callback()
    assert not storage.exists(name)


def test_create_image_annotations_files_queues_one_job_for_all_images(
    db_setup,
    image,
    point,
    annotations,
    benthic_attribute_1,
    classifier,
    django_capture_on_commit_callbacks,
):
    with open("api/tests/data/test_image.jpg", "rb") as f:
        content = f.read()

    image2 = Image.objects.create(
        collect_record_id=image.collect_record_id,
        image=SimpleUploadedFile(
            name="test_image2.jpg", content=content, content_type="image/jpeg"
        ),
        name="Test image 2",
    )
    point2 = Point.objects.create(image=image2, row=0, column=0)
    Annotation.objects.create(
        classifier=classifier,
        point=point2,
        benthic_attribute=benthic_attribute_1,
        growth_form=None,
        score=90,
        is_confirmed=True,
        is_machine_created=True,
    )

    record = SimpleNamespace(id=image.collect_record_id, data={"image_classification": True})
    with (
        patch("api.signals.classification.cls_utils.create_annotations_files_job") as queue_job,
        django_capture_on_commit_callbacks(execute=True),
    ):
        create_image_annotations_files(sender=CollectRecord, instance=record)

    # A single job call carries every image in the record, not one call per image.
    queue_job.assert_called_once()
    assert set(queue_job.call_args[0][0]) == {image.id, image2.id}


def test_create_image_annotations_files_uploads_all_images(
    db_setup,
    image,
    point,
    annotations,
    benthic_attribute_1,
    classifier,
    django_capture_on_commit_callbacks,
):
    with open("api/tests/data/test_image.jpg", "rb") as f:
        content = f.read()

    image2 = Image.objects.create(
        collect_record_id=image.collect_record_id,
        image=SimpleUploadedFile(
            name="test_image2.jpg", content=content, content_type="image/jpeg"
        ),
        name="Test image 2",
    )
    point2 = Point.objects.create(image=image2, row=0, column=0)
    Annotation.objects.create(
        classifier=classifier,
        point=point2,
        benthic_attribute=benthic_attribute_1,
        growth_form=None,
        score=90,
        is_confirmed=True,
        is_machine_created=True,
    )

    # Simulate real post-submit state: submit deletes the CollectRecord before this
    # job runs (see _write_collect_record_once).
    CollectRecord.objects.filter(pk=image.collect_record_id).delete()

    record = SimpleNamespace(id=image.collect_record_id, data={"image_classification": True})
    with django_capture_on_commit_callbacks(execute=True):
        create_image_annotations_files(sender=CollectRecord, instance=record)

    for img in (image, image2):
        img.refresh_from_db()
        assert img.annotations_file.name == f"{img.id}_annotations.csv"
        with img.annotations_file.open("r") as f:
            # Header plus the one confirmed annotation for that image.
            assert len(f.read().splitlines()) == 2


def test_create_annotations_files_skips_images_whose_collect_record_is_live(
    db_setup, image, point, annotations
):
    """Submit -> edit race: an edit recreated the CollectRecord (same id) before this
    job ran, so the image was edited back out of submitted state - don't rebuild its CSV.
    """
    _create_annotations_files([image.id])

    image.refresh_from_db()
    assert not image.annotations_file


def test_create_annotations_files_skips_failures_and_continues(
    db_setup, image, benthic_attribute_1, classifier, django_capture_on_commit_callbacks
):
    missing_image_id = image.id
    collect_record_id = image.collect_record_id
    Image.objects.filter(pk=image.pk).delete()
    CollectRecord.objects.filter(pk=collect_record_id).delete()

    with open("api/tests/data/test_image.jpg", "rb") as f:
        content = f.read()

    raising_image = Image.objects.create(
        collect_record_id=collect_record_id,
        image=SimpleUploadedFile(name="raises.jpg", content=content, content_type="image/jpeg"),
        name="Raises",
    )
    ok_image = Image.objects.create(
        collect_record_id=collect_record_id,
        image=SimpleUploadedFile(name="ok.jpg", content=content, content_type="image/jpeg"),
        name="OK",
    )
    ok_point = Point.objects.create(image=ok_image, row=0, column=0)
    Annotation.objects.create(
        classifier=classifier,
        point=ok_point,
        benthic_attribute=benthic_attribute_1,
        growth_form=None,
        score=90,
        is_confirmed=True,
        is_machine_created=True,
    )

    original_create_annotations_file = Image.create_annotations_file

    def fake_create_annotations_file(self):
        if self.pk == raising_image.pk:
            raise RuntimeError("boom")
        return original_create_annotations_file(self)

    # Processing continues past the missing/failing images, but the batch still
    # raises afterward so SQS redelivers rather than silently dropping the failure.
    with (
        patch.object(Image, "create_annotations_file", fake_create_annotations_file),
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(RuntimeError, match=str(raising_image.id)),
    ):
        _create_annotations_files([missing_image_id, raising_image.id, ok_image.id])

    ok_image.refresh_from_db()
    assert ok_image.annotations_file.name == f"{ok_image.id}_annotations.csv"


@override_settings(SQS_MESSAGE_VISIBILITY=60, ANNOTATIONS_FILE_JOB_SECONDS_PER_IMAGE=90)
def test_create_annotations_files_job_visibility_timeout_scales_with_batch_size():
    with patch("api.utils.classification.submit_job") as mock_submit_job:
        create_annotations_files_job(["a", "b", "c"])

    assert mock_submit_job.call_args.kwargs["visibility_timeout"] == 270


@override_settings(SQS_MESSAGE_VISIBILITY=60, ANNOTATIONS_FILE_JOB_SECONDS_PER_IMAGE=10)
def test_create_annotations_files_job_visibility_timeout_floors_at_queue_default():
    with patch("api.utils.classification.submit_job") as mock_submit_job:
        create_annotations_files_job(["a"])

    assert mock_submit_job.call_args.kwargs["visibility_timeout"] == 60


@override_settings(SQS_MESSAGE_VISIBILITY=60, ANNOTATIONS_FILE_JOB_SECONDS_PER_IMAGE=90)
def test_create_annotations_files_job_splits_large_batches_below_the_visibility_ceiling():
    image_ids = [str(i) for i in range(1000)]
    with patch("api.utils.classification.submit_job") as mock_submit_job:
        create_annotations_files_job(image_ids)

    assert mock_submit_job.call_count > 1
    seen_ids = []
    for call in mock_submit_job.call_args_list:
        assert call.kwargs["visibility_timeout"] <= 1800
        seen_ids.extend(call.kwargs["image_ids"])
    assert seen_ids == image_ids


def test_image_write_blocked_on_locked_project(db_setup, api_client1, project1, image):
    # ImageViewSet uses PROJECT_DATA_PERMISSION | ImagePermission; the lock guard is
    # ANDed outside the OR so an owner can't PATCH/DELETE their image on a locked project.
    from api.models import Project

    project1.status = Project.LOCKED
    project1.save()
    url = reverse("image-detail", kwargs={"project_pk": str(project1.pk), "pk": str(image.pk)})

    assert api_client1.patch(url, {"points": []}, format="json").status_code == 403
    assert api_client1.delete(url).status_code == 403
    assert Image.objects.filter(pk=image.pk).exists()


def test_image_upload_blocked_when_collect_record_project_locked(
    db_setup, api_client1, project1, project2, profile1, valid_benthic_pq_transect_collect_record
):
    # The permission layer checks the URL project's lock; create() also re-checks the
    # collect record's own project, so a POST to an open URL project can't attach an
    # image to a collect record in a locked project.
    from api.models import Project, ProjectProfile

    ProjectProfile.objects.create(project=project2, profile=profile1, role=ProjectProfile.ADMIN)
    project1.status = Project.LOCKED  # collect record's project
    project1.save()

    with open("api/tests/data/test_image.jpg", "rb") as f:
        img = SimpleUploadedFile(name="x.jpg", content=f.read(), content_type="image/jpeg")
    url = reverse("image-list", kwargs={"project_pk": str(project2.pk)})
    response = api_client1.post(
        url,
        {"image": img, "collect_record_id": str(valid_benthic_pq_transect_collect_record.pk)},
        format="multipart",
    )
    assert response.status_code == 403
    assert not Image.objects.filter(
        collect_record_id=valid_benthic_pq_transect_collect_record.pk
    ).exists()
