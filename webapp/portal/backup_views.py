"""The Backups page: make, list, download, upload, delete and restore backups (docs/portal_design.md §4).

A backup is ``db_<time>.dump`` (the database) and ``filings.tar.gz`` (the original filings) in the backup folder; the last N
made here are kept (``keep.txt``). Uploaded files are kept until deleted. A restore replaces the whole database, users and jobs
included: it runs as a job, after the word ``restore`` is typed and the browser has asked once more.
"""

from __future__ import annotations

import re

from django.conf import settings
from django.contrib import messages
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from webapp.analysis import jobs, tasks
from webapp.analysis.models import BatchRun
from webapp.analysis.worker import queue

MAX_UPLOAD = 4 * 2**30                 # a backup of a full copy with its filings is a few GB at most


def backups(request):
    files = tasks.backup_files()
    return render(request, "portal/backups.html", {
        "dumps": [f for f in files if f["database"]], "archives": [f for f in files if not f["database"]],
        "keep": tasks.keep_count(), "folder": settings.BACKUP_DIR, "running": jobs.running(),
        "last": BatchRun.objects.filter(kind__in=("backup", "restore")).order_by("-pk")[:5]})


@require_POST
def make(request):
    run = queue("backup")
    messages.success(request, f"Backup: job {run.pk} {'waits for the one running' if jobs.running() else 'started'}")
    return redirect("job", pk=run.pk)


def download(request, name: str):
    try:
        path = tasks.backup_path(name)
    except tasks.TaskError as exc:
        raise Http404(str(exc)) from exc
    return FileResponse(path.open("rb"), as_attachment=True, filename=path.name)


@require_POST
def delete(request, name: str):
    try:
        tasks.backup_path(name).unlink()
    except tasks.TaskError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"{name} deleted.")
    return redirect("backups")


@require_POST
def keep(request):
    try:
        count = int(request.POST.get("keep", ""))
        if not 1 <= count <= 1000:
            raise ValueError
    except ValueError:
        messages.error(request, "Keep between 1 and 1000 backups.")
        return redirect("backups")
    tasks.set_keep(count)
    gone = tasks.prune()
    messages.success(request, f"The last {count} backups made here are kept" + (f"; {len(gone)} older removed." if gone else "."))
    return redirect("backups")


@require_POST
def upload(request):
    """A database backup (pg_dump's own format, begins with PGDMP) or a filings archive (gzip), from this or another copy."""
    f = request.FILES.get("file")
    if f is None:
        messages.error(request, "Choose a file.")
        return redirect("backups")
    head = next(f.chunks(8), b"")
    stem = re.sub(r"[^\w.-]+", "_", f.name).lstrip(".")
    when = f"{timezone.localtime():%Y-%m-%d_%H%M%S}"
    if f.size > MAX_UPLOAD:
        messages.error(request, f"{f.name}: larger than {MAX_UPLOAD // 2**30} GB")
        return redirect("backups")
    if head.startswith(b"PGDMP"):
        name = f"uploaded_{when}_{stem.removesuffix('.dump')}.dump"
    elif head.startswith(b"\x1f\x8b"):
        name = f"filings_uploaded_{when}.tar.gz"
    else:
        messages.error(request, f"{f.name}: neither a database backup (.dump, made by this program) nor a filings archive (.tar.gz)")
        return redirect("backups")
    folder = settings.BACKUP_DIR
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f".{name}.part"
    with part.open("wb") as fh:
        for chunk in f.chunks():
            fh.write(chunk)
    part.replace(folder / name)
    messages.success(request, f"{f.name}: kept as {name}.")
    return redirect("backups")


@require_POST
def restore(request):
    data = request.POST
    if data.get("confirm", "").strip().lower() != "restore":
        messages.error(request, "Not restored: type the word restore to confirm.")
        return redirect("backups")
    try:
        dump = tasks.backup_path(data.get("dump", ""))
        filings = tasks.backup_path(data["filings"]) if data.get("filings") else None
    except tasks.TaskError as exc:
        messages.error(request, f"Not restored: {exc}")
        return redirect("backups")
    if not dump.name.endswith(".dump") or (filings and not filings.name.endswith(".tar.gz")):
        messages.error(request, "Not restored: choose a database backup, and a filings archive or none.")
        return redirect("backups")
    queue("restore", {"dump": dump.name, "filings": filings.name if filings else ""})
    messages.success(request, f"Restore of {dump.name} {'waits for the job running' if jobs.running() else 'started'}. "
                              "When it is done, this copy holds the backup's data, users and jobs: you may have to log in again, "
                              "with the password of the backup.")
    return redirect("backups")
