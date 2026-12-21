"""``python manage.py import_filings [FOLDER]``: filings into the database (by default from archives/ and Watchlist/), then the ratios they change."""

from contextlib import nullcontext
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from webapp.analysis.jobs import Cancelled, JobRunning, waiting
from webapp.analysis.tasks import TaskError, import_and_calculate


class Command(BaseCommand):
    help = "Import every filing (.xml, inline .html, also .gz) below a folder (default: archives/ and Watchlist/) and calculate the ratios of companies with something new."

    def add_arguments(self, parser):
        parser.add_argument("folder", type=Path, nargs="?", help="default: the archive (archives/) and Watchlist/")
        parser.add_argument("--force", action="store_true", help="read all filings and calculate all companies again")
        parser.add_argument("--wait", action="store_true", help="wait for a running job instead of stopping")

    def handle(self, *args, folder, force, wait, **options):
        try:
            with waiting() if wait else nullcontext():
                import_and_calculate(folder, force, tell=self.stdout.write)
        except (JobRunning, TaskError, Cancelled) as exc:
            raise CommandError(str(exc)) from None
