import ipaddress
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.utils import timezone
from django.utils.encoding import smart_str
from rest_framework import exceptions
from rest_framework.authentication import BaseAuthentication, get_authorization_header

from api.models.base import APIKey, Application, AuthUser, Profile
from api.utils import get_or_create_safeish
from api.utils.apikeys import (
    get_environment_label,
    looks_like_api_key,
    parse_api_key,
    secret_matches,
)
from api.utils.auth0utils import (
    QueryStringTokenRejected,
    decode,
    get_jwt_token,
    get_user_info,
    is_hs_token,
)
from api.utils.ratelimit import FailureRateLimiter

logger = logging.getLogger(__name__)


# Longest address we could legitimately see is an IPv4-mapped IPv6 one.
MAX_CLIENT_IP_LEN = 45


def _get_client_ip(request):
    """Best-effort client IP, for logging and rate-limit keys.

    X-Forwarded-For is whatever the caller sent, so the value is sanitised
    before it goes anywhere: control characters would let it forge log lines,
    and an unbounded string would become an unbounded cache key.
    """

    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip = xff.split(",")[0].strip() if xff else request.META.get("REMOTE_ADDR", "")
    ip = "".join(c for c in ip if c.isprintable() and not c.isspace())
    return ip[:MAX_CLIENT_IP_LEN]


def _client_ip_for_db(ip):
    """The IP as an `inet` value, or None when it is not an address.

    X-Forwarded-For is caller-controlled, so the raw value belongs in a log
    line and never in a typed column: a non-address there is a DataError
    raised from inside authenticate(), which DRF turns into a 500.
    """

    try:
        return str(ipaddress.ip_address(ip))
    except ValueError:
        return None


