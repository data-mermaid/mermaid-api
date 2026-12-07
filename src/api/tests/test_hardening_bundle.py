import inspect

from api.ingest.utils import clear_collect_records
from api.models import CollectRecord
from api.resources.classification.annotation import SaveAnnotationSerializer
from api.utils.s3 import get_presigned_url


def _cr(project, profile, protocol):
    return CollectRecord.objects.create(
        project=project, profile=profile, data={"protocol": protocol}
    )


def test_clear_collect_records_deletes_only_matching(db_setup, project1, profile1):
    _cr(project1, profile1, "fishbelt")
    _cr(project1, profile1, "fishbelt")
    keep = _cr(project1, profile1, "benthicpit")

    deleted = clear_collect_records(project1.pk, profile1.pk, "fishbelt")
    assert deleted == 2
    assert CollectRecord.objects.filter(pk=keep.pk).exists()


def test_clear_collect_records_handles_quote_safely(db_setup, project1, profile1):
    keep = _cr(project1, profile1, "fishbelt")
    deleted = clear_collect_records(project1.pk, profile1.pk, "x' OR '1'='1")
    assert deleted == 0
    assert CollectRecord.objects.filter(pk=keep.pk).exists()


def test_annotation_is_machine_created_is_read_only():
    fields = SaveAnnotationSerializer().get_fields()
    assert fields["is_machine_created"].read_only is True


def test_presigned_url_default_ttl_is_one_day():
    default = inspect.signature(get_presigned_url).parameters["expiration"].default
    assert default == 86_400
