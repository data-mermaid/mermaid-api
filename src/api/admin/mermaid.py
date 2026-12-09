from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Prefetch, Q
from django.http import HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html, format_html_join
from django.utils.translation import gettext_lazy as _

from ..models import (
    PROTOCOL_MAP,
    ArchivedRecord,
    AuditRecord,
    CollectRecord,
    Country,
    Current,
    Management,
    ManagementCompliance,
    ManagementParty,
    Notification,
    Observer,
    Profile,
    Project,
    ProjectProfile,
    ReefExposure,
    ReefSlope,
    ReefType,
    ReefZone,
    Region,
    RelativeDepth,
    SampleEvent,
    Site,
    Tag,
    Tide,
    Visibility,
)
from ..reports.formatters import MULTI_VALUE_SEPARATOR
from ..utils import is_uuid
from ..utils.notification import add_notification
from ..utils.project import delete_project
from .base import BaseAdmin, is_autocomplete_request


@admin.register(Project)
class ProjectAdmin(BaseAdmin):
    list_display = ("name", "status", "admin_list", "country_list", "tag_list")
    readonly_fields = ["created_by", "updated_by", "site_list"]
    exportable_fields = (
        "name",
        "status",
        "admin_list",
        "country_list",
        "tag_list",
        "data_policy_beltfish",
        "data_policy_benthiclit",
        "data_policy_benthicpit",
        "data_policy_habitatcomplexity",
        "data_policy_bleachingqc",
        "data_policy_benthicpqt",
        "data_policy_macroinvertebrate",
        "notes",
    )
    search_fields = [
        "name",
        "pk",
        "profiles__profile__email",
        "profiles__profile__id",
        "profiles__profile__first_name",
        "profiles__profile__last_name",
    ]
    list_filter = ("status", "tags")

    def admin_list(self, obj):
        return MULTI_VALUE_SEPARATOR.join(
            f"{p.profile.full_name} <{p.profile.email}>" for p in obj.admin_profiles
        )

    def country_list(self, obj):
        countries = []
        for s in obj.admin_sites:
            if s.country not in countries:
                countries.append(s.country)
        return MULTI_VALUE_SEPARATOR.join([c.name for c in countries])

    def tag_list(self, obj):
        return MULTI_VALUE_SEPARATOR.join(f"{t.name}" for t in obj.tags.all())

    tag_list.short_description = _("organizations")

    @admin.display(description=_("sites"))
    def site_list(self, obj):
        # Read-only table rather than an editable Site inline: rendering every site as
        # a form (FK selects + map widget) made this page huge and pushed project saves
        # past DATA_UPLOAD_MAX_NUMBER_FIELDS. Sites are edited via their own admin page.
        sites = obj.sites.select_related(
            "country", "reef_type", "reef_zone", "exposure", "predecessor"
        ).order_by("name")
        rows = format_html_join(
            "",
            '<tr><td><a href="{}">{}</a></td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>',
            (
                (
                    reverse("admin:api_site_change", args=[s.pk]),
                    s.name,
                    s.country.name,
                    s.reef_type.name,
                    s.reef_zone.name,
                    s.exposure.name,
                    s.predecessor.name if s.predecessor else "",
                )
                for s in sites
            ),
        )
        if not rows:
            return "-"
        return format_html(
            "<table><thead><tr><th>{}</th><th>{}</th><th>{}</th><th>{}</th><th>{}</th>"
            "<th>{}</th></tr></thead><tbody>{}</tbody></table>",
            _("name"),
            _("country"),
            _("reef type"),
            _("reef zone"),
            _("exposure"),
            _("predecessor"),
            rows,
        )

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if is_autocomplete_request(request):
            return qs
        return qs.select_related("created_by", "updated_by").prefetch_related(
            Prefetch(
                "profiles",
                queryset=ProjectProfile.objects.filter(role=ProjectProfile.ADMIN).select_related(
                    "profile"
                ),
                to_attr="admin_profiles",
            ),
            Prefetch(
                "sites",
                queryset=Site.objects.select_related("country").only(
                    "id", "project_id", "country__id", "country__name"
                ),
                to_attr="admin_sites",
            ),
            "tags",
        )

    def get_deleted_objects(self, objs, request):
        # Django's default collector treats any PROTECTed relation reachable
        # from a Project (e.g. SampleEvent.site) as fully blocking, so real
        # survey data would never reach delete_model()/delete_queryset() -
        # even though delete_project() below already resolves those
        # relations itself, atomically. Run the collector via super() so
        # perms_needed/model_count reflect cascaded models (Site, Management,
        # ProjectProfile, ...) instead of just Project, then drop its nested
        # tree and protected list: for a real project the tree can run to
        # hundreds/thousands of formatted rows (e.g. one per Site),
        # and the protected list is exactly what we're bypassing.
        #
        # Caveat: PROTECTed models (SampleEvent.site/.management) still stop
        # the collector's own recursion, so anything cascading *below*
        # SampleEvent (observations, transects, ...) is invisible to both
        # model_count and perms_needed here - same as vanilla Django admin.
        # delete_project() still deletes it; this page just can't preview or
        # permission-check that part. That's fine in practice because
        # has_delete_permission below already restricts this whole action to
        # superusers.
        _to_delete, model_count, perms_needed, _protected = super().get_deleted_objects(
            objs, request
        )
        to_delete = [str(obj) for obj in objs]
        return to_delete, model_count, perms_needed, []

    def has_delete_permission(self, request, obj=None):
        # Project deletion cascades to all of a project's survey data.
        # delete_project() resolves PROTECTed relations itself rather than
        # relying on Django's collector to block them (see get_deleted_objects
        # above), so this is the only gate left - restrict it to superusers.
        return request.user.is_superuser

    def delete_model(self, request, obj):
        # Route through the app's own deletion path (transaction + savepoint, handles
        # PROTECTed relations like images) instead of Django's raw cascade .delete(),
        # so a partial failure rolls back instead of leaving an orphaned project.
        delete_project(obj.pk)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            delete_project(obj.pk)


