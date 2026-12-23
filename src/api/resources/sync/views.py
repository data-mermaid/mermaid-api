from opentelemetry import trace as otel_trace
from rest_framework.decorators import api_view
from rest_framework.exceptions import (
    NotAuthenticated,
    NotFound,
    ParseError,
    PermissionDenied,
    ValidationError,
)
from rest_framework.response import Response

from api import utils
from api.models import CollectRecord
from api.permissions import get_project, invalidate_project, invalidate_project_profile
from api.resources import (
    benthic_attribute,
    choices,
    collect_record,
    fish_family,
    fish_genus,
    fish_grouping,
    fish_species,
    invert_attribute,
    pmanagement,
    project,
    project_profile,
    psite,
)
from api.resources.invert_attribute import InvertSpeciesViewSet
from ...exceptions import ReadOnlyError, check_uuid
from .pull import get_record, get_serialized_records, serialize_revisions
from .push import apply_changes, get_request_method
from .utils import create_view_request

NO_FILTERS = ()
PROJECT_FILTERS = ("project",)
PROJECT_PROFILE_FILTERS = ("project", "profile")

tracer = otel_trace.get_tracer("api.sync")

COLLECT_RECORDS_SOURCE_TYPE = "collect_records"
PROJECT_SITES_SOURCE_TYPE = "project_sites"
PROJECT_MANAGEMENTS_SOURCE_TYPE = "project_managements"
PROJECT_PROFILES_SOURCE_TYPE = "project_profiles"
PROJECTS_SOURCE_TYPE = "projects"
BENTHIC_ATTRIBUTES_SOURCE_TYPE = "benthic_attributes"
FISH_FAMILIES_SOURCE_TYPE = "fish_families"
FISH_GENERA_SOURCE_TYPE = "fish_genera"
FISH_GROUPINGS_SOURCE_TYPE = "fish_groupings"
FISH_SPECIES_SOURCE_TYPE = "fish_species"
INVERT_ATTRIBUTES_SOURCE_TYPE = "invert_attributes"
INVERT_SPECIES_SOURCE_TYPE = "invert_species"
CHOICES_SOURCE_TYPE = "choices"

project_sources = {
    COLLECT_RECORDS_SOURCE_TYPE: {
        "view": collect_record.CollectRecordViewSet,
        "required_filters": PROJECT_PROFILE_FILTERS,
        "read_only": False,
    },
    PROJECT_SITES_SOURCE_TYPE: {
        "view": psite.PSiteViewSet,
        "required_filters": PROJECT_FILTERS,
        "read_only": False,
    },
    PROJECT_MANAGEMENTS_SOURCE_TYPE: {
        "view": pmanagement.PManagementViewSet,
        "required_filters": PROJECT_FILTERS,
        "read_only": False,
    },
    PROJECT_PROFILES_SOURCE_TYPE: {
        "view": project_profile.ProjectProfileViewSet,
        "required_filters": PROJECT_FILTERS,
        "read_only": False,
    },
    PROJECTS_SOURCE_TYPE: {
        "view": project.ProjectViewSet,
        "required_filters": NO_FILTERS,
        "read_only": False,
    },
}

non_project_sources = {
    BENTHIC_ATTRIBUTES_SOURCE_TYPE: {
        "view": benthic_attribute.BenthicAttributeViewSet,
        "required_filters": NO_FILTERS,
        "read_only": False,
        "visibility_filtered": True,
    },
    FISH_FAMILIES_SOURCE_TYPE: {
        "view": fish_family.FishFamilyViewSet,
        "required_filters": NO_FILTERS,
        "read_only": True,
        "visibility_filtered": True,
    },
    FISH_GENERA_SOURCE_TYPE: {
        "view": fish_genus.FishGenusViewSet,
        "required_filters": NO_FILTERS,
        "read_only": True,
        "visibility_filtered": True,
    },
    FISH_GROUPINGS_SOURCE_TYPE: {
        "view": fish_grouping.FishGroupingViewSet,
        "required_filters": NO_FILTERS,
        "read_only": True,
        "visibility_filtered": True,
    },
    FISH_SPECIES_SOURCE_TYPE: {
        "view": fish_species.FishSpeciesViewSet,
        "required_filters": NO_FILTERS,
        "read_only": False,
        "visibility_filtered": True,
    },
    INVERT_ATTRIBUTES_SOURCE_TYPE: {
        "view": invert_attribute.InvertAttributeViewSet,
        "required_filters": NO_FILTERS,
        "read_only": True,
        "visibility_filtered": True,
    },
    INVERT_SPECIES_SOURCE_TYPE: {
        "view": InvertSpeciesViewSet,
        "required_filters": NO_FILTERS,
        "read_only": False,
        "visibility_filtered": True,
    },
    CHOICES_SOURCE_TYPE: {
        "view": choices.ChoiceViewSet,
        "required_filters": NO_FILTERS,
        "read_only": True,
    },
}


