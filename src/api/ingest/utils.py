import csv

from django.db import connection, transaction
from rest_framework.exceptions import NotFound

from api import mocks
from api.ingest import (
    BenthicLITCSVSerializer,
    BenthicPhotoQTCSVSerializer,
    BenthicPITCSVSerializer,
    BleachingCSVSerializer,
    FishBeltCSVSerializer,
    HabitatComplexityCSVSerializer,
    MacroInvertebrateCSVSerializer,
    ingest_serializers,
)
from api.models import (
    BENTHICLIT_PROTOCOL,
    BENTHICPIT_PROTOCOL,
    BENTHICPQT_PROTOCOL,
    BLEACHINGQC_PROTOCOL,
    FISHBELT_PROTOCOL,
    HABITATCOMPLEXITY_PROTOCOL,
    MACROINVERTEBRATE_PROTOCOL,
    CollectRecord,
    Management,
    Profile,
    ProjectProfile,
    Site,
)
from api.resources.project_profile import ProjectProfileSerializer
from api.submission.utils import submit_collect_records, validate_collect_records
from api.submission.validations import ERROR, WARN
from api.utils.image_migration import collect_record_image_ids
from api.utils.project import queue_image_deletion


class InvalidSchema(Exception):
    def __init__(self, message="Invalid Schema", errors=None):
        super().__init__(message)
        self.errors = errors


def get_ingest_project_choices(project_id):
    project_choices = dict()
    project_choices["data__sample_event__site"] = {
        s.name: str(s.id) for s in Site.objects.filter(project_id=project_id)
    }

    project_choices["data__sample_event__management"] = {
        m.name: str(m.id) for m in Management.objects.filter(project_id=project_id)
    }

    project_choices["data__observers"] = {
        pp.profile.email.lower(): ProjectProfileSerializer(instance=pp).data
        for pp in ProjectProfile.objects.select_related("profile").filter(project_id=project_id)
    }

    return project_choices


def get_su_serializer(sample_unit):
    serializer = None
    sample_unit = sample_unit.lower()
    for ingest_serializer in ingest_serializers:
        if ingest_serializer.protocol == sample_unit.lower():
            serializer = ingest_serializer
            break
    if serializer is None:
        raise NotFound(detail=f"{sample_unit} sample unit not found")

    return serializer


def _create_context(profile_id, request=None):
    if request is None:
        profile = Profile.objects.get_or_none(id=profile_id)
        if profile is None:
            raise ValueError(f"[{profile_id}] Profile does not exist.")

        # MockRequest mints a token when the profile has an AuthUser and goes
        # without one otherwise: a profile an API key was issued against need
        # never have logged in through Auth0.
        request = mocks.MockRequest(profile=profile)

    return {"request": request}


def _add_extra_fields(rows, project_id, profile_id):
    _rows = []
    for row in rows:
        row["project"] = project_id
        row["profile"] = profile_id
        _rows.append(row)
    return _rows


def _schema_check(csv_headers, instance):
    missing_required_headers = []
    if csv_headers is None:
        raise InvalidSchema(errors=["CSV headers are null"])

    for label in instance.get_schema_labels():
        fieldname, field = instance.get_schemafield(label)
        if field and field.required and label not in csv_headers:
            missing_required_headers.append(label)

    if missing_required_headers:
        print(missing_required_headers)
        raise InvalidSchema(errors=missing_required_headers)


def clear_collect_records(project, profile, protocol):
    sql = """
        DELETE FROM {table_name}
        WHERE 
            project_id='{project}' AND 
            profile_id='{profile}' AND 
            data->>'protocol' = '{protocol}'
        RETURNING id;
        """.format(  # noqa: UP032
        table_name=CollectRecord.objects.model._meta.db_table,
        project=project,
        profile=profile,
        protocol=protocol,
    )
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return [row[0] for row in cursor.fetchall()]


def ingest(
    protocol,
    datafile,
    project_id,
    profile_id,
    request=None,
    dry_run=False,
    clear_existing=False,
    bulk_validation=False,
    bulk_submission=False,
    validation_suppressants=None,
    serializer_class=None,
):
    output = dict()

    if protocol == BENTHICLIT_PROTOCOL:
        serializer = BenthicLITCSVSerializer
    elif protocol == BENTHICPIT_PROTOCOL:
        serializer = BenthicPITCSVSerializer
    elif protocol == FISHBELT_PROTOCOL:
        serializer = FishBeltCSVSerializer
    elif protocol == HABITATCOMPLEXITY_PROTOCOL:
        serializer = HabitatComplexityCSVSerializer
    elif protocol == BLEACHINGQC_PROTOCOL:
        serializer = BleachingCSVSerializer
    elif protocol == BENTHICPQT_PROTOCOL:
        serializer = BenthicPhotoQTCSVSerializer
    elif protocol == MACROINVERTEBRATE_PROTOCOL:
        serializer = MacroInvertebrateCSVSerializer
    else:
        return None, output

    reader = csv.DictReader(datafile)
    _schema_check(reader.fieldnames, serializer())

    context = _create_context(profile_id, request)
    rows = _add_extra_fields(reader, project_id, profile_id)
    project_choices = get_ingest_project_choices(project_id)
    profile = Profile.objects.get_or_none(id=profile_id)
    if profile is None:
        raise ValueError("Profile does not exist")

    s = serializer(data=rows, many=True, project_choices=project_choices, context=context)

    is_valid = s.is_valid()
    errors = s.formatted_errors

    if is_valid is False:
        output["errors"] = errors[0:1000]
        return None, output

    record_ids = []
    is_bulk_invalid = False
    with transaction.atomic():
        sid = transaction.savepoint()

        cleared_ids = []
        new_records = None
        successful_save = False
        try:
            if clear_existing:
                # Fetch ids to be deleted before deleting
                # because it's being done in a thread and
                # we want to avoid deleting new collect records.
                cleared_ids = clear_collect_records(project_id, profile_id, protocol)

            new_records = s.save()
            successful_save = True

            if bulk_validation or bulk_submission:
                record_ids = [str(r.pk) for r in new_records]
                validation_output = validate_collect_records(
                    profile,
                    record_ids,
                    serializer_class,
                    validation_suppressants,
                    project_id=project_id,
                )
                output["validate"] = validation_output
                statuses = [v.get("status") for v in validation_output.values()]
                if WARN in statuses or ERROR in statuses:
                    is_bulk_invalid = True
        finally:
            if dry_run is True or successful_save is False:
                transaction.savepoint_rollback(sid)
                record_ids = []
            else:
                transaction.savepoint_commit(sid)
                # Only here: rolling back a manual savepoint (e.g. a dry run) does
                # not discard on_commit callbacks.
                queue_image_deletion(collect_record_image_ids(cleared_ids))

    if dry_run is False and bulk_submission and not is_bulk_invalid:
        submit_output = submit_collect_records(
            profile,
            record_ids,
            serializer_class,
            validation_suppressants=validation_suppressants,
            project_id=project_id,
        )
        output["submit"] = submit_output

    return new_records, output
