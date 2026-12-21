"""``python manage.py jobs [ID] [--cancel ID]``: the jobs of this copy, wherever they were started."""

from django.utils import timezone

from webapp.analysis import jobs
from webapp.analysis.management.commands._job import JobCommand
from webapp.analysis.models import BatchRun


def _when(t) -> str:
    return f"{timezone.localtime(t):%Y-%m-%d %H:%M}" if t else "–"


class Command(JobCommand):
    help = "The latest jobs; with ID one job's steps, failed items and log; --cancel ID stops a job."

    def add_arguments(self, parser):
        parser.add_argument("id", nargs="?", type=int)
        parser.add_argument("--cancel", type=int, metavar="ID", help="stop this job (a waiting one does not start)")
        parser.add_argument("--limit", type=int, default=20, help="how many jobs (default 20)")
        parser.add_argument("--log", action="store_true", help="the whole log, not only its end")

    def handle(self, *args, id, cancel, limit, log, **options):
        if cancel:
            self.stdout.write(jobs.cancel(cancel))
            return
        if id:
            self.one(BatchRun.objects.filter(pk=id).first() or BatchRun(pk=id, kind="?"), log)
            return
        self.stdout.write(f"{'id':>6}  {'job':<18}{'from':<13}{'started':<17}{'status':<10}{'done':>7}{'unch.':>7}{'failed':>7}  message")
        for r in BatchRun.objects.filter(parent=None).order_by("-pk")[:limit]:
            self.stdout.write(f"{r.pk:>6}  {r.get_kind_display():<18}{r.get_started_from_display():<13}{_when(r.started_at or r.queued_at):<17}"
                              f"{r.get_status_display():<10}{r.done:>7}{r.skipped:>7}{r.failed:>7}  {r.message[:60]}")

    def one(self, r: BatchRun, whole: bool) -> None:
        if r.kind == "?":
            self.stdout.write(f"no job {r.pk}")
            return
        self.stdout.write(f"job {r.pk}: {r.get_kind_display()}, from {r.get_started_from_display().lower()}, {r.get_status_display().lower()}")
        self.stdout.write(f"  queued {_when(r.queued_at)}, started {_when(r.started_at)}, ended {_when(r.finished_at)}")
        self.stdout.write(f"  {r.total} in all: {r.done} done, {r.skipped} unchanged, {r.failed} failed" + (f"; {r.message}" if r.message else ""))
        for s in r.steps.order_by("pk"):
            self.stdout.write(f"  step {s.pk} {s.get_kind_display()}: {s.get_status_display().lower()}, {s.done} done, {s.failed} failed")
        failed = r.items.filter(status="failed").select_related("company", "filing")[:50]
        for item in failed:
            self.stdout.write(f"  FAILED {item.company or item.filing}: {item.message}")
        lines = r.log.splitlines()
        if lines:
            self.stdout.write("log:" if whole or len(lines) <= 40 else f"log (last 40 of {len(lines)} lines; --log for all):")
            for line in lines if whole else lines[-40:]:
                self.stdout.write(f"  {line}")