class JWTAuthentication(BaseAuthentication):
    """
    Token based authentication using the JSON Web Token standard.
    """

    www_authenticate_realm = "api"

    def authenticate_header(self, request):
        """
        Return a string to be used as the value of the `WWW-Authenticate`
        header in a `401 Unauthenticated` response, or `None` if the
        authentication scheme should return `403 Permission Denied` responses.
        """
        return f'Bearer realm="{self.www_authenticate_realm}"'

    def authenticate(self, request):
        """
        Returns a two-tuple of `User` and token if a valid signature has been
        supplied using JWT-based authentication.  Otherwise returns `None`.
        """
        # An API key shares the Bearer scheme; it belongs to
        # APIKeyAuthentication, which DRF tries next.
        if has_api_key_scheme(request):
            return None

        jwt_token = get_jwt_token(request)
        if jwt_token is None or is_hs_token(jwt_token) is False:
            logger.debug("Invalid Token")  # never log the token itself
            return None

        try:
            payload = decode(jwt_token)
            profile = self._authenticate_profile(payload)
        except (exceptions.AuthenticationFailed, exceptions.ValidationError) as exc:
            logger.warning(
                "[auth0.failed_auth] reason=%s ip=%s path=%s",
                str(exc),
                _get_client_ip(request),
                request.path,
            )
            raise

        # use a dummy Django user. (it doesn't stop you from scaling
        # to any number of instances as well).
        user = get_user_model()(username=payload.get("sub"), password="auth0")
        user.profile = profile
        return (user, jwt_token)

    def _authenticate_profile(self, payload):
        sub = payload.get("sub")
        if not sub:
            msg = "Missing 'sub' claim."
            logger.debug(msg)
            raise exceptions.AuthenticationFailed(msg)

        if "@clients" in sub:
            client_id = sub.split("@clients")[0]
            app = self._validate_app(client_id)
            profile = app.profile

        elif "|" in sub:
            profile = self._validate_profile(payload)

        else:
            msg = ("Invalid claim. sub should contain '|' or" + " '@clients': {}").format(sub)
            logger.debug(msg)
            raise exceptions.AuthenticationFailed(msg)

        return profile

    def _validate_profile(self, payload):
        """
        Returns an active Profile that matches the claims's user_id.
        """
        SECS_PER_DAY = 86400
        user_id = payload.get("sub")
        now_datetime = timezone.now()
        try:
            auth_user = AuthUser.objects.get(user_id=user_id)
            profile = auth_user.profile

            if (now_datetime - profile.updated_on).total_seconds() > SECS_PER_DAY:
                # ponytail: cosmetic picture refresh — a transient Auth0 hiccup must
                # not 503 an already-authenticated user. Keep the cached profile.
                try:
                    user_info = get_user_info(user_id)
                    picture = user_info.get("picture")
                    if picture != profile.picture_url:
                        profile.picture_url = picture
                        profile.save()
                    else:
                        self._touch_profile(profile, now_datetime)
                except exceptions.APIException:
                    # Bump updated_on so we don't re-enter (and re-fail) the refresh
                    # on every subsequent request while Auth0 is unavailable. Retry
                    # naturally on the next >24h window.
                    self._touch_profile(profile, now_datetime)
                    logger.warning(
                        "[auth0.refresh_skipped] picture refresh failed for %s; "
                        "serving cached profile",
                        user_id,
                    )
        except AuthUser.DoesNotExist:
            user_info = get_user_info(user_id)
            email = user_info["email"]
            # First login for this identity. If a Profile already exists for this email,
            # attaching the identity to it is account linking: only allow it when the
            # identity's own email is verified and matches, so a new identity cannot claim
            # an existing account via an unverified or user-set (user_metadata) email
            # (card 2317).
            if Profile.objects.filter(email=email).exists() and not (
                user_info["email_verified"] and user_info["identity_email"] == email
            ):
                raise exceptions.AuthenticationFailed(
                    "Your email is not verified, so it cannot be linked to an existing "
                    "MERMAID account."
                )
            profile, is_new = get_or_create_safeish(Profile, email=email)
            profile.first_name = user_info["first_name"]
            profile.last_name = user_info["last_name"]
            profile.picture_url = user_info["picture"]
            profile.save()

            if is_new is True:
                if (
                    settings.MC_API_KEY is not None
                    and settings.MC_USER is not None
                    and settings.MC_LIST_ID is not None
                ):
                    from mailchimp3 import MailChimp
                    from mailchimp3.helpers import get_subscriber_hash
                    from mailchimp3.mailchimpclient import MailChimpError
                    from requests.exceptions import RequestException

                    # https://developer.mailchimp.com/documentation/mailchimp/guides/manage-subscribers-with-the
                    # -mailchimp-api/
                    try:
                        client = MailChimp(mc_api=settings.MC_API_KEY, mc_user=settings.MC_USER)

                        merge_fields = {"API": "yes"}
                        if profile.first_name and profile.first_name.strip():
                            merge_fields["FNAME"] = profile.first_name.strip()
                        if profile.last_name and profile.last_name.strip():
                            merge_fields["LNAME"] = profile.last_name.strip()

                        client.lists.members.create_or_update(
                            settings.MC_LIST_ID,
                            get_subscriber_hash(profile.email),
                            {
                                "email_address": profile.email,
                                "status_if_new": "subscribed",
                                "merge_fields": merge_fields,
                            },
                        )
                    except MailChimpError as err:
                        # Merge-field validation failures (e.g. missing LNAME) are expected
                        # for some signups and shouldn't page/pollute Sentry as errors.
                        # Credential, rate-limit, and other API errors still log at error level.
                        error_data = err.args[0] if err.args else {}
                        status_code = getattr(error_data.get("response"), "status_code", None)
                        is_validation_error = status_code == 400 and bool(error_data.get("errors"))
                        log_fn = logger.warning if is_validation_error else logger.error
                        log_fn(
                            "Unable to create mailchimp member {} {} <{}>: {}".format(
                                profile.first_name, profile.last_name, profile.email, str(err)
                            )
                        )
                    except RequestException as err:
                        logger.error(
                            "Unable to create mailchimp member {} {} <{}>: {}".format(
                                profile.first_name, profile.last_name, profile.email, str(err)
                            )
                        )
                    except Exception as err:  # Don't ever fail because subscription didn't work
                        logger.error(
                            "Unable to create mailchimp member {} {} <{}>: {}".format(
                                profile.first_name, profile.last_name, profile.email, str(err)
                            )
                        )

        get_or_create_safeish(AuthUser, profile=profile, user_id=user_id)

        return profile

    @staticmethod
    def _touch_profile(profile, now_datetime):
        """Bump updated_on only, skipping post_save and its revision fan-out."""
        Profile.objects.filter(pk=profile.pk).update(updated_on=now_datetime)
        profile.updated_on = now_datetime

    def _validate_app(self, client_id):
        """
        Returns an active RegisteredApp that matches the claims's client_id.
        """

        try:
            app = Application.objects.get(client_id=client_id)
        except Application.DoesNotExist:
            msg = "Application does not exist: " + client_id
            logger.debug(msg)
            raise exceptions.PermissionDenied(msg)

        return app


