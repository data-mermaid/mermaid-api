import django_filters
from django.db.models import BooleanField
from django.db.models.expressions import RawSQL
from rest_framework import serializers

from ..exceptions import check_uuid
from ..models import Project, Site
from ..permissions import AuthenticatedReadOnlyPermission
from ..utils.project import data_sharing_visible_q
from .base import (
    BaseAPIFilterSet,
    BaseAPISerializer,
    BaseApiViewSet,
    ExtendedSerializer,
    ListFilter,
    ModelNameReadOnlyField,
)
from .mixins import ProtectedResourceMixin


class SiteExtendedSerializer(ExtendedSerializer):
    project = ModelNameReadOnlyField()
    country = ModelNameReadOnlyField()
    reef_type = ModelNameReadOnlyField()
    reef_zone = ModelNameReadOnlyField()
    exposure = ModelNameReadOnlyField()
    latitude = serializers.SerializerMethodField()
    longitude = serializers.SerializerMethodField()

    class Meta:
        geo_field = "location"
        model = Site
        exclude = []

    def get_latitude(self, obj):
        if obj.location is not None:
            return obj.location.y
        return None

    def get_longitude(self, obj):
        if obj.location is not None:
            return obj.location.x
        return None


class SiteSerializer(BaseAPISerializer):
    # No SiteDuplicateCheckMixin here: this serializer's only write path is
    # create_project's bulk copy into a brand-new project, which never has
    # existing submitted data for the check's precondition to match against
    # -- it would just be dead weight on every call.
    country_name = serializers.SerializerMethodField()
    project_name = serializers.SerializerMethodField()
    reef_type_name = serializers.SerializerMethodField()
    reef_zone_name = serializers.SerializerMethodField()
    exposure_name = serializers.SerializerMethodField()

    class Meta:
        geo_field = "location"
        model = Site
        available_fields = [
            "country_name",
            "project_name",
            "reef_type_name",
            "reef_zone_name",
            "exposure_name",
        ]
        exclude = []

    def get_country_name(self, obj):
        return obj.country.name

    def get_project_name(self, obj):
        return obj.project.name

    def get_reef_type_name(self, obj):
        return obj.reef_type.name

    def get_reef_zone_name(self, obj):
        return obj.reef_zone.name

    def get_exposure_name(self, obj):
        return obj.exposure.name


class SiteFilterSet(BaseAPIFilterSet):
    project = django_filters.UUIDFilter(
        field_name="project", distinct=True, label="Associated with project"
    )

    country_id = ListFilter()
    unique = django_filters.CharFilter(method="filter_unique")
    exclude_projects = django_filters.CharFilter(method="filter_not_projects")

    class Meta:
        model = Site
        fields = [
            "project",
            "country",
            "reef_type",
            "reef_zone",
            "exposure",
            "exclude_projects",
        ]

    def filter_unique(self, queryset, name, value):
        unique_fields = (
            "name",
            "country_id",
            "reef_type_id",
            "reef_zone_id",
            "exposure_id",
            "location",
        )
        project_id = value

        group_by = ",".join(['"{}"'.format(uf) for uf in unique_fields])  # noqa: UP032

        # Group only the rows the caller may see, so a duplicate group's representative
        # (agg_sites.ids)[1] is always a visible site and never a hidden private copy.
        visible_project_ids = [str(pk) for pk in queryset.values_list("project_id", flat=True)]

        sql = """
            "site".id::text IN (
                SELECT id
                FROM (
                    SELECT (agg_sites.ids)[1] AS id, project_ids
                    FROM
                    (
                        SELECT
                            ARRAY_AGG(id::text) AS ids,
                            ARRAY_AGG(project_id::text) AS project_ids
                        FROM site
                        WHERE project_id::text = ANY(%s)
                        GROUP BY {}
                    ) AS agg_sites
                    WHERE
                        NOT(%s = ANY(agg_sites.project_ids))
                ) AS site_ids
            )
        """.format(group_by)  # noqa: UP032

        return queryset.alias(
            _is_unique_site=RawSQL(
                sql, [visible_project_ids, project_id], output_field=BooleanField()
            )
        ).filter(_is_unique_site=True)

    def filter_not_projects(self, queryset, name, value):
        value_list = [check_uuid(v.strip()) for v in value.split(",")]

        return queryset.exclude(project__in=value_list)


class SiteViewSet(ProtectedResourceMixin, BaseApiViewSet):
    model_display_name = "Site"
    serializer_class = SiteSerializer
    queryset = Site.objects.select_related(
        "project", "country", "reef_type", "reef_zone", "exposure"
    ).exclude(project__status=Project.TEST)
    permission_classes = [AuthenticatedReadOnlyPermission]
    filterset_class = SiteFilterSet
    search_fields = [
        "$name",
        "$project__name",
        "$country__name",
    ]

    def get_queryset(self):
        profile = getattr(self.request.user, "profile", None)
        return super().get_queryset().filter(data_sharing_visible_q(profile)).distinct()
