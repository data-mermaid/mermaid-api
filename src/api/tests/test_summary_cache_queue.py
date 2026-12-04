import uuid

from api.models import SummaryCacheQueue
from api.utils.summary_cache import add_project_to_queue


def test_add_project_to_queue_creates_waiting_row():
    project_id = uuid.uuid4()

    add_project_to_queue(project_id)

    row = SummaryCacheQueue.objects.get(project_id=project_id)
    assert row.processing is False
    assert row.attempts == 0


def test_add_project_to_queue_resets_failed_row():
    """A waiting row that used up its attempts is re-armed instead of blocking re-queue."""
    project_id = uuid.uuid4()
    failed = SummaryCacheQueue.objects.create(project_id=project_id, processing=False, attempts=2)

    add_project_to_queue(project_id)

    rows = SummaryCacheQueue.objects.filter(project_id=project_id)
    assert rows.count() == 1
    row = rows.get()
    assert row.pk == failed.pk
    assert row.processing is False
    assert row.attempts == 0


def test_add_project_to_queue_leaves_processing_row_unchanged():
    project_id = uuid.uuid4()
    running = SummaryCacheQueue.objects.create(project_id=project_id, processing=True, attempts=1)

    add_project_to_queue(project_id)

    running.refresh_from_db()
    assert running.processing is True
    assert running.attempts == 1

    waiting = SummaryCacheQueue.objects.get(project_id=project_id, processing=False)
    assert waiting.pk != running.pk
    assert waiting.attempts == 0
    assert SummaryCacheQueue.objects.filter(project_id=project_id).count() == 2
