"""Jobs started on the portal: queued as a ``batch_run`` record, run by the worker (``manage.py qcluster``) through the tasks.

The record is made at once, so the page can show the job while it waits; the worker's job takes that record over.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from django_q.tasks import async_task

from webapp.analysis import tasks
from webapp.analysis.jobs import take_over
from webapp.analysis.models import BatchRun, ScheduledJob
from webapp.analysis import valuation
from webapp.analysis.valuation import find_company

log = logging.getLogger(__name__)
def _companies(symbols: list[str] | None):
    if not symbols:
        return None
    found = {s: find_company(s.upper()) for s in symbols}
    if unknown := [s for s, c in found.items() if c is None]:
        raise tasks.TaskError(f"no listed company has the symbol, BSE code or short name {', '.join(unknown)}")
    return list(found.values())


def _run(run: BatchRun, r: dict) -> None:
    common = {"started_from": run.started_from}
    match run.kind:
        case "import":
            tasks.import_and_calculate(Path(r["folder"]) if r.get("folder") else None, bool(r.get("force")), **common)
        case "value":
            tasks.value(_companies(r.get("symbols")), force=bool(r.get("force")), fetch=not r.get("offline"), **common)
        case "update":
            tasks.update(force=bool(r.get("force")), offline=bool(r.get("offline")), folder=settings.INPUT_DIR, **common)
        case "prices":
            valuation.fetch_prices(**common)
        case "backup":
            tasks.backup(**common)
        case "load_lists":
            tasks.load_lists(settings.INPUT_DIR, **common)
        case "load_actions":
            tasks.load_actions(settings.INPUT_DIR, **common)
        case "fetch" | "industries":
            raise tasks.TaskError(f"a {run.kind} job is no longer part of the program: downloading is done outside it (docs/building_a_downloader.md)")
        case _:
            raise tasks.TaskError(f"a {run.kind} job cannot be started from the portal")


def run_queued(pk: int) -> None:
    """What the worker runs for a queued job. A job cancelled while it waited is not started."""
    run = BatchRun.objects.filter(pk=pk).first()
    if run is None or run.status != "queued":
        return
    if run.kind == "restore":
        _restore(run)
        return
    try:
        with take_over(run):
            _run(run, run.scope.get("request", {}))
    except Exception as exc:  # noqa: BLE001 — kept on the job; the worker goes on with the next
        if not isinstance(exc, (tasks.TaskError,)):
            log.exception("job %s failed", pk)
        run.refresh_from_db()
        if run.status == "queued":                         # it failed before its work began
            run.status, run.message, run.finished_at = "stopped", f"{type(exc).__name__}: {exc}", timezone.now()
            run.log += f"STOPPED: {run.message}\n"
            run.save()
        return
    run.refresh_from_db()
    if run.status == "queued":                             # e.g. an import with nothing new: no job of its own was needed
        run.status, run.message, run.started_at, run.finished_at = "finished", "nothing to do", timezone.now(), timezone.now()
        run.save()


def _restore(run: BatchRun) -> None:
    """A restore replaces the job tables too: its waiting record is gone afterwards, and the restore records itself in the
    restored database (tasks.restore). If it fails, the database is unchanged (one transaction) and the record says why."""
    r = run.scope.get("request", {})
    BatchRun.objects.filter(pk=run.pk).update(status="running", started_at=timezone.now())
    try:
        tasks.restore(tasks.backup_path(r["dump"]), tasks.backup_path(r["filings"]) if r.get("filings") else None, started_from=run.started_from)
    except Exception as exc:  # noqa: BLE001 — kept on the job
        if not isinstance(exc, tasks.TaskError):
            log.exception("restore %s failed", run.pk)
        message = f"{type(exc).__name__}: {exc}"
        BatchRun.objects.filter(pk=run.pk, kind="restore").update(status="stopped", message=message, log=f"STOPPED: {message}\n",
                                                                  finished_at=timezone.now())


def run_scheduled(pk: int, intended: str | None = None, **_) -> None:
    """What a django-q schedule runs at a scheduled job's time (webapp/analysis/schedules.py): on one of the job's weekdays,
    its job is recorded as started from the schedule and run at once. ``intended`` is the time it was due, as the worker may
    be busy with a long job when it comes."""
    job = ScheduledJob.objects.filter(pk=pk).first()
    due = timezone.localtime(datetime.fromisoformat(intended) if intended else timezone.now())
    if job is None or not job.enabled or due.weekday() not in job.weekdays:
        return
    run = BatchRun.objects.create(kind=job.kind, status="queued", started_from="schedule", scope={"request": job.request, "schedule": job.pk})
    ScheduledJob.objects.filter(pk=pk).update(last_run=run)
    run_queued(run.pk)


def queue(kind: str, request: dict | None = None, started_from: str = "portal") -> BatchRun:
    """Record a job as waiting and hand it to the worker."""
    run = BatchRun.objects.create(kind=kind, status="queued", started_from=started_from, scope={"request": request or {}})
    async_task("webapp.analysis.worker.run_queued", run.pk, task_name=f"job {run.pk} {kind}")
    return run
