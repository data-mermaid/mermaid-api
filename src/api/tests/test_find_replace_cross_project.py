import pytest
from django.urls import reverse

from api.models import Site


def test_find_replace_rejects_cross_project_replacement(
    api_client1, project1, project2, site1, country1, reef_type1, reef_exposure1, reef_zone1
):
    # api_client1 is ADMIN of project1 only.
    victim = Site.objects.create(
        project=project2,
        name="Victim Site",
        location=site1.location,
        country=country1,
        reef_type=reef_type1,
        exposure=reef_exposure1,
        reef_zone=reef_zone1,
        notes="victim original",
    )

    url = reverse("project-find-and-replace-sites", args=[str(project1.pk)])
    response = api_client1.put(
        url, {"find": [str(site1.pk)], "replace": str(victim.pk)}, format="json"
    )

    assert response.status_code == 400, response.content
    victim.refresh_from_db()
    assert victim.notes == "victim original"  # B site untouched
    assert Site.objects.filter(pk=site1.pk).exists()  # A source not deleted


def test_find_replace_non_uuid_replace_is_400(api_client1, project1, site1):
    url = reverse("project-find-and-replace-sites", args=[str(project1.pk)])
    response = api_client1.put(
        url, {"find": [str(site1.pk)], "replace": "not-a-uuid"}, format="json"
    )
    assert response.status_code == 400, response.content
    assert Site.objects.filter(pk=site1.pk).exists()


@pytest.mark.parametrize("spelling", [str, lambda pk: str(pk).upper()])
def test_find_replace_replace_also_in_find_is_400(api_client1, project1, site1, site2, spelling):
    url = reverse("project-find-and-replace-sites", args=[str(project1.pk)])
    response = api_client1.put(
        url,
        {"find": [str(site1.pk), str(site2.pk)], "replace": spelling(site1.pk)},
        format="json",
    )
    assert response.status_code == 400, response.content
    assert Site.objects.filter(pk=site1.pk).exists()  # replacement kept
    assert Site.objects.filter(pk=site2.pk).exists()  # other find source kept


def test_find_replace_same_project_still_works(api_client1, project1, site1, site2):
    site1.notes = "keep me"
    site1.save()
    url = reverse("project-find-and-replace-sites", args=[str(project1.pk)])
    response = api_client1.put(
        url, {"find": [str(site2.pk)], "replace": str(site1.pk)}, format="json"
    )

    assert response.status_code == 200, response.content
    assert not Site.objects.filter(pk=site2.pk).exists()  # find source removed
    assert Site.objects.filter(pk=site1.pk).exists()  # replacement kept
