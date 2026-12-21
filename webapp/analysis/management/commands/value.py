"""``python manage.py value [SYMBOL …]``: default values from the database.

``python manage.py value SYMBOL --set wacc=11% [--save --name …]``: a full valuation with chosen settings, printed; kept only with --save.
``python manage.py value --list-settings``: every setting and calculation rule with its default.

This is the program's command line for valuing (decision #56): the portal's functions on the portal's database.
"""

from contextlib import nullcontext

from django.core.management.base import BaseCommand, CommandError

from finlib.valuation.report import render
from finlib.valuation.settings import SettingError, describe_settings, parse_pairs
from webapp.analysis.jobs import Cancelled, JobRunning, waiting
from webapp.analysis.models import ValuationRun
from webapp.analysis.valuation import NotValued, find_company, value_all, value_on_request
from webapp.companies.search import financial_warning


def _rupees(v: float | None) -> str:
    return "–" if v is None else f"₹{v:,.0f}"


class Command(BaseCommand):
    help = ("Default values (the settings of the copy) of all companies with ratios, or of those given; only what has changed is valued "
            "again. With --set, --report or --save: a full valuation of the companies given, stored only with --save.")

    def add_arguments(self, parser):
        parser.add_argument("symbols", nargs="*", metavar="SYMBOL", help="NSE symbol, BSE code or BSE short name")
        parser.add_argument("--offline", action="store_true", help="use the last stored price instead of asking Yahoo Finance (only the ticker is sent there)")
        parser.add_argument("--force", action="store_true", help="also if nothing has changed")
        parser.add_argument("--allow-failed-checks", action="store_true", help="no longer needed: since 2026-12-17 a failed check makes a value weak instead of holding it back (kept so that old scripts run)")
        parser.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", dest="pairs",
                            help="a setting for a full valuation, may be repeated (--list-settings lists them)")
        parser.add_argument("--list-settings", action="store_true", dest="list_settings", help="list every setting and calculation rule, and stop")
        parser.add_argument("--report", action="store_true", help="print the full valuation with the settings of the copy")
        parser.add_argument("--save", action="store_true", help="keep the full valuation, with its time")
        parser.add_argument("--name", default="", help="name of the saved valuation")
        parser.add_argument("--wait", action="store_true", help="wait for a running job instead of stopping")

    def tell(self, line: str) -> None:
        self.stdout.write(line)
        self.stdout.flush()                                 # an overnight run is followed in its log

    def handle(self, *args, symbols, offline, force, allow_failed_checks, pairs, report, save, name, wait, list_settings, **options):
        if list_settings:
            self.stdout.write(describe_settings())
            return
        companies = {s.upper(): find_company(s.upper()) for s in symbols}
        if unknown := [s for s, c in companies.items() if c is None]:
            raise CommandError(f"no listed company has the symbol, BSE code or short name {', '.join(unknown)}")
        if pairs or report or save or name:
            if not symbols:
                raise CommandError("a full valuation needs the symbols of the companies")
            self.on_request(companies, pairs, save, name, fetch=not offline, allow_failed_checks=allow_failed_checks)
            return

        try:
            with waiting() if wait else nullcontext():
                run = value_all(companies.values() if symbols else None, fetch=not offline, force=force,
                                allow_failed_checks=allow_failed_checks, tell=self.tell)
        except (JobRunning, Cancelled) as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(f"{run.done} valued, {run.skipped} unchanged, {run.failed} not valued")
        rows = ValuationRun.objects.filter(kind="default", is_current=True).select_related("company").order_by("company__name")
        if symbols:
            rows = rows.filter(company__in=[c.pk for c in companies.values()])
        wide = max([12, *(len(str(v.company)) + 1 for v in rows)])
        self.stdout.write(f"{'':<{wide}}{'price':>9}{'low':>9}{'base':>9}{'high':>9}  status")
        for v in rows:
            self.stdout.write(f"{v.company!s:<{wide}}{_rupees(v.price):>9}{_rupees(v.value_low):>9}{_rupees(v.value_base):>9}{_rupees(v.value_high):>9}  {v.status}"
                              + (f" ({v.company.get_company_type_display()})" if financial_warning(v.company) else ""))
        for warning in sorted({w for v in rows if (w := financial_warning(v.company))}):
            self.stdout.write(f"  WARNING {warning}")
        for item in run.items.filter(status="failed").select_related("company"):
            self.stdout.write(f"  NOT VALUED {item.company}: {item.message}")
        notes = [n for v in rows for n in v.record.get("notes", [])]
        for note in sorted({n for n in notes if "without a source" in n}):
            self.stdout.write(f"  NOTE {note}")
        if no_price := sum(1 for n in notes if n.startswith("no market data")):
            self.stdout.write(f"  NOTE {no_price} companies without a price from Yahoo Finance; their notes say why")

    def on_request(self, companies, pairs, save, name, **options):
        try:
            values = dict(parse_pairs(pairs))
        except SettingError as exc:
            raise CommandError(str(exc)) from exc
        for n, (symbol, company) in enumerate(companies.items()):
            if n:
                self.stdout.write("\n")
            try:
                report, saved = value_on_request(company, values, save=save, name=name, **options)
            except (NotValued, SettingError) as exc:
                self.stdout.write(f"{symbol}: not valued: {exc}")
                continue
            if warning := financial_warning(company):
                self.stdout.write(f"WARNING {warning}")
            self.stdout.write(render(report))
            if saved:
                self.stdout.write(f"\nSaved as valuation {saved.pk} ({saved.run_at:%Y-%m-%d %H:%M})")
