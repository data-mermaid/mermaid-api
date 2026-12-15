import json

from api.mocks import MockRequest
from api.models import CollectRecord, Profile, ProjectProfile, Site
from api.resources.psite import PSiteViewSet


def test_apply_changes_update_rejects_wrong_project(db_setup, site1, project1, project2, profile1):
    from api.resources.sync.push import apply_changes

    request = MockRequest(profile=profile1)
    record = {
        "id": str(site1.pk),
        "project": str(project2.pk),
        "_last_revision_num": 1,
        "name": "moved",
    }
    status_code, _, _ = apply_changes(request, PSiteViewSet.serializer_class, record, force=True)
    assert status_code == 403
    site1.refresh_from_db()
    assert site1.project_id == project1.pk


def test_apply_changes_delete_rejects_wrong_project(db_setup, site1, project1, project2, profile1):
    from api.resources.sync.push import apply_changes

    request = MockRequest(profile=profile1)
    record = {"id": str(site1.pk), "project": str(project2.pk), "_deleted": True}
    status_code, _, _ = apply_changes(request, PSiteViewSet.serializer_class, record)
    assert status_code == 403
    assert Site.objects.filter(pk=site1.pk).exists()


def test_apply_changes_delete_allows_matching_project(db_setup, site1, project1, profile1):
    from api.resources.sync.push import apply_changes

    request = MockRequest(profile=profile1)
    record = {"id": str(site1.pk), "project": str(project1.pk), "_deleted": True}
    status_code, _, _ = apply_changes(request, PSiteViewSet.serializer_class, record)
    assert status_code == 204
    assert not Site.objects.filter(pk=site1.pk).exists()


def test_push_readonly_cannot_delete_other_members_collect_record(
    db_setup, api_client3, project1, profile1, profile3, collect_record1
):
    ProjectProfile.objects.create(project=project1, profile=profile3, role=ProjectProfile.READONLY)
    payload = {
        "collect_records": [
            {
                "id": str(collect_record1.pk),
                "project": str(project1.pk),
                "profile": str(profile1.pk),
                "_deleted": True,
            }
        ]
    }
    response = api_client3.post("/v1/push/", payload, format="json")
    assert response.status_code == 200
    result = response.json()["collect_records"][0]
    assert result["status_code"] == 403
    assert CollectRecord.objects.filter(pk=collect_record1.pk).exists()


def test_apply_changes_project_delete_rejects_body_project_mismatch(
    db_setup, project1, project2, profile1
):
    from api.models import Project
    from api.resources.project import ProjectViewSet
    from api.resources.sync.push import apply_changes

    request = MockRequest(profile=profile1)
    record = {"id": str(project2.pk), "project": str(project1.pk), "_deleted": True}
    status_code, _, _ = apply_changes(request, ProjectViewSet.serializer_class, record)
    assert status_code == 403
    assert Project.objects.filter(pk=project2.pk).exists()


def test_apply_changes_accepts_uppercase_project_uuid(db_setup, site1, project1, profile1):
    from api.resources.sync.push import apply_changes

    request = MockRequest(profile=profile1)
    record = {"id": str(site1.pk), "project": str(project1.pk).upper(), "_deleted": True}
    status_code, _, _ = apply_changes(request, PSiteViewSet.serializer_class, record)
    assert status_code == 204


def test_push_malformed_collect_record_id_fails_only_that_record(
    db_setup, api_client1, project1, profile1
):
    payload = {
        "collect_records": [
            {
                "id": "not-a-uuid",
                "project": str(project1.pk),
                "profile": str(profile1.pk),
                "_deleted": True,
            }
        ]
    }
    response = api_client1.post("/v1/push/", payload, format="json")
    assert response.status_code == 200
    assert response.json()["collect_records"][0]["status_code"] == 400


def test_push_non_string_collect_record_id_fails_only_that_record(
    db_setup, api_client1, project1, profile1
):
    # A non-string id (e.g. 42) must not escape is_uuid as an AttributeError and
    # abort the batch; it fails that one record like any other malformed id.
    payload = {
        "collect_records": [
            {
                "id": 42,
                "project": str(project1.pk),
                "profile": str(profile1.pk),
                "_deleted": True,
            }
        ]
    }
    response = api_client1.post("/v1/push/", payload, format="json")
    assert response.status_code == 200
    assert response.json()["collect_records"][0]["status_code"] == 400


def test_apply_changes_post_existing_id_rejects_wrong_project(
    db_setup, site1, project1, project2, profile1
):
    # POST (no _last_revision_num) carrying another project's existing record id must
    # be refused: the create fallback would otherwise update and reassign it (card 2257).
    from api.resources.sync.push import apply_changes

    request = MockRequest(profile=profile1)
    record = {"id": str(site1.pk), "project": str(project2.pk), "name": "hijack"}
    status_code, _, _ = apply_changes(request, PSiteViewSet.serializer_class, record, force=True)
    assert status_code == 403
    site1.refresh_from_db()
    assert site1.project_id == project1.pk
    assert site1.name != "hijack"


