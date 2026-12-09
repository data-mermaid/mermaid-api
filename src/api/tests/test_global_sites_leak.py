from django.contrib.gis.geos import Point
from django.urls import reverse

from api.models import Project, Site
from api.utils.project import DATA_POLICY_FIELDS


def _make_private(project):
    for field in DATA_POLICY_FIELDS:
        setattr(project, field, Project.PRIVATE)
    project.save()


def _ids(response):
    data = response.json()
    rows = data["results"] if isinstance(data, dict) and "results" in data else data
    return {row["id"] for row in rows}


def test_non_member_sees_public_project_site(db_setup, api_client3, project1, site1):
    # project1 defaults to PUBLIC_SUMMARY policies.
    response = api_client3.get(reverse("site-list"), format="json")
    assert response.status_code == 200
    assert str(site1.pk) in _ids(response)


def test_non_member_cannot_see_private_project_site(db_setup, api_client3, project1, site1):
    _make_private(project1)
    response = api_client3.get(reverse("site-list"), format="json")
    assert response.status_code == 200
    assert str(site1.pk) not in _ids(response)


def test_member_sees_own_private_project_site(
    db_setup, api_client1, project1, project_profile1, site1
):
    _make_private(project1)
    response = api_client1.get(reverse("site-list"), format="json")
    assert response.status_code == 200
    assert str(site1.pk) in _ids(response)


def test_unique_keeps_public_representative_over_private_duplicate(
    db_setup, api_client3, project1, project2, country1, reef_type1, reef_zone1, reef_exposure1
):
    # project1 public (default), project2 fully private. Two identical sites, one in each.
    _make_private(project2)
    common = dict(
        name="Dup Site",
        location=Point(1.0, 2.0, srid=4326),
        country=country1,
        reef_type=reef_type1,
        reef_zone=reef_zone1,
        exposure=reef_exposure1,
    )
    public_site = Site.objects.create(project=project1, **common)
    private_site = Site.objects.create(project=project2, **common)

    # ?unique excludes groups already present in the given project; use a third project id.
    other = Project.objects.create(name="other-unique")
    url = reverse("site-list") + f"?unique={other.pk}"
    ids = _ids(api_client3.get(url, format="json"))

    assert str(public_site.pk) in ids  # visible public copy represents the group
    assert str(private_site.pk) not in ids  # private copy never surfaces
