"""``python manage.py load_actions``: corporate_actions.csv and dividends.csv from the exchanges' files in input/, then into the database."""

from pathlib import Path

from django.conf import settings

from webapp.analysis import tasks
from webapp.analysis.management.commands._job import JobCommand


class Command(JobCommand):
    help = "Make input/corporate_actions.csv and input/dividends.csv from corporateaction_nse_… and corporateaction_bse_…, then load them with the lists."

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument("--folder", type=Path, default=settings.INPUT_DIR, help="default %(default)s")
        parser.add_argument("--no-load", action="store_true", help="only write the file")

    def handle(self, *args, wait, folder, no_load, **options):
        self.run_job(wait, lambda: tasks.load_actions(folder, load=not no_load, tell=self.tell))
