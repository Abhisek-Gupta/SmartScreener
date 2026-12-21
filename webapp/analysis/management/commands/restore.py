"""``python manage.py restore FILE [--filings FILE]``: replace the database with a backup."""

from pathlib import Path

from django.core.management.base import CommandError

from webapp.analysis import tasks
from webapp.analysis.management.commands._job import JobCommand


class Command(JobCommand):
    help = ("Replace the database with a backup (db_<time>.dump), all or nothing; its tables are then brought up to this version. "
            "--filings adds the filings of filings.tar.gz that are missing.")

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument("file", type=Path)
        parser.add_argument("--filings", type=Path, help="e.g. backups/filings.tar.gz")
        parser.add_argument("--yes", action="store_true", help="do not ask")

    def handle(self, *args, wait, file, filings, yes, **options):
        if not yes:
            self.stdout.write(f"Everything in the database now is replaced by {file}. Type restore to go on: ", ending="")
            if input().strip() != "restore":
                raise CommandError("nothing was changed")
        self.run_job(wait, lambda: tasks.restore(file, filings, tell=self.tell))
