"""``python manage.py prices``: prices and market values of every listed company from Yahoo, in batches of 100."""

from django.core.management.base import CommandError

from webapp.analysis import valuation
from webapp.analysis.management.commands._job import JobCommand


class Command(JobCommand):
    help = "Price, market value and shares of every listed company from Yahoo Finance (only tickers are sent). Values nothing."

    def handle(self, *args, wait, **options):
        run = self.run_job(wait, lambda: valuation.fetch_prices(tell=self.tell))
        if run.total and not run.done:
            raise CommandError("no price received")         # so that the night script says FAILED
