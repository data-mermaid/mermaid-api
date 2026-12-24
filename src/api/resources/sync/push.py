from collections import defaultdict

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.forms.models import model_to_dict

from api.models import CollectRecord, Project, ProjectProfile, Revision, SampleEvent
from api.resources.project_profile import can_remove_member
from api.resources.sampleunitmethods.sample_unit_methods import SampleUnitMethodView
from api.utils import normalize_uuid
from api.utils.sample_unit_methods import get_project
from ...utils.image_migration import collect_record_image_ids
from ...utils.project import delete_project, queue_image_deletion
from ...utils.q import submit_job
from .utils import create_view_request


def _authorized_project_id(record, model_class, record_id):
    """The project the push was authorized against. Used to confirm the record being
    written actually belongs to that project (sync BOLA, card 2257).

    The permission check authorizes the body `project` whenever it is present, also
    for a Project record, so use it first. Fall back to the record id only for a
    Project record without a body `project`."""
    proj = record.get("project")
    if proj is None and model_class == Project:
        proj = record_id
    return normalize_uuid(proj)


def _instance_project_id(instance):
    if isinstance(instance, Project):
        return normalize_uuid(instance.pk)
    return normalize_uuid(getattr(instance, "project_id", None))


def _wrong_project(instance, record, model_class, record_id):
    """True when `instance` belongs to a different project than the one the push
    was authorized against - a cross-tenant write by record id."""
    authorized = _authorized_project_id(record, model_class, record_id)
    if authorized is None:
        return False
    inst_proj = _instance_project_id(instance)
    return inst_proj is not None and inst_proj != authorized


def get_request_method(record):
    """Determine the request method based on the record's edits.

    :param record: Edits record.
    :type record: dict
    :return: Request method
    :rtype: str
    """
    if record.get("_deleted") is True:
        return "DELETE"
    elif record.get("_last_revision_num") is None:
        return "POST"
    else:
        return "PUT"


def _has_push_conflict(record_id, last_revision_num):
    """Check if record would have a conflict if edits
    were applied.

    :param record_id: Id of the record with edits.
    :type record_id: str
    :param last_revision_num:
    :type last_revision_num: int or None
    :return: True if there's a conflict.
    :rtype: bool
    """
    if last_revision_num is None:
        return False

    try:
        rev = Revision.objects.get(record_id=record_id)
    except ObjectDoesNotExist:
        return False

    return rev.revision_num > last_revision_num


def _get_sumethods(request, se):
    project = get_project(se, se.project_lookup.split("__"))
    vw_request = create_view_request(request, method="GET")

    viewset = SampleUnitMethodView(request=vw_request, format_kwarg=None)
    queryset = viewset.limit_to_project(vw_request, project_pk=project.pk)
    serializer = viewset.get_serializer(queryset, many=True)

    return [sumethod for sumethod in serializer.data if sumethod.get("sample_event") == str(se.pk)]


def apply_changes(request, serializer, record, force=False):
    """Create, update or delete record.

    :param request: Generated django request or supplied ViewRequest created.  Request's method
    should be set based on the edit being applied (PUT, POST, DELETE).
    :type request: rest_framework.requests.Request or api.resources.sync.view.ViewRequest
    :param serializer: Serializer for deserializing record. example: CollectRecordSerializer
    :type serializer: rest_framework.serializers.ModelSerializer
    :param record: Serialized record
    :type record: dict
    :param force: Ignore conflicts and apply change, defaults to False
    :type force: bool, optional
    :return: Status code, message, and errors [optional]. Use 418 for special cases.
    :rtype: tuple
    """
    is_deleted = record.get("_deleted") is True
    record_id = record.get("id")
    model_class = serializer.Meta.model

    if is_deleted:
        try:
            instance = model_class.objects.get(pk=record_id)

            # The permission check authorized a project; refuse to act on a record
            # that belongs to a different one (cross-tenant delete by id, card 2257).
            if _wrong_project(instance, record, model_class, record_id):
                return 403, "Forbidden", "Record belongs to a different project"

            # If deleting a project, deliberately delete all protected objects!
            if model_class == Project:
                submit_job(0, True, delete_project, record_id)
                Revision.create_from_instance(instance, deleted=True)
                return 202, "Project has been flagged for deletion", None

            with transaction.atomic():
                if isinstance(instance, ProjectProfile):
                    # Same rule as the REST delete path: a non-admin may remove only
                    # their own membership (the permission check passes DELETE for any
                    # member of an open project, so enforce it here too).
                    if not can_remove_member(instance, request.user.profile, request):
                        return 403, "Only a project admin can remove another member.", None
                    if instance.is_last_admin(for_update=True):
                        return 400, "Last admin cannot be removed", None

                if hasattr(instance, "updated_by_id"):
                    try:
                        instance.updated_by = request.user.profile
                    except AttributeError:
                        pass
                image_ids = []
                if isinstance(instance, CollectRecord):
                    image_ids = collect_record_image_ids([instance.pk])
                instance.delete()
                queue_image_deletion(image_ids)

        except ProtectedError as err:
            protected_objects = defaultdict(list)
            if hasattr(err, "protected_objects"):
                for obj in err.protected_objects:
                    protected_model = obj._meta.model_name
                    protected_obj = model_to_dict(obj)
                    protected_objects[protected_model].append(protected_obj)

                    if isinstance(obj, SampleEvent):
                        sumethods = _get_sumethods(request, obj)
                        for sumethod in sumethods:
                            sumethod_model = sumethod.get("protocol", "undefined_method")
                            protected_objects[sumethod_model].append(sumethod)
            return 418, "Protected Objects", protected_objects

        except ObjectDoesNotExist:
            return (
                404,
                "Does Not Exist",
                f"{model_class._meta.model_name.capitalize()} with id {record_id} does not exist to delete",
            )

        return 204, "", None

    instance = None
    last_revision_num = record.get("_last_revision_num")

    if last_revision_num is not None:
        try:
            instance = model_class.objects.get(pk=record_id)
        except ObjectDoesNotExist:
            return (
                404,
                "Does Not Exist",
                f"{model_class._meta.model_name.capitalize()} with id {record_id} does not exist",
            )

        # Refuse to update or move a record belonging to another project (card 2257).
        # Before the conflict check: a 409 first would serialize that record by its
        # unscoped id and leak its fields (e.g. email/role).
        if _wrong_project(instance, record, model_class, record_id):
            return 403, "Forbidden", "Record belongs to a different project"

        status_code = 200
    else:
        # POST path. CreateOrUpdateSerializerMixin.create falls back to update when the
        # id exists, so apply the cross-project guard here too (card 2257). Same-project
        # id is an authorized retry and a missing row is a genuine create - both proceed.
        existing = model_class.objects.filter(pk=record_id).first()
        if existing is not None and _wrong_project(existing, record, model_class, record_id):
            return 403, "Forbidden", "Record belongs to a different project"
        status_code = 201

    if force is False and _has_push_conflict(record_id, last_revision_num):
        return 409, "Conflict", None

    s = serializer(instance=instance, data=record, context={"request": request})

    if s.is_valid() is False:
        return 400, "Validation Error", s.errors

    with transaction.atomic():
        if (
            instance is not None
            and isinstance(instance, ProjectProfile)
            and s.validated_data.get("role", instance.role) != ProjectProfile.ADMIN
            and instance.is_last_admin(for_update=True)
        ):
            return 400, "Last admin cannot be removed", None

        s.save()

    return status_code, "", None
