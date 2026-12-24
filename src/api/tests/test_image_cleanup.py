"""Images must be removed with the PQT sample unit, collect record or project that used
them - and must survive submit and edit, which also delete the row they are linked to."""

import os
import uuid
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from api.ingest import utils as ingest_utils
from api.models import (
    BENTHICPQT_PROTOCOL,
    BenthicPhotoQuadratTransect,
    CollectRecord,
    Image,
    ObsBenthicPhotoQuadrat,
    Project,
)
from api.utils.image_migration import get_project_image_ids
from api.utils.project import (
    IMAGE_DELETION_BATCH_SIZE,
    delete_collected_pqt_images,
    delete_project,
    queue_image_deletion,
)

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
INGEST_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ingest_data")


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)


def _create_image(collect_record_id):
    with open(os.path.join(DATA_DIR, "test_image.jpg"), "rb") as f:
        image_file = SimpleUploadedFile("test.jpg", f.read(), content_type="image/jpeg")
    return Image.objects.create(collect_record_id=collect_record_id, image=image_file)


@pytest.fixture
def deleted_files(django_capture_on_commit_callbacks):
    """Run a callable with its on_commit callbacks; return (result, storage paths deleted)."""

    def run(func):
        deleted = []
        with (
            override_settings(USE_S3_IMAGE_STORAGE=True),
            patch(
                "api.utils.project._delete_image_files",
                side_effect=lambda items, context: deleted.extend(path for _, path in items),
            ),
            django_capture_on_commit_callbacks(execute=True),
        ):
            result = func()
        return result, set(deleted)

    return run


@pytest.fixture
def pqt_images(
    benthic_photo_quadrat_transect_project,
    benthic_photo_quadrat_transect1,
    obs_benthic_photo_quadrat1_1,
    valid_benthic_pq_transect_collect_record,
):
    """A submitted sample unit with an image its observations use and one they don't."""
    # Take over a real collect record's id, as submit does.
    collect_record_id = valid_benthic_pq_transect_collect_record.pk
    valid_benthic_pq_transect_collect_record.delete()
    transect = benthic_photo_quadrat_transect1
    transect.collect_record_id = collect_record_id
    transect.image_classification = True
    transect.save()

    used, unused = _create_image(collect_record_id), _create_image(collect_record_id)
    obs_benthic_photo_quadrat1_1.image = used
    obs_benthic_photo_quadrat1_1.save()
    return [used, unused]


def _files(images):
    return {name for i in images for name in (i.image.name, i.thumbnail.name)}


def _remaining(images):
    return Image.objects.filter(pk__in=[i.pk for i in images]).count()


def _detail_url(name, project, pk):
    return reverse(f"{name}-detail", kwargs={"project_pk": str(project.pk), "pk": str(pk)})


def test_delete_sample_unit_deletes_images(
    api_client1, project1, benthic_photo_quadrat_transect1, pqt_images, deleted_files
):
    other = _create_image("11111111-1111-4111-8111-111111111111")
    url = _detail_url(
        "benthicphotoquadrattransectmethod", project1, benthic_photo_quadrat_transect1.pk
    )
    response, deleted = deleted_files(lambda: api_client1.delete(url))

    assert response.status_code == 204
    assert _remaining(pqt_images) == 0
    assert deleted == _files(pqt_images)
    assert _remaining([other]) == 1


