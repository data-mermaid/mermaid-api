from decimal import Decimal

import django_filters
from django.db.models import BooleanField
from django.db.models.expressions import RawSQL
from rest_framework import serializers

from ..exceptions import check_uuid
from ..models import Management, Project
from ..permissions import AuthenticatedReadOnlyPermission
from ..utils import validate_max_year
from ..utils.project import data_sharing_visible_q
from .base import (
    BaseAPIFilterSet,
    BaseAPISerializer,
    BaseApiViewSet,
    ExtendedSerializer,
    ModelNameReadOnlyField,
    NullableUUIDFilter,
)
from .mixins import ProtectedResourceMixin


def get_rules(obj):
    rules = []
    rules_map = (
        ("gear_restriction", "Gear Restriction"),
        ("no_take", "No Take"),
        ("open_access", "Open Access"),
        ("periodic_closure", "Periodic Closure"),
        ("size_limits", "Size Limits"),
        ("species_restriction", "Species Restriction"),
        ("access_restriction", "Access Restriction"),
    )

    for field, display in rules_map:
        if getattr(obj, field) is True:
            rules.append(display)

    return ",".join(rules)


class ManagementRulesMixin:
    """Shared `rules` field for the plain (/managements/), project-nested
    (/projects/<id>/managements/), and extended (nested-in-sample-event)
    Management serializers, so the three stay in sync instead of drifting
    independently.

    Injected via get_fields() rather than declared as a normal class-level
    field: DRF's SerializerMetaclass only collects declared fields from
    bases that have themselves already been processed by that metaclass,
    and this is a plain mixin, so a class-level Field here would silently
    never make it into `_declared_fields` (see the identical note on
    _DuplicateCheckMixin in mixins.py).
    """

    def get_fields(self):
        fields = super().get_fields()
        fields["rules"] = serializers.SerializerMethodField(source="get_rules")
        return fields

    def get_rules(self, obj):
        return get_rules(obj)


class ManagementExtendedSerializer(ManagementRulesMixin, ExtendedSerializer):
    project = ModelNameReadOnlyField()
    compliance = ModelNameReadOnlyField()
    parties = serializers.ListField(source="parties.all", child=ModelNameReadOnlyField())

    class Meta:
        geo_field = "boundary"
        model = Management
        exclude = []


class ManagementSerializer(ManagementRulesMixin, BaseAPISerializer):
    # No ManagementDuplicateCheckMixin here: this serializer's only write
    # path is create_project's bulk copy into a brand-new project, which
    # never has existing submitted data for the check's precondition to
    # match against -- it would just be dead weight on every call.
    project_name = serializers.SerializerMethodField()
    size = serializers.DecimalField(
        max_digits=12,
        decimal_places=3,
        coerce_to_string=False,
        allow_null=True,
        required=False,
        min_value=Decimal("0.001"),
    )

    class Meta:
        geo_field = "boundary"
        model = Management
        exclude = []
        additional_fields = ["rules", "project_name"]

    def get_project_name(self, obj):
        return obj.project.name

    def validate_est_year(self, value):
        if value is None:
            return value

        if value < 0:
            raise serializers.ValidationError("Year must be a positive integer")

        validate_max_year(value)
        return value


class ManagementFilterSet(BaseAPIFilterSet):
    project = django_filters.UUIDFilter(
        field_name="sampleevent__site__project", distinct=True, label="Associated with project"
    )
    predecessor = NullableUUIDFilter(field_name="predecessor")
    compliance = NullableUUIDFilter(field_name="compliance")
    est_year = django_filters.RangeFilter(field_name="est_year")

    unique = django_filters.CharFilter(method="filter_unique")
    exclude_projects = django_filters.CharFilter(method="filter_not_projects")

    class Meta:
        model = Management
        fields = [
            "project",
            "predecessor",
            "parties",
            "compliance",
            "est_year",
            "no_take",
            "periodic_closure",
            "open_access",
            "size_limits",
            "gear_restriction",
            "species_restriction",
            "access_restriction",
            "unique",
            "exclude_projects",
        ]

    def filter_unique(self, queryset, name, value):
        unique_fields = (
            "name",
            "name_secondary",
            "parties",
            "compliance_id",
            "est_year",
            "boundary",
            "size",
            "no_take",
            "periodic_closure",
            "open_access",
            "size_limits",
            "gear_restriction",
            "species_restriction",
            "access_restriction",
        )
        project_id = value
        group_by = ",".join(['"{}"'.format(uf) for uf in unique_fields])  # noqa: UP032

        # Group only the rows the caller may see, so a duplicate group's representative
        # (agg_managements.ids)[1] is always a visible regime, never a hidden private copy.
        visible_project_ids = [str(pk) for pk in queryset.values_list("project_id", flat=True)]

        sql = """
            "management".id::text IN (
                SELECT id
                FROM (
                    SELECT (agg_managements.ids)[1] AS id, project_ids
                    FROM
                    (
                        SELECT
                            ARRAY_AGG(id::text) AS ids,
                            ARRAY_AGG(project_id::text) AS project_ids
                        FROM
                            management
                        LEFT JOIN
                            (
                                SELECT array_to_string(ARRAY_AGG(management_party.name ORDER BY management_party.name), ',') AS parties, management_parties.management_id
                                FROM
                                    management_party
                                INNER JOIN
                                    management_parties
                                ON (management_parties.managementparty_id = management_party.id)

                                GROUP BY
                                    management_parties.management_id
                            ) AS mgmt_parties
                        ON (mgmt_parties.management_id = management.id)
                        WHERE management.project_id::text = ANY(%s)
                        GROUP BY {}
                    ) AS agg_managements
                    WHERE
                        NOT(%s = ANY(agg_managements.project_ids))
                ) AS management_ids
            )
        """.format(group_by)  # noqa: UP032

        return queryset.alias(
            _is_unique_management=RawSQL(
                sql, [visible_project_ids, project_id], output_field=BooleanField()
            )
        ).filter(_is_unique_management=True)

    def filter_not_projects(self, queryset, name, value):
        value_list = [check_uuid(v.strip()) for v in value.split(",")]
        return queryset.exclude(project__in=value_list)


class ManagementViewSet(ProtectedResourceMixin, BaseApiViewSet):
    model_display_name = "Management Regime"
    serializer_class = ManagementSerializer
    queryset = Management.objects.exclude(project__status=Project.TEST)
    permission_classes = [AuthenticatedReadOnlyPermission]
    filterset_class = ManagementFilterSet
    search_fields = ["$name", "$name_secondary", "$project__name", "$est_year"]

    def get_queryset(self):
        profile = getattr(self.request.user, "profile", None)
        return super().get_queryset().filter(data_sharing_visible_q(profile)).distinct()