@admin.register(ProjectProfile)
class ProjectProfileAdmin(BaseAdmin):
    list_display = ("project", "profile", "role")
    search_fields = [
        "id",
        "project__name",
        "profile__first_name",
        "profile__last_name",
        "profile__email",
        "project__id",
        "profile__id",
    ]
    list_filter = ("role",)
    autocomplete_fields = ("project", "profile")

    def has_delete_permission(self, request, obj=None):
        # Mirrors sync push.py's admin-demotion guard. Unlocked - just decides
        # whether to show the delete UI; delete_model/delete_queryset re-check
        # atomically with locking right before the actual delete.
        if not super().has_delete_permission(request, obj):
            return False
        if obj is not None and obj.is_last_admin():
            return False
        return True

    def delete_model(self, request, obj):
        with transaction.atomic():
            if obj.is_last_admin(for_update=True):
                raise PermissionDenied("You are the last admin of this project!")
            super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        # Check the whole selected batch per project at once, not row-by-row -
        # none of the batch is deleted yet while checking, so e.g. selecting
        # both of a project's two remaining admins would pass a per-row check.
        # Track every selected pk regardless of its role here: that read is
        # unlocked, so a row that looks like a non-admin now could still be
        # concurrently promoted to ADMIN before the locked check below runs -
        # would_leave_project_without_admin is what determines actual admin
        # status safely, under lock.
        with transaction.atomic():
            selected_pks_by_project = {}
            for obj in queryset:
                selected_pks_by_project.setdefault(obj.project_id, set()).add(obj.pk)
            for project_id, excluded_pks in selected_pks_by_project.items():
                if ProjectProfile.would_leave_project_without_admin(
                    project_id, excluded_pks, for_update=True
                ):
                    raise PermissionDenied("You are the last admin of this project!")
            super().delete_queryset(request, queryset)


@admin.register(Region)
class RegionAdmin(BaseAdmin):
    list_display = ("name",)


@admin.register(Site)
class SiteAdmin(BaseAdmin):
    list_display = ("country", "name", "reef_type", "reef_zone", "exposure")
    list_display_links = ("name",)
    search_fields = ["country__name", "name"]
    list_filter = ("reef_type", "reef_zone", "exposure")
    list_select_related = ("country", "reef_type", "reef_zone", "exposure")
    raw_id_fields = ("predecessor",)
    autocomplete_fields = ("project",)
    readonly_fields = ("created_by", "updated_by")


@admin.register(Country)
class CountryAdmin(BaseAdmin):
    list_display = ("iso", "name")


@admin.register(Current)
class CurrentAdmin(BaseAdmin):
    list_display = ("val", "name")


@admin.register(ReefExposure)
class ReefExposureAdmin(BaseAdmin):
    list_display = ("val", "name")


@admin.register(ReefSlope)
class ReefSlopeAdmin(BaseAdmin):
    list_display = ("val", "name")


@admin.register(ReefType)
class ReefTypeAdmin(BaseAdmin):
    list_display = ("name",)


@admin.register(ReefZone)
class ReefZoneAdmin(BaseAdmin):
    list_display = ("name",)


@admin.register(RelativeDepth)
class RelativeDepthAdmin(BaseAdmin):
    list_display = ("name",)


@admin.register(Tide)
class TideAdmin(BaseAdmin):
    list_display = ("val", "name")


@admin.register(Visibility)
class VisibilityAdmin(BaseAdmin):
    list_display = ("val", "name")


