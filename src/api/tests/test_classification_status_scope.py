import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework.test import APIClient

from api.models import (
    ClassificationStatus,
    CollectRecord,
    Image,
    ObsBenthicPhotoQuadrat,
    ProjectProfile,
)


def _image_file():
    with open("api/tests/data/test_image.jpg", "rb") as f:
        content = f.read()
    return SimpleUploadedFile(name="test_image.jpg", content=content, content_type="image/jpeg")


def test_classification_statuses_scoped_to_url_project(image, project2, profile3, token3):
    status = ClassificationStatus.objects.create(image=image, message="project1-sentinel")

    ProjectProfile.objects.create(project=project2, profile=profile3, role=ProjectProfile.ADMIN)
    attacker = APIClient()
    attacker.credentials(HTTP_AUTHORIZATION=f"Bearer {token3}")

    url = reverse("status-list", args=[str(project2.pk)])
    resp = attacker.get(url)
    assert resp.status_code == 200, resp.content
    ids = [row["id"] for row in resp.json()["results"]]
    assert str(status.pk) not in ids
    assert ids == []

    resp_all = attacker.get(url + "?showall")
    assert resp_all.status_code == 200, resp_all.content
    assert [row["id"] for row in resp_all.json()["results"]] == []


def test_classification_status_visible_to_own_project(image, api_client1, project1):
    status = ClassificationStatus.objects.create(image=image, message="own")
    url = reverse("status-list", args=[str(project1.pk)])
    resp = api_client1.get(url)
    assert resp.status_code == 200, resp.content
    ids = [row["id"] for row in resp.json()["results"]]
    assert str(status.pk) in ids


def test_body_project_override_is_denied(image, project1, project2, profile3, token3):
    # A body `project` that differs from the URL project is a BOLA attempt (card 2249).
    # get_project_pk now rejects it, so the project1 status cannot be read via a project2 body.
    status = ClassificationStatus.objects.create(image=image, message="project1-sentinel")

    ProjectProfile.objects.create(project=project2, profile=profile3, role=ProjectProfile.ADMIN)
    attacker = APIClient()
    attacker.credentials(HTTP_AUTHORIZATION=f"Bearer {token3}")

    url = reverse("status-list", args=[str(project1.pk)])
    resp = attacker.generic(
        "GET", url, json.dumps({"project": str(project2.pk)}), content_type="application/json"
    )
    assert resp.status_code == 403, resp.content
    assert status.message not in resp.content.decode()


def test_status_detail_cross_project_is_denied(image, project1, project2, profile3, token3):
    status = ClassificationStatus.objects.create(image=image, message="project1-sentinel")

    ProjectProfile.objects.create(project=project2, profile=profile3, role=ProjectProfile.ADMIN)
    attacker = APIClient()
    attacker.credentials(HTTP_AUTHORIZATION=f"Bearer {token3}")

    url = reverse("status-detail", args=[str(project1.pk), str(status.pk)])
    resp = attacker.get(url)
    assert resp.status_code in (403, 404), resp.content
    assert status.message not in resp.content.decode()


def test_list_returns_latest_status_per_image_and_showall_returns_all(image, api_client1, project1):
    first = ClassificationStatus.objects.create(image=image, message="first")
    second = ClassificationStatus.objects.create(image=image, message="second")
    url = reverse("status-list", args=[str(project1.pk)])

    resp = api_client1.get(url)
    assert resp.status_code == 200, resp.content
    ids = [row["id"] for row in resp.json()["results"]]
    assert len(ids) == 1  # only the latest status for the image
    assert ids[0] in (str(first.pk), str(second.pk))

    resp_all = api_client1.get(url + "?showall")
    assert resp_all.status_code == 200, resp_all.content
    all_ids = {row["id"] for row in resp_all.json()["results"]}
    assert all_ids == {str(first.pk), str(second.pk)}


def test_status_scoped_via_photo_quadrat_observation(
    api_client1, project1, project2, profile2, benthic_photo_quadrat_transect1, benthic_attribute_1a
):
    # The image's collect record is in project2, but the image is linked to project1 via a
    # submitted photo-quadrat observation. It must be visible via the image__obs_benthic_
    # photo_quadrats branch of project1's scope.
    cr = CollectRecord.objects.create(project=project2, profile=profile2, data={})
    img = Image.objects.create(collect_record_id=cr.pk, image=_image_file(), name="submitted")
    ObsBenthicPhotoQuadrat.objects.create(
        benthic_photo_quadrat_transect=benthic_photo_quadrat_transect1,
        quadrat_number=1,
        attribute=benthic_attribute_1a,
        num_points=49,
        image=img,
    )
    status = ClassificationStatus.objects.create(image=img, message="via-obs")

    url = reverse("status-list", args=[str(project1.pk)])
    resp = api_client1.get(url)
    assert resp.status_code == 200, resp.content
    ids = [row["id"] for row in resp.json()["results"]]
    assert str(status.pk) in ids
