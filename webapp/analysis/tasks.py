"""Every long action of a copy, once: the portal, the management commands and the worker call these (docs/portal_design.md §3).

Each records a job (``batch_run``) with its log, holds the lock of the heavy jobs, and passes what it says to ``tell``
(the screen of a command). Errors that stop an action are raised after the job is kept as ``stopped``.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import re
import shutil
import subprocess
import tarfile
from datetime import date, datetime
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

from finlib.sources import actions as corporate_actions
from finlib.sources.companies import ACTIONS, INPUT, newest_file, read_action_rows
from finlib.sources.xbrl import XbrlError
from webapp.analysis import valuation
from webapp.analysis.jobs import Cancelled, JobRunning, Tell, capture, check, job, lock, say
from webapp.analysis.models import Assumption, BatchItem, BatchRun
from webapp.analysis.rules import apply as apply_rules
from webapp.analysis.services import calculate_all
from webapp.companies import lists
from webapp.companies.models import Company
from webapp.filings.models import ValidationCheck
from webapp.filings.services import import_folder

log = logging.getLogger(__name__)
SETTINGS_FILE = INPUT / "valuation_assumptions.csv"


class TaskError(Exception):
    """An action that cannot be done, with a reason for the user."""


# --------------------------------------------------------------------------- lists and settings

def load_lists(folder: Path = INPUT, as_of: date | None = None, *, started_from: str = "command", parent: BatchRun | None = None,
               tell: Tell | None = None) -> BatchRun:
    """The exchanges' newest lists in ``folder`` merged into ``companies.csv`` and ``company_changes.csv``, and those loaded,
    with old names, symbols and the corporate actions file."""
    with job("load_lists", scope={"folder": str(folder)}, started_from=started_from, parent=parent) as run:
        try:
            sources = lists.load_lists(folder, as_of, note=lambda line: say(run, line, tell))
        except (lists.ListError, XbrlError, OSError) as exc:
            raise TaskError(f"nothing was loaded: {exc}") from None
        run.total = len(sources)
        for s in sources:
            label = f"{s.path.name}, {s.exchange.upper()}" if s.kind == "company_list" else s.path.name
            if s.known:
                run.skipped += 1
                say(run, f"{label}: loaded before", tell)
                continue
            run.done += 1
            count = ", ".join(f"{n} {what}" for what, n in s.count.items() if n)
            say(run, f"{label} ({s.as_of}): {len(s.rows)} rows: {count or 'nothing new'}", tell)
            for problem in s.problems:
                say(run, f"  CHECK {problem}", tell)
        listed = Company.objects.filter(status="active")
        run.message = (f"{listed.count()} listed companies: {listed.filter(nse_symbol__isnull=False, bse_code__isnull=False).count()} on both "
                       f"exchanges, {listed.filter(bse_code__isnull=True).count()} only NSE, {listed.filter(nse_symbol__isnull=True).count()} only BSE")
        say(run, run.message, tell)
        run.save()
    return run


def load_actions(folder: Path = INPUT, load: bool = True, *, started_from: str = "command", parent: BatchRun | None = None,
                 tell: Tell | None = None) -> BatchRun:
    """``corporate_actions.csv`` from the exchanges' files in ``folder``; with ``load`` also into the database (by :func:`load_lists`)."""
    apply_rules()                                   # same_event_days
    with job("load_actions", scope={"folder": str(folder)}, started_from=started_from, parent=parent) as run:
        try:
            lines = corporate_actions.build(folder)
        except (XbrlError, OSError) as exc:
            raise TaskError(f"corporate actions not made: {exc}") from None
        for line in lines:
            say(run, line, tell)
        run.done = run.total = 1
        run.save()
        if load:
            load_lists(folder, started_from=started_from, parent=run, tell=tell)
    return run


def load_settings(path: Path = SETTINGS_FILE, *, run: BatchRun | None = None, tell: Tell | None = None) -> dict[str, int]:
    """The settings of the file added to those of the copy (only adds and updates, F3). Short: no job of its own; ``run`` gets the
    line in its log."""
    count = valuation.load_assumptions(path)
    line = f"{path.name}: " + ", ".join(f"{n} {what}" for what, n in count.items())
    if run:
        say(run, line, tell)
    elif tell:
        tell(line)
    return count


