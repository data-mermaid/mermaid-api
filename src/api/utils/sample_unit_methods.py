import uuid

from django.db import transaction

from ..mocks import MockRequest
from ..models import AuditRecord, Project
from .related import defer_project_save, defer_project_updated_on


def get_project(obj, keys):
    if not keys:
        return obj

    new_obj = getattr(obj, keys[0])
    return get_project(new_obj, keys[1:])


def lock_project(instance):
    """
    Lock and return the project of `instance` (call inside transaction.atomic).

    Queue this instance with defer_project_save: the deferred save writes the
    whole row, so it must hold the row lock from read to save, or it could
    revert a project update that commits in between.

    FOR NO KEY UPDATE still serializes full-row project saves, but unlike
    FOR UPDATE it doesn't block inserts/updates of rows with an FK to project
    (collect records, sites, project profiles...) while it is held.

    Lock the sample unit method row before calling this, so every path takes
    the locks in the same order (sample unit method, then project) and can't
    deadlock with another.
    """
    keys = instance.project_lookup.split("__")
    project_id = getattr(get_project(instance, keys[:-1]), f"{keys[-1]}_id")
    return Project.objects.select_for_update(no_key=True).get(pk=project_id)


def add_protected_data(instance, k, v):
    decorated_v = v
    if k == "observers":
        observers = {str(o.id): o for o in instance.observers.select_related("profile")}
        for serialized_observer in decorated_v:
            serialized_observer["email"] = observers[serialized_observer["id"]].profile.email

    return decorated_v


def transect_method_to_collect_record(serializer, transect_method_instance, profile, protocol):
    from api.resources.collect_record import CollectRecordSerializer

    request = MockRequest(profile=profile)

    if transect_method_instance is None:
        raise TypeError("instance is None")

    skip_fields = (
        "created_on",
        "updated_on",
        "created_by",
        "updated_by",
    )

    project = get_project(
        transect_method_instance, transect_method_instance.project_lookup.split("__")
    )

    data = serializer(instance=transect_method_instance).data
    record = {
        "id": transect_method_instance.collect_record_id or str(uuid.uuid4()),
        "stage": CollectRecordSerializer.Meta.model.SAVED_STAGE,
        "project": str(project.pk),
        "profile": str(profile.pk),
        "data": {"protocol": protocol, "sample_unit_method_id": str(transect_method_instance.pk)},
    }

    for k, v in data.items():
        if k in skip_fields:
            record[k] = v
        else:
            record["data"][k] = add_protected_data(transect_method_instance, k, v)

    cr = CollectRecordSerializer(data=record, context={"request": request})
    cr.is_valid(raise_exception=True)
    return cr.save()


def create_audit_record(profile, event_type, record):
    return AuditRecord.objects.create(
        event_type=event_type,
        event_by=profile,
        model=record._meta.model.__name__.lower(),
        record_id=record.pk,
    )


@transaction.atomic
def edit_transect_method(serializer_class, collect_record_owner, request, instance, protocol):
    # `instance` is already looked up and project-scoped by the caller (the edit action
    # uses limit_to_project + get_object). Re-select it FOR UPDATE and lock the project
    # after, same order as perform_destroy, so concurrent edits/deletes can't deadlock.
    instance = type(instance).objects.select_for_update().get(pk=instance.pk)
    # Save the project once, not once per cascaded observation/observer row.
    with defer_project_updated_on():
        defer_project_save(lock_project(instance))
        collect_record = transect_method_to_collect_record(
            serializer_class, instance, collect_record_owner, protocol
        )
        create_audit_record(request.user.profile, AuditRecord.EDIT_RECORD_EVENT_TYPE, instance)
        instance.delete()

    return collect_record
