"""``python manage.py methods``: which valuation method gives each company type's and industry's default value (as the Settings page)."""

from django.core.management.base import BaseCommand, CommandError

from finlib.valuation.methods import methods
from finlib.valuation.settings import SettingError
from webapp.analysis.methods import choose, label, table


class Command(BaseCommand):
    help = ("List the valuation methods and the method of each company type. Choose with --set SCOPE=METHOD, where SCOPE is a company type "
            "(bank) or industry:NAME; an empty METHOD (or the default) removes the choice.")

    def add_arguments(self, parser):
        parser.add_argument("--set", action="append", default=[], metavar="SCOPE=METHOD", help="e.g. --set bank=dcf, --set 'industry:Cement=dcf'")
        parser.add_argument("--note", default="", help="a note kept with the choices made by this call")

    def handle(self, *args, set, note, **options):
        for item in set:
            scope, sep, method = item.rpartition("=")
            if not sep:
                raise CommandError(f"--set {item!r}: write SCOPE=METHOD")
            try:
                self.stdout.write(choose(scope.strip(), method.strip(), note))
            except SettingError as exc:
                raise CommandError(str(exc)) from exc
        if set:
            return
        self.stdout.write("Methods: " + ", ".join(f"{k} ({m.label})" for k, m in methods().items()))
        for r in table():
            self.stdout.write(f" {'*' if r['chosen'] else ' '} {r['scope']:28} {label(r['method'])}" + (f"  (default {label(r['default'])})" if r["default"] and r["chosen"] else ""))
        self.stdout.write("\n* chosen, not the program's default. The deepest industry wins over the company type.")
