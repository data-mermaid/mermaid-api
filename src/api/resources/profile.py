import django_filters
from rest_framework.exceptions import MethodNotAllowed

from ..models import Profile
from ..permissions import UnauthenticatedReadOnlyPermission
from .base import BaseAPIFilterSet, BaseAPISerializer, BaseApiViewSet


class ProfileSerializer(BaseAPISerializer):
    class Meta:
        model = Profile
        fields = ["id", "created_on", "updated_on", "updated_by"]


class ProfileFilterSet(BaseAPIFilterSet):
    organization = django_filters.UUIDFilter(
        field_name="projects__project__tagged_items__tag_id",
        distinct=True,
        label="Associated with organization associated with at least one project "
        "associated with profile",
    )
    project = django_filters.UUIDFilter(
        field_name="projects__project", distinct=True, label="Associated with project"
    )
    email = django_filters.CharFilter(lookup_expr="iexact")

    class Meta:
        model = Profile
        fields = ["organization", "project", "email"]


class ProfileViewSet(BaseApiViewSet):
    serializer_class = ProfileSerializer
    queryset = Profile.objects.all()
    permission_classes = [UnauthenticatedReadOnlyPermission]
    filterset_class = ProfileFilterSet
    # No search_fields: prefix search on email/first_name/last_name let any signed-in user
    # harvest names and emails by extending a prefix. The add-user lookup uses the exact
    # `?email=` filter instead (ProfileFilterSet).

    def create(self, request):
        raise MethodNotAllowed("POST")

    def update(self, request, pk=None):
        raise MethodNotAllowed("PUT")

    def partial_update(self, request, pk=None):
        raise MethodNotAllowed("PATCH")

    def destroy(self, request, pk=None):
        raise MethodNotAllowed("DELETE")
