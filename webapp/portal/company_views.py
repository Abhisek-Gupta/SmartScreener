"""The pages of one company: overview with its default value, financials, ratios, and their export (docs/portal_design.md §4).

``{s}`` in the address is the company's key (``search.key``): NSE symbol, else BSE short name or code. Consolidated and standalone
figures are shown each where they are calculated (P2); ``?basis=`` chooses, the main basis is the default.
"""

from __future__ import annotations

import csv
import io
import re

from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import render

from finlib.rules import rule
from finlib.taxonomy import FIELDS, Statement
from finlib.valuation.settings import SPECS
from webapp.analysis.columns import FLAGS, MARKS, RATIO_GROUPS, SUMMARY, fmt
from webapp.analysis.data_warnings import not_imported
from webapp.analysis.rules import apply as apply_rules, changed_for_calculation
from webapp.analysis.models import AnnualResult, Calculation, CompanySummary, PriceQuote, ValuationRun
from webapp.companies.models import Company, Watchlist
from webapp.companies.search import financial_warning, key
from webapp.filings.models import Correction, Filing
from webapp.filings.services import financial_years
from webapp.portal.charts import bars, spark
from webapp.portal.peers import dividend_yields, peers

STATEMENTS = [(Statement.PL, "Profit and loss"), (Statement.BS, "Balance sheet"), (Statement.CF, "Cash flow")]
PER_SHARE = {"eps_basic", "eps_diluted", "eps_basic_continuing", "eps_diluted_continuing", "face_value"}


def high_growth(record: dict | None) -> float:
    """Implied growth above this: the price expects much. The setting the value was made with, else its default."""
    given = ((record or {}).get("settings") or {}).get("growth_warning") or {}
    return given.get("value") if given.get("value") is not None else SPECS["growth_warning"].default


def company_by_key(s: str) -> Company:
    """The company of an address; a listed one before one that has left with the same symbol."""
    for q in (Q(nse_symbol=s), Q(bse_id__iexact=s), Q(bse_code=s)):
        if c := Company.objects.filter(q).order_by("status", "-last_seen_on").first():
            return c
    raise Http404(f"no company {s}")


def _base(request, s: str, tab: str) -> dict:
    company = company_by_key(s)
    calcs = {c.basis: c for c in Calculation.objects.filter(company=company).order_by("-is_main", "basis")}
    main = next(iter(calcs.values()), None)
    basis = request.GET.get("basis") if request.GET.get("basis") in calcs else main.basis if main else None
    calc = calcs.get(basis)
    years = list(AnnualResult.objects.filter(calculation=calc).order_by("fiscal_year")) if calc and calc.status == "ok" else []
    return {"company": company, "key": key(company), "calcs": calcs, "calc": calc, "basis": basis, "years": years, "tab": tab,
            "financial": financial_warning(company), "rules_changed": changed_for_calculation(), "in_lists": list(company.watchlists.all()),
            "addable": list(Watchlist.objects.exclude(companies=company))}


def _points(years: list[AnnualResult], name: str) -> list[tuple[int, float | None]]:
    return [(y.fiscal_year, getattr(y, name)) for y in years]


# --------------------------------------------------------------------------- overview

# The four charts of the overview: title, field, unit. A financial company is shown on its own measures (no ROCE, no free cash flow).
CHARTS = {
    "": [("Revenue, ₹ crore", "net_revenue", "cr"), ("Profit, continuing, ₹ crore", "pat", "cr"),
         ("Return on capital employed", "roce", "%"), ("Free cash flow, ₹ crore", "fcf", "cr")],
    "bank": [("Total income, ₹ crore", "net_revenue", "cr"), ("Profit, ₹ crore", "pat", "cr"),
             ("Net interest margin", "net_interest_margin", "%"), ("Gross NPA to advances", "gross_npa_ratio", "%")],
    "nbfc": [("Total income, ₹ crore", "net_revenue", "cr"), ("Profit, ₹ crore", "pat", "cr"),
             ("Net interest margin", "net_interest_margin", "%"), ("Debt to equity", "debt_to_equity", "x")],
    "insurer": [("Total income, ₹ crore", "net_revenue", "cr"), ("Profit, ₹ crore", "pat", "cr"),
                ("Expense ratio, of net premium", "insurance_expense_ratio", "%"), ("Solvency ratio", "solvency_ratio", "x")],
}

