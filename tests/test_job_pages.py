"""Jobs started on the portal and the command line, followed and stopped. Needs PostgreSQL: scripts/dev_db.sh start.

The worker's queue runs at once in the tests (DJANGO_Q_SYNC), so a job started on the page has ended when the page answers.
"""

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from tests.database import needs_database
from tests.test_company_lists import BSE as BSE_LIST, NSE as NSE_LIST, write
from webapp.accounts.models import User
from webapp.analysis import jobs, tasks, worker
from webapp.analysis.models import BatchRun

pytestmark = needs_database


@pytest.fixture
def admin(client, settings, tmp_path):
    settings.INPUT_DIR = tmp_path / "input"
    settings.INPUT_DIR.mkdir()
    client.force_login(User.objects.create_superuser("admin", password="x"))
    return client


def test_the_page_offers_every_job(admin):
    page = admin.get("/jobs/")
    for title in ("Import new filings", "Fetch prices", "Default values", "Update everything", "Backup",
                  "Corporate actions"):
        assert title in page.text
    assert "Nothing is running" in page.text and "also when no file is new" in page.text
    assert "worker does not seem to be running" not in page.text


def test_the_page_says_when_the_worker_is_missing(admin):
    from datetime import timedelta

    from django.utils import timezone
    run = BatchRun.objects.create(kind="value", status="queued", started_from="portal")
    BatchRun.objects.filter(pk=run.pk).update(queued_at=timezone.now() - timedelta(minutes=5))
    assert "worker does not seem to be running" in admin.get("/jobs/").text
    assert "manage.py qcluster" in admin.get(f"/jobs/{run.pk}/").text


def test_prices_from_the_page(admin, monkeypatch):
    from webapp.analysis import valuation
    seen = []

    def fake(started_from="command", parent=None, tell=None):
        with jobs.job("prices", total=1, started_from=started_from) as r:
            seen.append(r.pk)
        return r
    monkeypatch.setattr(valuation, "fetch_prices", fake)
    admin.post("/jobs/start/prices/")
    run = BatchRun.objects.get()
    assert seen == [run.pk] and (run.kind, run.status, run.started_from) == ("prices", "finished", "portal")


def test_a_job_started_on_the_page_keeps_its_record(admin, settings):
    write(settings.INPUT_DIR, "01_12_2026", NSE_LIST, BSE_LIST)
    response = admin.post("/jobs/start/load_lists/")
    run = BatchRun.objects.get()
    assert response.url == f"/jobs/{run.pk}/"                                    # the address of the queued job is that of the result
    assert (run.kind, run.status, run.started_from, run.done) == ("load_lists", "finished", "portal", 3)
    page = admin.get(response.url)
    assert "Finished" in page.text and "listed companies" in page.text and "every 3s" not in page.text


def test_an_import_with_nothing_new(admin, settings, tmp_path):
    (tmp_path / "empty").mkdir()
    settings.WATCHLIST_DIR = tmp_path / "empty"
    admin.post("/jobs/start/import/", {"import-force": ""})
    queued = BatchRun.objects.get(kind="import")
    assert (queued.status, queued.message) == ("finished", "nothing to do")
    assert BatchRun.objects.get(kind="calculate").started_from == "portal"


def test_bad_input_starts_nothing(admin):
    page = admin.post("/jobs/start/fetch/", {}, follow=True)
    assert "no job fetch" in page.text and not BatchRun.objects.exists()
    page = admin.post("/jobs/start/value/", {"value-symbols": "NOPE"}, follow=True)
    run = BatchRun.objects.get()
    assert run.status == "stopped" and "NOPE" in run.message                    # found only when it runs


def test_a_waiting_job_can_be_cancelled(admin):
    run = BatchRun.objects.create(kind="backup", status="queued", started_from="portal")
    page = admin.get(f"/jobs/{run.pk}/", HTTP_HX_REQUEST="true")
    assert "<html" not in page.text and "every 3s" in page.text and "Cancel" in page.text     # the part the page refreshes
    admin.post(f"/jobs/{run.pk}/stop/")
    worker.run_queued(run.pk)                                                     # the worker gets to it afterwards
    run.refresh_from_db()
    assert (run.status, run.message, run.started_at) == ("stopped", "cancelled before it started", None)


def test_a_running_job_stops_and_cannot_undo_it():
    with pytest.raises(jobs.Cancelled), jobs.job("value") as run:
        assert "stops after" in jobs.cancel(run.pk)
        run.save()                                                                # a save of the job keeps the request
        jobs.check(run)
    run.refresh_from_db()
    assert run.status == "stopped" and run.cancel and run.message == "Cancelled: stopped on request"
    assert "has ended" in jobs.cancel(run.pk)


def test_commands(capsys):
    run = BatchRun.objects.create(kind="backup", status="finished", started_from="command")
    call_command("jobs")
    assert "Backup" in capsys.readouterr().out
    call_command("jobs", str(run.pk))
    assert f"job {run.pk}: Backup, from command line, finished" in capsys.readouterr().out
    call_command("jobs", "--cancel", str(run.pk))
    assert "has ended already" in capsys.readouterr().out
    with pytest.raises(CommandError, match="no backup file"):
        call_command("restore", "nope.dump", "--yes")
