"""Scheduled jobs: each :class:`ScheduledJob` is carried out by a daily django-q schedule that calls
:func:`webapp.analysis.worker.run_scheduled` at its time; that skips the days not chosen. No cron library is needed.

The scheduler is part of the worker (``manage.py qcluster``): with the worker stopped nothing starts. A schedule missed
because the worker or the computer was off runs once when the worker starts again (django-q's ``catch_up`` is off).
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from django.utils import timezone
from django_q.models import Schedule

from webapp.analysis.models import ScheduledJob

FUNC = "webapp.analysis.worker.run_scheduled"


def _name(job: ScheduledJob) -> str:
    return f"scheduled job {job.pk}"


def first_run(at: time, now: datetime | None = None) -> datetime:
    """The next moment of the local time ``at``: today if it is still ahead, else tomorrow."""
    now = timezone.localtime(now)
    moment = timezone.make_aware(datetime.combine(now.date(), at), now.tzinfo)
    return moment if moment > now else moment + timedelta(days=1)


def next_run(job: ScheduledJob, now: datetime | None = None) -> datetime | None:
    """When the job starts next: the first moment of its time on one of its weekdays."""
    if not job.enabled or not job.weekdays:
        return None
    moment = first_run(job.at, now)
    while moment.weekday() not in job.weekdays:
        moment += timedelta(days=1)
    return moment


def sync(job: ScheduledJob) -> None:
    """Make the django-q schedule match the job: one daily schedule while it is on, none while it is off."""
    if not job.enabled:
        remove(job)
        return
    Schedule.objects.update_or_create(name=_name(job), defaults={
        "func": FUNC, "args": repr(job.pk), "kwargs": "", "schedule_type": Schedule.DAILY, "repeats": -1,
        "next_run": first_run(job.at), "intended_date_kwarg": "intended"})


def remove(job: ScheduledJob) -> None:
    Schedule.objects.filter(name=_name(job)).delete()
