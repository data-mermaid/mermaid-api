from urllib.parse import urlencode

from django.contrib import admin, messages
from django.contrib.contenttypes.admin import GenericTabularInline
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import NoReverseMatch, path, reverse
from django.utils.html import format_html

from ..fieldguide import review
from ..models import (
    Annotation,
    AttributeExternalRef,
    BenthicAttribute,
    ExternalImage,
    Profile,
)
from .base import BaseAdmin

QUEUE_PAGE_SIZE = 100
QUEUE_FILTERS = ("match_type", "q")


def _profile_for(request):
    email = getattr(request.user, "email", "")
    return Profile.objects.filter(email__iexact=email).first() if email else None


def _attribute_link(obj):
    attribute = obj.attribute
    if attribute is None:
        return "-"
    try:
        url = reverse(
            f"admin:{obj.content_type.app_label}_{obj.content_type.model}_change",
            args=(obj.object_id,),
        )
    except NoReverseMatch:
        return str(attribute)
    return format_html('<a href="{}">{}</a>', url, attribute)


def _thumbnail(obj, height=80):
    # Before download this is the source's own display-size image (e.g. WoRMS thumbs ?w=700).
    src = obj.preview_url
    if not src:
        return "-"
    return format_html('<img src="{}" style="max-height:{}px;max-width:240px">', src, height)


class GenericAttributeAdminMixin:
    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("attribute")

    def save_model(self, request, obj, form, change):
        obj.updated_by = _profile_for(request) or obj.updated_by
        super().save_model(request, obj, form, change)


class PendingChangesFilter(admin.SimpleListFilter):
    title = "upstream changes"
    parameter_name = "pending"

    def lookups(self, request, model_admin):
        return (("yes", "Pending review"), ("no", "None"))

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(pending_changes__isnull=False)
        if self.value() == "no":
            return queryset.filter(pending_changes__isnull=True)
        return queryset


class FilesFilter(admin.SimpleListFilter):
    title = "files"
    parameter_name = "files"

    def lookups(self, request, model_admin):
        return (("yes", "Downloaded"), ("no", "Not downloaded"))

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.exclude(image="")
        if self.value() == "no":
            return queryset.filter(image="")
        return queryset


