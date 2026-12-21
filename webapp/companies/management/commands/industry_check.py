"""``python manage.py industry_check``: companies whose filed type (bank, NBFC, insurer, ordinary) is not one their industry expects,
and how many of each expected format have no filed type yet. Reads only; finlib/industry_map.py has the expectations."""

from collections import Counter

from django.core.management.base import BaseCommand

from finlib.industry_map import expected_formats, mismatch
from webapp.companies.models import Company


class Command(BaseCommand):
    help = "Companies whose filed type does not fit their industry (a look, not an error: the industry is BSE's, the type is the filings')."

    def handle(self, *args, **options):
        companies = Company.objects.filter(status="active", industry__isnull=False).select_related("industry__parent__parent__parent")
        wrong, unknown, total = [], Counter(), 0
        for c in companies:
            total += 1
            if mismatch(c.industry.name, c.company_type):
                wrong.append(c)
            elif c.company_type == "unknown" and (formats := expected_formats(c.industry.name)) != {"ordinary"}:
                unknown["/".join(sorted(formats))] += 1
        for c in sorted(wrong, key=lambda c: c.name):
            self.stdout.write(f"{c.name} ({c.bse_code or c.nse_symbol}): filed as {c.get_company_type_display()}, "
                              f"industry {' > '.join(n.name for n in c.industry.path())}")
        self.stdout.write(f"{total} companies with an industry; {len(wrong)} filed in a format their industry does not expect")
        for formats, n in sorted(unknown.items()):
            self.stdout.write(f"{n} companies in industries that file as {formats} have no filed type yet")
