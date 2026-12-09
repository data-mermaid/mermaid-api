import sys
import warnings

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError, Q
from django.template.defaultfilters import pluralize
from django.utils.functional import cached_property
from rest_framework import exceptions, serializers, status
from rest_framework.decorators import action
from rest_framework.response import Response

from ..exceptions import check_uuid
from ..models import AuditRecord, ProjectProfile
from ..notifications import notify_cr_owners_site_mr_deleted
from ..permissions import ProjectDataAdminPermission, ProjectNotLockedWritePermission
from ..signals.classification import post_edit
from ..utils import get_protected_related_objects, is_uuid, truthy
from ..utils.duplicates import (
    NOT_UNIQUE_SITE_CODE,
    SIMILAR_NAME_CODE,
    find_duplicate_managements,
    find_duplicate_sites,
)
from ..utils.sample_unit_methods import create_audit_record, edit_transect_method


class ProtectedResourceMixin:
    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        try:
            self.perform_destroy(instance)
            return Response(status=status.HTTP_204_NO_CONTENT)
        except ProtectedError as _:
            protected_instances = list(get_protected_related_objects(instance))
            num_protected_instances = len(protected_instances)
            protected_instance_displays = [str(pi) for pi in protected_instances]

            model_name = self.model_display_name or self.queryset.model.__class__.__name__
            msg = "Cannot delete '{}' because " "it is referenced by {} {}.".format(
                model_name,
                num_protected_instances,
                pluralize(num_protected_instances, "record,records"),
            )

            msg += " [" + ", ".join(protected_instance_displays) + "]"
            return Response(msg, status=status.HTTP_403_FORBIDDEN)


class NotifyDeletedSiteMRMixin(ProtectedResourceMixin):
    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        deleted_by = getattr(request.user, "profile", None)
        response = super().destroy(request, *args, **kwargs)
        notify_cr_owners_site_mr_deleted(instance, deleted_by)
        return response


class CreateOrUpdateSerializerMixin:
    def create(self, validated_data):
        try:
            with transaction.atomic():
                return super().create(validated_data)
        except IntegrityError as err:
            if "violates unique constraint" in str(err).lower():
                ModelClass = self.Meta.model
                instance = ModelClass.objects.get(id=validated_data["id"])
                return self.update(instance, validated_data)
            raise


class _DuplicateCheckMixin:
    """
    Shared machinery for SiteDuplicateCheckMixin/ManagementDuplicateCheckMixin
    below: reject creation of a row that duplicates an existing, data-bearing
    row in the same project, with an "ignore_duplicate_warning": true escape
    hatch in the request body.

    ignore_duplicate_warning has to be injected via get_fields() rather than
    declared as a normal class-level serializer field: DRF's metaclass only
    collects declared fields from bases that are themselves already-processed
    Serializer subclasses, and this is a plain mixin, so a class-level Field
    here would silently never reach validated_data.

    The check itself runs in validate() rather than create(): it needs to
    raise before .save() so every caller's existing is_valid()-based error
    handling (create_project's per-item error accumulation, sync push's
    apply_changes) catches it correctly instead of it escaping as an
    uncaught exception mid-save.
    """

    def get_fields(self):
        fields = super().get_fields()
        fields["ignore_duplicate_warning"] = serializers.BooleanField(
            write_only=True, required=False, default=False
        )
        return fields

    def _should_check_duplicates(self, attrs):
        ignore_duplicate_warning = attrs.pop("ignore_duplicate_warning", False)
        return self.instance is None and not ignore_duplicate_warning

    def _reject_if_duplicate(self, duplicates, message, code, field="name"):
        if duplicates:
            # code/matches are nested under "duplicate" (rather than sibling
            # keys next to `field`) so DRF's error-detail normalization -- which
            # wraps any non-list/dict value in a list -- doesn't turn code into
            # a single-item list; nesting them in a dict value sidesteps that.
            raise exceptions.ValidationError(
                {
                    field: [message],
                    "duplicate": {"code": code, "matches": [str(d.id) for d in duplicates[:3]]},
                }
            )


class SiteDuplicateCheckMixin(_DuplicateCheckMixin):
    """
    Rejects Site creation when a nearby or similarly-named Site with submitted
    data already exists in the same project -- see find_duplicate_sites. Pass
    "ignore_duplicate_warning": true in the request body to skip the check
    and create anyway.
    """

    def validate(self, attrs):
        attrs = super().validate(attrs)

        if self._should_check_duplicates(attrs):
            duplicates = find_duplicate_sites(
                project_id=attrs["project"].pk,
                name=attrs.get("name"),
                location=attrs.get("location"),
                exclude_id=attrs.get("id"),
            )
            self._reject_if_duplicate(
                duplicates,
                "A site with a similar name or nearby location and submitted data already "
                "exists. Pass ignore_duplicate_warning=true to create anyway.",
                NOT_UNIQUE_SITE_CODE,
            )

        return attrs


