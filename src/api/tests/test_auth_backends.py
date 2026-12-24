from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone
from rest_framework import exceptions
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from api.auth_backends import AnonymousJWTAuthentication, JWTAuthentication
from api.exceptions import Auth0ServiceUnavailable
from api.models import Project, ProjectProfile, Revision
from api.models.base import Profile
from api.utils.auth0utils import QueryStringTokenRejected


def test_validate_profile_stale_refresh_survives_auth0_outage(profile1):
    """A transient Auth0 failure during the >24h picture refresh must not 503
    an already-authenticated user; the cached profile is returned unchanged."""
    user_id = f"test|{profile1.email}"
    profile1.picture_url = "https://old.example/pic.png"
    profile1.save()
    # bypass auto_now to make the profile stale (>1 day)
    Profile.objects.filter(pk=profile1.pk).update(updated_on=timezone.now() - timedelta(days=2))

    with patch(
        "api.auth_backends.get_user_info", side_effect=Auth0ServiceUnavailable()
    ) as mock_info:
        result = JWTAuthentication()._validate_profile({"sub": user_id})

    mock_info.assert_called_once_with(user_id)
    assert result.pk == profile1.pk
    profile1.refresh_from_db()
    assert profile1.picture_url == "https://old.example/pic.png"
    # updated_on bumped so the next request backs off instead of re-failing
    assert (timezone.now() - profile1.updated_on).total_seconds() < 60


def _stale_profile_in_projects(profile, picture_url, num_projects=3):
    profile.picture_url = picture_url
    profile.save()
    for i in range(num_projects):
        project = Project.objects.create(name=f"Refresh Project {i}", status=Project.OPEN)
        ProjectProfile.objects.create(
            project=project, profile=profile, role=ProjectProfile.COLLECTOR
        )
    stale = timezone.now() - timedelta(days=2)
    # bypass auto_now to make the profile stale (>1 day)
    Profile.objects.filter(pk=profile.pk).update(updated_on=stale)
    return stale


def _project_profile_revision_count(profile):
    record_ids = ProjectProfile.objects.filter(profile=profile).values_list("pk", flat=True)
    return Revision.objects.filter(
        table_name=ProjectProfile._meta.db_table, record_id__in=list(record_ids)
    ).count()


def test_stale_refresh_with_unchanged_picture_skips_revision_fanout(
    token1, profile1, django_assert_num_queries
):
    picture = "https://same.example/pic.png"
    stale = _stale_profile_in_projects(profile1, picture, num_projects=5)
    revisions_before = _project_profile_revision_count(profile1)
    revision_total = Revision.objects.count()

    with patch("api.auth_backends.get_user_info", return_value={"picture": picture}):
        # authuser, profile, updated_on bump, authuser get_or_create: no per-project work
        with django_assert_num_queries(4):
            user, _ = JWTAuthentication().authenticate(
                _request(HTTP_AUTHORIZATION=f"Bearer {token1}")
            )

    assert user.profile.pk == profile1.pk
    assert user.profile.updated_on > stale
    assert _project_profile_revision_count(profile1) == revisions_before
    assert Revision.objects.count() == revision_total
    profile1.refresh_from_db()
    assert profile1.picture_url == picture
    assert (timezone.now() - profile1.updated_on).total_seconds() < 60


def test_stale_refresh_with_changed_picture_creates_revisions(token1, profile1):
    _stale_profile_in_projects(profile1, "https://old.example/pic.png", num_projects=3)
    Revision.objects.filter(table_name=ProjectProfile._meta.db_table).delete()

    with patch(
        "api.auth_backends.get_user_info",
        return_value={"picture": "https://new.example/pic.png"},
    ):
        JWTAuthentication().authenticate(_request(HTTP_AUTHORIZATION=f"Bearer {token1}"))

    profile1.refresh_from_db()
    assert profile1.picture_url == "https://new.example/pic.png"
    assert (timezone.now() - profile1.updated_on).total_seconds() < 60
    assert _project_profile_revision_count(profile1) == 3


def test_stale_refresh_without_picture_clears_picture(token1, profile1):
    _stale_profile_in_projects(profile1, "https://old.example/pic.png", num_projects=1)

    with patch("api.auth_backends.get_user_info", return_value={}):
        JWTAuthentication().authenticate(_request(HTTP_AUTHORIZATION=f"Bearer {token1}"))

    profile1.refresh_from_db()
    assert profile1.picture_url is None
    assert (timezone.now() - profile1.updated_on).total_seconds() < 60


