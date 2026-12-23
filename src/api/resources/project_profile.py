from django.db import transaction
from django.db.models import Count, OuterRef, Subquery
from django.db.models.functions import Coalesce
from rest_framework import permissions, serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from ..models import CollectRecord, Project, ProjectProfile
from ..permissions import (
    ProjectDataAdminPermission,
    ProjectDataReadOnlyPermission,
    get_project,
    get_project_pk,
    get_project_profile,
)
from .base import BaseAPIFilterSet, BaseAPISerializer, BaseProjectApiViewSet


def can_remove_member(instance, user_profile, request):
    """A non-admin may remove only their own project membership.

    ProjectProfileMemberDeletePermission admits any member of an open project, so this rule
    is what stops a collector or read-only member from removing another member. Called from
    both the REST delete path and the sync-push delete path (apply_changes) so neither can
    bypass it. Returns True if the acting user may remove ``instance``.
    """
    acting_pp = get_project_profile(instance.project, user_profile, request=request)
    is_admin = acting_pp is not None and acting_pp.is_admin
    return is_admin or instance.profile_id == user_profile.pk


def _assert_open_for_new_member(project_id):
    """Refuse a new member on a locked project. Call inside transaction.atomic: the row
    lock keeps the project open until the membership commits."""
    project = Project.objects.select_for_update(no_key=True).get(pk=project_id)
    if not project.is_open:
        from .project import LOCKED_PROJECT_WRITE_MSG

        raise PermissionDenied(LOCKED_PROJECT_WRITE_MSG)


class ProjectProfileSerializer(BaseAPISerializer):
    profile_name = serializers.ReadOnlyField()
    is_collector = serializers.ReadOnlyField()
    is_admin = serializers.ReadOnlyField()
    email = serializers.ReadOnlyField(source="profile.email")
    num_active_sample_units = serializers.SerializerMethodField()
    picture = serializers.ReadOnlyField(source="profile.picture_url")
    num_account_connections = serializers.ReadOnlyField(source="profile.num_account_connections")

    class Meta:
        model = ProjectProfile
        exclude = []

    @transaction.atomic
    def create(self, validated_data):
        # Adding a member grants read access to private data, so block it on a locked
        # project; removal/role changes stay allowed.
        project = validated_data.get("project")
        if project is not None:
            _assert_open_for_new_member(project.pk)
        return super().create(validated_data)

    @transaction.atomic
    def update(self, instance, validated_data):
        # Swapping `profile` on an existing membership adds a different person (same read
        # access as a create), so block that when the membership's project is locked;
        # role changes stay. Key off instance.project_id (reassignment is rejected below),
        # not the incoming project, so swapping to a different open project can't dodge it.
        new_profile = validated_data.get("profile")
        if new_profile is not None and new_profile.pk != instance.profile_id:
            _assert_open_for_new_member(instance.project_id)
        return super().update(instance, validated_data)

    def get_num_active_sample_units(self, obj):
        # Annotated by ProjectProfileViewSet; count() for other instances.
        count = getattr(obj, "collect_records_count", None)
        if count is None:
            count = CollectRecord.objects.filter(
                profile_id=obj.profile_id, project_id=obj.project_id
            ).count()
        return count


class ProjectProfileFilterSet(BaseAPIFilterSet):
    class Meta:
        model = ProjectProfile
        fields = [
            "project",
            "profile",
            "role",
        ]


class ProjectProfileMemberDeletePermission(permissions.BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not user.is_authenticated:
            return False
        if request.method != "DELETE":
            return False
        pk = get_project_pk(request, view)

        project = get_project(pk, request=request)
        pp = get_project_profile(project, user.profile, request=request)
        if pp is None:
            return False
        return project.is_open


class ProjectProfileViewSet(BaseProjectApiViewSet):
    serializer_class = ProjectProfileSerializer
    queryset = (
        ProjectProfile.objects.select_related("profile")
        .prefetch_related("profile__authusers")
        .annotate(
            collect_records_count=Coalesce(
                Subquery(
                    CollectRecord.objects.filter(
                        profile_id=OuterRef("profile_id"), project_id=OuterRef("project_id")
                    )
                    .order_by()
                    .values("profile_id")
                    .annotate(count=Count("id"))
                    .values("count")
                ),
                0,
            )
        )
    )
    permission_classes = [
        ProjectDataReadOnlyPermission
        | ProjectProfileMemberDeletePermission
        | ProjectDataAdminPermission
    ]
    filterset_class = ProjectProfileFilterSet

    def perform_update(self, serializer):
        instance = serializer.instance
        # Reject moving a membership to another project, same as BaseProjectApiViewSet
        # (this viewset overrides perform_update, so the base check doesn't run). The
        # serializer's locked-project guard then only has to consider instance.project.
        new_project = serializer.validated_data.get("project")
        if new_project is not None and new_project.pk != instance.project_id:
            raise ValidationError(
                "Reassigning project data to another project not currently supported."
            )
        new_role = serializer.validated_data.get("role", instance.role)
        old_ids = (instance.profile_id, instance.project_id)
        with transaction.atomic():
            if new_role != ProjectProfile.ADMIN and instance.is_last_admin(for_update=True):
                raise ValidationError(
                    "You are the last admin of this project! Create another admin before you relinquish."
                )
            serializer.save()
        # Annotated count is stale if the member's profile/project changed.
        if (instance.profile_id, instance.project_id) != old_ids:
            instance.__dict__.pop("collect_records_count", None)

    def perform_destroy(self, instance):
        if not can_remove_member(instance, self.request.user.profile, self.request):
            raise PermissionDenied("Only a project admin can remove another member.")

        with transaction.atomic():
            if instance.is_last_admin(for_update=True):
                raise ValidationError(
                    "You are the last admin of this project! Create another admin before you relinquish."
                )
            instance.updated_by = self._set_updated_by(self.request)
            instance.delete()
