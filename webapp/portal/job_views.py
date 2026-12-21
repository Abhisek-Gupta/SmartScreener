"""The Jobs page: start, follow and stop the long actions (docs/portal_design.md §4)."""

from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from datetime import time

from webapp.analysis import jobs, schedules
from webapp.analysis.models import BatchRun, ScheduledJob
from webapp.analysis.worker import queue
from webapp.portal.job_forms import FORMS

ACTIVE = ("queued", "running")


def job_list(request):
    forms = [(kind, title, form_class(prefix=kind), " ".join((form_class.__doc__ or "").split()))
             for kind, (title, form_class) in FORMS.items()]
    running = jobs.running()                    # first: a dead job is stopped before the list is read
    page = Paginator(BatchRun.objects.filter(parent=None).order_by("-pk"), 50).get_page(request.GET.get("page"))
    planned = [(j, schedules.next_run(j)) for j in ScheduledJob.objects.select_related("last_run")]
    return render(request, "portal/jobs.html", {"page": page, "forms": forms, "running": running, "stuck": jobs.stuck(),
                                                "planned": planned, "schedulable": dict(ScheduledJob.KINDS),
                                                "days": list(enumerate(ScheduledJob.DAYS)),
                                                "waiting": BatchRun.objects.filter(status="queued", parent=None).count()})


@require_POST
def start(request, kind: str):
    if kind not in FORMS:
        messages.error(request, f"no job {kind}")
        return redirect("jobs")
    title, form_class = FORMS[kind]
    form = form_class(request.POST, prefix=kind)
    if not form.is_valid():
        messages.error(request, f"{title}: " + "; ".join(f"{k}: {' '.join(v)}" for k, v in form.errors.items()))
        return redirect("jobs")
    run = queue(kind, form.request())
    messages.success(request, f"{title}: job {run.pk} {'waits for the one running' if jobs.running() else 'started'}")
    return redirect("job", pk=run.pk)


def job_detail(request, pk: int):
    stuck = jobs.stuck()                        # also stops a dead job, before it is read
    run = get_object_or_404(BatchRun, pk=pk)
    context = {"run": run, "active": run.status in ACTIVE or run.steps.filter(status__in=ACTIVE).exists(),
               "steps": run.steps.order_by("pk"), "failed": run.items.filter(status="failed").select_related("company", "filing")[:200],
               "failed_count": run.items.filter(status="failed").count(), "log": run.log.splitlines()[-300:],
               "log_lines": run.log.count("\n"), "stuck": stuck}
    if request.htmx:
        return render(request, "portal/_job.html", context)
    return render(request, "portal/job.html", context)


@require_POST
def stop(request, pk: int):
    messages.info(request, jobs.cancel(pk))
    return redirect("job", pk=pk)


@require_POST
def schedule_add(request, kind: str):
    """The same form as Start, with a time and weekdays: the job then starts by itself (off until one is added, Q5)."""
    if kind not in dict(ScheduledJob.KINDS):
        messages.error(request, f"a {kind} job cannot be scheduled")
        return redirect("jobs")
    title, form_class = FORMS[kind]
    form = form_class(request.POST, prefix=kind)
    try:
        at = time.fromisoformat(request.POST.get("at", ""))
        days = sorted({int(d) for d in request.POST.getlist("weekdays") if 0 <= int(d) <= 6})
    except ValueError:
        at, days = None, []
    if not form.is_valid() or at is None or not days:
        problems = [f"{k}: {' '.join(v)}" for k, v in form.errors.items()] + (["give a time"] if at is None else []) + (["choose a day"] if not days else [])
        messages.error(request, f"{title} not scheduled: " + "; ".join(problems))
        return redirect("jobs")
    job = ScheduledJob.objects.create(kind=kind, request=form.request(), at=at, weekdays=days)
    schedules.sync(job)
    messages.success(request, f"{title}: {job.days()} at {at:%H:%M}, first on {schedules.next_run(job):%a %d %b %H:%M}. "
                              "It starts only while the worker runs.")
    return redirect("jobs")


@require_POST
def schedule_toggle(request, pk: int):
    job = get_object_or_404(ScheduledJob, pk=pk)
    job.enabled = not job.enabled
    job.save(update_fields=["enabled"])
    schedules.sync(job)
    messages.success(request, f"{job.get_kind_display()} at {job.at:%H:%M} {'on' if job.enabled else 'off'}.")
    return redirect("jobs")


@require_POST
def schedule_delete(request, pk: int):
    job = get_object_or_404(ScheduledJob, pk=pk)
    schedules.remove(job)
    job.delete()
    messages.success(request, f"{job.get_kind_display()} at {job.at:%H:%M} removed from the schedule.")
    return redirect("jobs")
