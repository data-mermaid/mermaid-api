from types import SimpleNamespace

import pytest

from simpleq.jobs import Job


def sample_callable(*args, **kwargs):  # module-level so it is picklable
    return "ok"


def _received(message_dict):
    return SimpleNamespace(
        body=message_dict["MessageBody"],
        message_attributes=message_dict["MessageAttributes"],
        attributes={},
        message_id="m1",
        receipt_handle="r1",
    )


def test_signed_message_round_trips():
    job = Job(None, "mermaid", False, sample_callable, 1, two=2)
    received = _received(job.message)
    rebuilt = Job.from_message(received)
    assert rebuilt.callable is sample_callable
    assert rebuilt.args == (1,)
    assert rebuilt.kwargs == {"two": 2}


def test_missing_signature_is_rejected():
    job = Job(None, "mermaid", False, sample_callable)
    received = _received(job.message)
    del received.message_attributes["sig"]
    with pytest.raises(ValueError):
        Job.from_message(received)


def test_tampered_body_is_rejected():
    job = Job(None, "mermaid", False, sample_callable)
    message = job.message
    forged = Job(None, "mermaid", False, sample_callable, "attacker").message
    message["MessageBody"] = forged["MessageBody"]
    with pytest.raises(ValueError):
        Job.from_message(_received(message))


def test_non_ascii_signature_is_rejected():
    # A non-ASCII sig would make hmac.compare_digest raise TypeError; it must be a
    # clean ValueError rejection instead.
    job = Job(None, "mermaid", False, sample_callable)
    message = job.message
    message["MessageAttributes"]["sig"]["StringValue"] = "é" * 64
    with pytest.raises(ValueError):
        Job.from_message(_received(message))


def test_rejected_message_does_not_stop_the_batch():
    from simpleq.queues import Queue

    bad = _received(Job(None, "mermaid", False, sample_callable).message)
    del bad.message_attributes["sig"]
    good = _received(Job(None, "mermaid", False, sample_callable, 1).message)

    queue = Queue("test-sig", sqs_resource=SimpleNamespace())
    queue._queue = SimpleNamespace(receive_messages=lambda **kwargs: [bad, good])

    jobs = list(queue.jobs)
    assert len(jobs) == 1
    assert jobs[0].args == (1,)
