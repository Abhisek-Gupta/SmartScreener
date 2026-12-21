"""D5 (2026-12-17): every copy has a daily price job after the market's close, switched on. An exception to Q5 (no schedules in
a new copy). Added once per database: a copy that already schedules prices keeps its own, and one removed later does not come back."""

from datetime import datetime, time, timedelta

from django.db import migrations
from django.utils import timezone

AT = time(16, 0)                # NSE and BSE close at 15:30 IST; Yahoo's prices follow within minutes
WEEKDAYS = [0, 1, 2, 3, 4]


def add(apps, schema_editor):
    ScheduledJob = apps.get_model("analysis", "ScheduledJob")
    Schedule = apps.get_model("django_q", "Schedule")
    if ScheduledJob.objects.filter(kind="prices").exists():
        return
    job = ScheduledJob.objects.create(kind="prices", request={}, at=AT, weekdays=WEEKDAYS, enabled=True)
    now = timezone.localtime()
    first = timezone.make_aware(datetime.combine(now.date(), AT), now.tzinfo)
    first = first if first > now else first + timedelta(days=1)
    # As webapp.analysis.schedules.sync makes it: one daily django-q schedule, which skips the days not chosen.
    Schedule.objects.update_or_create(name=f"scheduled job {job.pk}", defaults={
        "func": "webapp.analysis.worker.run_scheduled", "args": repr(job.pk), "kwargs": "", "schedule_type": "D", "repeats": -1,
        "next_run": first, "intended_date_kwarg": "intended"})


class Migration(migrations.Migration):
    dependencies = [
        ("analysis", "0008_scheduled_job"),
        ("django_q", "0016_schedule_intended_date_kwarg"),
    ]
    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
