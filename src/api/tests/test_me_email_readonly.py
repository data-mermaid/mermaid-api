from unittest.mock import patch

from api.models import Profile


@patch("api.resources.me.MeViewSet._sync_auth0_metadata")
def test_patch_me_cannot_change_email(_sync, db_setup, api_client1, profile1):
    original = profile1.email
    response = api_client1.patch(
        "/v1/me/",
        {"email": "attacker@evil.example", "first_name": "Zed"},
        format="json",
    )
    assert response.status_code == 200
    profile1.refresh_from_db()
    assert profile1.email == original
    assert profile1.first_name == "Zed"


@patch("api.resources.me.MeViewSet._sync_auth0_metadata")
def test_me_response_never_echoes_submitted_email(_sync, db_setup, api_client1, profile1):
    response = api_client1.patch("/v1/me/", {"email": "attacker@evil.example"}, format="json")
    assert response.status_code == 200
    assert response.json()["email"] == profile1.email
    assert Profile.objects.filter(email="attacker@evil.example").exists() is False


@patch("api.resources.me.MeViewSet._sync_auth0_metadata")
def test_put_me_cannot_change_email(_sync, db_setup, api_client1, profile1):
    # Collect uses PUT (partial=False), so cover the full-body path too.
    original = profile1.email
    response = api_client1.put(
        "/v1/me/",
        {"email": "attacker@evil.example", "first_name": "Zed", "last_name": "Zee"},
        format="json",
    )
    assert response.status_code == 200
    profile1.refresh_from_db()
    assert profile1.email == original
    assert profile1.first_name == "Zed"


@patch("api.resources.me.MeViewSet._sync_auth0_metadata")
def test_me_ignores_submitted_id(_sync, db_setup, api_client1, profile1):
    original_id = profile1.pk
    response = api_client1.put(
        "/v1/me/",
        {"id": "00000000-0000-0000-0000-000000000000", "first_name": "Zed"},
        format="json",
    )
    assert response.status_code == 200
    profile1.refresh_from_db()
    assert profile1.pk == original_id
    assert profile1.first_name == "Zed"
    assert not Profile.objects.filter(pk="00000000-0000-0000-0000-000000000000").exists()
