"""Settings of the tests. Those of the database need PostgreSQL (scripts/dev_db.sh start) and use a separate
database on it. The tests of finlib need neither PostgreSQL nor a .env file.
"""

import os
import tempfile
from pathlib import Path

os.environ["DJANGO_MEDIA_ROOT"] = tempfile.mkdtemp(prefix="smartscreener-test-")
if not (Path(__file__).resolve().parents[2] / ".env").exists():
    os.environ.setdefault("DJANGO_SECRET_KEY", "only-for-tests")
    os.environ.setdefault("POSTGRES_PASSWORD", "")

os.environ["DJANGO_Q_SYNC"] = "1"                                  # a queued job runs at once, in the test

from webapp.config.settings import *  # noqa: E402, F403

STATIC_ROOT = Path(tempfile.mkdtemp(prefix="smartscreener-static-"))
STORAGES = {**STORAGES, "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}  # noqa: F405
