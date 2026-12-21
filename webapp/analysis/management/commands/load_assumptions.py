"""``python manage.py load_assumptions``: the settings of the file are added to those of the copy (the database is the master, F3)."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from finlib.sources.companies import INPUT
from finlib.valuation.dcf import DCFError
from webapp.analysis.valuation import load_assumptions


class Command(BaseCommand):
    help = "Add the settings of the file to those of the copy, or update them. Settings not in the file stay (remove them on the Settings page)."

    def add_arguments(self, parser):
        parser.add_argument("file", nargs="?", type=Path, default=INPUT / "valuation_assumptions.csv", help="default %(default)s")

    def handle(self, *args, file, **options):
        try:
            count = load_assumptions(file)
        except (DCFError, OSError) as exc:
            raise CommandError(f"nothing was loaded: {exc}") from exc
        self.stdout.write("settings: " + ", ".join(f"{n} {what}" for what, n in count.items()))
