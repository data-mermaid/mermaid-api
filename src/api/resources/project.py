import logging

import django_filters
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import JSONField, OuterRef, Prefetch, Subquery
from django.db.models.expressions import RawSQL
from psycopg.errors import UniqueViolation
from rest_framework import exceptions, permissions, serializers, status
from rest_framework.decorators import action
from rest_framework.response import Response

from ..auth_backends import AnonymousJWTAuthentication
from ..exceptions import check_uuid
from ..models import (
    CollectRecord,
    Management,
    Profile,
    Project,
    ProjectProfile,
    SampleEvent,
    Site,
    Tag,
    TransectMethod,
)
from ..notifications import notify_crs_transferred
from ..permissions import (
    ProjectDataAdminPermission,
    ProjectDataPermission,
    UnauthenticatedReadOnlyPermission,
    get_project,
    get_project_pk,
    get_project_profile,
)
from ..reports.fields import ReportField, ReportMethodField
from ..reports.formatters import MULTI_VALUE_SEPARATOR, to_data_policy, to_str, to_yesno
from ..reports.report_serializer import ReportSerializer
from ..utils import (
    delete_instance_and_related_objects,
    get_extent,
    get_subclasses,
    normalize_email,
    to_uuid,
    truthy,
)
from ..utils.notification import suppress_all_notifications
from ..utils.project import (
    ImageCopyError,
    citation_retrieved_text,
    collect_project_pqt_image_ids,
    copy_project_and_resources,
    create_collecting_summary,
    create_submitted_summary,
    default_citation,
    delete_collected_pqt_images,
    delete_project,
    email_members_of_new_project,
    get_profiles,
    suggested_citation,
)
from ..utils.q import submit_job
from ..utils.replace import replace_collect_record_owner, replace_sampleunit_objs
from .base import (
    BaseAPIFilterSet,
    BaseAPISerializer,
    BaseApiViewSet,
    BaseInFilter,
    TagField,
)
from .management import ManagementSerializer
from .mixins import DynamicFieldsMixin, OrFilterSetMixin
from .project_profile import ProjectProfileSerializer
from .site import SiteSerializer

logger = logging.getLogger(__name__)


