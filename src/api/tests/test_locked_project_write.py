import uuid
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from api.models import Project, ProjectProfile, Site
from api.permissions import ProjectNotLockedWritePermission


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
    # Adding a member grants read access to private data, so it is blocked on a locked
    # project (unlike member removal and role changes, which stay allowed).
    project1.status = Project.LOCKED
    project1.save()
    url = reverse("project-add-profile", args=[str(project1.pk)])
    response = api_client1.post(url, {"email": "newperson@example.invalid"}, format="json")
    assert response.status_code == 403
    assert not ProjectProfile.objects.filter(
        project=project1, profile__email="newperson@example.invalid"
    ).exists()


def test_admin_cannot_create_project_profile_rest_on_locked_project(
    db_setup, api_client1, project1, project_profile1, profile2
):
    # The project_profiles create endpoint is the sibling of the add_profile action; it
    # also grants read access, so it must be blocked on a locked project too.
    project1.status = Project.LOCKED
    project1.save()
    response = api_client1.post(
        f"/v1/projects/{project1.pk}/project_profiles/",
        {"project": str(project1.pk), "profile": str(profile2.pk), "role": ProjectProfile.READONLY},
        format="json",
    )
    assert response.status_code == 403
    assert not ProjectProfile.objects.filter(project=project1, profile=profile2).exists()


def test_admin_cannot_create_project_profile_via_push(
    db_setup, api_client1, project1, project_profile1, profile2
):
    project1.status = Project.LOCKED
    project1.save()
    payload = {
        "project_profiles": [
            {
                "id": str(uuid.uuid4()),
                "project": str(project1.pk),
                "profile": str(profile2.pk),
                "role": ProjectProfile.READONLY,
            }
        ]
    }
    response = api_client1.post("/v1/push/", payload, format="json")
    assert response.status_code == 200
    assert response.json()["project_profiles"][0]["status_code"] == 403
    assert not ProjectProfile.objects.filter(project=project1, profile=profile2).exists()


def test_admin_cannot_swap_member_profile_rest_on_locked_project(
    db_setup, api_client1, project1, project_profile1, profile2, profile3
):
    # Changing `profile` on an existing membership swaps in a new person (new read
    # access), so block it on a locked project; role changes stay allowed.
    pp = ProjectProfile.objects.create(
        project=project1, profile=profile2, role=ProjectProfile.COLLECTOR
    )
    project1.status = Project.LOCKED
    project1.save()
    response = api_client1.patch(
        f"/v1/projects/{project1.pk}/project_profiles/{pp.pk}/",
        {"profile": str(profile3.pk)},
        format="json",
    )
    assert response.status_code == 403
    pp.refresh_from_db()
    assert pp.profile_id == profile2.pk


def test_admin_cannot_swap_member_profile_via_push_on_locked_project(
    db_setup, api_client1, project1, project_profile1, profile2, profile3
):
    pp = ProjectProfile.objects.create(
        project=project1, profile=profile2, role=ProjectProfile.COLLECTOR
    )
    project1.status = Project.LOCKED
    project1.save()
    payload = {
        "project_profiles": [
            {
                "id": str(pp.pk),
                "project": str(project1.pk),
                "profile": str(profile3.pk),
                "role": ProjectProfile.COLLECTOR,
                "_last_revision_num": 1,
            }
        ]
    }
    response = api_client1.post("/v1/push/?force=true", payload, format="json")
    assert response.status_code == 200
    assert response.json()["project_profiles"][0]["status_code"] == 403
    pp.refresh_from_db()
    assert pp.profile_id == profile2.pk


def test_cannot_reassign_membership_to_another_project(
    db_setup, api_client1, project1, project2, project_profile1, profile2
):
    # Moving a membership to another project is refused (so the locked-project guard
    # can't be dodged by swapping project instead of profile). A body project that
    # disagrees with the URL is already a 403 via the URL-authoritative guard;
    # perform_update's reassignment check is the backstop behind it.
    pp = ProjectProfile.objects.create(
        project=project1, profile=profile2, role=ProjectProfile.COLLECTOR
    )
    response = api_client1.patch(
        f"/v1/projects/{project1.pk}/project_profiles/{pp.pk}/",
        {"project": str(project2.pk)},
        format="json",
    )
    assert response.status_code in (400, 403)
    pp.refresh_from_db()
    assert pp.project_id == project1.pk


