"""``python manage.py update``: the whole chain as one job, as a scheduled update runs it. It downloads nothing."""

from django.conf import settings
from django.core.management.base import CommandError

from webapp.analysis import tasks
from webapp.analysis.management.commands._job import JobCommand


class Command(JobCommand):
    help = ("Corporate actions, lists, import and ratios, default values, backup. A failed step is reported and the next one still runs. "
            "The filings are those of archives/ and Watchlist/: nothing is downloaded.")

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument("--force", action="store_true", help="read all filings and calculate and value all companies again")
        parser.add_argument("--offline", action="store_true", help="value with the stored prices; nothing is asked of Yahoo")

    def handle(self, *args, wait, force, offline, **options):
        run = self.run_job(wait, lambda: tasks.update(force=force, offline=offline, folder=settings.INPUT_DIR, tell=self.tell))
        if run.failed:
            raise CommandError(run.message)
