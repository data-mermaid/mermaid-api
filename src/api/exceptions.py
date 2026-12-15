from django.utils.translation import gettext as _
from rest_framework import status
from rest_framework.exceptions import APIException, ParseError

from .utils import to_uuid


class UnknownProtocolError(Exception):
    pass


class ReadOnlyError(Exception):
    pass


class UpdateSummariesException(Exception):
    def __init__(self, message="Error updating summaries", errors=None):
        super().__init__(message)
        self.errors = errors


class Auth0ServiceUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = _("Authentication service temporarily unavailable. Please try again.")
    default_code = "auth_service_unavailable"


def check_uuid(pk):
    """Return pk unchanged if it is a valid UUID, otherwise raise ParseError."""
    if to_uuid(pk) is None:
        raise ParseError(detail=_("'%(value)s' is not a valid uuid") % {"value": pk})
    return pk
