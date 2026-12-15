def test_pull_denied_source_does_not_leak_record_ids(db_setup, api_client3, project1, site1):
    # profile3 (api_client3) is not a member of project1.
    payload = {"project_sites": {"project": str(project1.pk), "last_revision": 0}}
    response = api_client3.post("/v1/pull/", payload, format="json")
    assert response.status_code == 200
    source = response.json()["project_sites"]
    assert source["error"]["code"] in (401, 403)
    assert "record_ids" not in source["error"]
    assert source["updates"] == []
    assert source["deletes"] == []


def test_pull_missing_project_returns_400(db_setup, api_client1, project1, project_profile1):
    # A missing project is a malformed request, not lost access; it must be a 400 so the
    # client does not mistake it for a 403 and purge local data.
    payload = {"project_sites": {"last_revision": 0}}
    response = api_client1.post("/v1/pull/", payload, format="json")
    assert response.status_code == 400


def test_pull_non_integer_last_revision_returns_400(
    db_setup, api_client1, project1, project_profile1
):
    payload = {"project_sites": {"project": str(project1.pk), "last_revision": "abc"}}
    response = api_client1.post("/v1/pull/", payload, format="json")
    assert response.status_code == 400
