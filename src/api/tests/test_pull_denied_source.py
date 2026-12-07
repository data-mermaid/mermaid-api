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
