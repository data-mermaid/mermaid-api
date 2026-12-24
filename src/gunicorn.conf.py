# Gunicorn loads this file automatically from the directory it starts in.


def post_worker_init(worker):
    # The first lookup in a process loads the timezone data files (~1.5s on prod).
    # Do it before the worker takes requests, so a user's validate doesn't wait for it.
    try:
        from timezonefinder import timezone_at

        timezone_at(lng=0.0, lat=0.0)
    except Exception:
        # An uncaught error here would stop the worker from starting.
        worker.log.exception("Timezone warm-up failed")