@admin.register(Management)
class ManagementAdmin(BaseAdmin):
    list_display = (
        "name",
        "name_secondary",
        "project",
        "est_year",
        "open_access",
        "periodic_closure",
        "size_limits",
        "gear_restriction",
        "species_restriction",
        "access_restriction",
        "no_take",
    )
    readonly_fields = ("area",)
    autocomplete_fields = ("project", "predecessor")
    search_fields = ["name", "name_secondary", "project__name", "est_year"]

    def delete_view(self, request, object_id, extra_context=None):
        extra_context = extra_context or {}
        extra_context.update({"objects_that_use_label": "sample events"})

        obj = self.get_object(request, unquote(object_id))
        other_objs = Management.objects.filter(~Q(pk=obj.pk), project=obj.project)
        if other_objs.count() > 0:
            extra_context.update({"other_objs": other_objs})

        atleast_one_se = False
        collect_records = []
        sample_events = []

        crs = CollectRecord.objects.filter(data__sample_event__management=obj.pk)
        if crs.count() > 0:
            for cr in crs:
                admin_url = reverse(
                    f"admin:{SampleEvent._meta.app_label}_collectrecord_change",
                    args=(cr.pk,),
                )
                crstr = format_html('<a href="{}">{}</a>', admin_url, cr)
                collect_records.append(crstr)

        ses = SampleEvent.objects.filter(management=obj).distinct()
        if ses.count() > 0:
            atleast_one_se = True
            for se in ses:
                admin_url = reverse(
                    f"admin:{SampleEvent._meta.app_label}_{SampleEvent._meta.model_name}_change",
                    args=(se.pk,),
                )
                sestr = format_html('<a href="{}">{}</a>', admin_url, se)
                sample_events.append(sestr)

        if collect_records:
            extra_context.update({"collect_records": collect_records})
        if sample_events:
            extra_context.update({"objects_that_use": sample_events})

        # Check delete permission here: super() only enforces it after the reassignment below.
        if request.method == "POST" and self.has_delete_permission(request, obj):
            replacement_obj = request.POST.get("replacement_obj")

            # Sample events have a protected FK, so they always need a valid replacement.
            # Collect records only need one when the project has another management to
            # point them at; with no candidate (and no sample events) the delete proceeds
            # and blanks their management, as it did before this change -- otherwise a
            # management only collect records reference could never be deleted.
            needs_replacement = atleast_one_se or (crs.exists() and other_objs.exists())
            if (replacement_obj is None or replacement_obj == "") and needs_replacement:
                self.message_user(
                    request,
                    "To delete, you must select a replacement object to assign to all items "
                    "using this object.",
                    level=messages.ERROR,
                )
                # Don't fall through: super() would delete a management only collect records reference.
                return HttpResponseRedirect(request.get_full_path())

            # is_uuid first so a non-UUID replacement_obj gives this error, not a 500 from
            # the pk lookup raising ValidationError.
            if replacement_obj and (
                not is_uuid(replacement_obj)
                or not Management.objects.filter(pk=replacement_obj, project=obj.project)
                .exclude(pk=obj.pk)
                .exists()
            ):
                self.message_user(
                    request,
                    "The replacement must belong to the same project.",
                    level=messages.ERROR,
                )
                return HttpResponseRedirect(request.get_full_path())

            # One transaction, so an error in the delete rolls back the reassignment.
            with transaction.atomic():
                for cr in crs:
                    if "sample_event" in cr.data and "management" in cr.data["sample_event"]:
                        cr.data["sample_event"]["management"] = replacement_obj
                    cr.save()

                ses.update(management=replacement_obj)
                response = super().delete_view(request, object_id, extra_context)
                # On a successful delete super() redirects to the changelist. If protected
                # objects block it (e.g. a sample event created after ses.update above), it
                # re-renders the confirmation page (200) and the object survives, so roll
                # back the reassignment instead of committing it against a live management.
                if not isinstance(response, HttpResponseRedirect):
                    transaction.set_rollback(True)
                return response

        return super().delete_view(request, object_id, extra_context)


@admin.register(ManagementCompliance)
class ManagementComplianceAdmin(BaseAdmin):
    list_display = ("name",)


@admin.register(ManagementParty)
class ManagementPartyAdmin(BaseAdmin):
    list_display = ("name",)


@admin.register(SampleEvent)
class SampleEventAdmin(BaseAdmin):
    list_display = ("site", "management", "sample_date")
    list_display_links = ("site", "sample_date")
    search_fields = ["site__name", "sample_date"]
    autocomplete_fields = ("site", "management")


@admin.register(Observer)
class ObserverAdmin(BaseAdmin):
    list_display = ("profile", "transectmethod")
    autocomplete_fields = ("profile",)
    search_fields = [
        "id",
        "profile__first_name",
        "profile__last_name",
        "profile__email",
    ]