def _get_source(source_type):
    return project_sources.get(source_type) or non_project_sources.get(source_type)


def _get_project(request, data, source_type):
    projid = None
    projname = "NO PROJECT"
    if "project" in data[source_type]:
        projid = data[source_type].get("project")
    elif source_type == PROJECTS_SOURCE_TYPE and "id" in data[source_type]:
        projid = data[source_type].get("id")

    if projid:
        try:
            if utils.to_uuid(projid) is not None:
                # get_project memoizes per-request (see permissions.cached_lookup)
                # so repeated source types/records referencing the same project
                # don't each re-query it.
                proj = get_project(projid, request=request)
                projname = proj.name
        except NotFound:
            pass

    return {"project_id": projid, "project_name": projname}


def _get_profile_id(request):
    user = request.user
    return None if user is None else str(user.profile.pk)


def _get_required_parameters(request, data, required_filters):
    last_revision = data.get("last_revision")
    if last_revision is not None:
        try:
            last_revision = int(last_revision)
        except (TypeError, ValueError):
            raise ValueError("last_revision must be an integer")
    params = {"revision_num": last_revision}

    if "project" in required_filters:
        project = data.get("project")
        if project is None:
            raise ValueError("Project is missing")
        # pull.py builds raw SQL from this value (revision.project_id = '{..}'::uuid);
        # validate here, at the boundary, rather than trust client input into that string.
        params["project"] = check_uuid(project)

    if "profile" in required_filters:
        profile_id = _get_profile_id(request)
        if profile_id is None:
            raise ValueError("Profile is missing")

        params["profile"] = profile_id

    return params


def _validate_source_types(data):
    return [st for st in data if _get_source(st) is None]


def _get_choices():
    src = _get_source(CHOICES_SOURCE_TYPE)
    return {
        "updates": src["view"]().get_choices(),
        "deletes": [],
        "last_revision_num": -1,
    }


def _error(status_code, exception, data=None):
    message = str(exception)
    if status_code == 500:
        data = {"name": message}
        message = "Server error"
    return {"status_code": status_code, "message": message, "data": data}


def _format_errors(errors):
    if errors is None:
        return None

    # Field errors are normally a list (DRF's {field: [messages]} convention),
    # but a value can also be a nested dict -- e.g. the duplicate-check
    # mixins' {"duplicate": {"code": ..., "matches": [...]}} -- which isn't
    # subscriptable by [0].
    return {k: (v[0] if isinstance(v, list) else v) for k, v in errors.items()}


def _get_serialized_record(viewset, profile_id, record_id):
    serializer = viewset.serializer_class
    record = get_record(viewset, profile_id, record_id)

    if isinstance(record, dict):
        data = serialize_revisions(serializer, [], [record], [])
    else:
        data = serialize_revisions(serializer, [record], [], [])

    if data["updates"]:
        return data["updates"][0]
    elif data["deletes"]:
        return data["deletes"][0]

    return None


def _invalidate_project_caches(request, source_type, record):
    """Clear just the cache entry `record` touched (see
    permissions.invalidate_project/invalidate_project_profile), not the whole
    per-request cache. A push batch can write a project's status or a
    profile's role and rely on that for permission checks on later records
    in the same batch - without this, those checks would reuse stale data."""
    if source_type == PROJECTS_SOURCE_TYPE:
        project_id = record.get("id")
        if project_id is not None:
            invalidate_project(request, project_id)
    elif source_type == PROJECT_PROFILES_SOURCE_TYPE:
        project_id = record.get("project")
        # get_project_profile is only ever looked up by request.user.profile,
        # never a record's own "profile" field - the only one that can be stale.
        profile = getattr(request.user, "profile", None)
        if project_id is not None and profile is not None:
            invalidate_project_profile(request, project_id, profile)


