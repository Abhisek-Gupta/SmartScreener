"""Mark of the tests that need PostgreSQL. Without it they are skipped, not failed."""

import socket

import pytest
from django.conf import settings


def _runs() -> bool:
    d = settings.DATABASES["default"]
    try:
        socket.create_connection((d["HOST"], int(d["PORT"])), timeout=1).close()
    except OSError:
        return False
    return True


needs_database = [pytest.mark.django_db, pytest.mark.skipif(not _runs(), reason="PostgreSQL does not run (scripts/dev_db.sh start)")]
