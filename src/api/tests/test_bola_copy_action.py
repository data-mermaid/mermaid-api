import uuid

import pytest
from django.urls import reverse

from api.models import Site


def test_copy_within_own_project_allowed(db_setup, api_client1, project1, project_profile1, site1):
    before = Site.objects.filter(project=project1).count()
    url = reverse("psite-copy", args=[str(project1.pk)])
    response = api_client1.post(url, {"original_ids": [str(site1.pk)]}, format="json")
    assert response.status_code == 200
    assert Site.objects.filter(project=project1).count() == before + 1


@pytest.mark.django_db(transaction=True)
def test_rejected_copy_leaves_no_partial_clones(
    db_setup, api_client1, project1, project_profile1, site1
):
    # One valid id followed by a non-existent one: the first clone must be rolled back
    # so a rejected batch leaves nothing behind (copy() is @transaction.atomic).
    url = reverse("psite-copy", args=[str(project1.pk)])
    before = Site.objects.filter(project=project1).count()
    response = api_client1.post(
        url, {"original_ids": [str(site1.pk), str(uuid.uuid4())]}, format="json"
    )
    assert response.status_code == 400
    assert Site.objects.filter(project=project1).count() == before