def test_admin_cannot_unlock_locked_project_via_push(
    db_setup, api_client1, project1, project_profile1
):
    # Sync push saves project settings through ProjectSerializer, bypassing the view, so
    # the lock check lives in the serializer. A push that would unlock must be refused.
    project1.status = Project.LOCKED
    project1.save()
    payload = {
        "projects": [
            {
                "id": str(project1.pk),
                "name": project1.name,
                "status": Project.OPEN,
                "_last_revision_num": 1,
            }
        ]
    }
    response = api_client1.post("/v1/push/?force=true", payload, format="json")
    assert response.status_code == 200
    result = response.json()["projects"][0]
    assert result["status_code"] == 403
    # data carries the project id/name from the permission check, not null, so Collect's
    # data.project_name read on every push result doesn't throw and skip the sync message.
    assert result["data"] is not None and result["data"].get("project_name") == project1.name
    project1.refresh_from_db()
    assert project1.status == Project.LOCKED


def test_admin_can_remove_member_on_locked_project(
    db_setup, api_client1, project1, project_profile1, profile2
):
    pp = ProjectProfile.objects.create(
        project=project1, profile=profile2, role=ProjectProfile.COLLECTOR
    )
    project1.status = Project.LOCKED
    project1.save()
    response = api_client1.delete(
        f"/v1/projects/{project1.pk}/project_profiles/{pp.pk}/", format="json"
    )
    assert response.status_code == 204
    assert not ProjectProfile.objects.filter(pk=pp.pk).exists()


def test_admin_can_change_role_on_locked_project(
    db_setup, api_client1, project1, project_profile1, profile2
):
    pp = ProjectProfile.objects.create(
        project=project1, profile=profile2, role=ProjectProfile.COLLECTOR
    )
    project1.status = Project.LOCKED
    project1.save()
    response = api_client1.patch(
        f"/v1/projects/{project1.pk}/project_profiles/{pp.pk}/",
        {"role": ProjectProfile.READONLY},
        format="json",
    )
    assert response.status_code == 200
    pp.refresh_from_db()
    assert pp.role == ProjectProfile.READONLY


def test_admin_can_delete_locked_project(db_setup, api_client1, project1, project_profile1):
    project1.status = Project.LOCKED
    project1.save()
    response = api_client1.delete(_url(project1))
    assert response.status_code in (202, 204)
    assert not Project.objects.filter(pk=project1.pk).exists()


def test_admin_cannot_transfer_sample_units_on_locked_project(
    db_setup, api_client1, project1, project_profile1
):
    project1.status = Project.LOCKED
    project1.save()
    url = reverse("project-transfer-sample-units", args=[str(project1.pk)])
    response = api_client1.put(url, {}, format="json")
    assert response.status_code == 403


def test_admin_cannot_find_and_replace_sites_on_locked_project(
    db_setup,
    api_client1,
    project1,
    project_profile1,
    site1,
    country1,
    reef_type1,
    reef_zone1,
    reef_exposure1,
):
    find_site = Site.objects.create(
        project=project1,
        name="find-site",
        location=site1.location,
        country=country1,
        reef_type=reef_type1,
        reef_zone=reef_zone1,
        exposure=reef_exposure1,
    )
    project1.status = Project.LOCKED
    project1.save()
    url = reverse("project-find-and-replace-sites", args=[str(project1.pk)])
    response = api_client1.put(
        url, {"find": [str(find_site.pk)], "replace": str(site1.pk)}, format="json"
    )
    assert response.status_code == 403
    assert Site.objects.filter(pk=find_site.pk).exists()  # merge blocked, source kept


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
    # A replacement outside the URL project is rejected as nonexistent, locked or not.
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
    assert response.status_code == 400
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


def test_create_project_locked_rolls_back_when_member_save_blocked(db_setup, api_client1, profile2):
    # A project created already-LOCKED blocks the member save (adding a member grants read
    # access). The whole create must roll back, leaving no orphan project with only the owner.
    payload = {
        "project": {"name": "locked-on-create", "status": Project.LOCKED},
        "profiles": [{"profile": str(profile2.pk), "role": ProjectProfile.COLLECTOR}],
    }
    response = api_client1.post(reverse("project-create-project"), payload, format="json")
    assert response.status_code == 403
    assert not Project.objects.filter(name="locked-on-create").exists()