class ManagementDuplicateCheckMixin(_DuplicateCheckMixin):
    """
    Rejects Management creation when a name-matching Management with
    submitted data already exists in the same project -- see
    find_duplicate_managements. Pass "ignore_duplicate_warning": true in the
    request body to skip the check and create anyway.
    """

    def validate(self, attrs):
        attrs = super().validate(attrs)

        if self._should_check_duplicates(attrs):
            duplicates = find_duplicate_managements(
                project_id=attrs["project"].pk,
                name=attrs.get("name"),
                exclude_id=attrs.get("id"),
            )
            self._reject_if_duplicate(
                duplicates,
                "A management regime with a matching name and submitted data already "
                "exists. Pass ignore_duplicate_warning=true to create anyway.",
                SIMILAR_NAME_CODE,
            )

        return attrs


# Use this to override DRF DEFAULT_AUTHENTICATION_CLASSES (in settings) from ViewSet for specific methods
# Avoids 401s for unprotected endpoints -- but 403s (permissions classes) unaffected
class MethodAuthenticationMixin:
    # method_authentication_classes = {
    #     "OPTIONS": None,
    #     "GET": None,
    #     "POST": None,
    #     "PUT": None,
    #     "PATCH": None,
    #     "HEAD": None,
    #     "DELETE": None,
    #     "TRACE": None,
    #     "CONNECT": None,
    # }

    def initialize_request(self, request, *args, **kwargs):
        request = super().initialize_request(request, *args, **kwargs)
        method = request.method.upper()
        if hasattr(self, "method_authentication_classes") and isinstance(
            self.method_authentication_classes.get(method), (list, tuple)
        ):
            request.authenticators = [auth() for auth in self.method_authentication_classes[method]]
        return request


class OrFilterSetMixin:
    def str_or_lookup(self, queryset, name, value, key=None, lookup_expr="iexact"):
        if not isinstance(name, (list, set, tuple)):
            name = [name]
        q = Q()
        for n in name:
            fieldname = f"{n}__{lookup_expr}"
            for v in set(value):
                if v is not None and v != "":
                    predicate = {fieldname: str(v).strip()}
                    if key is not None:
                        predicate = {fieldname: [{key: str(v).strip()}]}
                    q |= Q(**predicate)

        return queryset.filter(q).distinct()

    def id_lookup(self, queryset, name, value):
        return self.str_or_lookup(queryset, name, value)

    def char_lookup(self, queryset, name, value):
        return self.str_or_lookup(queryset, name, value, lookup_expr="icontains")

    def json_id_lookup(self, queryset, name, value):
        return self.str_or_lookup(queryset, name, value, "id", "contains")

    def json_name_lookup(self, queryset, name, value):
        return self.str_or_lookup(queryset, name, value, "name", "contains")


class SampleUnitMethodEditMixin:
    def edit_sample_unit(self, request, pk, project_pk):
        # `owner` is a Profile id. Accept it only for a member of the URL project;
        # otherwise the collect record goes to the caller.
        owner_id = request.data.get("owner")
        owner_pp = None
        if isinstance(owner_id, str) and is_uuid(owner_id):
            owner_pp = (
                ProjectProfile.objects.select_related("profile")
                .filter(project_id=project_pk, profile_id=owner_id)
                .first()
            )
        collect_record_owner = owner_pp.profile if owner_pp else request.user.profile

        model = self.get_queryset().model
        if hasattr(model, "protocol") is False:
            raise ValueError("Unsupported model")

        return edit_transect_method(
            self.serializer_class, collect_record_owner, request, pk, model.protocol, project_pk
        )

    # Submitted data changes only via /edit/ -> collect record -> submit, so that
    # submission validation runs. "put" stays in http_method_names for /edit/.
    DIRECT_WRITE_NOT_ALLOWED = (
        "Submitted records cannot be updated directly. Ask a project admin to move the "
        "record back to Collecting, then edit and resubmit it."
    )

    @property
    def allowed_methods(self):
        # Keep the detail route from advertising PUT/PATCH (Allow header, OPTIONS);
        # the /edit/ route's action_map maps PUT to "edit", so it still lists PUT.
        blocked = {
            method.upper()
            for method, action_name in (getattr(self, "action_map", None) or {}).items()
            if action_name in ("update", "partial_update")
        }
        return [m for m in super().allowed_methods if m not in blocked]

    def update(self, request, *args, **kwargs):
        raise exceptions.MethodNotAllowed(request.method, detail=self.DIRECT_WRITE_NOT_ALLOWED)

    def partial_update(self, request, *args, **kwargs):
        raise exceptions.MethodNotAllowed(request.method, detail=self.DIRECT_WRITE_NOT_ALLOWED)

    @transaction.atomic
    def perform_destroy(self, instance):
        locked = type(instance).objects.select_for_update().filter(pk=instance.pk).first()
        if locked is None:
            raise exceptions.NotFound()

        create_audit_record(self.request.user.profile, AuditRecord.DELETE_RECORD_EVENT_TYPE, locked)
        locked.delete()

    @transaction.atomic
    @action(
        detail=True,
        methods=["PUT"],
        # Converting a submitted sample unit back to a collect record is a data write,
        # so gate it on the project being unlocked (the admin permission alone no longer
        # blocks locked-project writes).
        permission_classes=[ProjectNotLockedWritePermission & ProjectDataAdminPermission],
    )
    def edit(self, request, project_pk, pk):
        try:
            collect_record = self.edit_sample_unit(request, pk, project_pk)
            post_edit.send(sender=collect_record.__class__, instance=collect_record)

            return Response({"id": str(collect_record.pk)})
        except ObjectDoesNotExist:
            return Response(
                f"{self.get_queryset().model.__name__} with id {pk} not found", status=404
            )