def _update_source_record(source_type, serializer, record, request, force=False):
    src = _get_source(source_type)
    vw_request = create_view_request(request, method=get_request_method(record), data=record)
    viewset = src["view"](request=vw_request)
    vw_request.query_params = vw_request.query_params or {}
    vw_request.query_params["show_hidden"] = "true"

    record_id = record.get("id")
    # Pass the record's real method so check_permissions' collect-record ownership
    # branch fires for the write. A malformed id makes CollectRecordOwner raise
    # ParseError; turn it into a 400 so the batch continues.
    try:
        permission_checks = check_permissions(
            vw_request, {source_type: record}, [source_type], method=get_request_method(record)
        )
    except ParseError as err:
        return _error(400, err)

    code = permission_checks[source_type]["code"]
    data = permission_checks[source_type]["data"]
    if code in [401, 403]:
        exception = NotAuthenticated if code == 401 else PermissionDenied
        return _error(code, exception(), data)

    if record_id is None:
        return _error(400, ValidationError(), data={"id": "This field may not be null."})

    try:
        check_uuid(record_id)
    except ParseError as err:
        return _error(400, err)

    if src["read_only"] is True:
        return _error(405, ReadOnlyError(f"{source_type} is read-only"))

    try:
        profile_id = _get_profile_id(request)
        status_code, msg, errors = apply_changes(vw_request, serializer, record, force=force)
        if source_type in (PROJECTS_SOURCE_TYPE, PROJECT_PROFILES_SOURCE_TYPE):
            _invalidate_project_caches(request, source_type, record)
        if status_code == 400:
            data = _format_errors(errors)
        elif status_code == 404:
            data = errors
        elif status_code == 409:
            data = _get_serialized_record(viewset, profile_id, record_id)
        elif status_code == 418:  # other custom error output
            status_code = 409
            data = errors
        elif status_code in (401, 403):
            # Keep the permission-check project data (id/name of the authorized project)
            # so Collect's data.project_name works; do NOT serialize the record, whose id
            # is unscoped and could leak another project's fields (email/role).
            pass
        else:
            data = _get_serialized_record(viewset, profile_id, record_id)

        return {"status_code": status_code, "message": msg, "data": data}
    except (PermissionDenied, NotAuthenticated) as err:
        # e.g. a locked-project write refused in the serializer: that record's 403/401,
        # not a 500. Pass the permission-check `data` so project_name reaches Collect.
        return _error(err.status_code, err, data)
    except Exception as err:
        print(err)
        return _error(500, err)


def _update_source_records(source_type, records, request, force=False):
    src = _get_source(source_type)
    response = []
    if source_type == CHOICES_SOURCE_TYPE:
        # Since choices data structure is different than other
        # source types, it needs to be handled differently.
        return [_error(405, ReadOnlyError(f"{CHOICES_SOURCE_TYPE} area read-only"))]

    serializer = src["view"].serializer_class

    for record in records:
        result = _update_source_record(source_type, serializer, record, request, force=force)
        response.append(result)

    return response


def _get_source_records(source_type, source_data, request):
    # One span per source, so a slow pull shows which source it spent its time on.
    with tracer.start_as_current_span(f"pull.{source_type}") as span:
        records = _fetch_source_records(source_type, source_data, request)
        attributes = {"mermaid_source": source_type}
        if source_type != CHOICES_SOURCE_TYPE:
            attributes["mermaid_row_count"] = len(records["updates"])
            attributes["mermaid_full_pull"] = source_data.get("last_revision") is None
        span.set_attributes({**attributes, "aws.xray.annotations": list(attributes)})
        return records


def _fetch_source_records(source_type, source_data, request):
    if source_type == CHOICES_SOURCE_TYPE:
        return _get_choices()

    src = _get_source(source_type)

    try:
        req_params = _get_required_parameters(request, source_data, src["required_filters"])
    except ValueError as ve:
        raise ValidationError(str(ve))

    viewset = src["view"](request=request)
    profile_id = _get_profile_id(request)
    generate_visibility_removes = src.get("visibility_filtered", False)
    return get_serialized_records(
        viewset,
        profile_id,
        required_params=req_params,
        generate_visibility_removes=generate_visibility_removes,
    )