@admin.register(AttributeExternalRef)
class AttributeExternalRefAdmin(GenericAttributeAdminMixin, BaseAdmin):
    list_display = (
        "attribute_link",
        "content_type",
        "source",
        "external_id",
        "external_name",
        "match_type",
        "status",
        "has_pending_changes",
        "verified_by",
        "last_synced",
    )
    # attribute_link holds its own <a>, so link the change page from the external name
    list_display_links = ("external_name",)
    change_list_template = "admin/api/fieldguide/attributeexternalref_change_list.html"
    list_filter = (
        "status",
        "source",
        "match_type",
        PendingChangesFilter,
        "content_type",
    )
    search_fields = (
        "external_id",
        "external_name",
        "notes",
        "benthic_attribute__name",
        "growth_form__name",
    )
    list_select_related = ("content_type", "verified_by")
    # status changes only through the actions, so verified_by/verified_on stay consistent
    readonly_fields = ("attribute_link", "status", "verified_by", "verified_on", "last_synced")
    exportable_fields = (
        "attribute",
        "content_type",
        "source",
        "external_id",
        "external_name",
        "match_type",
        "status",
        "verified_by",
        "verified_on",
        "last_synced",
        "notes",
    )
    actions = (
        "verify",
        "reject",
        "reset_to_auto",
        "accept_pending_changes",
        "discard_pending_changes",
        *BaseAdmin.actions,
    )

    @admin.display(description="attribute")
    def attribute_link(self, obj):
        return _attribute_link(obj)

    @admin.display(boolean=True, description="pending")
    def has_pending_changes(self, obj):
        return obj.pending_changes is not None

    def _set_status(self, request, queryset, status):
        try:
            n = review.set_ref_status(queryset, status, _profile_for(request))
        except review.ReviewError as e:
            self.message_user(request, str(e), messages.ERROR)
            return
        self.message_user(request, f"{n} reference(s) set to {status}.", messages.SUCCESS)

    @admin.action(description="Verify selected references")
    def verify(self, request, queryset):
        self._set_status(request, queryset, AttributeExternalRef.VERIFIED)

    @admin.action(description="Reject selected references")
    def reject(self, request, queryset):
        self._set_status(request, queryset, AttributeExternalRef.REJECTED)

    @admin.action(description="Reset selected references to auto")
    def reset_to_auto(self, request, queryset):
        self._set_status(request, queryset, AttributeExternalRef.AUTO)

    @admin.action(description="Accept upstream changes (back to auto for re-review)")
    def accept_pending_changes(self, request, queryset):
        n = review.accept_pending_changes(queryset, _profile_for(request))
        self.message_user(request, f"Applied upstream changes to {n} reference(s).")

    @admin.action(description="Discard upstream changes")
    def discard_pending_changes(self, request, queryset):
        n = review.discard_pending_changes(queryset, _profile_for(request))
        self.message_user(request, f"Discarded upstream changes on {n} reference(s).")

    # ---- Review pages: one attribute at a time, ref and images together ----

    def get_urls(self):
        view = self.admin_site.admin_view
        return [
            path("review/", view(self.review_queue_view), name="api_fieldguide_review_queue"),
            path(
                "review/benthic/<uuid:object_id>/",
                view(self.review_benthic_view),
                name="api_fieldguide_review_benthic",
            ),
        ] + super().get_urls()

    def _check_perm(self, request):
        if not self.has_change_permission(request):
            raise PermissionDenied

    @staticmethod
    def _queue_filters(data):
        return {k: data.get(k, "") for k in QUEUE_FILTERS}

    def review_queue_view(self, request):
        self._check_perm(request)
        filters = self._queue_filters(request.GET)
        show = request.GET.get("show", "needs")
        if request.method == "POST":
            ids = set(request.POST.getlist("verify"))
            rows = [
                r
                for r in review.benthic_queue(show="all", **filters)
                if str(r.attribute.pk) in ids and r.clean
            ]
            ref_ids = [ref.pk for r in rows for ref in r.refs]
            try:
                n = review.set_ref_status(
                    AttributeExternalRef.objects.filter(pk__in=ref_ids),
                    AttributeExternalRef.VERIFIED,
                    _profile_for(request),
                )
                self.message_user(request, f"Verified {n} reference(s).", messages.SUCCESS)
            except review.ReviewError as e:
                self.message_user(request, str(e), messages.ERROR)
            return redirect(request.get_full_path())

        rows = review.benthic_queue(show=show, **filters)
        page = Paginator(rows, QUEUE_PAGE_SIZE).get_page(request.GET.get("page"))
        filter_qs = urlencode({k: v for k, v in filters.items() if v})
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Field guide review: benthic attributes",
            "page": page,
            "show": show,
            "filters": filters,
            "filter_qs": filter_qs,
            "match_types": AttributeExternalRef.MATCH_TYPES,
            "shows": (
                ("needs", "Needs review"),
                ("reviewed", "Reviewed"),
                ("unfetched", "Not fetched"),
                ("all", "All"),
            ),
            "total": len(rows),
            "clean_count": sum(1 for r in rows if r.clean),
        }
        return TemplateResponse(request, "admin/api/fieldguide/review_queue.html", context)

    def review_benthic_view(self, request, object_id):
        self._check_perm(request)
        attribute = get_object_or_404(
            BenthicAttribute.objects.select_related("parent"), pk=object_id
        )
        source = request.POST if request.method == "POST" else request.GET
        filters = self._queue_filters(source)
        filter_qs = urlencode({k: v for k, v in filters.items() if v})

        def review_url(attr):
            url = reverse("admin:api_fieldguide_review_benthic", args=(attr.pk,))
            return f"{url}?{filter_qs}" if filter_qs else url

        if request.method == "POST":
            decision = request.POST.get("decision")
            profile = _profile_for(request)
            refs = review.refs_for(attribute)
            try:
                if decision in ("verify", "reject"):
                    msg = review.review_attribute(
                        attribute, decision, request.POST.getlist("approve"), profile
                    )
                    self.message_user(request, f"{attribute}: {msg}", messages.SUCCESS)
                elif decision == "accept_changes":
                    n = review.accept_pending_changes(refs, profile)
                    self.message_user(request, f"Applied upstream changes to {n} reference(s).")
                    return redirect(review_url(attribute))
                elif decision == "discard_changes":
                    n = review.discard_pending_changes(refs, profile)
                    self.message_user(request, f"Discarded upstream changes on {n} reference(s).")
                    return redirect(review_url(attribute))
                elif decision != "skip":
                    raise review.ReviewError(f"Unknown decision {decision!r}")
            except review.ReviewError as e:
                self.message_user(request, str(e), messages.ERROR)
                return redirect(review_url(attribute))
            nxt = review.next_in_queue(attribute.pk, **filters)
            if nxt is None:
                self.message_user(request, "Nothing left to review in this queue.")
                queue = reverse("admin:api_fieldguide_review_queue")
                return redirect(f"{queue}?{filter_qs}" if filter_qs else queue)
            return redirect(review_url(nxt))

        lineage, p = [], attribute.parent
        while p is not None:
            lineage.append(p)
            p = p.parent
        refs = []
        for ref in review.refs_for(attribute).select_related("verified_by").order_by("source"):
            payload = ref.cached_payload or {}
            refs.append(
                {
                    "obj": ref,
                    "payload": payload,
                    "record": payload.get("record") or {},
                    "classification": " › ".join(
                        c.get("scientificname", "")
                        for c in payload.get("classification") or []
                        if c.get("rank") != "Superdomain"
                    ),
                    "vernaculars": ", ".join(
                        v.get("vernacular", "")
                        for v in payload.get("vernaculars") or []
                        if v.get("language_code") == "eng"
                    ),
                    "warnings": review.review_warnings(ref),
                }
            )
        images = []
        for img in review.images_for(attribute).order_by("created_on"):
            images.append(
                {
                    "obj": img,
                    "publishable": img.is_publishable,
                    "checked": img.status == ExternalImage.APPROVED
                    or (img.status == ExternalImage.PENDING and img.is_publishable),
                    "meta": img.metadata or {},
                }
            )
        points = Annotation.objects.filter(is_confirmed=True, benthic_attribute=attribute).count()
        queue_url = reverse("admin:api_fieldguide_review_queue")
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": f"Review: {attribute.name}",
            "attribute": attribute,
            "lineage": lineage,
            "regions": ", ".join(sorted(r.name for r in attribute.regions.all())),
            "points": points,
            "refs": refs,
            "images": images,
            "has_pending_changes": any(r["obj"].pending_changes is not None for r in refs),
            "only_none": bool(refs)
            and all(r["obj"].match_type == AttributeExternalRef.NONE for r in refs),
            "filters": filters,
            "queue_url": f"{queue_url}?{filter_qs}" if filter_qs else queue_url,
            "attribute_admin_url": reverse(
                "admin:api_benthicattribute_change", args=(attribute.pk,)
            ),
        }
        return TemplateResponse(request, "admin/api/fieldguide/review_attribute.html", context)