class CopyRecordsMixin:
    # Atomic so the savepoint rollbacks below take effect: without it each save()
    # autocommits, and a later rejected id leaves partial clones behind.
    @transaction.atomic
    @action(
        detail=False,
        methods=["post"],
    )
    def copy(self, request, project_pk, *args, **kwargs):
        """
        Payload schema:

        {
            "original_ids": [Array] Original record ids to copy to project.
        }

        """

        profile = request.user.profile
        context = {"request": request}
        data = request.data
        original_ids = data.get("original_ids") or []
        save_point_id = transaction.savepoint()

        new_records = []
        for original_id in original_ids:
            check_uuid(original_id)

            new_record = self.get_queryset().model.objects.get_or_none(id=original_id)
            if new_record is None:
                transaction.savepoint_rollback(save_point_id)
                raise exceptions.ValidationError(f"Original id does not exist [{original_id}]")

            # Only copy from a project the caller belongs to; else any member could
            # clone (and read) another project's records (BOLA, card 2247). Kept
            # outside the try/except below so the 403 is not re-wrapped as a 500.
            if not ProjectProfile.objects.filter(
                project_id=new_record.project_id, profile=profile
            ).exists():
                transaction.savepoint_rollback(save_point_id)
                raise exceptions.PermissionDenied(f"No access to source record [{original_id}]")

            try:
                new_record.id = None
                new_record.project_id = project_pk
                new_record.created_by = profile
                new_record.save()

                record_serializer = self.serializer_class(instance=new_record, context=context)
                new_records.append(record_serializer.data)
            except Exception as err:
                print(err)
                transaction.savepoint_rollback(save_point_id)
                raise exceptions.APIException(
                    detail=f"[{type(err).__name__}] Copy records"
                ) from err

        transaction.savepoint_commit(save_point_id)
        return Response(new_records)


class DynamicFieldsMixin:
    """
    A serializer mixin that takes an additional `fields` argument that controls
    which fields should be displayed.

    License:
    Copyright (c) 2014--2016 Danilo Bargen and contributors

    Permission is hereby granted, free of charge, to any person obtaining a copy of
    this software and associated documentation files (the "Software"), to deal in
    the Software without restriction, including without limitation the rights to
    use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies
    of the Software, and to permit persons to whom the Software is furnished to do
    so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.
    """

    @cached_property
    def fields(self):
        """
        Filters the fields according to the `fields` query parameter.

        A blank `fields` parameter (?fields) will remove all fields. Not
        passing `fields` will pass all fields individual fields are comma
        separated (?fields=id,name,url,email).

        """
        fields = super().fields

        if not hasattr(self, "_context"):
            # We are being called before a request cycle
            return fields

        # Only filter if this is the root serializer, or if the parent is the
        # root serializer with many=True
        is_root = self.root == self
        parent_is_list_root = self.parent == self.root and getattr(self.parent, "many", False)
        if not (is_root or parent_is_list_root):
            return fields

        try:
            request = self.context["request"]
        except KeyError:
            is_testing = (
                getattr(settings, "TEST", False)
                or "pytest" in sys.modules
                or "unittest" in sys.modules
            )
            if is_testing:
                return fields
            conf = getattr(settings, "DRF_DYNAMIC_FIELDS", {})
            if conf.get("SUPPRESS_CONTEXT_WARNING", False) is not True:
                warnings.warn(
                    "Context does not have access to request. " "See README for more information."
                )
            return fields

        # NOTE: drf test framework builds a request object where the query
        # parameters are found under the GET attribute.
        params = getattr(request, "query_params", getattr(request, "GET", None))
        if params is None:
            warnings.warn("Request object does not contain query parameters")

        try:
            filter_fields = params.get("fields", None).split(",")
        except AttributeError:
            filter_fields = None

        try:
            exclude_fields = params.get("exclude", "").split(",")
            omit_fields = params.get("omit", "").split(",")
            omit_fields += exclude_fields
        except AttributeError:
            omit_fields = []

        try:
            show_hidden = truthy(params.get("show_hidden", False))
        except AttributeError:
            show_hidden = False
        if not show_hidden:
            if hasattr(self, "Meta") and hasattr(self.Meta, "hidden_fields"):
                omit_fields += self.Meta.hidden_fields

        # Drop any fields that are not specified in the `fields` argument.
        existing = set(fields.keys())
        if filter_fields is None:
            # no fields param given, don't filter.
            allowed = existing
        else:
            allowed = set(filter(None, filter_fields))

        # omit fields in the `omit` argument.
        omitted = set(filter(None, omit_fields))

        for field in existing:
            if field not in allowed:
                fields.pop(field, None)

            if field in omitted:
                fields.pop(field, None)

        return fields