def get_api_key_credential(request):
    """The raw API key from `Authorization: Bearer mmd_...`, or None.

    Auth0 access tokens use the same scheme, so the key prefix is what decides
    which backend owns the request.
    """

    auth = get_authorization_header(request).split()
    if len(auth) != 2:
        return None
    if smart_str(auth[0]).lower() != APIKeyAuthentication.keyword.lower():
        return None

    raw = smart_str(auth[1])
    return raw if looks_like_api_key(raw) else None


def has_api_key_scheme(request):
    """True when the caller presented a MERMAID API key as a bearer token."""

    return get_api_key_credential(request) is not None


class APIKeyAuthentication(BaseAuthentication):
    """
    Authentication for machine clients using a MERMAID-issued API key.

    The key is read from `Authorization: Bearer mmd_<env>_<key_id>_<secret>`
    and never from the query string, which would put a long-lived credential
    into nginx, ALB and Sentry logs. The scheme is shared with Auth0 access
    tokens, so a bearer credential is ours only when it carries the `mmd_`
    prefix; anything else is left to `JWTAuthentication`.

    A key that is present but bad always fails closed with a 401. Returning
    `None` would let a misconfigured client fall through to the anonymous
    backend and silently read public data instead of seeing the error.
    """

    keyword = "Bearer"
    www_authenticate_realm = "api"
    # per-key throttle on the last_used_at write, in seconds
    last_used_throttle = 60
    # Failures per minute, counted per IP and per key_id, before the rest of
    # that minute is answered with 429. Only failures count, so a client
    # presenting a good key is never throttled by this. The two scopes count
    # different things: every rejection counts against the address, but only a
    # rejection of a correct secret counts against the key_id.
    failure_limiter = FailureRateLimiter("apikey", limit=10, window=60)

    def authenticate_header(self, request):
        return f'{self.keyword} realm="{self.www_authenticate_realm}"'

    def authenticate(self, request):
        raw = get_api_key_credential(request)
        if raw is None:
            # not our credential; let the next backend try
            return None

        ip = _get_client_ip(request)
        # Before any work: a caller already over the limit does not get another
        # database lookup and hash out of us this minute.
        self._check_rate_limit(request, "ip", ip)

        try:
            env, key_id, secret = parse_api_key(raw)
        except ValueError:
            raise self._fail(request, "malformed_key", None, ip=ip)

        # Counted separately from the IP: a stale credential retried from a
        # fleet of hosts is one incident, and no single host's failures should
        # lock out a good key. Only a failure that proved knowledge of the
        # secret reaches this counter (see `_fail`), so a third party who has
        # learned a key_id (it is not a secret: it appears in logs, the admin
        # and the API) cannot use it to throttle the key's legitimate holder.
        self._check_rate_limit(request, "key_id", key_id)

        # ImproperlyConfigured here is a deployment error, not a client error;
        # let it surface as a 500. api.checks catches it at startup.
        if env != get_environment_label():
            raise self._fail(
                request,
                "wrong_environment",
                key_id,
                detail="key issued for a different environment",
                ip=ip,
            )

        try:
            api_key = APIKey.objects.select_related("profile").get(pk=key_id)
        except APIKey.DoesNotExist:
            raise self._fail(request, "unknown_key_id", key_id, ip=ip)

        if not secret_matches(secret, api_key.secret_hash):
            raise self._fail(request, "bad_secret", key_id, ip=ip)

        # Past this point the secret was correct, so the failure is a real
        # signal about this key rather than about whoever presented it, and it
        # is safe to count against the key_id. Revocation is checked before
        # is_active because revoke() clears is_active too; the other order
        # would log every revoked key as "inactive".
        if api_key.revoked_at is not None:
            raise self._fail(request, "revoked", key_id, ip=ip, count_key_id=True)
        if not api_key.is_active:
            raise self._fail(request, "inactive", key_id, ip=ip, count_key_id=True)
        if api_key.expires_at is not None and api_key.expires_at < timezone.now():
            raise self._fail(request, "expired", key_id, ip=ip, count_key_id=True)

        self._touch(api_key, ip)

        # dummy Django user, as in JWTAuthentication
        user = get_user_model()(username=f"apikey|{api_key.pk}", password="apikey")
        user.profile = api_key.profile
        return (user, api_key)

    def _check_rate_limit(self, request, scope, identifier):
        """Raise 429 while `identifier` is over its failure limit for the minute."""

        wait = self.failure_limiter.retry_after(scope, identifier)
        if wait is None:
            return

        logger.warning(
            "[apikey.rate_limited] scope=%s id=%s path=%s retry_after=%s",
            scope,
            identifier,
            request.path,
            wait,
        )
        raise exceptions.Throttled(wait=wait)

    def _fail(self, request, reason, key_id, detail=None, ip=None, count_key_id=False):
        """Log and count the rejection, and return the exception to raise.

        Every rejection counts against the address that sent it. It counts
        against the key_id only when the caller proved they hold the secret
        (`count_key_id`), which is the stale-deployed-credential signal the
        key_id scope exists for. A key_id is not a secret: it is logged, and it
        is visible in the admin, the CSV export and the API. Counting
        wrong-secret attempts against it would let anyone who learned a key_id
        keep its owner throttled for the cost of ten requests a minute.
        """

        ip = ip if ip is not None else _get_client_ip(request)
        logger.warning(
            "[apikey.failed_auth] reason=%s key_id=%s ip=%s path=%s",
            reason,
            key_id or "malformed",
            ip,
            request.path,
        )
        self.failure_limiter.record_failure("ip", ip)
        if count_key_id and key_id:
            self.failure_limiter.record_failure("key_id", key_id)
        # One opaque message: which check failed is not the caller's business,
        # and saying so would narrow a guessing attack.
        return exceptions.AuthenticationFailed(detail or "Invalid API key")

    def _touch(self, api_key, ip):
        """Record usage, at most once per key per throttle window.

        A busy client would otherwise write to the row on every request.
        """

        cache_key = f"apikey:last_used:{api_key.pk}"
        if cache.get(cache_key):
            return
        cache.set(cache_key, True, self.last_used_throttle)
        now = timezone.now()
        db_ip = _client_ip_for_db(ip)
        # update() to avoid touching updated_on/updated_by on every call
        APIKey.objects.filter(pk=api_key.pk).update(last_used_at=now, last_used_ip=db_ip)
        api_key.last_used_at = now
        api_key.last_used_ip = db_ip


class AnonymousJWTAuthentication(JWTAuthentication):
    """
    If token has been provided, JWT Authentication is used
    else user is set to AnonymousUser
    """

    def authenticate(self, request, *args, **kwargs):
        # An API key on a public endpoint must be validated, not ignored:
        # a bad key has to 401 rather than quietly return public data.
        if has_api_key_scheme(request):
            return APIKeyAuthentication().authenticate(request)

        jwt_token = None
        try:
            jwt_token = get_jwt_token(request)
        except QueryStringTokenRejected:
            # 401 rather than public data, so the client learns to stop putting it in URLs.
            raise
        except exceptions.AuthenticationFailed:
            pass

        if jwt_token:
            return super().authenticate(request)
        return AnonymousUser(), None
