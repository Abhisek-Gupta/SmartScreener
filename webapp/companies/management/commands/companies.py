"""``python manage.py companies [TEXT …]``: find companies as the companies page does."""

from django.core.management.base import BaseCommand

from webapp.companies.search import describe, search


class Command(BaseCommand):
    help = ("Find companies by name, NSE symbol, BSE code or short name, ISIN, CIN, or an old name or symbol; "
            "exact codes first. Without text: all companies by name.")

    def add_arguments(self, parser):
        parser.add_argument("text", nargs="*", help="what to look for; several words must all be in the name")
        parser.add_argument("--with-filings", action="store_true", help="only companies with imported filings")
        parser.add_argument("--limit", type=int, default=20, help="at most this many (default %(default)s; 0: all)")

    def handle(self, *args, text, with_filings, limit, **options):
        query = " ".join(text)
        found = search(query, with_filings)
        total = found.count()
        companies = list(found[:limit] if limit else found)
        self.stdout.write(f"{'Key':<14} {'Name':<44} {'NSE':<12} {'BSE':<8} {'Filings':>7}  {'Years':<13} Bases")
        for r in describe(companies, query):
            c = r.company
            notes = [n for n in ("no longer listed" if c.status != "active" else "",
                                 f"{c.get_company_type_display().lower()}: DCF not meaningful yet" if r.financial else "",
                                 f"{r.failed_checks} failed checks" if r.failed_checks else "", f"was {r.old}" if r.old else "") if n]
            self.stdout.write(f"{r.key:<14} {c.name[:44]:<44} {c.nse_symbol or '':<12} {c.bse_code or '':<8} {r.filings:>7}  "
                              f"{r.years:<13} {', '.join(r.bases)}{'  (' + '; '.join(notes) + ')' if notes else ''}")
        self.stdout.write(f"{total} found" + (f", {len(companies)} shown (--limit 0 for all)" if len(companies) < total else ""))
