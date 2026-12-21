"""What is wrong or missing in the filed data: for a company's "Read with care" and for the owner's list of all companies.

Nothing is stored for this. The warnings of the merge are kept with each calculation; the filings that were not imported keep
their reason. A refused filing is often not linked to its company, so that is found by the BSE code in the download's name.
Filings in the template of a bank, NBFC or insurer are left out: those companies have a warning of their own until Milestone 8.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from django.db.models import Q

from finlib.sources.archive import STORED_RE
from finlib.timeseries import FILINGS_DIFFER, MISSING_YEARS, YEAR_END_CHANGED
from webapp.analysis.models import Calculation
from webapp.companies.models import Company, Industry
from webapp.filings.models import Filing

KINDS = {"year_end": "Year end changed", "not_imported": "Not imported", "differ": "Filings differ", "missing": "Missing years",
         "no_industry": "No industry"}
IN_TEXT = {"year_end": YEAR_END_CHANGED, "differ": FILINGS_DIFFER, "missing": MISSING_YEARS}      # kind → part of the merge's text
CODE_RE = re.compile(r"_(\d{6})_\d")                # in BSE's own part of a download's name only: an NSE name has other numbers
NOT_SUPPORTED = re.compile(r"not supported yet")


@dataclass(frozen=True)
class DataWarning:
    kind: str
    company: Company | None
    text: str
    bases: str = ""
    filing: Filing | None = None                    # one of those meant, to look at


def _code(name: str) -> str:
    stored = STORED_RE.match(name)
    found = CODE_RE.search(stored.group(3)) if stored else None
    return found.group(1) if found else ""


def _year(name: str) -> int | None:
    """The year of a download by its code: DC2025-2026 ends in December 2025, the other year codes in 2026."""
    if not (stored := STORED_RE.match(name)):
        return None
    code = stored.group(2)
    return int(code[2:6]) if code.startswith("D") else int(code[-4:])


def _reason(filing: Filing) -> str:
    if NOT_SUPPORTED.search(filing.message):        # the message begins with the taxonomy's long address
        return "its taxonomy is not supported yet"
    return filing.message or filing.get_status_display().lower()


def not_imported(company: Company | None = None) -> list[DataWarning]:
    """Filings that were not imported, one warning for a company and reason. Without ``company``: of all."""
    rows = Filing.objects.filter(status__in=("refused", "unmatched", "failed"), company_type="").select_related("company").order_by("pk")
    if company:
        mine = Q(company=company)
        if company.bse_code:
            mine |= Q(company=None, name__contains=f"_{company.bse_code}_")
        rows = rows.filter(mine)
    filings = list(rows)
    codes = {code for f in filings if not f.company and (code := _code(f.name))}
    by_code = {c.bse_code: c for c in Company.objects.filter(bse_code__in=codes).order_by("-status", "pk")}   # a listed one wins

    groups: dict[tuple, list[Filing]] = defaultdict(list)
    owners: dict[tuple, Company | None] = {}
    for f in filings:
        owner = f.company or by_code.get(_code(f.name))
        if company and owner != company:            # the code was only somewhere in the name
            continue
        group = (owner.pk, _reason(f)) if owner else (None, f.pk)
        owners[group] = owner
        groups[group].append(f)

    out = []
    for group, members in groups.items():
        years = ", ".join(f"FY{y}" for y in sorted({_year(f.name) for f in members} - {None}))
        what = members[0].name if owners[group] is None else f"{len(members)} filing{'s' if len(members) > 1 else ''}"
        text = f"{what}{f' ({years})' if years else ''} not imported: {_reason(members[0])}"
        out.append(DataWarning("not_imported", owners[group], text, filing=members[0]))
    return out


def merged() -> list[DataWarning]:
    """The merge's warnings kept with the calculations; one that both bases have is listed once."""
    found: dict[tuple[int, str, str], list[Calculation]] = defaultdict(list)
    for calc in Calculation.objects.filter(status="ok").exclude(warnings=[]).select_related("company").order_by("company", "basis"):
        for text in calc.warnings:
            if kind := next((k for k, part in IN_TEXT.items() if part in text), None):
                found[calc.company_id, kind, text].append(calc)
    return [DataWarning(kind, calcs[0].company, text, ", ".join(c.basis for c in calcs)) for (_, kind, text), calcs in found.items()]


def no_industry() -> list[DataWarning]:
    """Listed companies the industries file gives no industry (none at all if no industries were loaded: that is not a fault of a company)."""
    if not Industry.objects.exists():
        return []
    text = "no industry: BSE gave none, or the company is not on BSE; add a row for it to industries.csv (source owner)"
    return [DataWarning("no_industry", c, text) for c in Company.objects.filter(status="active", industry=None)]


def all_warnings() -> list[DataWarning]:
    """Of all companies: by company, and within one in the order of ``KINDS``."""
    order = list(KINDS)
    return sorted(merged() + not_imported() + no_industry(),
                  key=lambda w: (w.company is None, w.company.name.lower() if w.company else "", order.index(w.kind), w.text))