def default_lists(defaults: Path | None, folder: Path = INPUT, *, tell: Tell | None = None) -> list[str]:
    """First start of a copy: the lists that came with the image into ``folder``, then loaded if the database has no companies.

    A kind of list the folder has already (a newer upload, say) is not copied. Loaded only once: on later starts the
    database has its companies and nothing is done. Problems are returned as lines, so the site still starts.
    """
    lines: list[str] = []

    def note(line: str) -> None:
        lines.append(line)
        if tell:
            tell(line)

    if defaults and defaults.is_dir() and defaults.resolve() != folder.resolve():
        folder.mkdir(parents=True, exist_ok=True)
        for src in sorted(defaults.glob("*.csv")):
            kind = re.sub(r"_\d{2}_\d{2}_\d{4}\.csv$|\.csv$", "", src.name)
            if (folder / src.name).exists() or (src.name != f"{kind}.csv" and newest_file(folder, kind)):
                continue
            shutil.copy2(src, folder / src.name)
            note(f"{src.name}: copied into {folder}")
    if Company.objects.exists():
        return lines
    try:
        run = load_lists(folder, tell=tell)
        note(run.message)
        if not Assumption.objects.exists() and (folder / SETTINGS_FILE.name).exists():
            load_settings(folder / SETTINGS_FILE.name, run=run, tell=tell)
            run.save(update_fields=["log"])
    except (TaskError, JobRunning) as exc:
        note(f"the lists were not loaded: {exc}")
    return lines


def decide_actions(factors: dict[tuple[str, str, str], float], folder: Path = INPUT) -> int:
    """Fill in the factor of corporate actions that wait for review, in ``corporate_actions.csv``; key: (symbol, ex-date, kind).

    The row keeps the status ``review`` with its factor, which is how the next build from the exchanges' files keeps the
    decision. Returns how many rows were changed; the file is loaded by the next :func:`load_lists`.
    """
    path = folder / ACTIONS.name
    if not path.exists():
        raise TaskError(f"no {path}")
    for factor in factors.values():
        if not 0 < factor < 1000:
            raise TaskError(f"a factor must be above 0 and below 1000, not {factor:g}")
    rows, changed = read_action_rows(path), 0
    for i, a in enumerate(rows):
        f = factors.get((a.symbol, a.ex_date.isoformat(), a.kind))
        if f is not None and a.status == "review" and a.factor is None:
            rows[i] = dataclasses.replace(a, factor=f, note=f"{a.note + '; ' if a.note else ''}factor {f:g} set by hand {date.today()}")
            changed += 1
    if changed:
        part = path.with_name(f".{path.name}.part")
        part.write_text(corporate_actions.to_csv(rows), encoding="utf-8")
        part.replace(path)
    return changed


# --------------------------------------------------------------------------- filings, ratios, values

def filing_folders() -> list[Path]:
    """Where the import looks by default: the filings archive, and Watchlist/ (filings put there by hand, uploads)."""
    return [Path(settings.ARCHIVE_DIR), Path(settings.WATCHLIST_DIR)]


def import_and_calculate(folder: Path | None = None, force: bool = False, *, started_from: str = "command", parent: BatchRun | None = None,
                         tell: Tell | None = None) -> tuple[BatchRun | None, BatchRun]:
    """Every filing below ``folder`` (by default the archive and Watchlist/) into the database, then the ratios of the companies
    with something new; nothing between them."""
    if folder is not None and not folder.is_dir():
        raise TaskError(f"{folder} is not a folder")
    folders = [folder] if folder is not None else [f for f in filing_folders() if f.is_dir()]
    with lock():
        run, count = import_folder(folders, force=force, started_from=started_from, parent=parent)
        lines = [f"files: {count['new']} new, {count['known']} known, {count['twice']} the same twice"
                 + (f", {count['damaged']} damaged and left out (see the log)" if count.get("damaged") else "")]
        if run:
            lines.append(f"filings: {run.done} imported, {run.failed} not imported, {run.skipped} unchanged")
            lines += [f"  NOT IMPORTED {item.filing.name}: {item.message}" for item in run.items.filter(status="failed").select_related("filing")]
            lines += [f"  CHECK FAILED {c.filing.name} FY{c.fiscal_year} {c.name}: {c.expected} ≠ {c.actual}"
                      for c in ValidationCheck.objects.filter(filing__in=run.items.values("filing"), passed=False, severity="error").select_related("filing")]
            for line in lines:
                say(run, line, tell)
            run.save(update_fields=["log"])
        elif tell:
            tell(lines[0])
        done = calculate_all(force=force, started_from=started_from, parent=parent)
        say(done, f"ratios: {done.done} companies calculated, {done.skipped} unchanged, {done.failed} failed", tell)
        for item in done.items.filter(status="failed").select_related("company"):
            say(done, f"  FAILED {item.company}: {item.message}", tell)
        done.save(update_fields=["log"])
    return run, done