@admin.register(ExternalImage)
class ExternalImageAdmin(GenericAttributeAdminMixin, BaseAdmin):
    list_display = (
        "thumbnail",
        "attribute_link",
        "source",
        "status",
        "has_files",
        "missing_upstream",
        "licence",
        "author",
        "source_link",
        "created_on",
    )
    list_display_links = ("thumbnail",)
    list_filter = ("status", "source", "licence", FilesFilter, "content_type")
    search_fields = (
        "author",
        "credit",
        "original_url",
        "content_hash",
        "benthic_attribute__name",
        "growth_form__name",
    )
    list_select_related = ("content_type",)
    # status changes only through the actions, which handle file cleanup and licence checks
    readonly_fields = (
        "preview",
        "attribute_link",
        "status",
        "image",
        "image_screen",
        "content_hash",
    )
    exportable_fields = (
        "attribute",
        "content_type",
        "source",
        "status",
        "licence",
        "author",
        "credit",
        "source_page_url",
        "original_url",
        "content_hash",
        "created_on",
    )
    actions = ("approve", "reject", "reset_to_pending", *BaseAdmin.actions)
    list_per_page = 50

    @admin.display(boolean=True, description="files")
    def has_files(self, obj):
        return bool(obj.image)

    @admin.display(boolean=True, description="missing upstream")
    def missing_upstream(self, obj):
        return bool((obj.metadata or {}).get("missing_upstream_since"))

    @admin.display(description="image")
    def thumbnail(self, obj):
        return _thumbnail(obj)

    @admin.display(description="preview")
    def preview(self, obj):
        return _thumbnail(obj, height=480)

    @admin.display(description="attribute")
    def attribute_link(self, obj):
        return _attribute_link(obj)

    @admin.display(description="source page")
    def source_link(self, obj):
        if not obj.source_page_url:
            return "-"
        return format_html(
            '<a href="{}" target="_blank" rel="noopener noreferrer">open</a>', obj.source_page_url
        )

    def _set_status(self, request, queryset, status):
        n, blocked = review.set_image_status(queryset, status, _profile_for(request))
        if blocked:
            self.message_user(
                request,
                f"{blocked} image(s) not approved: licence not open or withdrawn upstream.",
                messages.WARNING,
            )
        self.message_user(request, f"{n} image(s) set to {status}.", messages.SUCCESS)

    @admin.action(description="Approve selected images (files download on the next fetch run)")
    def approve(self, request, queryset):
        self._set_status(request, queryset, ExternalImage.APPROVED)

    @admin.action(description="Reject selected images (deletes any stored files)")
    def reject(self, request, queryset):
        self._set_status(request, queryset, ExternalImage.REJECTED)

    @admin.action(description="Reset selected images to pending")
    def reset_to_pending(self, request, queryset):
        self._set_status(request, queryset, ExternalImage.PENDING)


class AttributeExternalRefInline(GenericTabularInline):
    model = AttributeExternalRef
    extra = 0
    fields = ("source", "external_id", "external_name", "match_type", "status", "review_link")
    readonly_fields = fields
    show_change_link = True
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="review")
    def review_link(self, obj):
        if obj.content_type.model != "benthicattribute":
            return "-"
        url = reverse("admin:api_fieldguide_review_benthic", args=(obj.object_id,))
        return format_html('<a href="{}">Review ref and images</a>', url)


class ExternalImageInline(GenericTabularInline):
    model = ExternalImage
    extra = 0
    fields = ("thumb", "source", "status", "licence", "author")
    readonly_fields = fields
    show_change_link = True
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="image")
    def thumb(self, obj):
        return _thumbnail(obj, height=60)
