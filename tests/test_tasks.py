"""The actions of a copy as jobs: lists, update chain, backup and restore. Needs PostgreSQL: scripts/dev_db.sh start."""

from datetime import date

import pytest

from tests.database import needs_database
from tests.test_company_lists import BSE as BSE_LIST, NSE as NSE_LIST, write
from webapp.analysis import tasks
from webapp.analysis.models import BatchRun
from webapp.companies.models import Company

pytestmark = needs_database
DAY = date(2026, 12, 1)


@pytest.fixture
def copy(settings, tmp_path):
    """Where a copy keeps its files, all in the test's own folder."""
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.BACKUP_DIR = tmp_path / "backups"
    (tmp_path / "media" / "filings").mkdir(parents=True)
    return tmp_path


def test_lists_as_a_job(tmp_path):
    write(tmp_path, "01_12_2026", NSE_LIST, BSE_LIST)
    said = []
    run = tasks.load_lists(tmp_path, started_from="portal", tell=said.append)
    assert (run.kind, run.status, run.started_from, run.done, run.skipped) == ("load_lists", "finished", "portal", 3, 0)
    assert "listed companies" in run.message and run.log.splitlines() == said
    assert "companies.csv: written" in said and (tmp_path / "companies.csv").exists()     # the merged list, made in the same job
    again = tasks.load_lists(tmp_path)
    assert (again.done, again.skipped) == (0, 3)


@pytest.mark.django_db(transaction=True)
def test_update_goes_on_after_a_failed_step(copy):
    write(copy, "01_12_2026", NSE_LIST, BSE_LIST)                        # no corporate action files of the exchanges
    (copy / "W").mkdir()
    said = []
    run = tasks.update(folder=copy, watchlist=copy / "W", offline=True, tell=said.append)
    assert (run.status, run.total, run.done, run.failed) == ("finished", 5, 4, 1)
    assert run.message == "finished, with failures: corporate actions"
    steps = {s.kind: s.status for s in run.steps.all()}
    assert steps == {"load_actions": "stopped", "load_lists": "finished", "calculate": "finished", "value": "finished", "backup": "finished"}
    assert "valuation settings" not in run.log and any(line.startswith("FAILED corporate actions") for line in said)   # F3
    assert list((copy / "backups").glob("db_*.dump")) and (copy / "backups" / "filings.tar.gz").exists()


@pytest.mark.django_db(transaction=True)
def test_backup_and_restore(copy):
    kept = Company.objects.create(name="Kept Ltd", bse_code="500001", first_seen_on=DAY, last_seen_on=DAY)
    (copy / "media" / "filings" / "a.xml.gz").write_bytes(b"filing")
    (copy / "archives" / "ITC_500875").mkdir(parents=True)                               # #57: the archive is in the backup too
    (copy / "archives" / "ITC_500875" / "standalone_MC2025-2026_a.xml.gz").write_bytes(b"archived")
    made = tasks.backup()
    dump = copy / "backups" / made.message.rsplit("/", 1)[-1]
    assert made.status == "finished" and dump.exists() and not list((copy / "backups").glob("*.part"))

    kept.delete()
    Company.objects.create(name="Later Ltd", bse_code="500002", first_seen_on=DAY, last_seen_on=DAY)
    (copy / "media" / "filings" / "a.xml.gz").unlink()
    (copy / "media" / "filings" / "b.xml.gz").write_bytes(b"newer")
    (copy / "archives" / "ITC_500875" / "standalone_MC2025-2026_a.xml.gz").unlink()
    run = tasks.restore(dump, copy / "backups" / "filings.tar.gz")
    assert (copy / "archives" / "ITC_500875" / "standalone_MC2025-2026_a.xml.gz").read_bytes() == b"archived"
    assert list(Company.objects.values_list("name", flat=True)) == ["Kept Ltd"]
    assert (copy / "media" / "filings" / "a.xml.gz").read_bytes() == b"filing"
    assert (copy / "media" / "filings" / "b.xml.gz").exists()                             # filings are only added
    assert BatchRun.objects.get(kind="backup").status == "stopped"                         # it was running when it was dumped
    assert run.kind == "restore" and "2 added" in run.log


def test_the_archive_is_referred_to_backed_up_and_restored(copy, settings):
    """#57: a filing in archives/ is referred to where it is, with no copy in the media folder; a stored copy moves there."""
    import gzip
    import hashlib
    from webapp.filings.models import Filing
    from webapp.filings.services import add_file, filings_to_archive
    itc = Company.objects.create(name="ITC Ltd", bse_code="500875", bse_id="ITC", first_seen_on=DAY, last_seen_on=DAY)
    archive = settings.ARCHIVE_DIR / "ITC_500875"
    archive.mkdir(parents=True)
    (archive / "standalone_MC2025-2026_a.xml.gz").write_bytes(gzip.compress(b"<a/>", mtime=0))
    filing, new = add_file(archive / "standalone_MC2025-2026_a.xml.gz")
    assert new and filing.archive_name == "ITC_500875/standalone_MC2025-2026_a.xml.gz" and not filing.file
    assert filing.name == "standalone_MC2025-2026_a.xml" and filing.original() == b"<a/>"

    # a filing stored before the archive existed: moved into it, its media copy removed
    stored = Filing(name="consolidated_MC2024-2025_b.xml", sha256=hashlib.sha256(b"<b/>").hexdigest(), company=itc)
    stored.file.name = "filings/bb/b.xml.gz"
    (copy / "media" / "filings" / "bb").mkdir()
    (copy / "media" / "filings" / "bb" / "b.xml.gz").write_bytes(gzip.compress(b"<b/>", mtime=0))
    stored.save()
    assert filings_to_archive() == {"moved": 1, "had": 0}
    stored.refresh_from_db()
    assert stored.archive_name == "ITC_500875/consolidated_MC2024-2025_b.xml.gz" and not stored.file
    assert not (copy / "media" / "filings" / "bb" / "b.xml.gz").exists() and stored.original() == b"<b/>"

    # the company's folder renamed (a new Security Id): the filing is still found by its name
    archive.rename(settings.ARCHIVE_DIR / "ITCNEW_500875")
    assert stored.original() == b"<b/>"



def test_restore_needs_a_file(tmp_path):
    with pytest.raises(tasks.TaskError, match="no backup file"):
        tasks.restore(tmp_path / "nope.dump")