def overview(request, s: str):
    apply_rules()                                       # the display rules (peers, dividend yield, warnings) are those of the Settings page
    c = _base(request, s, "overview")
    company, calc, years = c["company"], c["calc"], c["years"]
    latest = years[-1] if years else None
    value = ValuationRun.objects.filter(company=company, kind="default", is_current=True).select_related("calculation").first()
    quote = PriceQuote.objects.filter(company=company).first()
    summary = CompanySummary.objects.filter(calculation=calc).first() if calc else None
    tiles = []
    if quote:
        tiles.append(("Price", f"₹{fmt(quote.price, '₹')}", f"on {quote.as_of:%d %b %Y}"))
    if value:
        tiles += [("Value per share", f"₹{fmt(value.value_base, '₹')}" if value.value_base is not None else "–", value.get_status_display()),
                  ("Upside", fmt(value.upside, "%"), "value ÷ price − 1"), ("P/E", fmt(value.pe, "x"), "continuing"),
                  (("P/B", fmt(value.pb, "x"), "price to book") if company.company_type in ("bank", "nbfc", "insurer") else ("EV/EBITDA", fmt(value.ev_ebitda, "x"), "")),
                  ("Market value", f"₹{fmt(value.market_cap_cr, 'cr')} cr", "")]
    if latest:
        fy = f"FY{latest.fiscal_year}"
        tiles.append(("ROE", fmt(latest.roe, "%"), fy))
        if company.company_type == "bank":
            npa, npa_note = latest.gross_npa_ratio, f"{fy}, of advances"
            if npa is None and calc and calc.basis != "standalone":       # a bank's consolidated filing often leaves its NPAs out: the standalone states them
                alone = AnnualResult.objects.filter(calculation__company=company, calculation__basis="standalone", fiscal_year=latest.fiscal_year,
                                                    gross_npa_ratio__isnull=False).first()
                if alone:
                    npa, npa_note = alone.gross_npa_ratio, f"{fy}, of advances, standalone"
            tiles += [("Net interest margin", fmt(latest.net_interest_margin, "%"), fy), ("Gross NPA", fmt(npa, "%"), npa_note),
                      ("Cost to income", fmt(latest.cost_to_income, "%"), fy), ("ROA", fmt(latest.roa, "%"), fy)]
        elif company.company_type == "nbfc":
            tiles += [("Net interest margin", fmt(latest.net_interest_margin, "%"), fy), ("Credit cost", fmt(latest.credit_cost, "%"), f"{fy}, of average loans"),
                      ("Debt to equity", fmt(latest.debt_to_equity, "x"), fy), ("ROA", fmt(latest.roa, "%"), fy)]
        elif company.company_type == "insurer":
            tiles += [("Combined ratio", fmt(latest.combined_ratio, "%") or "–", f"{fy}, general insurers"),
                      ("Expense ratio", fmt(latest.insurance_expense_ratio, "%"), f"{fy}, of net premium"),
                      ("Solvency ratio", fmt(latest.solvency_ratio, "x"), f"{fy}, as filed")]
        else:
            tiles += [("ROCE", fmt(latest.roce, "%"), fy), ("Debt to equity", fmt(latest.debt_to_equity, "x"), fy)]
    if y := dividend_yields([company.pk]).get(company.pk):
        tiles.append(("Dividend yield", fmt(y[0], "%") or "0.0%", f"₹{y[1]:g} a share with ex-dates in the last {rule('dividend_yield_days')} days (exchange files), over the Yahoo price"))
    if summary:
        tiles.append(("Revenue CAGR 5 years", fmt(summary.revenue_cagr_5y, "%") or "–", f"{summary.years_available} years of figures"))

    warnings = []
    if company.status != "active":
        warnings.append("No longer in the exchanges' lists.")
    if c["financial"]:
        warnings.append(c["financial"])
    for kind, years in financial_years(company).items():          # D7: no longer filed as financial; those years are read with care
        warnings.append(f"{', '.join(f'FY{y}' for y in years)} filed as {dict(Company.TYPES)[kind]}: the figures of "
                        f"{'that year' if len(years) == 1 else 'those years'} follow the template of other companies and may be read wrongly.")
    if calc and calc.status == "failed":
        warnings.append(f"The ratios could not be calculated: {calc.message}")
    if calc and calc.is_outdated:
        warnings.append("Filings changed since the ratios were calculated; the next import calculates them again.")
    if calc and calc.failed_checks:
        warnings.append(f"{calc.failed_checks} accounting checks failed in the filings used.")
    warnings += calc.warnings if calc else []
    warnings += [w.text for w in not_imported(company)]
    if summary and (summary.negative_fcf_years_5y or 0) >= rule("negative_fcf_years"):
        warnings.append(f"Free cash flow was negative in {summary.negative_fcf_years_5y} of the last 5 years.")
    if value and value.implied_growth is not None and value.implied_growth > (limit := high_growth(value.record)):
        warnings.append(f"The price implies {fmt(value.implied_growth, '%')} growth a year, above {limit:.0%}.")

    c |= {"peers": peers(company), "tiles": tiles, "warnings": warnings, "value": value, "quote": quote,
          "charts": [bars(title, _points(years, name), unit) for title, name, unit in CHARTS.get(company.company_type, CHARTS[""])]}
    return render(request, "portal/company_overview.html", c)


