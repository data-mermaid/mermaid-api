from django.urls import reverse


def _rows(response):
    data = response.data
    if isinstance(data, dict) and "results" in data:
        return data["results"]
    return data


def test_fields_param_cannot_select_email(db_setup, api_client3, profile1):
    response = api_client3.get(reverse("profile-list"), {"fields": "id,email"}, format="json")
    assert response.status_code == 400


def test_fields_param_cannot_select_name(db_setup, api_client3, profile1):
    response = api_client3.get(
        reverse("profile-list"), {"fields": "id,first_name,last_name"}, format="json"
    )
    assert response.status_code == 400


def test_fields_param_allows_serializer_field(db_setup, api_client3, profile1):
    response = api_client3.get(reverse("profile-list"), {"fields": "id"}, format="json")
    assert response.status_code == 200
    rows = _rows(response)
    assert rows
    for row in rows:
        assert "id" in row
        assert "email" not in row
        assert "first_name" not in row


def test_fields_param_rejects_write_only_field(db_setup, api_client1, project1, project_profile1):
    url = reverse("psite-list", kwargs=dict(project_pk=project1.pk))
    response = api_client1.get(url, {"fields": "id,ignore_duplicate_warning"}, format="json")
    assert response.status_code == 400
