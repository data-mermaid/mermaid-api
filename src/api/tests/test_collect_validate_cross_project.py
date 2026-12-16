import json

from django.urls import reverse

from api.models import CollectRecord


def _owned_draft(project, profile):
    return CollectRecord.objects.create(
        project=project, profile=profile, data={"protocol": "fishbelt"}
    )


def test_validate_ignores_record_outside_url_project(api_client1, project1, project2, profile1):
    # profile1 is ADMIN of project1 only.
    foreign = _owned_draft(project2, profile1)
    own = _owned_draft(project1, profile1)

    url = reverse("collectrecords-validate", args=[str(project1.pk)])
    response = api_client1.post(url, {"ids": [str(foreign.pk), str(own.pk)]}, format="json")

    assert response.status_code == 200, response.content
    body = response.json()
    assert str(foreign.pk) not in body
    assert str(own.pk) in body


def test_submit_reports_record_outside_url_project_as_not_found(
    api_client1, project1, project2, profile1
):
    # profile1 is ADMIN of project1 only.
    foreign = _owned_draft(project2, profile1)
    own = _owned_draft(project1, profile1)

    url = reverse("collectrecords-submit", args=[str(project1.pk)])
    response = api_client1.post(url, {"ids": [str(foreign.pk), str(own.pk)]}, format="json")

    assert response.status_code == 200, response.content
    body = response.json()
    assert body.get(str(foreign.pk), {}).get("message") == "Not found", body
    assert CollectRecord.objects.filter(pk=foreign.pk, project=project2).exists()
    # The same-project record is reached by submit (not "Not found").
    assert body.get(str(own.pk), {}).get("message") != "Not found", body


def test_validate_denies_body_project_override(api_client1, project1, project2, profile1):
    # A body `project` that differs from the URL project is a BOLA attempt (card 2249),
    # rejected by get_project_pk before validate runs.
    foreign = _owned_draft(project2, profile1)

    url = reverse("collectrecords-validate", args=[str(project1.pk)])
    response = api_client1.generic(
        "POST",
        url,
        json.dumps({"ids": [str(foreign.pk)], "project": str(project2.pk)}),
        content_type="application/json",
    )
    assert response.status_code == 403, response.content
