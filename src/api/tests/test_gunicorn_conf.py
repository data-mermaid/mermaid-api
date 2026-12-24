import runpy
from pathlib import Path
from unittest.mock import MagicMock, patch

from timezonefinder import global_functions

GUNICORN_CONF = Path(__file__).resolve().parents[2] / "gunicorn.conf.py"


def _post_worker_init(worker):
    runpy.run_path(str(GUNICORN_CONF))["post_worker_init"](worker)


def test_post_worker_init_loads_timezone_data(monkeypatch):
    monkeypatch.setattr(global_functions, "TF_INSTANCE", None)
    worker = MagicMock()

    _post_worker_init(worker)

    assert global_functions.TF_INSTANCE is not None
    worker.log.exception.assert_not_called()


def test_post_worker_init_logs_errors_and_lets_the_worker_start():
    worker = MagicMock()

    with patch("timezonefinder.timezone_at", side_effect=OSError("missing data")):
        _post_worker_init(worker)

    worker.log.exception.assert_called_once()