# --------------------------------------------------------------------------- financials

def _statements(company: Company, basis: str | None, years: list[AnnualResult]) -> list[dict]:
    corrected = {(f, y): note for f, y, note in Correction.objects.filter(company=company, basis=basis, removed_at__isnull=True)
                 .values_list("field", "fiscal_year", "note")}
    out = []
    for statement, title in STATEMENTS:
        rows = []
        for f in (f for f in FIELDS if f.statement == statement):
            cells = [y.figures.get(f.name) for y in years]
            if not any(cells):
                continue
            unit = "₹" if f.name in PER_SHARE else "cr"
            row = []
            for y, cell in zip(years, cells, strict=True):
                if not cell:
                    row.append({"text": ""})
                    continue
                notes = [FLAGS.get(flag, flag) for flag in cell.get("flags", [])]
                if note := corrected.get((f.name, y.fiscal_year)):
                    notes.insert(0, f"corrected: {note}")
                row.append({"text": fmt(cell.get("value"), unit), "value": cell.get("value"), "notes": "; ".join(notes),
                            "corrected": (f.name, y.fiscal_year) in corrected, "filing": cell.get("filing"), "year": y.fiscal_year})
            rows.append({"name": f.name, "label": f.label + (" (₹)" if unit == "₹" and "₹" not in f.label else ""), "total": f.is_total, "cells": row})
        if rows:
            out.append({"title": title, "rows": rows})
    return out


def financials(request, s: str):
    c = _base(request, s, "financials")
    c["statements"] = _statements(c["company"], c["basis"], c["years"])
    c["filings"] = (Filing.objects.filter(company=c["company"]).order_by("-period_end", "basis", "name")
                    .annotate(failed=Count("checks", filter=Q(checks__passed=False, checks__severity="error"))))
    return render(request, "portal/company_financials.html", c)


# --------------------------------------------------------------------------- ratios

OWN_GROUP = {"bank": "Bank and NBFC", "nbfc": "Bank and NBFC", "insurer": "Insurers"}


TYPE_LABELS = {"net_revenue": "Total income", "revenue_growth": "Total income growth"}      # what revenue is for a financial company


