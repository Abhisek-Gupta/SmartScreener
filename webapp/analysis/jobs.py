"""Jobs over many companies or files: one heavy job at a time, recorded wherever it was started (docs/portal_design.md §3).

The portal, the command line and the schedule all go through :func:`job`, so each sees the jobs of the others.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta

from django.db import connection
from django.utils import timezone

from webapp.analysis.models import BatchRun

LOCK = 0x53534A42          # PostgreSQL advisory lock of the heavy jobs ("SSJB")


class JobRunning(Exception):
    """Another heavy job holds the lock."""


class Cancelled(Exception):
    """The user asked the job to stop."""


_queued: ContextVar[BatchRun | None] = ContextVar("queued", default=None)
_waiting: ContextVar[bool] = ContextVar("waiting", default=False)


@contextmanager
def waiting() -> Iterator[None]:
    """Jobs started in this block wait for a running one instead of refusing to start."""
    token = _waiting.set(True)
    try:
        yield
    finally:
        _waiting.reset(token)


@contextmanager
def take_over(run: BatchRun) -> Iterator[None]:
    """The first job of ``run``'s kind started in this block is ``run`` itself, a job queued by the portal; it waits for the lock."""
    tokens = _queued.set(run), _waiting.set(True)
    try:
        yield
    finally:
        _queued.reset(tokens[0])
        _waiting.reset(tokens[1])


def cancel(pk: int) -> str:
    """Ask a job to stop. Returns what happened, for the user."""
    run = BatchRun.objects.filter(pk=pk).first()
    if run is None:
        return f"no job {pk}"
    if run.status == "queued":
        BatchRun.objects.filter(pk=pk, status="queued").update(cancel=True, status="stopped", message="cancelled before it started",
                                                              finished_at=timezone.now())
        return f"job {pk} cancelled before it started"
    if run.status == "running":
        BatchRun.objects.filter(pk=pk).update(cancel=True)
        return f"job {pk} stops after the item it is working on"
    return f"job {pk} has ended already ({run.get_status_display().lower()})"


def check(run: BatchRun) -> None:
    """Raise :class:`Cancelled` if the user asked this job, or the update it is a step of, to stop. Called between items."""
    if BatchRun.objects.filter(pk__in=[run.pk, run.parent_id], cancel=True).exists():
        raise Cancelled("stopped on request")


def running() -> BatchRun | None:
    """The heavy job that is running now. A job the database calls running while nobody holds the lock is dead and is stopped."""
    if BatchRun.objects.filter(status="running").exists() and not lock_held():
        clear_dead()
    return BatchRun.objects.filter(status="running", parent=None).order_by("-started_at").first()


def lock_held() -> bool:
    """Whether some connection, this one included, holds the lock of the heavy jobs (it is let go when its process ends)."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted AND classid = 0 AND objid = %s "
                       "AND objsubid = 1 AND database = (SELECT oid FROM pg_database WHERE datname = current_database()))", [LOCK])
        return cursor.fetchone()[0]


DEAD = "its process ended without finishing (killed, or the computer stopped); what it did is kept"


def clear_dead() -> list[int]:
    """Stop the jobs, and their steps, that are recorded as running though no job holds the lock. Returns their ids."""
    dead = list(BatchRun.objects.filter(status="running"))
    for run in dead:
        run.status, run.message, run.finished_at = "stopped", DEAD, timezone.now()
        run.log += f"STOPPED: {DEAD}\n"
        run.save(update_fields=["status", "message", "finished_at", "log"])
    return [r.pk for r in dead]


STUCK_AFTER = 60            # seconds a job may wait with nothing running before the worker is thought to be missing


def stuck() -> BatchRun | None:
    """The oldest waiting job if it has waited too long while nothing runs: the worker (``manage.py qcluster``) is not running."""
    if running():
        return None
    since = timezone.now() - timedelta(seconds=STUCK_AFTER)
    return BatchRun.objects.filter(status="queued", parent=None, queued_at__lt=since).order_by("queued_at").first()


@contextmanager
def lock(wait: bool = False) -> Iterator[None]:
    """Hold the lock of the heavy jobs. Taken again by the same connection it is only counted, so jobs can call each other.

    Without ``wait`` a held lock is an error that names the job holding it.
    """
    with connection.cursor() as cursor:
        if wait or _waiting.get():
            cursor.execute("SELECT pg_advisory_lock(%s)", [LOCK])
        else:
            cursor.execute("SELECT pg_try_advisory_lock(%s)", [LOCK])
            if not cursor.fetchone()[0]:
                other = running()
                raise JobRunning("a job is running" + (f": {other.get_kind_display()} (job {other.pk}, started "
                                                       f"{timezone.localtime(other.started_at or other.queued_at):%Y-%m-%d %H:%M})" if other else ""))
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [LOCK])


@contextmanager
def job(kind: str, *, scope: dict | None = None, force: bool = False, total: int = 0, skipped: int = 0,
        started_from: str = "command", parent: BatchRun | None = None, wait: bool = False) -> Iterator[BatchRun]:
    """Record a job and hold the lock while it runs. An error stops it: it is kept as ``stopped`` with the reason, then raised."""
    with lock(wait):
        queued = _queued.get()
        if queued is not None and queued.kind == kind and parent is None:
            _queued.set(None)
            run = queued
            run.scope, run.force, run.total, run.skipped = {**run.scope, **(scope or {})}, force, total, skipped
            run.status, run.started_at = "running", timezone.now()
            run.save()
        else:
            run = BatchRun.objects.create(kind=kind, scope=scope or {}, force=force, total=total, skipped=skipped, status="running",
                                          started_from=started_from, parent=parent, started_at=timezone.now())
        try:
            yield run
        except BaseException as exc:
            run.status, run.message, run.finished_at = "stopped", f"{type(exc).__name__}: {exc}", timezone.now()
            say(run, f"STOPPED: {run.message}")
            run.save()
            raise
        if run.status == "running":
            run.status, run.finished_at = "finished", timezone.now()
            run.save()


Tell = Callable[[str], None]


def say(run: BatchRun, line: str, tell: Tell | None = None) -> None:
    """Add a line to the job's log (stored with its next save) and pass it on, e.g. to the screen."""
    run.log += line + "\n"
    if tell:
        tell(line)


class _ToJob(logging.Handler):
    def __init__(self, run: BatchRun, tell: Tell | None):
        super().__init__(logging.INFO)
        self.run, self.tell = run, tell
        self.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        say(self.run, self.format(record), self.tell)


@contextmanager
def capture(run: BatchRun, *loggers: str, tell: Tell | None = None) -> Iterator[None]:
    """What the named loggers say at INFO or above goes into the job's log while the block runs."""
    handler, old = _ToJob(run, tell), {}
    for name in loggers:
        logger = logging.getLogger(name)
        old[name] = logger.level, logger.propagate
        logger.setLevel(min(logger.level or logging.INFO, logging.INFO))
        logger.propagate = False                            # said once, through ``tell``, not again by the root logger
        logger.addHandler(handler)
    try:
        yield
    finally:
        for name, (level, propagate) in old.items():
            logger = logging.getLogger(name)
            logger.removeHandler(handler)
            logger.setLevel(level)
            logger.propagate = propagate
        run.save(update_fields=["log"])