@pytest.mark.parametrize("via", ["rest", "push"])
def test_edit_then_delete_collect_record_deletes_images(
    via,
    api_client1,
    project1,
    profile1,
    benthic_photo_quadrat_transect1,
    pqt_images,
    deleted_files,
):
    url = reverse(
        "benthicphotoquadrattransectmethod-edit",
        kwargs={"project_pk": str(project1.pk), "pk": str(benthic_photo_quadrat_transect1.pk)},
    )
    response, deleted = deleted_files(lambda: api_client1.put(url, {}, format="json"))
    assert response.status_code == 200
    assert _remaining(pqt_images) == 2
    assert deleted == set()

    record_id = response.json()["id"]
    if via == "rest":
        response, deleted = deleted_files(
            lambda: api_client1.delete(_detail_url("collectrecords", project1, record_id))
        )
        assert response.status_code == 204
    else:
        record = {
            "id": record_id,
            "project": str(project1.pk),
            "profile": str(profile1.pk),
            "_deleted": True,
        }
        response, deleted = deleted_files(
            lambda: api_client1.post("/v1/push/", {"collect_records": [record]}, format="json")
        )
        assert response.json()["collect_records"][0]["status_code"] == 204

    assert not CollectRecord.objects.filter(pk=record_id).exists()
    assert _remaining(pqt_images) == 0
    assert deleted == _files(pqt_images)


def test_delete_collect_record_keeps_images_of_submitted_sample_unit(
    api_client1, project1, profile1, pqt_images, deleted_files
):
    # Collect record ids are client-supplied, so one can match a submitted sample unit.
    record = CollectRecord.objects.create(
        id=pqt_images[0].collect_record_id, project=project1, profile=profile1, data={}
    )
    response, deleted = deleted_files(
        lambda: api_client1.delete(_detail_url("collectrecords", project1, record.pk))
    )
    assert response.status_code == 204
    assert _remaining(pqt_images) == 2
    assert deleted == set()


def test_delete_project_deletes_images(project1, profile1, pqt_images, deleted_files):
    record = CollectRecord.objects.create(project=project1, profile=profile1, data={})
    images = [*pqt_images, _create_image(record.pk)]

    _, deleted = deleted_files(lambda: delete_project(project1.pk))

    assert not Project.objects.filter(pk=project1.pk).exists()
    assert _remaining(images) == 0
    assert deleted == _files(images)


def test_submit_keeps_images(
    api_client1,
    project1,
    valid_benthic_pq_transect_collect_record,
    deleted_files,
):
    record = valid_benthic_pq_transect_collect_record
    image = _create_image(record.pk)
    url = reverse("collectrecords-submit", kwargs={"project_pk": str(project1.pk)})
    with patch("api.submission.utils._run_validations") as run_validations:
        run_validations.return_value.status = "ok"
        run_validations.return_value.to_dict.return_value = {"status": "ok"}
        response, deleted = deleted_files(
            lambda: api_client1.post(url, {"ids": [str(record.pk)], "version": "2"}, format="json")
        )

    assert response.json()[str(record.pk)]["status"] == "ok"
    assert not CollectRecord.objects.filter(pk=record.pk).exists()
    assert BenthicPhotoQuadratTransect.objects.filter(collect_record_id=record.pk).exists()
    assert _remaining([image]) == 1
    assert deleted == set()


@pytest.mark.parametrize("dry_run", [True, False])
def test_ingest_clear_existing_deletes_images(
    dry_run,
    project1,
    profile1,
    base_project,
    all_test_benthic_attributes,
    relative_depth1,
    relative_depth2,
    reef_slope1,
    visibility1,
    current3,
    tide1,
    tide2,
    growth_form1,
    valid_benthic_pq_transect_collect_record,
    deleted_files,
):
    image = _create_image(valid_benthic_pq_transect_collect_record.pk)

    def ingest():
        with open(os.path.join(INGEST_DIR, "benthicpqt.csv")) as f:
            return ingest_utils.ingest(
                BENTHICPQT_PROTOCOL,
                f,
                project1.pk,
                profile1.pk,
                dry_run=dry_run,
                clear_existing=True,
            )

    (records, output), deleted = deleted_files(ingest)

    assert records, output
    assert _remaining([image]) == (1 if dry_run else 0)
    assert deleted == (set() if dry_run else _files([image]))


