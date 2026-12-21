"""The Backups page and scheduled jobs. Needs PostgreSQL (and its pg_dump) : scripts/dev_db.sh start.

The worker's queue runs at once in the tests (DJANGO_Q_SYNC): a job started on the page has ended when the page answers.
"""

from datetime import datetime, time

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from django_q.models import Schedule

from tests.database import needs_database
from tests.test_job_pages import admin  # noqa: F401 — fixture
from tests.test_tasks import copy  # noqa: F401 — fixture
from webapp.analysis import schedules, tasks, worker
from webapp.analysis.models import BatchRun, ScheduledJob
from webapp.companies.models import Company

pytestmark = needs_database


@pytest.fixture
def page(admin, copy):  # noqa: F811
    return admin


def test_backups_are_made_listed_kept_and_deleted(page, copy):  # noqa: F811
    assert "No backup yet" in page.get("/backups/").text
    page.post("/backups/make/")
    dumps = list((copy / "backups").glob("db_*.dump"))
    assert len(dumps) == 1 and BatchRun.objects.get(kind="backup").status == "finished"
    text = page.get("/backups/").text
    assert dumps[0].name in text and "filings.tar.gz" in text and 'value="7"' in text and "Restore" in text
    assert page.get(f"/backups/{dumps[0].name}").getvalue().startswith(b"PGDMP")
    assert page.get("/backups/..%2Fsecret.dump").status_code == 404

    for n in range(3):                                                    # older backups made here
        (copy / "backups" / f"db_2026-01-0{n + 1}_000000.dump").write_bytes(b"PGDMP old")
    (copy / "backups" / "uploaded_2025-01-01_000000_other.dump").write_bytes(b"PGDMP other")
    page.post("/backups/keep/", {"keep": "2"})
    assert tasks.keep_count() == 2
    left = sorted(p.name for p in (copy / "backups").glob("*.dump"))
    assert left == ["db_2026-01-03_000000.dump", dumps[0].name, "uploaded_2025-01-01_000000_other.dump"]   # uploads stay
    assert "between 1 and 1000" in page.post("/backups/keep/", {"keep": "0"}, follow=True).text
    page.post("/backups/db_2026-01-03_000000.dump/delete/")
    assert not (copy / "backups" / "db_2026-01-03_000000.dump").exists()


def test_uploads_are_checked(page, copy):  # noqa: F811
    text = page.post("/backups/upload/", {"file": SimpleUploadedFile("my copy.dump", b"PGDMP\x01rest")}, follow=True).text
    assert "kept as uploaded_" in text and list((copy / "backups").glob("uploaded_*_my_copy.dump"))
    page.post("/backups/upload/", {"file": SimpleUploadedFile("filings.tar.gz", b"\x1f\x8b\x08rest")})
    assert list((copy / "backups").glob("filings_uploaded_*.tar.gz"))
    text = page.post("/backups/upload/", {"file": SimpleUploadedFile("notes.txt", b"hello")}, follow=True).text
    assert "neither a database backup" in text


@pytest.mark.django_db(transaction=True)                                         # pg_restore uses its own connection
def test_restore_asks_and_runs_as_a_job(page, copy):  # noqa: F811
    Company.objects.create(name="Kept Ltd", bse_code="500001", first_seen_on="2026-12-01", last_seen_on="2026-12-01")
    dump = (copy / "backups" / tasks.backup().message.rsplit("/", 1)[-1]).name
    Company.objects.create(name="Later Ltd", bse_code="500002", first_seen_on="2026-12-01", last_seen_on="2026-12-01")
    text = page.post("/backups/restore/", {"dump": dump, "filings": "", "confirm": "yes"}, follow=True).text
    assert "type the word restore" in text and Company.objects.count() == 2
    assert "no backup file" in page.post("/backups/restore/", {"dump": "../x.dump", "confirm": "restore"}, follow=True).text

    page.post("/backups/restore/", {"dump": dump, "filings": "filings.tar.gz", "confirm": "restore"})
    assert list(Company.objects.values_list("name", flat=True)) == ["Kept Ltd"]
    assert BatchRun.objects.filter(kind="restore", status="finished").exists()