def check_permissions(request, data, source_types, method=False):
    permission_checks = {}
    # _get_project/create_view_request lazily set up per-request project and
    # project-profile caches on `request` (see permissions.cached_lookup and
    # sync.utils.create_view_request) so that repeated source types - and, for
    # push, repeated records - referencing the same project only hit the
    # database once for it.
    for source_type in source_types:
        src = _get_source(source_type)
        proj = _get_project(request, data, source_type)
        try:
            params = _get_required_parameters(request, data[source_type], src["required_filters"])
        except ValueError:
            permission_checks[source_type] = {"data": proj, "code": 403}
            continue

        # Pass the record id for a collect-record write so CollectRecordOwner runs;
        # without it that permission returned True for any member (card 2257, H8). POST
        # is included because create falls back to updating an existing row. Only set it
        # when the row exists: a stale id must fall through to apply_changes' 404, not a
        # 403 the webapp reads as "whole project not syncable".
        if source_type == COLLECT_RECORDS_SOURCE_TYPE and method in ("POST", "PUT", "DELETE"):
            record_id = data[source_type].get("id")
            if (
                utils.to_uuid(record_id) is not None
                and CollectRecord.objects.filter(id=record_id).exists()
            ):
                params["collect_record_id"] = record_id

        view_request = create_view_request(request, method=method, data=params)

        vw = src["view"]()
        vw.kwargs = {}
        if source_type == PROJECTS_SOURCE_TYPE:
            vw.kwargs["pk"] = proj.get("project_id")

        permission_check = {"data": proj, "code": 200}
        try:
            vw.check_permissions(view_request)
        except NotAuthenticated:
            permission_check["code"] = 401
        except PermissionDenied:
            permission_check["code"] = 403
        except NotFound as e:
            print(e)

        permission_checks[source_type] = permission_check

    return permission_checks


@api_view(http_method_names=["POST"])
def vw_pull(request):
    request_data = request.data or {}
    source_types = request_data.keys()

    invalid_source_types = _validate_source_types(request_data)
    if invalid_source_types:
        invalid_types = ", ".join(invalid_source_types)
        raise ValidationError(f"Invalid source types: {invalid_types}")

    # A malformed request (missing project, non-integer last_revision) is a 400, not a
    # denied source. check_permissions turns these ValueErrors into a 403, which a client
    # can't tell apart from lost access -- and lost access means deleting local data -- so
    # reject them here, before the permission pass. (Push keeps the 403 via check_permissions.)
    for source_type, source_data in request_data.items():
        src = _get_source(source_type)
        try:
            _get_required_parameters(request, source_data, src["required_filters"])
        except ValueError as ve:
            raise ValidationError(str(ve))

    permission_checks = check_permissions(request, request_data, source_types, method="GET")

    response_data = {}
    for source_type, source_data in request_data.items():
        code = permission_checks[source_type]["code"]
        if code == 200:
            response_data[source_type] = _get_source_records(source_type, source_data, request)
        elif code in [401, 403]:
            # No record ids on denial: they let a non-member enumerate a project's records.
            # Clients that lost access purge using the ids they already hold.
            response_data[source_type] = {
                "updates": [],
                "deletes": [],
                "error": {"code": code},
            }

    return Response(response_data)


@api_view(http_method_names=["POST"])
def vw_push(request):
    request_data = request.data or {}
    force = utils.truthy(str(request.query_params.get("force")).strip())

    invalid_source_types = _validate_source_types(request_data)
    if invalid_source_types:
        invalid_types = ", ".join(invalid_source_types)
        raise ValidationError(f"Invalid source types: {invalid_types}")

    response_data = {}
    source_types = list(request_data.keys())
    if PROJECTS_SOURCE_TYPE in source_types:
        source_types.remove(PROJECTS_SOURCE_TYPE)
        source_types.insert(0, PROJECTS_SOURCE_TYPE)

    for source_type in source_types:
        records = request_data[source_type]
        result = _update_source_records(source_type, records, request, force=force)
        response_data[source_type] = result

    return Response(response_data)
