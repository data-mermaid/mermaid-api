from django.urls import reverse

from api.models import Project, Site


def _url(project):
    return reverse("project-detail", args=[str(project.pk)])


def _lock(project):
    project.status = Project.LOCKED
    project.save()


def test_admin_cannot_unlock_locked_project(db_setup, api_client1, project1, project_profile1):
    project1.status = Project.LOCKED
    project1.save()
    response = api_client1.patch(_url(project1), {"status": Project.OPEN}, format="json")
    assert response.status_code == 403
    project1.refresh_from_db()
    assert project1.status == Project.LOCKED


def test_admin_cannot_edit_locked_project(db_setup, api_client1, project1, project_profile1):
    project1.status = Project.LOCKED
    project1.save()
    response = api_client1.patch(_url(project1), {"name": "renamed-while-locked"}, format="json")
    assert response.status_code == 403
    project1.refresh_from_db()
    assert project1.name != "renamed-while-locked"


def test_admin_can_edit_open_project(db_setup, api_client1, project1, project_profile1):
    response = api_client1.patch(_url(project1), {"name": "renamed-open"}, format="json")
    assert response.status_code == 200
    project1.refresh_from_db()
    assert project1.name == "renamed-open"


def test_admin_cannot_add_profile_to_locked_project(
    db_setup, api_client1, project1, project_profile1
):
    project1.status = Project.LOCKED
    project1.save()
    url = reverse("project-add-profile", args=[str(project1.pk)])
    response = api_client1.post(url, {"email": "newperson@example.com"}, format="json")
    assert response.status_code == 403


def test_admin_cannot_transfer_sample_units_on_locked_project(
    db_setup, api_client1, project1, project_profile1
):
    project1.status = Project.LOCKED
    project1.save()
    url = reverse("project-transfer-sample-units", args=[str(project1.pk)])
    response = api_client1.put(url, {}, format="json")
    assert response.status_code == 403


def test_admin_cannot_find_and_replace_sites_on_locked_project(
    db_setup, api_client1, project1, project_profile1
):
    project1.status = Project.LOCKED
    project1.save()
    url = reverse("project-find-and-replace-sites", args=[str(project1.pk)])
    response = api_client1.put(
        url, {"find": [str(project1.pk)], "replace": str(project1.pk)}, format="json"
    )
    assert response.status_code == 403


def test_find_and_replace_blocked_when_replacement_in_locked_project(
    db_setup,
    api_client1,
    project1,
    project2,
    project_profile1,
    site1,
    country1,
    reef_type1,
    reef_zone1,
    reef_exposure1,
):
    # URL project1 is open, but the replacement site lives in a LOCKED project.
    project2.status = Project.LOCKED
    project2.save()
    replacement = Site.objects.create(
        project=project2,
        name="locked-replacement",
        location=site1.location,
        country=country1,
        reef_type=reef_type1,
        reef_zone=reef_zone1,
        exposure=reef_exposure1,
    )
    url = reverse("project-find-and-replace-sites", args=[str(project1.pk)])
    response = api_client1.put(
        url, {"find": [str(site1.pk)], "replace": str(replacement.pk)}, format="json"
    )
    assert response.status_code == 403
    assert Site.objects.filter(pk=site1.pk).exists()  # find source not deleted


def test_admin_cannot_delete_sample_unit_on_locked_project(
    db_setup, api_client1, project1, project_profile1, belt_fish1, belt_fish_project
):
    from api.models import BeltFish

    _lock(project1)
    url = reverse(
        "beltfishtransectmethod-detail",
        kwargs={"project_pk": str(project1.pk), "pk": str(belt_fish1.pk)},
    )
    response = api_client1.delete(url)
    assert response.status_code == 403
    assert BeltFish.objects.filter(pk=belt_fish1.pk).exists()


def test_locked_delete_not_bypassed_by_body_project(
    db_setup,
    api_client1,
    project1,
    project2,
    project_profile1,
    profile1,
    belt_fish1,
    belt_fish_project,
):
    # A body `project` naming an open project the caller admins must not unlock the delete
    # on the LOCKED URL project (the body/URL mismatch is rejected).
    from api.models import BeltFish, ProjectProfile

    ProjectProfile.objects.create(project=project2, profile=profile1, role=ProjectProfile.ADMIN)
    _lock(project1)
    url = reverse(
        "beltfishtransectmethod-detail",
        kwargs={"project_pk": str(project1.pk), "pk": str(belt_fish1.pk)},
    )
    response = api_client1.delete(url, {"project": str(project2.pk)}, format="json")
    assert response.status_code == 403
    assert BeltFish.objects.filter(pk=belt_fish1.pk).exists()


def test_admin_cannot_edit_sample_unit_on_locked_project(
    db_setup, api_client1, project1, project_profile1, belt_fish1, belt_fish_project
):
    from api.models import BeltFish

    _lock(project1)
    url = reverse(
        "beltfishtransectmethod-edit",
        kwargs={"project_pk": str(project1.pk), "pk": str(belt_fish1.pk)},
    )
    response = api_client1.put(url, {}, format="json")
    assert response.status_code == 403
    assert BeltFish.objects.filter(pk=belt_fish1.pk).exists()


def test_admin_can_still_read_sample_unit_on_locked_project(
    db_setup, api_client1, project1, project_profile1, belt_fish1, belt_fish_project
):
    _lock(project1)
    url = reverse(
        "beltfishtransectmethod-detail",
        kwargs={"project_pk": str(project1.pk), "pk": str(belt_fish1.pk)},
    )
    assert api_client1.get(url).status_code == 200
