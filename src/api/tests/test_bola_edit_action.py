import pytest
from django.urls import reverse
from rest_framework.exceptions import NotFound

from api.models import FISHBELT_PROTOCOL, BeltFish, Project, ProjectProfile


@pytest.fixture
def attacker_admin_project(db, profile3):
    project = Project.objects.create(name="attacker-2246")
    ProjectProfile.objects.create(project=project, profile=profile3, role=ProjectProfile.ADMIN)
    return project


def test_edit_cannot_delete_other_projects_method(
    db_setup, api_client3, attacker_admin_project, belt_fish1, belt_fish_project
):
    url = reverse(
        "beltfishtransectmethod-edit",
        kwargs={"project_pk": str(attacker_admin_project.pk), "pk": str(belt_fish1.pk)},
    )
    response = api_client3.put(url, {}, format="json")
    assert response.status_code == 404
    assert BeltFish.objects.filter(pk=belt_fish1.pk).exists()


def test_edit_works_for_owning_project_admin(
    db_setup, api_client1, project1, project_profile1, belt_fish1, belt_fish_project
):
    assert belt_fish1.transect.sample_event.site.project_id == project1.pk
    url = reverse(
        "beltfishtransectmethod-edit",
        kwargs={"project_pk": str(project1.pk), "pk": str(belt_fish1.pk)},
    )
    response = api_client1.put(url, {}, format="json")
    assert response.status_code == 200
    assert not BeltFish.objects.filter(pk=belt_fish1.pk).exists()


def test_edit_assigns_collect_record_to_requested_owner(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    project_profile2,
    profile2,
    belt_fish1,
    belt_fish_project,
):
    from api.models import CollectRecord

    url = reverse(
        "beltfishtransectmethod-edit",
        kwargs={"project_pk": str(project1.pk), "pk": str(belt_fish1.pk)},
    )
    response = api_client1.put(url, {"owner": str(profile2.pk)}, format="json")
    assert response.status_code == 200
    assert CollectRecord.objects.get(pk=response.json()["id"]).profile_id == profile2.pk


def test_edit_ignores_owner_who_is_not_a_project_member(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    profile1,
    profile3,
    belt_fish1,
    belt_fish_project,
):
    from api.models import CollectRecord

    url = reverse(
        "beltfishtransectmethod-edit",
        kwargs={"project_pk": str(project1.pk), "pk": str(belt_fish1.pk)},
    )
    response = api_client1.put(url, {"owner": str(profile3.pk)}, format="json")
    assert response.status_code == 200
    assert CollectRecord.objects.get(pk=response.json()["id"]).profile_id == profile1.pk


def test_edit_ignores_readonly_owner(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    profile1,
    profile2,
    belt_fish1,
    belt_fish_project,
):
    # A read-only member cannot resubmit, so assigning the record to one falls back to
    # the caller rather than stranding it.
    from api.models import CollectRecord

    ProjectProfile.objects.update_or_create(
        project=project1, profile=profile2, defaults={"role": ProjectProfile.READONLY}
    )
    url = reverse(
        "beltfishtransectmethod-edit",
        kwargs={"project_pk": str(project1.pk), "pk": str(belt_fish1.pk)},
    )
    response = api_client1.put(url, {"owner": str(profile2.pk)}, format="json")
    assert response.status_code == 200
    assert CollectRecord.objects.get(pk=response.json()["id"]).profile_id == profile1.pk


def test_edit_transect_method_concurrent_delete_404s(
    belt_fish_project, belt_fish1, profile1, profile1_request
):
    # Row deleted between the caller's get_object() and the FOR UPDATE re-select:
    # 404 (NotFound), not an uncaught DoesNotExist (500).
    from api.resources.sampleunitmethods.beltfishmethod import BeltFishMethodSerializer
    from api.utils import Testing
    from api.utils.sample_unit_methods import edit_transect_method

    with Testing():
        stale = belt_fish1
        BeltFish.objects.filter(pk=belt_fish1.pk).delete()
        with pytest.raises(NotFound):
            edit_transect_method(
                BeltFishMethodSerializer, profile1, profile1_request, stale, FISHBELT_PROTOCOL
            )
