#!/bin/sh
# web: tables up to date, the account from ADMIN_PASSWORD and the lists of the image on the first start, then the website.
# worker: the queue of long jobs. Anything else is a command of manage.py: entrypoint.sh value ITC
set -e
case "${1:-}" in
  web)
    python manage.py migrate --noinput
    python manage.py ensure_admin
    python manage.py default_lists
    exec gunicorn webapp.config.wsgi --bind 0.0.0.0:8000 --workers 2 --timeout 120 --access-logfile - ;;
  worker)
    exec python manage.py qcluster ;;
  *)
    exec python manage.py "$@" ;;
esac
