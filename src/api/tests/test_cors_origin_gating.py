from django.conf import settings

from app.settings import ENVIRONMENT


def test_cors_allow_all_is_fail_closed():
    expected = ENVIRONMENT == "local"
    assert settings.CORS_ALLOW_ALL_ORIGINS is expected


def test_credentials_allowed_requires_an_allowlist_type():
    assert settings.CORS_ALLOW_CREDENTIALS is True
    # CORS_ALLOWED_ORIGINS is the explicit allow-list used when allow-all is off.
    assert isinstance(settings.CORS_ALLOWED_ORIGINS, list)
