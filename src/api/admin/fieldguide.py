from django.contrib import admin, messages
from django.contrib.contenttypes.admin import GenericTabularInline
from django.db import transaction
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.html import format_html

from ..models import AttributeExternalRef, ExternalImage, Profile
from .base import BaseAdmin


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
        now = timezone.now()
        profile = _profile_for(request)
        is_review = status != AttributeExternalRef.AUTO
        if is_review and profile is None:
            self.message_user(
                request,
                f"No MERMAID profile matches your admin email ({request.user.email or 'blank'}); "
                "nothing was changed.",
                messages.ERROR,
            )
            return
        n = queryset.update(
            status=status,
            verified_by=profile if is_review else None,
            verified_on=now if is_review else None,
            updated_on=now,
            updated_by=profile,
        )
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
        now = timezone.now()
        profile = _profile_for(request)
        n = 0
        with transaction.atomic():
            for ref in queryset.filter(pending_changes__isnull=False):
                pending = ref.pending_changes
                # Keys present in pending are authoritative; null means "no longer has a value".
                if "external_id" in pending:
                    ref.external_id = pending["external_id"] or ""
                if "external_name" in pending:
                    ref.external_name = pending["external_name"] or ""
                if "notes" in pending:
                    ref.notes = pending["notes"] or ""
                if pending.get("match_type"):
                    ref.match_type = pending["match_type"]
                if "payload" in pending:
                    ref.cached_payload = pending["payload"] or {}
                ref.pending_changes = None
                ref.status = AttributeExternalRef.AUTO
                ref.verified_by = None
                ref.verified_on = None
                ref.last_synced = now
                ref.updated_by = profile
                ref.save()
                n += 1
        self.message_user(request, f"Applied upstream changes to {n} reference(s).")

    @admin.action(description="Discard upstream changes")
    def discard_pending_changes(self, request, queryset):
        n = queryset.filter(pending_changes__isnull=False).update(
            pending_changes=None, updated_on=timezone.now(), updated_by=_profile_for(request)
        )
        self.message_user(request, f"Discarded upstream changes on {n} reference(s).")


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
        n = queryset.update(
            status=status, updated_on=timezone.now(), updated_by=_profile_for(request)
        )
        self.message_user(request, f"{n} image(s) set to {status}.", messages.SUCCESS)

    @admin.action(description="Approve selected images (files download on the next fetch run)")
    def approve(self, request, queryset):
        blocked = [img.pk for img in queryset if not img.is_publishable]
        if blocked:
            self.message_user(
                request,
                f"{len(blocked)} image(s) not approved: licence not open or withdrawn upstream.",
                messages.WARNING,
            )
        self._set_status(request, queryset.exclude(pk__in=blocked), ExternalImage.APPROVED)

    @admin.action(description="Reject selected images (deletes any stored files)")
    def reject(self, request, queryset):
        with transaction.atomic():
            for img in queryset.exclude(image=""):
                img.delete_files(save=True)
            self._set_status(request, queryset, ExternalImage.REJECTED)

    @admin.action(description="Reset selected images to pending")
    def reset_to_pending(self, request, queryset):
        self._set_status(request, queryset, ExternalImage.PENDING)


class AttributeExternalRefInline(GenericTabularInline):
    model = AttributeExternalRef
    extra = 0
    fields = ("source", "external_id", "external_name", "match_type", "status", "notes")
    readonly_fields = fields
    show_change_link = True
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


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
