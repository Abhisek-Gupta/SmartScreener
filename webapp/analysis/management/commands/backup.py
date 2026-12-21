"""``python manage.py backup``: the database and the original filings into backups/."""

from pathlib import Path

from webapp.analysis import tasks
from webapp.analysis.management.commands._job import JobCommand


class Command(JobCommand):
    help = "Write backups/db_<time>.dump (the database) and backups/filings.tar.gz (the original filings)."

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument("--folder", type=Path, help="default: backups/ (DJANGO_BACKUP_DIR)")

    def handle(self, *args, wait, folder, **options):
        self.run_job(wait, lambda: tasks.backup(folder, tell=self.tell))
