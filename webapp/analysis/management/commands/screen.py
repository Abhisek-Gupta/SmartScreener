"""``python manage.py screen "QUERY"``: the screen page on the command line (webapp/analysis/screen.py)."""

import csv as csvlib
import sys

from django.core.management.base import BaseCommand, CommandError

from webapp.analysis import screen
from webapp.analysis.columns import fmt
from webapp.analysis.models import SavedScreen
from webapp.analysis.screen import BASES, COLUMNS, ScreenError


class Command(BaseCommand):
    help = "Screen the companies: roce > 15% AND debt_to_equity < 0.5. --list-columns names the columns."

    def add_arguments(self, parser):
        parser.add_argument("query", nargs="?", default=None, help="conditions; empty: every company with figures")
        parser.add_argument("--basis", choices=list(BASES), default=None, help="main (consolidated, else standalone; default), consolidated, standalone")
        parser.add_argument("--columns", default=None, help="more columns, separated by commas")
        parser.add_argument("--sort", default=None, help="a column, - before it for largest first (default -yahoo_market_cap_cr)")
        parser.add_argument("--limit", type=int, default=50, help="rows shown (default 50; 0: all); not for --csv")
        parser.add_argument("--csv", action="store_true", help="the whole result as CSV on the standard output")
        parser.add_argument("--saved", metavar="NAME", help="run a saved screen; the other options change it for this run")
        parser.add_argument("--save", metavar="NAME", help="save the screen under this name (replaces one of that name)")
        parser.add_argument("--list-columns", action="store_true", help="the columns that can be used")
        parser.add_argument("--list-saved", action="store_true", help="the saved screens")

    def handle(self, *args, query, basis, columns, sort, limit, csv: bool, saved, save, list_columns, list_saved, **options):
        if list_columns:
            group = None
            for c in COLUMNS.values():
                if c.group != group:
                    group = c.group
                    self.stdout.write(f"\n{group}")
                self.stdout.write(f"  {c.name:34} {c.label}{' (fraction: 15% = 0.15)' if c.unit == '%' else ''}")
            return
        if list_saved:
            for s in SavedScreen.objects.all():
                self.stdout.write(f"{s.name:30} [{s.basis}] {s.query}")
            return
        base = SavedScreen.objects.filter(name=saved).first() if saved else None
        if saved and base is None:
            raise CommandError(f"no saved screen named “{saved}” (--list-saved)")
        query = query if query is not None else base.query if base else ""
        basis = basis or (base.basis if base else "main")
        cols = [c.strip() for c in columns.split(",") if c.strip()] if columns is not None else (base.columns if base else [])
        sort = sort if sort is not None else (base.sort if base else "")
        for c in cols:
            if c not in COLUMNS:
                raise CommandError(screen.unknown(c))
        try:
            result = screen.everything(query, basis, cols, sort) if csv or limit == 0 else screen.run(query, basis, cols, sort, per_page=limit)
        except ScreenError as exc:
            raise CommandError(str(exc)) from None
        if save:
            SavedScreen.objects.update_or_create(name=save, defaults={"query": query, "basis": basis, "columns": cols, "sort": sort})
            self.stderr.write(f"saved as “{save}”")
        if csv:
            w = csvlib.writer(sys.stdout)
            w.writerow(["company", "nse_symbol", "bse_code", "basis", *[c.name for c in result.columns]])
            for r in result.rows:
                w.writerow([r["name"], r["nse_symbol"] or "", r["bse_code"] or "", r["basis"], *["" if v is None else v for v in r["values"]]])
            return
        heads = ["company", "basis", *[c.name for c in result.columns]]
        table = [[r["name"][:40], r["basis"][:5], *[("" if v is None else str(v)) if c.unit in ("text", "year") else fmt(v, c.unit)
                                                     for c, v in zip(result.columns, r["values"])]] for r in result.rows]
        widths = [max(len(h), *(len(row[i]) for row in table)) if table else len(h) for i, h in enumerate(heads)]
        self.stdout.write("  ".join(h.ljust(w) for h, w in zip(heads, widths)))
        for row in table:
            self.stdout.write("  ".join(v.ljust(w) if i < 2 else v.rjust(w) for i, (v, w) in enumerate(zip(row, widths))))
        more = f"; {len(table)} shown" if len(table) < result.total else ""
        missing = f"; {result.missing} left out for a missing value" if result.missing else ""
        self.stderr.write(f"{result.total} of {result.considered} companies{missing}{more}")
