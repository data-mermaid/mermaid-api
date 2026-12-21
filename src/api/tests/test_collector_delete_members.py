import pytest
from django.urls import reverse

from api.models import Project, ProjectProfile


def _detail_url(project, project_profile):
    return reverse("project_profile-detail", args=[str(project.pk), str(project_profile.pk)])


def test_collector_cannot_delete_another_member(
    db_setup, api_client2, project1, project_profile1, project_profile2, profile3
):
    # api_client2 is a COLLECTOR of project1.
    target = ProjectProfile.objects.create(
        project=project1, profile=profile3, role=ProjectProfile.READONLY
    )
    response = api_client2.delete(_detail_url(project1, target), format="json")
    assert response.status_code == 403
    assert ProjectProfile.objects.filter(pk=target.pk).exists()


def test_collector_can_remove_self(
    db_setup, api_client2, project1, project_profile1, project_profile2
):
    response = api_client2.delete(_detail_url(project1, project_profile2), format="json")
    assert response.status_code == 204
    assert not ProjectProfile.objects.filter(pk=project_profile2.pk).exists()


def test_admin_can_delete_another_member(
    db_setup, api_client1, project1, project_profile1, profile3
):
    target = ProjectProfile.objects.create(
        project=project1, profile=profile3, role=ProjectProfile.READONLY
    )
    response = api_client1.delete(_detail_url(project1, target), format="json")
    assert response.status_code == 204
    assert not ProjectProfile.objects.filter(pk=target.pk).exists()


def _push(project, project_profile):
    return {
        "project_profiles": [
            {"id": str(project_profile.pk), "project": str(project.pk), "_deleted": True}
        ]
    }


def test_collector_cannot_delete_another_member_via_push(
    db_setup, api_client2, project1, project_profile1, project_profile2, profile3
):
    # The webapp removes members through /v1/push/, not REST DELETE, so the rule must
    # hold there too (api_client2 is a COLLECTOR of project1).
    target = ProjectProfile.objects.create(
        project=project1, profile=profile3, role=ProjectProfile.READONLY
    )
    response = api_client2.post("/v1/push/", _push(project1, target), format="json")
    assert response.status_code == 200
    assert response.json()["project_profiles"][0]["status_code"] == 403
    assert ProjectProfile.objects.filter(pk=target.pk).exists()


def test_collector_can_remove_self_via_push(
    db_setup, api_client2, project1, project_profile1, project_profile2
):
    response = api_client2.post("/v1/push/", _push(project1, project_profile2), format="json")
    assert response.status_code == 200
    assert response.json()["project_profiles"][0]["status_code"] == 204
    assert not ProjectProfile.objects.filter(pk=project_profile2.pk).exists()


def test_collector_cannot_remove_self_from_locked_project(
    db_setup, api_client2, project1, project_profile1, project_profile2
):
    project1.status = Project.LOCKED
    project1.save()
    response = api_client2.delete(_detail_url(project1, project_profile2), format="json")
    assert response.status_code == 403
    assert ProjectProfile.objects.filter(pk=project_profile2.pk).exists()


def test_collector_cannot_remove_self_from_locked_project_via_push(
    db_setup, api_client2, project1, project_profile1, project_profile2
):
    project1.status = Project.LOCKED
    project1.save()
    response = api_client2.post("/v1/push/", _push(project1, project_profile2), format="json")
    assert response.status_code == 200
    assert response.json()["project_profiles"][0]["status_code"] == 403
    assert ProjectProfile.objects.filter(pk=project_profile2.pk).exists()


def test_admin_can_delete_another_member_via_push(
    db_setup, api_client1, project1, project_profile1, profile3
):
    target = ProjectProfile.objects.create(
        project=project1, profile=profile3, role=ProjectProfile.READONLY
    )
    response = api_client1.post("/v1/push/", _push(project1, target), format="json")
    assert response.status_code == 200
    assert response.json()["project_profiles"][0]["status_code"] == 204
    assert not ProjectProfile.objects.filter(pk=target.pk).exists()


# -- Read-only members: may leave an open project, nothing more (card 2339) --


@pytest.fixture
def readonly_pp3(project1, profile3):
    return ProjectProfile.objects.create(
        project=project1, profile=profile3, role=ProjectProfile.READONLY
    )


def test_readonly_can_remove_self(db_setup, api_client3, project1, project_profile1, readonly_pp3):
    response = api_client3.delete(_detail_url(project1, readonly_pp3), format="json")
    assert response.status_code == 204
    assert not ProjectProfile.objects.filter(pk=readonly_pp3.pk).exists()


def test_readonly_can_remove_self_via_push(
    db_setup, api_client3, project1, project_profile1, readonly_pp3
):
    response = api_client3.post("/v1/push/", _push(project1, readonly_pp3), format="json")
    assert response.status_code == 200
    assert response.json()["project_profiles"][0]["status_code"] == 204
    assert not ProjectProfile.objects.filter(pk=readonly_pp3.pk).exists()


def test_readonly_cannot_delete_another_member(
    db_setup, api_client3, project1, project_profile1, project_profile2, readonly_pp3
):
    response = api_client3.delete(_detail_url(project1, project_profile2), format="json")
    assert response.status_code == 403
    assert ProjectProfile.objects.filter(pk=project_profile2.pk).exists()


def test_readonly_cannot_delete_another_member_via_push(
    db_setup, api_client3, project1, project_profile1, project_profile2, readonly_pp3
):
    response = api_client3.post("/v1/push/", _push(project1, project_profile2), format="json")
    assert response.status_code == 200
    assert response.json()["project_profiles"][0]["status_code"] == 403
    assert ProjectProfile.objects.filter(pk=project_profile2.pk).exists()


def test_readonly_cannot_remove_self_from_locked_project(
    db_setup, api_client3, project1, project_profile1, readonly_pp3
):
    project1.status = Project.LOCKED
    project1.save()
    response = api_client3.delete(_detail_url(project1, readonly_pp3), format="json")
    assert response.status_code == 403
    assert ProjectProfile.objects.filter(pk=readonly_pp3.pk).exists()


def test_readonly_cannot_remove_self_from_locked_project_via_push(
    db_setup, api_client3, project1, project_profile1, readonly_pp3
):
    project1.status = Project.LOCKED
    project1.save()
    response = api_client3.post("/v1/push/", _push(project1, readonly_pp3), format="json")
    assert response.status_code == 200
    assert response.json()["project_profiles"][0]["status_code"] == 403
    assert ProjectProfile.objects.filter(pk=readonly_pp3.pk).exists()
