import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from api.models import BeltFish, Project, ProjectProfile


def _get_with_body(client, url, body):
    return client.generic("GET", url, data=json.dumps(body), content_type="application/json")


def _dummy_csv():
    return SimpleUploadedFile("records.csv", b"not,a,valid,csv\n", content_type="text/csv")


def test_admin_of_other_project_cannot_delete_via_body_project(
    db_setup, api_client3, profile3, belt_fish1, belt_fish_project, project1
):
    attacker_project = Project.objects.create(name="attacker-2249")
    ProjectProfile.objects.create(
        project=attacker_project, profile=profile3, role=ProjectProfile.ADMIN
    )
    url = reverse(
        "beltfishtransectmethod-detail",
        kwargs={"project_pk": str(project1.pk), "pk": str(belt_fish1.pk)},
    )
    response = api_client3.delete(url, {"project": str(attacker_project.pk)}, format="json")
    assert response.status_code == 403
    assert BeltFish.objects.filter(pk=belt_fish1.pk).exists()


def test_anonymous_cannot_read_private_se_via_body_project(
    db_setup, api_client_public, project1, project3
):
    url = reverse("benthicpitmethod-sampleevent-list", args=[str(project3.pk)])
    response = api_client_public.generic(
        "GET", url, data=json.dumps({"project": str(project1.pk)}), content_type="application/json"
    )
    assert response.status_code == 403


# 2253: project_profiles member/email enumeration


def test_cannot_enumerate_other_project_members_via_body_override(
    db_setup, api_client1, project1, project_profile1, project2, project_profile2
):
    # api_client1 is a member of project1, not of project2.
    url = reverse("project_profile-list", args=[str(project2.pk)])
    response = _get_with_body(api_client1, url, {"project": str(project1.pk)})
    assert response.status_code == 403


def test_member_can_list_own_project_members(db_setup, api_client1, project1, project_profile1):
    url = reverse("project_profile-list", args=[str(project1.pk)])
    response = api_client1.get(url, format="json")
    assert response.status_code == 200


# 2254: images / classification statuses read


def test_cannot_read_other_project_images_via_body_override(
    db_setup, api_client1, project1, project_profile1, project2
):
    # api_client1 is a member of project1, not of project2.
    url = reverse("image-list", args=[str(project2.pk)])
    response = _get_with_body(api_client1, url, {"project": str(project1.pk)})
    assert response.status_code == 403


def test_member_can_list_own_project_images(db_setup, api_client1, project1, project_profile1):
    url = reverse("image-list", args=[str(project1.pk)])
    response = api_client1.get(url, format="json")
    assert response.status_code == 200


# 2234: ADMIN takeover via add_profile


def test_cannot_add_profile_to_other_project_via_body_override(
    db_setup, api_client1, project1, project_profile1, project2, profile1
):
    # api_client1 is ADMIN of project1, not a member of project2.
    url = reverse("project-add-profile", args=[str(project2.pk)])
    response = api_client1.post(
        url,
        {"email": profile1.email, "role": ProjectProfile.ADMIN, "project": str(project1.pk)},
        format="json",
    )
    assert response.status_code not in (200, 201)
    assert not ProjectProfile.objects.filter(project=project2, profile=profile1).exists()


def test_admin_can_add_profile_to_own_project(
    db_setup, api_client1, project1, project_profile1, profile2
):
    url = reverse("project-add-profile", args=[str(project1.pk)])
    response = api_client1.post(
        url,
        {"email": profile2.email, "role": ProjectProfile.READONLY},
        format="json",
    )
    assert response.status_code == 200
    assert ProjectProfile.objects.filter(project=project1, profile=profile2).exists()


# 2248: CSV ingest cross-project write via form project


def test_ingest_rejected_when_form_project_differs_from_url(
    db_setup, api_client1, project1, project_profile1, project2
):
    # api_client1 is ADMIN of project1, not a member of project2.
    url = reverse("collectrecords-ingest", args=[str(project2.pk)])
    response = api_client1.post(
        url,
        {"file": _dummy_csv(), "protocol": "fishbelt", "project": str(project1.pk)},
        format="multipart",
    )
    assert response.status_code == 403


def test_ingest_permission_passes_for_own_project(
    db_setup, api_client1, project1, project_profile1
):
    url = reverse("collectrecords-ingest", args=[str(project1.pk)])
    response = api_client1.post(
        url,
        {"file": _dummy_csv(), "protocol": "fishbelt", "project": str(project1.pk)},
        format="multipart",
    )
    # Permission passes for the admin's own project; the dummy CSV then fails
    # downstream, but never with a 403.
    assert response.status_code != 403


def test_ingest_rejected_on_locked_project(db_setup, api_client1, project1, project_profile1):
    # CSV ingest must not write to a locked project, even for an admin.
    project1.status = Project.LOCKED
    project1.save()
    url = reverse("collectrecords-ingest", args=[str(project1.pk)])
    response = api_client1.post(
        url,
        {"file": _dummy_csv(), "protocol": "fishbelt", "project": str(project1.pk)},
        format="multipart",
    )
    assert response.status_code == 403


# 2236: project modify/delete via ?showall


def test_showall_does_not_widen_write_scope(
    db_setup, api_client1, project1, project_profile1, project2
):
    # api_client1 is admin of project1, not a member of project2.
    url = reverse("project-detail", args=[str(project2.pk)]) + "?showall"
    response = api_client1.patch(url, {"name": "pwned-2236"}, format="json")
    assert response.status_code not in (200, 201)
    project2.refresh_from_db()
    assert project2.name != "pwned-2236"


def test_showall_write_with_body_override_denied(
    db_setup, api_client1, project1, project_profile1, project2
):
    url = reverse("project-detail", args=[str(project2.pk)]) + "?showall"
    response = api_client1.generic(
        "PATCH",
        url,
        data=json.dumps({"project": str(project1.pk), "name": "pwned-2236b"}),
        content_type="application/json",
    )
    assert response.status_code not in (200, 201)
    project2.refresh_from_db()
    assert project2.name != "pwned-2236b"


def test_showall_read_still_lists_all_projects(
    db_setup, api_client1, project1, project_profile1, project2
):
    url = reverse("project-list") + "?showall"
    response = api_client1.get(url, format="json")
    assert response.status_code == 200
    body = response.json()
    rows = body["results"] if isinstance(body, dict) and "results" in body else body
    ids = {row["id"] for row in rows}
    assert str(project2.pk) in ids
