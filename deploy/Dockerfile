# One image for the website, the worker and the commands of SmartScreener (deploy/entrypoint.sh chooses).
FROM python:3.14-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 DJANGO_MEDIA_ROOT=/data/media DJANGO_BACKUP_DIR=/data/backups \
    DJANGO_DEFAULTS_DIR=/app/defaults
# pg_dump and pg_restore of the same major version as the database (backup, restore), from PostgreSQL's own Debian repository.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
 && install -d /usr/share/postgresql-common/pgdg \
 && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc \
 && . /etc/os-release \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" \
      > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update && apt-get install -y --no-install-recommends postgresql-client-18 \
 && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY deploy/requirements.txt deploy/requirements.txt
RUN pip install --only-binary=:all: -r deploy/requirements.txt
COPY manage.py ./
COPY finlib finlib
COPY webapp webapp
# The program's lists of the repository (companies.csv, company_changes.csv, corporate_actions.csv, …; no exchange file):
# copied into input/ and loaded on the first start (manage.py default_lists).
COPY input defaults
COPY deploy/entrypoint.sh deploy/entrypoint.sh
RUN DJANGO_SECRET_KEY=build POSTGRES_PASSWORD= python manage.py collectstatic --noinput -v 0 \
 && useradd --create-home --uid 1000 app && mkdir -p /data/media /data/backups && chown -R app /data
USER app
ENTRYPOINT ["deploy/entrypoint.sh"]
CMD ["check"]
