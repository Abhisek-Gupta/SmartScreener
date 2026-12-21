#!/usr/bin/env bash
# PostgreSQL for development, owned by you: no sudo, no system service, data in .pgdata/.
#   scripts/dev_db.sh start | stop | status | shell
# The first start writes .env with random passwords and creates the cluster, the role and the database.
set -euo pipefail
cd "$(dirname "$0")/.."
DATA="$PWD/.pgdata"
PORT=5433
secret() { python3 -c 'import secrets; print(secrets.token_urlsafe(36))'; }

case "${1:-start}" in
  start)
    if [ ! -f .env ]; then
      (umask 077; cat > .env <<ENV
DJANGO_SECRET_KEY=$(secret)
DJANGO_DEBUG=1
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
POSTGRES_DB=smartscreener
POSTGRES_USER=smartscreener
POSTGRES_PASSWORD=$(secret)
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=$PORT
ENV
)
    fi
    get() { sed -n "s/^$1=//p" .env; }
    if [ ! -d "$DATA" ]; then
      pw=$(mktemp); trap 'rm -f "$pw"' EXIT
      get POSTGRES_PASSWORD > "$pw"
      initdb -D "$DATA" -U "$(get POSTGRES_USER)" --pwfile="$pw" --auth=scram-sha-256 -E UTF8 --locale=C.UTF-8 >/dev/null
      printf "listen_addresses = '127.0.0.1'\nport = %s\nunix_socket_directories = '%s'\n" "$PORT" "$DATA" >> "$DATA/postgresql.conf"
    fi
    pg_ctl -D "$DATA" status >/dev/null || pg_ctl -D "$DATA" -l "$DATA/server.log" -w start
    export PGPASSWORD; PGPASSWORD=$(get POSTGRES_PASSWORD)
    db=$(get POSTGRES_DB)
    run() { psql -h 127.0.0.1 -p "$PORT" -U "$(get POSTGRES_USER)" -d postgres -tAc "$1"; }
    [ "$(run "select 1 from pg_database where datname='$db'")" = 1 ] || run "create database \"$db\""
    ;;
  stop)   pg_ctl -D "$DATA" -w stop ;;
  status) pg_ctl -D "$DATA" status ;;
  shell)  # psql on the database; more arguments are passed on, e.g. shell -c "select count(*) from company"
    get() { sed -n "s/^$1=//p" .env; }
    shift; PGPASSWORD=$(get POSTGRES_PASSWORD) exec psql -h 127.0.0.1 -p "$PORT" -U "$(get POSTGRES_USER)" -d "$(get POSTGRES_DB)" "$@" ;;
  *) echo "usage: $0 start|stop|status|shell" >&2; exit 2 ;;
esac
