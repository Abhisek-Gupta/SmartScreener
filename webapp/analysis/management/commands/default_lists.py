"""``python manage.py default_lists``: on the first start, the lists that came with the copy, loaded. Run by the image on each start."""

from django.conf import settings
from django.core.management.base import BaseCommand

from webapp.analysis import tasks


class Command(BaseCommand):
    help = ("Copy the lists that came with the image into input/ (kinds input/ has not got), and load them if the database has "
            "no companies yet. Does nothing on later starts. Never fails, so that the site starts; problems are printed.")

    def handle(self, *args, **options):
        lines = tasks.default_lists(settings.DEFAULTS_DIR, settings.INPUT_DIR, tell=self.stdout.write)
        if not lines:
            self.stdout.write("lists: nothing to do")