def test_local_storage_never_deletes_from_bucket(
    api_client1,
    project1,
    valid_benthic_pq_transect_collect_record,
    django_capture_on_commit_callbacks,
):
    record = valid_benthic_pq_transect_collect_record
    image = _create_image(record.pk)
    storage, name = image.image.storage, image.image.name
    assert storage.exists(name)
    with (
        override_settings(USE_S3_IMAGE_STORAGE=False),
        patch("api.utils.project.s3_utils.delete_files") as delete_files,
        django_capture_on_commit_callbacks(execute=True),
    ):
        api_client1.delete(_detail_url("collectrecords", project1, record.pk))

    delete_files.assert_not_called()
    assert _remaining([image]) == 0
    assert not storage.exists(name)


@override_settings(SQS_MESSAGE_VISIBILITY=60)
def test_queue_image_deletion_splits_large_batches(django_capture_on_commit_callbacks):
    image_ids = [uuid.uuid4() for _ in range(IMAGE_DELETION_BATCH_SIZE + 1)]
    with (
        patch("api.utils.project.submit_job") as submit_job,
        django_capture_on_commit_callbacks(execute=True),
    ):
        queue_image_deletion(image_ids)

    batches = [call.kwargs["candidate_ids"] for call in submit_job.call_args_list]
    assert batches == [image_ids[:-1], image_ids[-1:]]
    assert [call.kwargs["visibility_timeout"] for call in submit_job.call_args_list] == [
        IMAGE_DELETION_BATCH_SIZE,
        60,
    ]


def test_get_project_image_ids(project1, project2, profile1, pqt_images):
    record1, record2 = (
        CollectRecord.objects.create(project=project, profile=profile1, data={})
        for project in (project1, project2)
    )
    ids1 = {*(image.pk for image in pqt_images), _create_image(record1.pk).pk}
    ids2 = {_create_image(record2.pk).pk}

    assert get_project_image_ids([project1.pk]) == ids1
    assert get_project_image_ids([project2.pk]) == ids2
    assert get_project_image_ids({project1.pk, project2.pk}) == ids1 | ids2
    assert get_project_image_ids([]) == set()


def test_get_project_image_ids_reused_collect_record_id(project1, project2, profile1, pqt_images):
    # Submit frees the collect record id, so another project can create a record with it.
    used, unused = pqt_images
    record = CollectRecord.objects.create(
        id=used.collect_record_id, project=project2, profile=profile1, data={}
    )
    other = _create_image(record.pk)

    assert get_project_image_ids([project1.pk]) == {used.pk}
    assert other.pk in get_project_image_ids([project2.pk])


@pytest.mark.parametrize(
    "failure",
    [
        {"side_effect": Exception("S3 down")},
        {"side_effect": lambda bucket, keys, **kw: [{"Key": keys[0], "Message": "denied"}]},
    ],
)
def test_failed_file_deletion_keeps_rows_for_retry(failure):
    image = _create_image("11111111-1111-4111-8111-111111111111")
    with (
        override_settings(USE_S3_IMAGE_STORAGE=True),
        patch("api.utils.project.s3_utils.delete_files", **failure) as delete_files,
    ):
        with pytest.raises(RuntimeError):
            delete_collected_pqt_images([image.pk])
        assert Image.objects.get(pk=image.pk).image.name == image.image.name

        delete_files.side_effect = None
        delete_files.return_value = []
        delete_collected_pqt_images(candidate_ids=[image.pk])

    assert _remaining([image]) == 0
    assert {key.rsplit("/", 1)[-1] for key in delete_files.call_args.args[1]} == _files([image])


def test_delete_orphaned_images_command(pqt_images):
    orphan = _create_image("11111111-1111-4111-8111-111111111111")

    call_command("delete_orphaned_images", "--dry-run")
    assert _remaining([orphan]) == 1

    call_command("delete_orphaned_images")
    assert _remaining([orphan]) == 0
    # Includes the image no observation uses.
    assert _remaining(pqt_images) == 2
    assert ObsBenthicPhotoQuadrat.objects.filter(image=pqt_images[0]).exists()
