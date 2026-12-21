"""``python manage.py rules``: the calculation rules of the copy, as the Settings page shows them (the same functions)."""

from django.core.management.base import BaseCommand, CommandError

from finlib.rules import GROUPS, RULES, STAGE
from finlib.valuation.settings import SettingError
from webapp.analysis.rules import STAGE_TEXT, entered, reset_rules, set_rule, show


class Command(BaseCommand):
    help = ("List the calculation rules (one value for all companies), enter one with --set NAME=VALUE (an empty value or the default puts it "
            "back), or put rules back to their defaults with --default NAME... or --default all. A change says when it applies.")

    def add_arguments(self, parser):
        parser.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="enter a rule, e.g. --set lease_rate=12%%")
        parser.add_argument("--note", default="", help="a note kept with the rules set by this call")
        parser.add_argument("--default", nargs="+", metavar="NAME", help="back to the default: names, or all")

    def handle(self, *args, set, note, default, **options):
        if not set and default is None:
            return self.show()
        for item in set:
            name, sep, value = item.partition("=")
            if not sep:
                raise CommandError(f"--set {item!r}: write NAME=VALUE")
            try:
                self.stdout.write(set_rule(name.strip(), value, note))
            except KeyError as exc:
                raise CommandError(exc.args[0]) from exc
            except SettingError as exc:
                raise CommandError(f"not saved: {exc}") from exc
        if default is not None:
            names = None if default == ["all"] else default
            unknown = [n for n in names or [] if n not in RULES]
            if unknown:
                raise CommandError(f"no calculation rule {', '.join(unknown)}")
            gone = reset_rules(names)
            self.stdout.write(f"back to the defaults: {', '.join(gone)}." if gone else "every rule asked for had its default already.")

    def show(self):
        stored = entered()
        for group, names in GROUPS.items():
            self.stdout.write(f"\n{group}")
            for n in names:
                spec = RULES[n]
                mark = "*" if n in stored else " "
                value = stored[n].value if n in stored else show(n, spec.default)
                self.stdout.write(f" {mark} {n:24} {value:>8}  (default {show(n, spec.default)}; {STAGE_TEXT[STAGE[n]]}) {spec.help}")
        self.stdout.write("\n* differs from the default. Change: manage.py rules --set NAME=VALUE; back: --default NAME|all.")
