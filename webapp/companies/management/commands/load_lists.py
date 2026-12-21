"""``python manage.py load_lists``: create or update the companies from the newest files in ``input/``."""

from datetime import date
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from finlib.sources.companies import INPUT
from webapp.analysis import tasks
from webapp.analysis.jobs import JobRunning


class Command(BaseCommand):
    help = ("Merge the newest exchange lists in input/ into companies.csv and company_changes.csv, and load those. "
            "A file that was loaded before is skipped.")

    def add_arguments(self, parser):
        parser.add_argument("--folder", type=Path, default=INPUT, help="default %(default)s")
        parser.add_argument("--as-of", type=date.fromisoformat, metavar="YYYY-MM-DD", help="date of the new files, if their names are wrong")

    def handle(self, *args, folder, as_of, **options):
        try:
            tasks.load_lists(folder, as_of, tell=self.stdout.write)
        except (tasks.TaskError, JobRunning) as exc:
            raise CommandError(str(exc)) from None
