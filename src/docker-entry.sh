#!/bin/sh
set -e

echo "Starting Django Migrations"
python manage.py migrate --noinput

# exec "$@"
# graceful-timeout must stay below timeout: gthread doesn't heartbeat while draining
exec opentelemetry-instrument gunicorn app.wsgi \
  --bind 0.0.0.0:8081 \
  --timeout 300 \
  --graceful-timeout 240 \
  --workers 2 \
  --threads 4 \
  --worker-class gthread \
  --max-requests 2000 \
  --max-requests-jitter 200 \
  --access-logfile "-" \
  --access-logformat '%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" "%({x-forwarded-for}i)s"' \
  --error-logfile "-" \
  --worker-tmp-dir /dev/shm
