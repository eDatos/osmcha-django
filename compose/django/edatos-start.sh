#!/bin/sh
# EDATOS-5941: Swarm start of `django` (migrate, collectstatic, gunicorn) and `fetcher` (ingestion loop),
# run behind with-config.sh. Not /entrypoint.sh: its unquoted `exec $@` splits commands. See CLAUDE.md.
set -eu
role="${1:?usage: edatos-start.sh django|fetcher}"
heartbeat=/tmp/fetcher.heartbeat

until python -c "import psycopg2; psycopg2.connect('')" 2>/dev/null; do
  echo "[$role] waiting for postgres..." >&2
  [ "$role" = fetcher ] && touch "$heartbeat"
  sleep 2
done

case "$role" in
  django)
    python manage.py migrate --noinput
    # The named volume keeps the first version's files unless refreshed on every start.
    python manage.py collectstatic --noinput --clear
    exec gunicorn config.wsgi -t 120 -b 0.0.0.0:5000 --access-logfile -
    ;;
  fetcher)
    interval="${FETCH_INTERVAL_SECONDS:-25}"
    echo "[fetcher] ingestion loop every ${interval}s" >&2
    while true; do
      # The heartbeat (healthcheck) tracks the loop, not the database: a DB outage must not kill it.
      touch "$heartbeat"
      python manage.py shell -c "from osmchadjango.changeset.tasks import fetch_latest; fetch_latest()" 2>&1 \
        | grep -aiE "Importing|created|Error|Traceback" | tail -3 || echo "[fetcher] nothing new"
      sleep "$interval"
    done
    ;;
  *)
    echo "unknown role: $role" >&2
    exit 64
    ;;
esac