@pytest.mark.django_db(transaction=True)                                         # pg_restore uses its own connection
def test_a_failed_restore_says_why(page, copy):  # noqa: F811
    (copy / "backups").mkdir(exist_ok=True)
    (copy / "backups" / "uploaded_x.dump").write_bytes(b"PGDMP broken")
    page.post("/backups/restore/", {"dump": "uploaded_x.dump", "confirm": "restore"})
    run = BatchRun.objects.get(kind="restore")
    assert run.status == "stopped" and run.message and run.finished_at


def _without_the_daily_prices():
    """The tests below count schedules from none; the price job every copy starts with (D5) is tested on its own."""
    ScheduledJob.objects.all().delete()
    Schedule.objects.all().delete()


def test_a_new_copy_fetches_prices_after_the_close(page):
    """D5 (2026-12-17): migration 0009 gives every copy a daily price job, Monday to Friday at 16:00, switched on."""
    job = ScheduledJob.objects.get(kind="prices")
    assert (job.at, job.weekdays, job.enabled) == (time(16, 0), [0, 1, 2, 3, 4], True)
    assert Schedule.objects.get(name=f"scheduled job {job.pk}").func == schedules.FUNC
    assert "Mon–Fri" in page.get("/jobs/").text


def test_a_job_is_scheduled_from_the_jobs_page(page):
    _without_the_daily_prices()
    text = page.post("/jobs/schedule/backup/", {"at": "02:30", "weekdays": ["0", "2", "4"]}, follow=True).text
    job = ScheduledJob.objects.get()
    assert (job.kind, job.at, job.weekdays, job.days()) == ("backup", time(2, 30), [0, 2, 4], "Mon, Wed, Fri")
    assert "Backup: Mon, Wed, Fri at 02:30" in text and "Turn off" in text
    schedule = Schedule.objects.get()
    assert (schedule.func, schedule.args, schedule.schedule_type) == (schedules.FUNC, repr(job.pk), Schedule.DAILY)
    assert "choose a day" in page.post("/jobs/schedule/backup/", {"at": "02:30"}, follow=True).text
    assert "cannot be scheduled" in page.post("/jobs/schedule/fetch/", {"at": "02:30", "weekdays": ["0"]}, follow=True).text
    page.post("/jobs/schedule/value/", {"at": "18:00", "weekdays": ["0", "1", "2", "3", "4"], "value-symbols": "TCS"})
    assert ScheduledJob.objects.get(kind="value").request["symbols"] == ["TCS"] and "Mon–Fri" in page.get("/jobs/").text

    page.post(f"/jobs/schedule/{job.pk}/toggle/")
    assert not ScheduledJob.objects.get(pk=job.pk).enabled and Schedule.objects.count() == 1    # only the value job's
    page.post(f"/jobs/schedule/{job.pk}/toggle/")
    assert Schedule.objects.count() == 2
    page.post(f"/jobs/schedule/{job.pk}/delete/")
    assert not ScheduledJob.objects.filter(pk=job.pk).exists() and Schedule.objects.count() == 1


def test_the_schedule_runs_on_its_days_only(copy):  # noqa: F811
    _without_the_daily_prices()
    job = ScheduledJob.objects.create(kind="backup", at=time(2, 0), weekdays=[0])                    # Mondays
    tz = timezone.get_current_timezone()
    worker.run_scheduled(job.pk, intended=datetime(2026, 12, 15, 2, 0, tzinfo=tz).isoformat())       # a Tuesday
    assert not BatchRun.objects.exists()
    worker.run_scheduled(job.pk, intended=datetime(2026, 12, 14, 2, 0, tzinfo=tz).isoformat())       # a Monday
    run = BatchRun.objects.get()
    assert (run.kind, run.status, run.started_from) == ("backup", "finished", "schedule")
    assert ScheduledJob.objects.get().last_run == run
    assert schedules.next_run(job, datetime(2026, 12, 14, 3, 0, tzinfo=tz)) == datetime(2026, 12, 21, 2, 0, tzinfo=tz)
    assert schedules.next_run(job, datetime(2026, 12, 14, 1, 0, tzinfo=tz)) == datetime(2026, 12, 14, 2, 0, tzinfo=tz)