def test_unauthenticated_write_does_not_reveal_project_existence(
    db_setup, api_client_public, project1, project_profile1
):
    # The lock permission must not run get_project before the auth check, or an unknown
    # project would 404 while an existing one 401s, revealing which UUIDs exist.
    existing = api_client_public.post(
        reverse("psite-list", kwargs={"project_pk": str(project1.pk)}), {}, format="json"
    )
    missing = api_client_public.post(
        reverse("psite-list", kwargs={"project_pk": str(uuid.uuid4())}), {}, format="json"
    )
    assert existing.status_code == missing.status_code
    assert existing.status_code != 404


def test_patch_response_keeps_queryset_annotations(
    db_setup, api_client1, project1, project_profile1, belt_fish1, belt_fish_project
):
    before = api_client1.get(_url(project1)).json()
    assert before["num_sample_units"] > 0
    assert before["bbox"] is not None

    response = api_client1.patch(_url(project1), {"name": "renamed-open"}, format="json")
    assert response.status_code == 200
    after = response.json()
    assert after["name"] == "renamed-open"
    assert after["num_sample_units"] == before["num_sample_units"]
    assert after["bbox"] == before["bbox"]


@pytest.mark.parametrize("method, action", [("delete", "detail"), ("put", "edit")])
def test_sample_unit_write_rechecks_lock_after_permission(
    db_setup, api_client1, project1, project_profile1, belt_fish1, belt_fish_project, method, action
):
    # The project is locked after the permission check passed.
    _lock(project1)
    url = reverse(
        f"beltfishtransectmethod-{action}",
        kwargs={"project_pk": str(project1.pk), "pk": str(belt_fish1.pk)},
    )
    with patch.object(ProjectNotLockedWritePermission, "has_permission", return_value=True):
        response = getattr(api_client1, method)(url, {}, format="json")
    assert response.status_code == 403
    assert type(belt_fish1).objects.filter(pk=belt_fish1.pk).exists()


def test_member_swap_rechecks_lock_on_stale_project(
    db_setup, api_client1, project1, project_profile1, profile2, profile3
):
    from rest_framework.exceptions import PermissionDenied

    from api.resources.project_profile import ProjectProfileSerializer

    pp = ProjectProfile.objects.create(
        project=project1, profile=profile2, role=ProjectProfile.COLLECTOR
    )
    assert pp.project.is_open  # cached before the lock commits
    Project.objects.filter(pk=project1.pk).update(status=Project.LOCKED)

    with pytest.raises(PermissionDenied):
        ProjectProfileSerializer().update(pp, {"profile": profile3})
    pp.refresh_from_db()
    assert pp.profile_id == profile2.pk


def test_related_save_does_not_reopen_project(db_setup, project1, project_profile1):
    # Saving a related record bumps project.updated_on, here through a stale open project.
    assert project_profile1.project.is_open
    Project.objects.filter(pk=project1.pk).update(status=Project.LOCKED)
    old_updated_on = Project.objects.get(pk=project1.pk).updated_on

    project_profile1.save()

    project1.refresh_from_db()
    assert project1.status == Project.LOCKED
    assert project1.updated_on > old_updated_on


@pytest.mark.parametrize(
    "method, action",
    [
        ("put", "find-and-replace-sites"),
        ("put", "transfer-sample-units"),
        ("post", "add-profile"),
    ],
)
def test_custom_actions_lock_project_row(
    db_setup, api_client1, project1, project_profile1, method, action
):
    url = reverse(f"project-{action}", args=[str(project1.pk)])
    data = {"find": [], "replace": str(uuid.uuid4()), "email": "new@example.invalid"}
    with CaptureQueriesContext(connection) as queries:
        getattr(api_client1, method)(url, data, format="json")
    assert any('FROM "project"' in q["sql"] and "FOR NO KEY UPDATE" in q["sql"] for q in queries)


@pytest.mark.parametrize("valid_site", [True, False])
def test_create_project_sends_member_emails_only_on_commit(
    db_setup, api_client1, profile2, django_capture_on_commit_callbacks, valid_site
):
    payload = {
        "project": {"name": "email-on-commit"},
        "profiles": [{"profile": str(profile2.pk), "role": ProjectProfile.COLLECTOR}],
        "sites": [] if valid_site else [{"id": str(uuid.uuid4())}],
    }
    with (
        patch("api.utils.email._to_in_dev_emails", side_effect=lambda to: to),
        patch("api.utils.email.submit_job") as submit_job,
    ):
        with django_capture_on_commit_callbacks(execute=True):
            response = api_client1.post(reverse("project-create-project"), payload, format="json")
            submit_job.assert_not_called()
    assert response.status_code == (200 if valid_site else 400)
    assert submit_job.called is valid_site
