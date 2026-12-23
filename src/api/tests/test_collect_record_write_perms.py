from django.urls import reverse

from api.models import CollectRecord, Project, ProjectProfile


def _list_url(project):
    return reverse("collectrecords-list", kwargs={"project_pk": str(project.pk)})


def _payload(project, profile):
    return {"project": str(project.pk), "profile": str(profile.pk), "data": {}}


def test_readonly_member_cannot_create_collect_record(db_setup, api_client3, project1, profile3):
    ProjectProfile.objects.create(project=project1, profile=profile3, role=ProjectProfile.READONLY)
    response = api_client3.post(_list_url(project1), _payload(project1, profile3), format="json")
    assert response.status_code == 403


def test_readonly_member_can_read(db_setup, api_client3, project1, profile3):
    ProjectProfile.objects.create(project=project1, profile=profile3, role=ProjectProfile.READONLY)
    response = api_client3.get(_list_url(project1), format="json")
    assert response.status_code == 200


def test_collector_can_create_on_open_project(db_setup, api_client3, project1, profile3):
    ProjectProfile.objects.create(project=project1, profile=profile3, role=ProjectProfile.COLLECTOR)
    response = api_client3.post(_list_url(project1), _payload(project1, profile3), format="json")
    assert response.status_code == 201


def test_collector_cannot_write_on_locked_project(db_setup, api_client3, project1, profile3):
    ProjectProfile.objects.create(project=project1, profile=profile3, role=ProjectProfile.COLLECTOR)
    project1.status = Project.LOCKED
    project1.save()
    response = api_client3.post(_list_url(project1), _payload(project1, profile3), format="json")
    assert response.status_code == 403


def test_collector_write_cannot_be_authorized_against_a_body_project(
    db_setup, api_client3, project1, project2, profile3
):
    # Collector of project1 only. Writing to project2's URL while naming project1 in the
    # body must not pass the collector check against project1.
    ProjectProfile.objects.create(project=project1, profile=profile3, role=ProjectProfile.COLLECTOR)
    before = CollectRecord.objects.filter(project=project2).count()
    response = api_client3.post(_list_url(project2), _payload(project1, profile3), format="json")
    assert response.status_code in (403, 404)
    assert CollectRecord.objects.filter(project=project2).count() == before


def test_collector_can_delete_own_draft(db_setup, api_client3, project1, profile3):
    ProjectProfile.objects.create(project=project1, profile=profile3, role=ProjectProfile.COLLECTOR)
    cr = CollectRecord.objects.create(project=project1, profile=profile3, data={})
    url = reverse(
        "collectrecords-detail", kwargs={"project_pk": str(project1.pk), "pk": str(cr.pk)}
    )
    response = api_client3.delete(url, format="json")
    assert response.status_code == 204
    assert not CollectRecord.objects.filter(pk=cr.pk).exists()


def test_readonly_member_cannot_submit(db_setup, api_client3, project1, profile3):
    # submit writes sample units, so a READONLY member must be blocked from it.
    ProjectProfile.objects.create(project=project1, profile=profile3, role=ProjectProfile.READONLY)
    url = reverse("collectrecords-submit", kwargs={"project_pk": str(project1.pk)})
    response = api_client3.post(url, {"ids": []}, format="json")
    assert response.status_code == 403


def test_readonly_member_cannot_write_via_push(db_setup, api_client3, project1, profile3):
    ProjectProfile.objects.create(project=project1, profile=profile3, role=ProjectProfile.READONLY)
    payload = {"collect_records": [_payload(project1, profile3)]}
    response = api_client3.post("/v1/push/", payload, format="json")
    assert response.status_code == 200
    assert response.json()["collect_records"][0]["status_code"] == 403
