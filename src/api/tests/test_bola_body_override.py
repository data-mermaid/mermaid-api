import json

from django.urls import reverse

from api.models import BeltFish, Project, ProjectProfile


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
