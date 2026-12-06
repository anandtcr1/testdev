#!/usr/bin/env bash
# Single entrypoint for every role that uses the backend image.
set -euo pipefail

role="${1:-api}"
shift || true

# Development hot reload: file-change events often do not reach Linux containers from folders on
# a Windows (or macOS) host. DEV_FORCE_POLLING=true makes the reloaders poll for changes instead.
watch_poll=()
if [ "${DEV_FORCE_POLLING:-false}" = "true" ]; then
  export WATCHFILES_FORCE_POLLING=true  # uvicorn --reload
  watch_poll=(--debug-force-polling)    # watchmedo
fi

case "$role" in
  migrate)
    # Apply DB migrations, create the local administrator, then load Natural Earth country
    # boundaries (all idempotent).
    alembic upgrade head
    python -m app.auth.manage ensure-admin
    exec python /app/db_init/load_countries.py "$@"
    ;;
  api)
    exec gunicorn app.main:app -c /app/gunicorn.conf.py "$@"
    ;;
  api-dev)
    exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload --reload-dir /app/app "$@"
    ;;
  worker)
    exec celery -A app.worker worker --loglevel="${LOG_LEVEL:-INFO}" --concurrency="${WORKER_CONCURRENCY:-2}" "$@"
    ;;
  worker-dev)
    exec watchmedo auto-restart "${watch_poll[@]}" --directory=/app/app --pattern='*.py' --recursive -- \
      celery -A app.worker worker --loglevel="${LOG_LEVEL:-INFO}" --concurrency="${WORKER_CONCURRENCY:-2}" "$@"
    ;;
  watcher)
    exec python -m app.watcher "$@"
    ;;
  watcher-dev)
    exec watchmedo auto-restart "${watch_poll[@]}" --directory=/app/app --pattern='*.py' --recursive -- python -m app.watcher "$@"
    ;;
  publisher)
    exec python -m app.events "$@"
    ;;
  publisher-dev)
    exec watchmedo auto-restart "${watch_poll[@]}" --directory=/app/app --pattern='*.py' --recursive -- python -m app.events "$@"
    ;;
  test)
    exec pytest "$@"
    ;;
  *)
    exec "$role" "$@"
    ;;
esac