def value(companies=None, *, started_from: str = "command", parent: BatchRun | None = None, tell: Tell | None = None, **options) -> BatchRun:
    """Default values of the companies given, or of all with ratios (:func:`webapp.analysis.valuation.value_all`)."""
    return valuation.value_all(companies, tell=tell, started_from=started_from, parent=parent, **options)


# --------------------------------------------------------------------------- backups

def _postgres() -> tuple[list[str], dict[str, str], str]:
    d = connection.settings_dict
    return ["-h", str(d["HOST"]), "-p", str(d["PORT"]), "-U", d["USER"]], {**os.environ, "PGPASSWORD": d["PASSWORD"] or ""}, d["NAME"]


def _call(command: list[str], env: dict[str, str]) -> None:
    try:
        subprocess.run(command, env=env, check=True, capture_output=True, text=True)
    except FileNotFoundError:
        raise TaskError(f"{command[0]} is not installed") from None
    except subprocess.CalledProcessError as exc:
        raise TaskError(f"{command[0]} failed: {exc.stderr.strip()[-500:]}") from None


def backup(folder: Path | None = None, *, started_from: str = "command", parent: BatchRun | None = None, tell: Tell | None = None) -> BatchRun:
    """``db_<time>.dump`` (the database, pg_dump's own format) and ``filings.tar.gz`` (the original filings: the media folder
    and the archive, which the database refers to) in ``folder``.

    Filings are only ever added, so one archive of them is enough; it is replaced each time. A file is renamed into place
    only when it is complete.
    """
    folder = Path(folder or settings.BACKUP_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    with job("backup", scope={"folder": str(folder)}, started_from=started_from, parent=parent) as run:
        args, env, name = _postgres()
        dump = folder / f"db_{timezone.localtime():%Y-%m-%d_%H%M%S}.dump"
        part = dump.with_suffix(".part")
        _call(["pg_dump", "-Fc", *args, "-f", str(part), name], env)
        part.replace(dump)
        say(run, f"database: {dump} ({dump.stat().st_size / 1e6:.1f} MB)", tell)
        for gone in prune(folder):
            say(run, f"removed the older backup {gone.name} (the last {keep_count(folder)} are kept)", tell)
        archive, part = folder / "filings.tar.gz", folder / "filings.tar.gz.part"
        media, archive_dir = Path(settings.MEDIA_ROOT), Path(settings.ARCHIVE_DIR)
        with tarfile.open(part, "w:gz") as tar:
            if media.exists():
                tar.add(media, arcname="media")
            if archive_dir.exists():                        # the database refers to these files: a backup needs them
                tar.add(archive_dir, arcname="archives")
        part.replace(archive)
        say(run, f"filings: {archive} ({archive.stat().st_size / 1e6:.1f} MB)", tell)
        run.done = run.total = 2
        run.message = str(dump)
        run.save()
    return run


KEEP_FILE, KEEP = "keep.txt", 7          # in the backup folder: how many of the backups made here are kept


def keep_count(folder: Path | None = None) -> int:
    """How many ``db_*.dump`` files a backup keeps (the Backups page sets it; 7 if never set)."""
    path = Path(folder or settings.BACKUP_DIR) / KEEP_FILE
    try:
        return max(1, int(path.read_text().strip()))
    except (OSError, ValueError):
        return KEEP


def set_keep(count: int, folder: Path | None = None) -> None:
    folder = Path(folder or settings.BACKUP_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / KEEP_FILE).write_text(f"{max(1, count)}\n")


def prune(folder: Path | None = None) -> list[Path]:
    """Remove the oldest backups made here beyond the number kept. Uploaded files and the filings archive are left alone."""
    folder = Path(folder or settings.BACKUP_DIR)
    made = sorted(folder.glob("db_*.dump"), key=lambda p: p.name, reverse=True)       # the name holds the time
    gone = made[keep_count(folder):]
    for path in gone:
        path.unlink(missing_ok=True)
    return gone


BACKUP_NAME = re.compile(r"^[\w.-]+\.(dump|tar\.gz)$")


def backup_files(folder: Path | None = None) -> list[dict]:
    """The database backups and filings archives in the backup folder, newest first."""
    folder = Path(folder or settings.BACKUP_DIR)
    if not folder.is_dir():
        return []
    out = []
    for path in folder.iterdir():
        if path.is_file() and BACKUP_NAME.match(path.name) and not path.name.startswith("."):
            stat = path.stat()
            out.append({"name": path.name, "size": stat.st_size, "time": datetime.fromtimestamp(stat.st_mtime, timezone.get_current_timezone()),
                        "database": path.name.endswith(".dump"), "uploaded": path.name.startswith(("uploaded_", "filings_uploaded_"))})
    return sorted(out, key=lambda f: f["time"], reverse=True)


def backup_path(name: str, folder: Path | None = None) -> Path:
    """A file of the backup folder by its name; an error for any other name (no paths)."""
    folder = Path(folder or settings.BACKUP_DIR)
    if not BACKUP_NAME.match(name) or name.startswith(".") or not (folder / name).is_file():
        raise TaskError(f"no backup file {name}")
    return folder / name


def restore(dump: Path, filings: Path | None = None, *, started_from: str = "command", tell: Tell | None = None) -> BatchRun:
    """Replace the database with ``dump``, then bring its tables up to this version; add the filings of ``filings`` that are missing.

    All or nothing for the database (one transaction). The job is recorded afterwards, in the restored database: the
    record of a job that was running then cannot be kept across the restore.
    """
    if not dump.is_file():
        raise TaskError(f"no backup file {dump}")
    started, lines = timezone.now(), []

    def note(line: str) -> None:
        lines.append(line)
        if tell:
            tell(line)

    with lock():
        args, env, name = _postgres()
        _call(["pg_restore", "--clean", "--if-exists", "--no-owner", "--single-transaction", *args, "-d", name, str(dump)], env)
        note(f"database: replaced by {dump}")
        call_command("migrate", interactive=False, verbosity=0)
        stale = BatchRun.objects.filter(status__in=("queued", "running")).update(
            status="stopped", message="was running when the backup was made", finished_at=timezone.now())
        if stale:
            note(f"{stale} jobs of the backup were still running then; marked as stopped")
        if filings:
            note(f"filings: {_restore_filings(filings)} added from {filings}")
        return BatchRun.objects.create(kind="restore", scope={"dump": str(dump), "filings": str(filings) if filings else None}, status="finished",
                                       started_from=started_from, total=1, done=1, message=lines[0], log="\n".join(lines) + "\n",
                                       started_at=started, finished_at=timezone.now())


def _restore_filings(archive: Path) -> int:
    """The files of the backup's ``media/`` and ``archives/`` folders that are not in ``MEDIA_ROOT`` and ``ARCHIVE_DIR``;
    present ones are left alone."""
    added = 0
    roots = {"media/": Path(settings.MEDIA_ROOT), "archives/": Path(settings.ARCHIVE_DIR)}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            prefix = next((p for p in roots if member.name.startswith(p)), None)
            if not member.isfile() or prefix is None:
                continue
            root = roots[prefix]
            target = root / member.name.removeprefix(prefix)
            if target.exists():
                continue
            member = member.replace(name=member.name.removeprefix(prefix))
            tar.extract(member, root, filter="data")
            added += 1
    return added


# --------------------------------------------------------------------------- everything

def update(*, folder: Path = INPUT, watchlist: Path | None = None, force: bool = False,
           offline: bool = False, started_from: str = "command", tell: Tell | None = None) -> BatchRun:
    """The whole chain, as a scheduled update runs it: corporate actions, lists, import and ratios, default values, backup.
    Nothing is downloaded: the filings are those in the archive (archives/) and Watchlist/, put there by the owner's pipeline or by hand. A failed step is recorded and the next one still runs. The valuation settings are not read from the file: the database
    is their master (F3), changed on the Settings page."""
    with job("update", scope={"force": force}, force=force, started_from=started_from) as run:
        steps = [
            ("corporate actions", lambda: load_actions(folder, load=False, started_from=started_from, parent=run, tell=tell)),
            ("lists", lambda: load_lists(folder, started_from=started_from, parent=run, tell=tell)),
            ("import and ratios", lambda: import_and_calculate(watchlist, force, started_from=started_from, parent=run, tell=tell)),
            ("default values", lambda: value(started_from=started_from, parent=run, tell=tell, force=force, fetch=not offline)),
            ("backup", lambda: backup(started_from=started_from, parent=run, tell=tell)),
        ]
        run.total = len(steps)
        failed = []
        for name, step in steps:
            say(run, f"== {timezone.localtime():%Y-%m-%d %H:%M:%S} {name}", tell)
            run.save(update_fields=["log"])
            try:
                check(run)
                step()
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001 — the next step still runs, as night.sh did
                if not isinstance(exc, TaskError):
                    log.exception("update step %s failed", name)
                failed.append(name)
                say(run, f"FAILED {name}: {type(exc).__name__}: {exc}", tell)
            else:
                run.done += 1
            run.failed = len(failed)
            run.save()
        run.message = f"finished, with failures: {', '.join(failed)}" if failed else "finished"
        say(run, f"== {timezone.localtime():%Y-%m-%d %H:%M:%S} {run.message}", tell)
        run.save()
    return run