def test_push_cross_project_profile_delete_leaks_no_record_fields(
    db_setup, api_client1, project1, project2, project_profile1
):
    # api_client1 is admin of project1. A denied cross-project project_profiles delete
    # (body project = project1, record id from project2) must return 403 with no record
    # data, so the other project's email/role are not serialized into the response.
    victim = Profile.objects.create(
        email="victim-2257@example.invalid", first_name="V", last_name="P"
    )
    victim_pp = ProjectProfile.objects.create(
        project=project2, profile=victim, role=ProjectProfile.ADMIN
    )
    payload = {
        "project_profiles": [
            {
                "id": str(victim_pp.pk),
                "project": str(project1.pk),
                "profile": str(victim.pk),
                "role": ProjectProfile.ADMIN,
                "_deleted": True,
            }
        ]
    }
    response = api_client1.post("/v1/push/", payload, format="json")
    assert response.status_code == 200
    result = response.json()["project_profiles"][0]
    assert result["status_code"] == 403
    assert ProjectProfile.objects.filter(pk=victim_pp.pk).exists()  # not deleted
    assert "victim-2257@example.invalid" not in json.dumps(result)  # no leaked email


def test_push_cross_project_profile_update_conflict_leaks_no_record_fields(
    db_setup, api_client1, project1, project2
):
    # A would-be 409 (stale revision) on a cross-project project_profiles UPDATE must
    # return 403 before the conflict check runs, so the other project's email/role are
    # never serialized into the 409 response (card 2257).
    from api.models import Revision

    victim = Profile.objects.create(
        email="victim-2257b@example.invalid", first_name="V", last_name="P"
    )
    victim_pp = ProjectProfile.objects.create(
        project=project2, profile=victim, role=ProjectProfile.ADMIN
    )
    Revision.create_from_instance(victim_pp)  # revision_num now > the stale 0 below
    payload = {
        "project_profiles": [
            {
                "id": str(victim_pp.pk),
                "project": str(project1.pk),
                "profile": str(victim.pk),
                "role": ProjectProfile.READONLY,
                "_last_revision_num": 0,
            }
        ]
    }
    response = api_client1.post("/v1/push/", payload, format="json")
    assert response.status_code == 200
    result = response.json()["project_profiles"][0]
    assert result["status_code"] == 403
    victim_pp.refresh_from_db()
    assert victim_pp.role == ProjectProfile.ADMIN  # unchanged
    assert "victim-2257b@example.invalid" not in json.dumps(result)  # no leaked email


def test_push_stale_collect_record_delete_returns_404_not_403(
    db_setup, api_client1, project1, profile1
):
    # A collect record deleted on another device no longer exists on the server. The
    # push DELETE must get a 404 (drop the stale record) rather than a 403, which the
    # webapp reads as "whole project not syncable" (card 2257).
    import uuid as _uuid

    payload = {
        "collect_records": [
            {
                "id": str(_uuid.uuid4()),
                "project": str(project1.pk),
                "profile": str(profile1.pk),
                "_deleted": True,
            }
        ]
    }
    response = api_client1.post("/v1/push/", payload, format="json")
    assert response.status_code == 200
    assert response.json()["collect_records"][0]["status_code"] == 404


def test_push_post_cannot_update_other_members_collect_record(
    db_setup, api_client3, project1, profile1, profile3, collect_record1
):
    # A POST (no _last_revision_num) falls back to update when the id exists, so the
    # owner check must fire for POST too: a collector editing another member's record
    # is refused, not silently updated (card 2257).
    ProjectProfile.objects.create(project=project1, profile=profile3, role=ProjectProfile.COLLECTOR)
    payload = {
        "collect_records": [
            {
                "id": str(collect_record1.pk),
                "project": str(project1.pk),
                "profile": str(profile1.pk),
                "data": {},
            }
        ]
    }
    response = api_client3.post("/v1/push/", payload, format="json")
    assert response.status_code == 200
    assert response.json()["collect_records"][0]["status_code"] == 403


def test_push_post_owner_can_retry_create_of_own_collect_record(
    db_setup, api_client1, project1, profile1, collect_record1
):
    # Retrying a create (POST, no _last_revision_num) of your own existing record still
    # works -- the owner check passes for the owner.
    payload = {
        "collect_records": [
            {
                "id": str(collect_record1.pk),
                "project": str(project1.pk),
                "profile": str(profile1.pk),
                "data": {},
            }
        ]
    }
    response = api_client1.post("/v1/push/", payload, format="json")
    assert response.status_code == 200
    assert response.json()["collect_records"][0]["status_code"] in (200, 201)
