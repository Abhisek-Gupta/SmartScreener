"""One heavy job at a time, recorded wherever it was started. Needs PostgreSQL: scripts/dev_db.sh start."""

import psycopg
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from tests.database import needs_database
from webapp.analysis import jobs
from webapp.analysis.models import BatchRun

pytestmark = needs_database


@pytest.fixture
def other_process():
    """A second connection to the same database, as a job in another container would have."""
    d = connection.settings_dict
    with psycopg.connect(dbname=d["NAME"], user=d["USER"], password=d["PASSWORD"], host=d["HOST"], port=d["PORT"], autocommit=True) as other:
        yield other


def test_a_job_is_recorded_and_finished():
    with jobs.job("value", total=2, started_from="portal") as run:
        assert BatchRun.objects.get(pk=run.pk).status == "running" and jobs.running() == run
    run.refresh_from_db()
    assert (run.status, run.started_from, run.total) == ("finished", "portal", 2) and run.finished_at


def test_a_failed_job_is_kept_with_its_reason():
    with pytest.raises(ValueError), jobs.job("import"):
        raise ValueError("disk full")
    run = BatchRun.objects.get()
    assert run.status == "stopped" and run.message == "ValueError: disk full"


def test_jobs_may_call_each_other():
    with jobs.job("update") as outer, jobs.job("value", parent=outer) as step:
        assert step.parent == outer and jobs.running() == outer        # a step is not "the" running job
    assert BatchRun.objects.filter(status="finished").count() == 2


def test_a_second_heavy_job_is_refused(other_process, tmp_path):
    running = BatchRun.objects.create(kind="import", status="running")
    other_process.execute("SELECT pg_advisory_lock(%s)", [jobs.LOCK])
    with pytest.raises(jobs.JobRunning, match=f"Import filings \\(job {running.pk}"), jobs.job("value"):
        pass
    with pytest.raises(CommandError, match="a job is running"):
        call_command("import_filings", str(tmp_path))
    with pytest.raises(CommandError, match="a job is running"):
        call_command("value", "--offline")
    other_process.execute("SELECT pg_advisory_unlock(%s)", [jobs.LOCK])
    with jobs.job("value"):                                               # free again
        pass


def test_a_job_whose_process_died_is_stopped(other_process):
    dead = BatchRun.objects.create(kind="value", status="running")
    step = BatchRun.objects.create(kind="calculate", status="running", parent=dead)
    other_process.execute("SELECT pg_advisory_lock(%s)", [jobs.LOCK])             # alive while another process holds the lock
    assert jobs.running() == dead
    other_process.execute("SELECT pg_advisory_unlock(%s)", [jobs.LOCK])           # its process is gone: the lock with it
    assert jobs.running() is None
    for run in (dead, step):
        run.refresh_from_db()
        assert run.status == "stopped" and "ended without finishing" in run.message and run.finished_at and "STOPPED" in run.log
    with jobs.job("value") as alive:                                              # a job of this process holds the lock: alive
        assert jobs.running() == alive


def test_a_waiting_job_with_nothing_running_points_to_the_worker():
    from datetime import timedelta

    from django.utils import timezone
    run = BatchRun.objects.create(kind="value", status="queued", started_from="portal")
    assert jobs.stuck() is None                                                   # just queued
    BatchRun.objects.filter(pk=run.pk).update(queued_at=timezone.now() - timedelta(minutes=5))
    assert jobs.stuck() == run
    with jobs.job("import"):                                                      # waiting behind a running job is normal
        assert jobs.stuck() is None