class BaseProjectSerializer(DynamicFieldsMixin, BaseAPISerializer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cached_profiles = {}

    countries = serializers.SerializerMethodField()
    num_sites = serializers.SerializerMethodField()
    num_active_sample_units = serializers.SerializerMethodField()
    num_sample_units = serializers.SerializerMethodField()
    tags = serializers.ListField(source="tags.all", child=TagField(), required=False)
    members = serializers.SerializerMethodField()
    project_admins = serializers.SerializerMethodField()
    default_citation = serializers.SerializerMethodField()
    suggested_citation = serializers.SerializerMethodField()
    citation_retrieved_text = serializers.SerializerMethodField()
    bbox = serializers.SerializerMethodField()

    class Meta:
        model = Project
        exclude = []
        hidden_fields = ["default_citation", "user_citation", "citation_retrieved_text"]
        additional_fields = ["countries", "num_sites", "bbox"]

    def _get_profiles(self, obj):
        project_id = str(obj.id)
        if project_id not in self._cached_profiles or self._cached_profiles[project_id] is None:
            # Prefetched by ProjectViewSet, in get_profiles() order.
            profiles = getattr(obj, "profiles_by_name", None)
            if profiles is None:
                profiles = get_profiles(obj)
            self._cached_profiles[project_id] = profiles
        return self._cached_profiles[project_id]

    def get_citation_retrieved_text(self, obj):
        return citation_retrieved_text(obj.name)

    def get_default_citation(self, obj):
        profiles = self._get_profiles(obj)
        return default_citation(obj, profiles)

    def get_suggested_citation(self, obj):
        profiles = self._get_profiles(obj)
        return f"{suggested_citation(obj, profiles)} {citation_retrieved_text(obj.name)}"

    def get_countries(self, obj):
        sites = obj.sites.all()
        return sorted(list(set([s.country.name for s in sites if s.country is not None])))

    def get_num_sites(self, obj):
        # len() over the prefetched set; .count() would issue a fresh query per project
        return len(obj.sites.all())

    def get_members(self, obj):
        profiles = self._get_profiles(obj)
        return [pp.profile_id for pp in profiles]

    def get_project_admins(self, obj):
        # iterate the prefetched profiles (in name order); .filter() would bypass the cache
        return [
            {"id": str(pp.profile.id), "name": pp.profile.full_name}
            for pp in self._get_profiles(obj)
            if pp.role == ProjectProfile.ADMIN
        ]

    def get_num_active_sample_units(self, obj):
        # Use the DB-level annotation from the list/retrieve queryset (no N+1).
        # Falls back to a count() when the serializer is given a non-annotated
        # instance (e.g. copy_project / create_project responses).
        count = getattr(obj, "collect_records_count", None)
        if count is None:
            count = obj.collect_records.count()
        return count

    def get_num_sample_units(self, obj):
        num_sample_units = getattr(obj, "num_sample_units", None)
        return num_sample_units if num_sample_units is not None else 0

    def get_bbox(self, obj):
        extent = getattr(obj, "extent", None)
        return get_extent(extent)


class ProjectSerializer(BaseProjectSerializer):
    @transaction.atomic()
    def create(self, validated_data):
        p = super().create(validated_data)
        request = self.context.get("request")
        pp = ProjectProfile(project=p, profile=request.user.profile, role=ProjectProfile.ADMIN)
        pp.save()
        return p

    @transaction.atomic
    def update(self, instance, validated_data):
        # In the serializer so it covers REST and sync push. Re-read under a row lock so a
        # concurrent lock (OPEN -> LOCKED) committed after get_object() is still seen here.
        # Locking still works: the row is open while being locked; unlocking is a staff action.
        loaded = instance
        instance = Project.objects.select_for_update().get(pk=loaded.pk)
        if not instance.is_open:
            raise exceptions.PermissionDenied(LOCKED_PROJECT_WRITE_MSG)
        # Keep the view queryset's annotations (num_sample_units, extent...) for the response.
        for name, value in vars(loaded).items():
            instance.__dict__.setdefault(name, value)

        request = self.context.get("request")
        profile = request.user.profile

        tags_data = []
        if "tags" in validated_data:
            tags_data = validated_data["tags"].get("all") or []
            del validated_data["tags"]
        instance = super().update(instance, validated_data)

        # Pre-create any missing tags with created_by/updated_by, ensuring post-save signal triggers email
        tag_names = [t.name for t in tags_data]
        existing_tags = Tag.objects.filter(name__in=tag_names)
        existing_names = set(t.name for t in existing_tags)
        for name in tag_names:
            if name not in existing_names:
                tag = Tag(name=name, created_by=profile, updated_by=profile)
                tag.save()

        # all tags now exist and have metadata
        instance.tags.set(tag_names)
        return instance


class ProjectCSVSerializer(ReportSerializer, BaseProjectSerializer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cached_profiles = {}

    fields = [
        ReportField("name", "Project Name"),
        ReportMethodField("get_num_sites", "Number of Sites"),
        ReportMethodField("get_num_sample_units", "Number of Sample Units"),
        ReportMethodField("get_tags", "Organizations"),
        ReportField("data_policy_beltfish", "Beltfish Data Policy", to_data_policy),
        ReportField("data_policy_benthiclit", "Benthic LIT Data Policy", to_data_policy),
        ReportField("data_policy_benthicpit", "Benthic PIT Data Policy", to_data_policy),
        ReportField(
            "data_policy_habitatcomplexity", "Habitat Complexity Data Policy", to_data_policy
        ),
        ReportField("data_policy_bleachingqc", "Bleaching QC Data Policy", to_data_policy),
        ReportField("data_policy_benthicpqt", "Benthic PQT Data Policy", to_data_policy),
        ReportField(
            "data_policy_macroinvertebrate", "Macroinvertebrate Data Policy", to_data_policy
        ),
        ReportField("includes_gfcr", "Includes GFCR", to_yesno),
        ReportField("notes", "Notes"),
        ReportMethodField("get_suggested_citation", "Suggested Citation"),
        ReportMethodField("get_project_admins_csv", "Project Admins"),
        ReportMethodField("get_contact_link", "Contact link"),
        ReportField("id", "Project Id", to_str),
    ]

    def get_tags(self, obj):
        tags = obj.tags.all().values_list("name", flat=True)
        if tags:
            return MULTI_VALUE_SEPARATOR.join(tags)
        return ""

    def get_project_admins_csv(self, obj):
        admins = super().get_project_admins(obj)
        return MULTI_VALUE_SEPARATOR.join([admin["name"] for admin in admins])

    def get_contact_link(self, obj):
        return f"{settings.DEFAULT_DOMAIN_MARKETING}/contact-project?project_id={obj.id}"


class ProjectFilterSet(BaseAPIFilterSet, OrFilterSetMixin):
    name = BaseInFilter(method="char_lookup")
    tags = django_filters.CharFilter(distinct=True, method="filter_tags")
    country = BaseInFilter(method="site_country")

    class Meta:
        model = Project
        exclude = []
        filter_overrides = {
            JSONField: {
                "filter_class": django_filters.CharFilter,
                "extra": lambda f: {
                    "lookup_expr": "icontains",
                },
            }
        }

    def filter_tags(self, queryset, name, value):
        values = [v.strip() for v in value.split(",")]
        return queryset.filter(tags__name__in=values)

    def site_country(self, queryset, name, value):
        return self.char_lookup(queryset, "sites__country__name", value)


class ProjectAuthenticatedUserPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if user.is_authenticated is False:
            return False
        elif request.method in permissions.SAFE_METHODS or request.method == "POST":
            return True
        elif hasattr(view, "action_map") and "put" in view.action_map:
            action = view.action_map["put"]
            if action in ("find_and_replace_sites", "find_and_replace_managements"):
                pk = get_project_pk(request, view)
                project = get_project(pk, request=request)
                pp = get_project_profile(project, user.profile, request=request)
                if pp is None:
                    return False
                return pp.role > ProjectProfile.READONLY

        return False


def annotate_num_sample_units(qs):
    project_table = Project._meta.db_table
    site_table = Site._meta.db_table
    sample_event_table = SampleEvent._meta.db_table
    counts = []
    for method_cls in get_subclasses(TransectMethod):
        su_field = method_cls._meta.get_field(method_cls.sample_unit_field())
        counts.append(
            f"""
                    SELECT COUNT(*) as su_count
                    FROM {method_cls._meta.db_table} t
                    JOIN {su_field.related_model._meta.db_table} su ON t.{su_field.column} = su.id
                    JOIN {sample_event_table} se ON su.sample_event_id = se.id
                    JOIN {site_table} ON se.site_id = {site_table}.id
                    WHERE {site_table}.project_id = {project_table}.id"""
        )
    sample_unit_counts = "\n\n                    UNION ALL\n".join(counts)

    return qs.annotate(
        num_sample_units=RawSQL(
            f"""
            (
                WITH sample_unit_counts AS ({sample_unit_counts}
                )
                SELECT COALESCE(SUM(su_count), 0)
                FROM sample_unit_counts
            )
            """,
            [],
        )
    )


LOCKED_PROJECT_WRITE_MSG = "This project is locked. Contact MERMAID support to unlock it."


class ProjectViewSet(BaseApiViewSet):
    serializer_class = ProjectSerializer
    permission_classes = [
        UnauthenticatedReadOnlyPermission
        | ProjectAuthenticatedUserPermission
        | ProjectDataAdminPermission
    ]
    method_authentication_classes = {"GET": [AnonymousJWTAuthentication]}
    filterset_class = ProjectFilterSet
    search_fields = ["$name", "$sites__country__name"]

    def _assert_project_not_locked(self, project_pk):
        # For custom write actions that bypass ProjectSerializer.update. Call inside
        # transaction.atomic: the row lock keeps the project open until the write commits.
        # Skip a malformed pk (rejected downstream) so the lookup can't 500.
        if to_uuid(project_pk) is None:
            return
        project = Project.objects.select_for_update(no_key=True).filter(pk=project_pk).first()
        if project is not None and not project.is_open:
            raise exceptions.PermissionDenied(LOCKED_PROJECT_WRITE_MSG)

    def get_queryset(self):
        site_table = Site._meta.db_table
        project_table = Project._meta.db_table
        collect_record_table = CollectRecord._meta.db_table

        qs = (
            Project.objects.select_related(
                "created_by",
                "updated_by",
            )
            .prefetch_related(
                # get_countries and get_num_sites only need the country name and row count
                Prefetch(
                    "sites",
                    queryset=Site.objects.only("id", "project_id", "country_id").select_related(
                        "country"
                    ),
                ),
                "tags",
                # the only profiles prefetch: members, admins and citations all read it
                Prefetch(
                    "profiles",
                    queryset=ProjectProfile.objects.select_related("profile").order_by(
                        "profile__last_name", "profile__first_name"
                    ),
                    to_attr="profiles_by_name",
                ),
            )
            .annotate(
                # read by default_citation()
                latest_sample_date=Subquery(
                    SampleEvent.objects.filter(site__project=OuterRef("pk"))
                    .order_by("-sample_date")
                    .values("sample_date")[:1]
                ),
                # need to cast to text to avoid box2d equality operator error
                extent=RawSQL(
                    f"""
                    (
                        SELECT ST_Extent({site_table}.location)::text
                        FROM {site_table}
                        WHERE {site_table}.project_id = {project_table}.id
                    )
                    """,
                    [],
                ),
                # count collect records at the DB to avoid an N+1 count() per project
                # (correlated subquery, like extent — no GROUP BY on the main query)
                collect_records_count=RawSQL(
                    f"""
                    (
                        SELECT COUNT(*)
                        FROM {collect_record_table}
                        WHERE {collect_record_table}.project_id = {project_table}.id
                    )
                    """,
                    [],
                ),
            )
            .order_by("name")
        )
        qs = annotate_num_sample_units(qs)
        user = self.request.user
        show_all = "showall" in self.request.query_params and self.request.method in (
            "GET",
            "HEAD",
            "OPTIONS",
        )

        if show_all is True:
            return qs.all()

        if user is None or user.is_authenticated is False:
            return qs.none()
        else:
            profile = user.profile
            return qs.filter(profiles__profile=profile)

    @transaction.atomic
    @action(
        detail=False,
        methods=["post"],
        permission_classes=[ProjectAuthenticatedUserPermission],
    )
    def create_project(self, request):
        has_validation_errors = False
        validation_errors = {}
        data = request.data
        context = {"request": request}
        save_point_id = transaction.savepoint()

        project_data = data.get("project")
        profiles_data = data.get("profiles") or []
        sites_data = data.get("sites") or []
        managements_data = data.get("managements") or []
        tags_data = data.get("tags") or []

        if project_data is None:
            transaction.savepoint_rollback(save_point_id)
            raise exceptions.ParseError("No project data specified")

        # Save Project
        project_data["id"] = None
        project_serializer = ProjectSerializer(data=project_data, context=context)
        if project_serializer.is_valid() is False:
            errors = {"Project": project_serializer.errors}
            raise exceptions.ParseError(errors)

        project = project_serializer.save()

        # Save Project Profiles
        for profile_data in profiles_data:
            data = dict(
                id=None,
                project=project.pk,
                profile=profile_data.get("profile"),
                role=profile_data.get("role"),
            )
            pp_serializer = ProjectProfileSerializer(data=data, context=context)
            if pp_serializer.is_valid() is False:
                validation_errors["Users"] = pp_serializer.errors
                has_validation_errors = True
            else:
                pp_serializer.save()

        # Save Sites
        for site_data in sites_data:
            site_data["predecessor"] = site_data["id"]
            site_data["project"] = project.pk
            site_data["id"] = None
            site_serializer = SiteSerializer(data=site_data, context=context)
            if site_serializer.is_valid() is False:
                validation_errors["Sites"] = site_serializer.errors
                has_validation_errors = True
            else:
                site_serializer.save()

        # Save Managements
        for management_data in managements_data:
            management_data["predecessor"] = management_data["id"]
            management_data["project"] = project.pk
            management_data["id"] = None
            mgmt_serializer = ManagementSerializer(data=management_data, context=context)
            if mgmt_serializer.is_valid() is False:
                validation_errors["Management Regimes"] = mgmt_serializer.errors
                has_validation_errors = True
            else:
                mgmt_serializer.save()

        project.tags.add(*tags_data)

        if has_validation_errors is True:
            transaction.savepoint_rollback(save_point_id)
            raise exceptions.ParseError(validation_errors)

        transaction.savepoint_commit(save_point_id)
        return Response(project_serializer.data)

    @action(
        detail=False,
        methods=["post"],
        permission_classes=[ProjectAuthenticatedUserPermission],
    )
    def create_demo(self, request):
        with suppress_all_notifications():
            # Delete any existing demo project for this user instead of rejecting.
            # select_for_update() ensures we wait for any in-progress async delete to finish:
            # if the row is locked by the async worker, we block until it commits (row gone),
            # and if it hasn't started, we lock the row and delete it here (async job will no-op).
            with transaction.atomic():
                existing_demo = (
                    Project.objects.select_for_update()
                    .filter(created_by=request.user.profile, is_demo=True)
                    .first()
                )
                if existing_demo:
                    # Collect PQT image IDs before the cascade-delete removes the
                    # ObsBenthicPhotoQuadrat rows that link back to them.
                    pqt_image_ids = collect_project_pqt_image_ids(existing_demo)
                    delete_instance_and_related_objects(existing_demo)
                    # Now that ObsBenthicPhotoQuadrat rows are gone (PROTECT lifted),
                    # delete the orphaned Image records and schedule S3 cleanup.
                    delete_collected_pqt_images(pqt_image_ids)

            tries = 0
            profile = request.user.profile
            project_name = f"Demo - {profile.full_name}"
            while True:
                if not Project.objects.filter(name=project_name).exists():
                    break
                tries += 1
                project_name = f"Demo - {profile.full_name} ({tries})"
                if tries == 1_000_000:
                    raise exceptions.APIException(
                        detail="Could not generate unique demo project name"
                    )

            request.data["original_project_id"] = settings.DEMO_PROJECT_ID
            request.data["notify_users"] = False
            request.data["new_project_name"] = project_name
            try:
                return self.copy_project(request)
            except IntegrityError:
                # A concurrent create_demo request already committed a demo for this user; return it.
                demo = Project.objects.filter(created_by=profile, is_demo=True).first()
                if demo:
                    context = {"request": request}
                    return Response(ProjectSerializer(instance=demo, context=context).data)
                # No demo found means this was a real copy failure, not a concurrency race.
                raise

    @action(
        detail=False,
        methods=["post"],
        permission_classes=[ProjectAuthenticatedUserPermission],
    )
    def copy_project(self, request):
        """
        Payload schema:

        {
            "new_project_name": [string] New project name
            "original_project_id": [string] Project id to copy
            "notify_users": [boolean] Sends email to all members of new project. (defaults: false)
        }

        """

        profile = request.user.profile

        data = request.data
        try:
            new_project_name = data["new_project_name"]
        except KeyError as e:
            raise exceptions.ParseError(detail="'new_project_name' is required") from e

        existing_named_projects = Project.objects.filter(name=new_project_name)
        if existing_named_projects.count() > 0:
            raise exceptions.ValidationError({"new_project_name": "Project name already exists"})

        try:
            original_project_id = data["original_project_id"]
            if original_project_id and str(original_project_id).strip() != "":
                check_uuid(original_project_id)

            requested_id = to_uuid(original_project_id)
            if requested_id is not None and requested_id == to_uuid(settings.DEMO_PROJECT_ID):
                original_project = Project.objects.get(id=settings.DEMO_PROJECT_ID)
            else:
                original_project = ProjectProfile.objects.get(
                    project_id=original_project_id, profile=profile
                ).project
        except KeyError as e:
            raise exceptions.ParseError(detail="'original_project_id' is required") from e
        except ProjectProfile.DoesNotExist as not_exist_err:
            raise exceptions.ParseError(
                detail="Original project does not exist or you are not a member"
            ) from not_exist_err
        except Project.DoesNotExist as demo_project_not_exist_err:
            raise exceptions.ParseError(
                detail="Demo project does not exist"
            ) from demo_project_not_exist_err

        notify_users = truthy(data.get("notify_users"))

        try:
            new_project = copy_project_and_resources(
                owner_profile=profile,
                new_project_name=new_project_name,
                original_project=original_project,
            )

            if notify_users:
                email_members_of_new_project(new_project, profile)

            context = {"request": request}
            project_serializer = ProjectSerializer(instance=new_project, context=context)
            return Response(project_serializer.data)
        except ImageCopyError as err:
            raise exceptions.ValidationError(detail=str(err)) from err
        except IntegrityError:
            raise
        except Exception as err:
            print(err)
            raise exceptions.APIException(detail=f"[{type(err).__name__}] Copying project") from err

    @transaction.atomic
    def _find_and_replace_objs(self, request, pk, obj_cls, field, *args, **kwargs):
        project_id = pk
        qp_find_obj_ids = request.data.get("find")
        qp_replace_obj_id = request.data.get("replace")

        if qp_find_obj_ids is None:
            raise exceptions.ValidationError("'find' is required", code=400)

        if qp_replace_obj_id is None:
            raise exceptions.ValidationError("'replace' is required", code=400)

        self._assert_project_not_locked(project_id)

        # Validate before the broad except below so bad input is a 400, not a 500. A replace
        # id in find would make replace_sampleunit_objs delete the replacement.
        if not isinstance(qp_find_obj_ids, list):
            raise exceptions.ValidationError("'find' must be a list", code=400)
        check_uuid(qp_replace_obj_id)
        for find_obj_id in qp_find_obj_ids:
            check_uuid(find_obj_id)
        if qp_replace_obj_id in qp_find_obj_ids:
            raise exceptions.ValidationError(
                f"'replace' {field} cannot also appear in 'find'", code=400
            )

        profile = request.user.profile
        with transaction.atomic():
            sid = transaction.savepoint()
            try:
                replace_obj = obj_cls.objects.get(id=qp_replace_obj_id, project__id=project_id)
                find_objs = obj_cls.objects.filter(id__in=qp_find_obj_ids, project__id=project_id)
                results = replace_sampleunit_objs(find_objs, replace_obj, field, profile)
                transaction.savepoint_commit(sid)
            except obj_cls.DoesNotExist:
                msg = f"Replace {field} {qp_replace_obj_id} does not exist"
                logger.error(msg)
                transaction.savepoint_rollback(sid)
                raise exceptions.ValidationError(msg, code=400)
            except Exception as err:
                logger.error(err)
                transaction.savepoint_rollback(sid)
                return Response(f"Unknown error while replacing {field}s", status=500)

        return Response(results)

    @action(detail=True, methods=["put"])
    def find_and_replace_managements(self, request, pk, *args, **kwargs):
        return self._find_and_replace_objs(request, pk, Management, "management", *args, **kwargs)

    @action(detail=True, methods=["put"])
    def find_and_replace_sites(self, request, pk, *args, **kwargs):
        return self._find_and_replace_objs(request, pk, Site, "site", *args, **kwargs)

    def _get_profile(self, project_id, profile_id):
        try:
            return ProjectProfile.objects.get(project_id=project_id, profile_id=profile_id).profile
        except ProjectProfile.DoesNotExist:
            msg = f"[{profile_id}] Profile does not exist in project"
            logger.error(f"Profile {profile_id} does not exist in project {project_id}")
            raise exceptions.ValidationError(msg, code=400)

    @transaction.atomic
    @action(detail=True, methods=["put"])
    def transfer_sample_units(self, request, pk, *args, **kwargs):
        try:
            project_id = check_uuid(pk)
            # Row lock: keeps the project open until the transfer commits.
            project = Project.objects.select_for_update(no_key=True).get(pk=project_id)
        except (exceptions.ParseError, Project.DoesNotExist):
            raise exceptions.ValidationError("Invalid or nonexistent project", code=400)

        if not project.is_open:
            raise exceptions.PermissionDenied(LOCKED_PROJECT_WRITE_MSG)

        qp_to_profile_id = request.data.get("to_profile")
        qp_from_profile_id = request.data.get("from_profile")

        if qp_to_profile_id is None:
            raise exceptions.ValidationError("'to_profile' is required", code=400)

        if qp_from_profile_id is None:
            raise exceptions.ValidationError("'from_profile' is required", code=400)

        from_profile = self._get_profile(project_id, qp_from_profile_id)
        to_profile = self._get_profile(project_id, qp_to_profile_id)

        profile = request.user.profile
        with transaction.atomic():
            sid = transaction.savepoint()
            try:
                num_transferred = replace_collect_record_owner(
                    project_id, from_profile, to_profile, profile
                )
                transaction.savepoint_commit(sid)
                notify_crs_transferred(project, from_profile, to_profile, profile)
            except Exception as err:
                logger.error(err)
                transaction.savepoint_rollback(sid)
                raise Response("Unknown error while replacing sites", status=500)

        return Response({"num_collect_records_transferred": num_transferred})

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        submit_job(0, True, delete_project, instance.pk)

        return Response(
            data="Project has been flagged for deletion",
            status=status.HTTP_202_ACCEPTED,
        )

    @transaction.atomic
    @action(
        detail=True,
        methods=["post"],
        permission_classes=[ProjectDataAdminPermission],
    )
    def add_profile(self, request, pk, *args, **kwargs):
        # Removing members and changing roles stay available on a locked project, but
        # adding a member grants read access to private data, so that is blocked.
        self._assert_project_not_locked(pk)
        email = normalize_email(request.data.get("email"))
        if not email:
            raise exceptions.ValidationError(detail={"email": "Email is required"})
        try:
            validate_email(email)
        except DjangoValidationError:
            raise exceptions.ValidationError(detail={"email": "Enter a valid email address"})

        email = email.lower()

        try:
            role = int(request.data.get("role"))
        except (TypeError, ValueError):
            role = ProjectProfile.COLLECTOR

        admin_profile = request.user.profile

        profile, _ = Profile.objects.get_or_create(email=email)

        try:
            project_profile, created = ProjectProfile.objects.get_or_create(
                project_id=pk,
                profile=profile,
                role=role,
                created_by=admin_profile,
                updated_by=admin_profile,
            )
            if not created:
                raise exceptions.ValidationError(
                    detail={"email": "Profile has already been added to project"}
                )
        except IntegrityError as ie:
            if isinstance(ie.__cause__, UniqueViolation):
                raise exceptions.ValidationError(
                    detail={"email": "Profile has already been added to project"}
                )
            raise

        return Response(ProjectProfileSerializer(instance=project_profile).data)

    @action(
        detail=True,
        methods=["get"],
        permission_classes=[ProjectDataPermission],
    )
    def summary(self, request, pk, *args, **kwargs):
        project = Project.objects.prefetch_related("sites", "profiles", "collect_records").get(
            id=pk
        )
        summary = {
            "name": project.name,
            "site_collecting_summary": {},
            "site_submitted_summary": {},
        }
        protocols = []

        collecting_protocols, site_collecting_summary = create_collecting_summary(project)
        summary["site_collecting_summary"] = site_collecting_summary
        protocols.extend(collecting_protocols)

        submitted_protocols, site_submitted_summary = create_submitted_summary(project)
        summary["site_submitted_summary"] = site_submitted_summary
        protocols.extend(submitted_protocols)

        summary["protocols"] = sorted(set(protocols))
        return Response(summary)