def test_stale_refresh_auth0_outage_skips_revision_fanout(profile1):
    _stale_profile_in_projects(profile1, "https://old.example/pic.png", num_projects=3)
    Revision.objects.filter(table_name=ProjectProfile._meta.db_table).delete()

    with patch("api.auth_backends.get_user_info", side_effect=Auth0ServiceUnavailable()):
        JWTAuthentication()._validate_profile({"sub": f"test|{profile1.email}"})

    assert _project_profile_revision_count(profile1) == 0


def _request(path="/v1/projects/", **extra):
    # DRF Request, as the backends see it at runtime
    return Request(APIRequestFactory().get(path, **extra))


@pytest.mark.parametrize("backend", [JWTAuthentication, AnonymousJWTAuthentication])
def test_jwt_in_query_string_is_rejected(backend, token1, profile1):
    """A token in the URL lands in ALB, nginx and Sentry logs: refuse it, even on
    public endpoints, so the client learns to move it to the header."""
    with pytest.raises(QueryStringTokenRejected):
        backend().authenticate(_request(f"/v1/projects/?access_token={token1}"))


def test_jwt_in_authorization_header_authenticates(token1, profile1):
    user, _ = JWTAuthentication().authenticate(_request(HTTP_AUTHORIZATION=f"Bearer {token1}"))

    assert user.profile == profile1


def test_header_wins_over_query_string(token1, profile1):
    user, _ = JWTAuthentication().authenticate(
        _request("/v1/projects/?access_token=junk", HTTP_AUTHORIZATION=f"Bearer {token1}")
    )

    assert user.profile == profile1


def test_malformed_header_with_query_token_is_rejected(token1, profile1):
    with pytest.raises(exceptions.AuthenticationFailed, match="should not contain spaces"):
        JWTAuthentication().authenticate(
            _request(f"/v1/projects/?access_token={token1}", HTTP_AUTHORIZATION="Bearer a b")
        )


@pytest.mark.parametrize("path", ["/v1/me/", "/v1/projects/", "/v1/projecttags/"])
def test_query_string_token_gets_401_over_http(path, api_client_public, token1, profile1):
    """/v1/me/ needs a login; /v1/projects/ GET is public (AnonymousJWTAuthentication);
    /v1/projecttags/ GET runs no authentication, so only the middleware catches it."""
    response = api_client_public.get(f"{path}?access_token={token1}")

    assert response.status_code == 401
    assert "Authorization header" in response.json()["detail"]


def _user_info(email, identity_email=None, email_verified=True):
    return {
        "first_name": "A",
        "last_name": "B",
        "email": email,
        "identity_email": identity_email or email,
        "email_verified": email_verified,
        "picture": "",
    }


def test_first_login_new_profile_does_not_require_verified_email(db):
    from api.models import AuthUser

    user_id = "auth0|new-identity"
    with patch(
        "api.auth_backends.get_user_info",
        return_value=_user_info("newuser@test.com", email_verified=False),
    ):
        profile = JWTAuthentication()._validate_profile({"sub": user_id})

    assert profile.email == "newuser@test.com"
    assert AuthUser.objects.filter(user_id=user_id, profile=profile).exists()


def test_first_login_links_existing_profile_requires_verified_email(db):
    from api.models import AuthUser

    Profile.objects.create(email="member@test.com")
    user_id = "auth0|attacker"
    with patch(
        "api.auth_backends.get_user_info",
        return_value=_user_info("member@test.com", email_verified=False),
    ):
        with pytest.raises(exceptions.AuthenticationFailed):
            JWTAuthentication()._validate_profile({"sub": user_id})

    assert not AuthUser.objects.filter(user_id=user_id).exists()


def test_first_login_metadata_email_mismatch_is_blocked(db):
    from api.models import AuthUser

    # The link email (user_metadata) names an existing profile, but the verified identity
    # email is a different address -> an attempted account claim, blocked.
    Profile.objects.create(email="victim@test.com")
    user_id = "auth0|attacker"
    info = _user_info("victim@test.com", identity_email="attacker@evil.test", email_verified=True)
    with patch("api.auth_backends.get_user_info", return_value=info):
        with pytest.raises(exceptions.AuthenticationFailed):
            JWTAuthentication()._validate_profile({"sub": user_id})

    assert not AuthUser.objects.filter(user_id=user_id).exists()


def test_first_login_verified_identity_email_links_existing_profile(db):
    from api.models import AuthUser

    existing = Profile.objects.create(email="member@test.com")
    user_id = "auth0|member-identity"
    info = _user_info("member@test.com", identity_email="member@test.com", email_verified=True)
    with patch("api.auth_backends.get_user_info", return_value=info):
        profile = JWTAuthentication()._validate_profile({"sub": user_id})

    assert profile.pk == existing.pk
    assert AuthUser.objects.filter(user_id=user_id, profile=existing).exists()
