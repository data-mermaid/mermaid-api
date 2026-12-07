import pytest
from rest_framework.exceptions import AuthenticationFailed

from api.utils import auth0utils, tokenutils


def test_hs256_accepted_when_allowed(db, monkeypatch):
    # auth0utils reads `from app import settings`, so override the module attribute, not
    # django.conf.settings (the pytest `settings` fixture would not reach it).
    monkeypatch.setattr("app.settings.ALLOW_HS256_TOKENS", True)
    token = tokenutils.create_token("auth0|victim")
    payload = auth0utils.decode(token)
    assert payload["sub"] == "auth0|victim"


def test_hs256_rejected_when_not_allowed(db, monkeypatch):
    monkeypatch.setattr("app.settings.ALLOW_HS256_TOKENS", False)
    token = tokenutils.create_token("auth0|victim")
    with pytest.raises(AuthenticationFailed):
        auth0utils.decode(token)
