"""``python manage.py correct COMPANY``: list, make or remove corrections of filed figures, as the filing page does."""

from django.core.management.base import BaseCommand, CommandError
from django.http import Http404

from webapp.filings.models import Correction
from webapp.filings.services import CorrectionError, correct, remove_correction


class Command(BaseCommand):
    help = ("Corrections of one company's figures. Without --field: list those in force. With --field, --year, --value and "
            "--note: set one (₹ crore; per-share figures in ₹). With --remove ID: go back to the filed value. "
            "The company is calculated again; value it again afterwards.")

    def add_arguments(self, parser):
        parser.add_argument("company", help="NSE symbol, BSE short name or BSE code")
        parser.add_argument("--basis", default="consolidated", choices=["consolidated", "standalone"])
        parser.add_argument("--field", help="the field's name, as in the export of the financials")
        parser.add_argument("--year", type=int, help="fiscal year, e.g. 2025 for the year to March 2025")
        parser.add_argument("--value", type=float)
        parser.add_argument("--note", default="", help="where the value is from (needed)")
        parser.add_argument("--remove", type=int, metavar="ID", help="the correction to remove")

    def handle(self, *args, company, basis, field, year, value, note, remove, **options):
        from webapp.portal.company_views import company_by_key

        try:
            found = company_by_key(company)
        except Http404 as exc:
            raise CommandError(str(exc)) from exc
        try:
            if remove is not None:
                c = Correction.objects.filter(company=found, pk=remove).first()
                if c is None:
                    raise CommandError(f"no correction {remove} of {found}")
                outcome, valued = remove_correction(c)
                self.stdout.write(f"removed; calculation {outcome}; default value: {valued}")
            elif field:
                if year is None or value is None:
                    raise CommandError("--field needs --year and --value")
                c, outcome, valued = correct(found, basis, field, year, value, note)
                self.stdout.write(f"correction {c.pk} set; calculation {outcome}; default value: {valued}")
        except CorrectionError as exc:
            raise CommandError(str(exc)) from exc
        for c in Correction.objects.filter(company=found, removed_at__isnull=True).order_by("basis", "fiscal_year", "field"):
            self.stdout.write(f"{c.pk:>6}  {c.basis:<13} FY{c.fiscal_year}  {c.field:<28} {c.value:>14,.2f}  {c.note}")
