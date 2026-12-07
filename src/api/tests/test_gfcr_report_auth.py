from django.urls import reverse


def _gfcr_report(client, project, background=True):
    return client.post(
        reverse("reports"),
        {"report_type": "gfcr", "project_ids": [str(project.pk)], "background": background},
        format="json",
    )


def test_anonymous_cannot_request_report(db_setup, api_client_public, project1):
    assert _gfcr_report(api_client_public, project1).status_code == 401


def test_authenticated_non_member_can_request_gfcr_report(db_setup, api_client3, project1):
    # Per product owner, a GFCR report is readable by any authenticated user; profile3 is
    # not a member of project1 but must not be blocked.
    assert _gfcr_report(api_client3, project1).status_code not in (401, 403)


def test_member_can_request_gfcr_report(db_setup, api_client1, project1, project_profile1):
    assert _gfcr_report(api_client1, project1).status_code not in (401, 403)