def _ratio_groups(years: list[AnnualResult], company_type: str = "") -> list[dict]:
    groups = []
    first = OWN_GROUP.get(company_type)
    for title, columns in sorted(RATIO_GROUPS, key=lambda g: g[0] != first):          # a financial company's own ratios on top
        if title in ("Bank and NBFC", "Insurers") and title != first:
            continue                                                                    # the other type's ratios are empty for it anyway
        rows = [{"name": name, "label": TYPE_LABELS.get(name, label) if first else label, "unit": unit, "cells": [fmt(getattr(y, name), unit) for y in years],
                 "spark": spark(_points(years, name))} for name, label, unit in columns]
        rows = [r for r in rows if any(r["cells"])]
        if rows:
            groups.append({"title": title, "rows": rows})
    return groups


def _together(pairs: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    """Neighbours that differ only in their numbers (over 3 and 5 years) in one group, so a column never splits them."""
    groups: list[list[tuple[str, str]]] = []
    for label, v in pairs:
        if groups and re.sub(r"\d+", "#", groups[-1][0][0]) == re.sub(r"\d+", "#", label):
            groups[-1].append((label, v))
        else:
            groups.append([(label, v)])
    return groups


def ratios(request, s: str):
    c = _base(request, s, "ratios")
    years = c["years"]
    summary = CompanySummary.objects.filter(calculation=c["calc"]).first() if c["calc"] else None
    pairs = [(label, fmt(getattr(summary, name), unit)) for name, label, unit in SUMMARY if getattr(summary, name) is not None] if summary else []
    c |= {"groups": _ratio_groups(years, c["company"].company_type), "summary": _together(pairs),
          "marks": [(y.fiscal_year, [text for name, text in MARKS.items() if getattr(y, name)]) for y in years
                    if any(getattr(y, name) for name in MARKS)]}
    return render(request, "portal/company_ratios.html", c)


# --------------------------------------------------------------------------- export

def _table(c: dict, what: str) -> list[list]:
    years = c["years"]
    head = [what.capitalize(), "name", "unit", *(f"FY{y.fiscal_year}" for y in years)]
    rows = [head, [c["financial"]]] if c["financial"] else [head]
    if what == "financials":
        for st in _statements(c["company"], c["basis"], years):
            rows.append([st["title"]])
            unit = lambda r: "₹" if r["name"] in PER_SHARE else "₹ crore"  # noqa: E731
            rows += [[r["label"], r["name"], unit(r), *(cell.get("value") for cell in r["cells"])] for r in st["rows"]]
    else:
        for title, columns in RATIO_GROUPS:
            rows.append([title])
            rows += [[label, name, {"cr": "₹ crore", "%": "fraction"}.get(unit, unit), *(getattr(y, name) for y in years)]
                     for name, label, unit in columns]
    return rows


def export(request, s: str, what: str, kind: str):
    if what not in ("financials", "ratios") or kind not in ("csv", "xlsx"):
        raise Http404("financials or ratios, as csv or xlsx")
    c = _base(request, s, what)
    if not c["years"]:
        raise Http404("no calculated figures")
    rows = [[round(v, 4) if isinstance(v, float) else v for v in row] for row in _table(c, what)]
    name = f"{c['key']}_{c['basis']}_{what}.{kind}"
    if kind == "csv":
        out = io.StringIO()
        csv.writer(out).writerows(rows)
        response = HttpResponse(out.getvalue(), content_type="text/csv; charset=utf-8")
    else:
        from openpyxl import Workbook
        from openpyxl.styles import Font

        book = Workbook()
        sheet = book.active
        sheet.title = what
        for row in rows:
            sheet.append(row)
            if len(row) == 1:
                sheet.cell(sheet.max_row, 1).font = Font(bold=True)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        sheet.column_dimensions["A"].width = 44
        out = io.BytesIO()
        book.save(out)
        response = HttpResponse(out.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response