class ProtocolFilter(admin.SimpleListFilter):
    title = _("protocol")
    parameter_name = "protocol"

    def lookups(self, request, model_admin):
        return [(key, val) for key, val in PROTOCOL_MAP.items()]

    def queryset(self, request, queryset):
        if self.value() is None:
            return queryset
        return queryset.filter(data__protocol=self.value())


@admin.register(CollectRecord)
class CollectRecordAdmin(BaseAdmin):
    list_display = ("id", "protocol", "profile", "created_by")
    autocomplete_fields = ("project", "profile")
    search_fields = [
        "id",
        "project__id",
        "project__name",
        "profile__first_name",
        "profile__last_name",
        "profile__email",
    ]
    list_filter = [ProtocolFilter]

    def protocol(self, obj):
        data = obj.data or dict()
        return data.get("protocol")


@admin.register(ArchivedRecord)
class ArchivedRecordAdmin(BaseAdmin):
    list_display = ("app_label", "model", "record_pk", "project_pk")
    list_filter = ("model", "project_pk")


@admin.register(Tag)
class TagAdmin(BaseAdmin):
    list_display = ("name", "status", "updated_by")
    list_filter = ("status",)
    readonly_fields = ["created_on", "updated_on"]
    search_fields = ["name"]

    def delete_view(self, request, object_id, extra_context=None):
        obj = Tag.objects.get(pk=object_id)
        extra_context = extra_context or {}

        other_objs = Tag.objects.exclude(id=object_id).order_by("name")
        if other_objs.count() > 0:
            extra_context.update({"other_objs": other_objs})

        projects = []
        ps = Project.objects.filter(tags=obj)
        for p in ps:
            admin_url = reverse(
                f"admin:{Project._meta.app_label}_{Project._meta.model_name}_change",
                args=(p.pk,),
            )
            app_url = f"{settings.DEFAULT_DOMAIN_COLLECT}/projects/{p.pk}/project-info"
            pstr = format_html(
                '<a href="{}">{}</a> [<a href="{}" target="_blank">{}</a>]',
                admin_url,
                p,
                app_url,
                app_url,
            )
            projects.append(pstr)

        if projects:
            extra_context.update({"projects": projects})

        # Check delete permission here: super() only enforces it after the reassignment
        # below, so view-only staff could otherwise retag every project first.
        if request.method == "POST" and self.has_delete_permission(request):
            replacement_obj = request.POST.get("replacement_obj")
            # Only reassign to a real replacement tag; a None/empty/invalid value would
            # otherwise add a blank tag (p.tags.add('')) to every project.
            replacement = None
            if replacement_obj and is_uuid(replacement_obj):
                replacement = Tag.objects.filter(pk=replacement_obj).first()
            if replacement is not None:
                for p in ps:
                    p.tags.remove(obj)
                    p.tags.add(replacement)

        return super().delete_view(request, object_id, extra_context)


@admin.register(AuditRecord)
class AuditRecordAdmin(BaseAdmin):
    list_display = ("event_on", "event_type", "model", "record_id")
    autocomplete_fields = ("event_by",)


@admin.register(Notification)
class NotificationAdmin(BaseAdmin):
    list_display = ("owner", "status", "title", "created_on")
    autocomplete_fields = ("owner",)
    search_fields = ["owner__first_name", "owner__last_name", "owner__pk", "title", "status"]

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "bulk_notification/",
                self.admin_site.admin_view(self.bulk_notification_view),
                name="bulk_notification",
            )
        ]
        return custom_urls + urls

    def bulk_notification_view(self, request):
        # admin_view only checks is_staff, so enforce the Notification add permission here.
        if not self.has_add_permission(request):
            raise PermissionDenied

        template = "admin/api/notification/bulk_create_notification.html"
        opts = self.model._meta
        statuses = [s[0] for s in Notification.STATUSES]
        all_projects = Project.objects.order_by("name")
        projects = [{"id": p.id, "name": p.name} for p in all_projects]
        context = dict(
            self.admin_site.each_context(request),
            opts=opts,
            statuses=statuses,
            projects=projects,
        )

        if request.method == "POST":
            data = request.POST
            title = data.get("title") or ""
            status = data.get("status") or ""
            description = data.get("description") or ""
            project_id = data.get("project") or ""
            if title == "" or status == "" or description == "":
                messages.error(request, "Missing required input(s)")
                return TemplateResponse(request, template, context)

            notify_template = "notifications/adhoc.txt"
            form_context = {"adhoctext": description}

            profiles = Profile.objects.all()
            if project_id != "":
                project_profiles = ProjectProfile.objects.filter(
                    project_id=project_id
                ).select_related("profile")
                profiles = [p.profile for p in project_profiles]

            add_notification(title, status, notify_template, form_context, profiles)
            messages.success(request, "Notifications created")

        return TemplateResponse(request, template, context)
