"""Finding companies by name, code or an old name or symbol; for the companies page and ``manage.py companies``.

A code (NSE symbol, BSE code or short name, ISIN, CIN) that matches exactly comes first, then symbols that start with the
text, then names: every word of the text must begin a word of the name ("tata motors ltd" finds "Tata Motors Limited";
"itc" does not find "Switchgear"). Old names and symbols (``company_change``) are found too, after the present ones.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from django.db.models import Case, Count, IntegerField, Q, QuerySet, Value, When

from finlib.sources.companies import normal_name
from webapp.analysis.models import Calculation, PriceQuote
from webapp.companies.models import Company, CompanyChange
from webapp.filings.models import Filing

FILLER = {"ltd", "limited", "the", "co", "company"}
FINANCIAL = {"bank", "nbfc", "insurer"}
WARNED = {"bank", "nbfc", "insurer"}       # until their own value methods are added the DCF is not meaningful for any of them


def financial_warning(company: Company) -> str:
    """What goes with every display of a financial company's figures; empty for the others."""
    if company.company_type not in WARNED:
        return ""
    return (f"{company.get_company_type_display()}: its figures are read with its own taxonomy and shown with its own ratios; "
            "the DCF is not meaningful for it yet (a method for financial companies comes next).")


def key(company: Company) -> str:
    """The company's name in addresses: NSE symbol, else BSE short name unless it is another's NSE symbol, else BSE code."""
    return _keys([company])[company.pk]


def _keys(companies: list[Company]) -> dict[int, str]:
    """``key`` of each, in one query."""
    short = {c.bse_id for c in companies if not c.nse_symbol and c.bse_id}
    taken = set(Company.objects.filter(nse_symbol__in=short).values_list("nse_symbol", flat=True)) if short else set()
    return {c.pk: c.nse_symbol or (c.bse_id if c.bse_id not in taken else None) or c.bse_code for c in companies}


def search(text: str = "", with_filings: bool = False) -> QuerySet[Company]:
    """Companies matching ``text``, best first; all companies by name without one."""
    found = Company.objects.all()
    if with_filings:
        found = found.filter(pk__in=Filing.objects.filter(status="imported").values("company"))
    text = text.strip()
    if not text:
        return found.order_by("status", "name")
    exact = (Q(nse_symbol__iexact=text) | Q(bse_code=text) | Q(bse_id__iexact=text) | Q(isin__iexact=text) | Q(cin__iexact=text)
             | Q(name__iexact=text))
    prefix = Q(nse_symbol__istartswith=text) | Q(bse_id__istartswith=text)
    words = [w for w in re.split(r"[^\w&]+", text.lower()) if w and w not in FILLER]
    named = Q()
    for w in words:
        named &= Q(name__iregex=_word(w))
    old = Q(pk__in=CompanyChange.objects.exclude(kind="industry").filter(old_value__iregex=_word(text)).values("company"))
    match = exact | prefix | old | (named if words else Q(pk__in=[]))
    rank = Case(When(exact, then=Value(0)), When(prefix, then=Value(1)), When(name__istartswith=words[0] if words else text, then=Value(2)),
                *([When(named, then=Value(3))] if words else []), default=Value(4), output_field=IntegerField())
    return found.filter(match).annotate(rank=rank).order_by("rank", "status", "name")


def _word(text: str) -> str:
    """A PostgreSQL pattern: ``text`` at the start of a word."""
    return r"\m" + re.escape(text)


@dataclass
class Row:
    """A company as the list shows it."""
    company: Company
    key: str
    filings: int = 0
    bases: list[str] = field(default_factory=list)     # calculated, the main one first
    years: str = ""
    failed_checks: int = 0
    price: float | None = None
    price_on: object = None
    old: str = ""                                       # the old name or symbol that matched

    @property
    def financial(self) -> bool:
        return self.company.company_type in WARNED


def describe(companies: list[Company], text: str = "") -> list[Row]:
    """What the list shows of each company, in a few queries for all of them."""
    ids = [c.pk for c in companies]
    filings = dict(Filing.objects.filter(company__in=ids, status="imported").values_list("company").annotate(n=Count("pk")))
    calcs: dict[int, list[Calculation]] = {}
    for calc in Calculation.objects.filter(company__in=ids, status="ok").order_by("-is_main", "basis"):
        calcs.setdefault(calc.company_id, []).append(calc)
    quotes = {q.company_id: q for q in PriceQuote.objects.filter(company__in=ids)}
    keys = _keys(companies)
    old = {}
    if text.strip():
        for company_id, value in CompanyChange.objects.exclude(kind="industry").filter(company__in=ids, old_value__iregex=_word(text.strip())).values_list("company", "old_value"):
            old.setdefault(company_id, value)
    rows = []
    for c in companies:
        mine = calcs.get(c.pk, [])
        main = next((x for x in mine if x.is_main), None)
        quote = quotes.get(c.pk)
        rows.append(Row(c, keys[c.pk], filings.get(c.pk, 0), [x.basis for x in mine],
                        f"FY{main.first_year}–FY{main.last_year}" if main and main.first_year else "",
                        main.failed_checks if main else 0, quote.price if quote else None, quote.as_of if quote else None,
                        _was(old.get(c.pk, ""), c)))
    return rows


def _was(old: str, c: Company) -> str:
    """An old name or symbol worth showing: not the present one written differently."""
    return "" if not old or normal_name(old) == normal_name(c.name) or old.upper() in {c.nse_symbol, c.bse_id} else old
