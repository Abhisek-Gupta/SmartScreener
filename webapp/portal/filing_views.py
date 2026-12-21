"""The page of one filing: what it is, its accounting checks, its statements with the XBRL concept of every figure, the
original file, and the corrections of the company's figures (docs/portal_design.md §4).

A correction replaces a figure in the calculation, never in the filing: the line items keep what was filed. Saving or
removing one calculates the company again at once, and makes its default value again at the stored price (D8).
"""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from finlib.taxonomy import FIELDS, FIELDS_BY_NAME
from webapp.analysis.columns import FLAGS, fmt
from webapp.analysis.models import Calculation
from webapp.companies.search import financial_warning, key
from webapp.filings.models import Correction, Filing
from webapp.filings.services import CorrectionError, correct, remove_correction
from webapp.portal.company_views import PER_SHARE, STATEMENTS, company_by_key

ORDER = {f.name: i for i, f in enumerate(FIELDS)}
OUTCOME = {"done": "calculated again", "skipped": "nothing to calculate again", "failed": "the calculation failed: see the overview"}


class CorrectionForm(forms.Form):
    field = forms.ChoiceField(choices=[(f.name, f"{f.label} ({f.name})") for f in FIELDS])
    fiscal_year = forms.IntegerField(min_value=1990, max_value=2100, label="Fiscal year")
    value = forms.FloatField(help_text="₹ crore; per-share figures in ₹")
    note = forms.CharField(max_length=300, help_text="Where the value is from, e.g. the annual report, page 112")


def _concept(source_ref: str) -> str:
    """``xbrl:RevenueFromOperations@D2026`` → ``RevenueFromOperations``."""
    return source_ref.removeprefix("xbrl:").split("@", 1)[0]


def _statements(filing: Filing, corrected: dict[tuple[str, int], Correction]) -> list[dict]:
    titles = dict(STATEMENTS)
    out = []
    for st in sorted(filing.statements.all(), key=lambda x: [s for s, _ in STATEMENTS].index(x.statement)):
        years = sorted(st.years)
        by_field: dict[str, dict] = {}
        for item in st.items.all():
            by_field.setdefault(item.field, {})[item.fiscal_year] = item
        rows = []
        for name in sorted(by_field, key=lambda n: (ORDER.get(n, len(ORDER)), n)):
            f = FIELDS_BY_NAME.get(name)
            unit = "₹" if name in PER_SHARE else "cr"
            cells = []
            for y in years:
                item = by_field[name].get(y)
                fix = corrected.get((name, y))
                notes = [FLAGS.get(flag, flag) for flag in (item.flags if item else [])]
                if item and item.source_ref:
                    notes.insert(0, item.source_ref)
                if fix:
                    notes.insert(0, f"corrected to {fmt(fix.value, unit)}: {fix.note}")
                cells.append({"year": y, "text": fmt(item.value, unit) if item else "", "notes": "; ".join(notes), "corrected": bool(fix)})
            concepts = sorted({_concept(i.source_ref) for i in by_field[name].values() if i.source_ref})
            rows.append({"name": name, "label": (f.label if f else name) + (" (₹)" if unit == "₹" and f and "₹" not in f.label else ""),
                         "total": bool(f and f.is_total), "concepts": ", ".join(concepts), "cells": cells})
        out.append({"title": titles.get(st.statement, st.get_statement_display()), "years": years, "rows": rows,
                    "step": st.step})
    return out


def filing(request, s: str, pk: int):
    company = company_by_key(s)
    f = get_object_or_404(Filing.objects.prefetch_related("statements__items"), pk=pk, company=company)
    active = list(Correction.objects.filter(company=company, removed_at__isnull=True).order_by("basis", "fiscal_year", "field"))
    corrected = {(c.field, c.fiscal_year): c for c in active if c.basis == f.basis}
    checks = sorted(f.checks.all(), key=lambda c: ({False: 0, None: 1, True: 2}[c.passed], c.severity != "error", -c.fiscal_year, c.name))
    initial = {"field": request.GET.get("field", ""), "fiscal_year": request.GET.get("year", "")}
    filed = None
    if initial["field"] and initial["fiscal_year"]:
        item = next((i for st in f.statements.all() for i in st.items.all()
                     if i.field == initial["field"] and str(i.fiscal_year) == initial["fiscal_year"]), None)
        if item:
            initial["value"], filed = item.value, item.value
    calcs = {c.basis: c for c in Calculation.objects.filter(company=company).order_by("-is_main", "basis")}
    return render(request, "portal/filing.html", {
        "company": company, "key": key(company), "calcs": calcs, "basis": f.basis, "years": [], "tab": "filing",
        "financial": financial_warning(company), "filing": f, "statements": _statements(f, corrected),
        "checks": checks, "failed": sum(1 for c in checks if c.passed is False and c.severity == "error"),
        "corrections": active, "form": CorrectionForm(initial=initial), "filed": filed,
        "chosen": bool(initial["field"]), "others": Filing.objects.filter(company=company).exclude(pk=f.pk).order_by("-period_end", "basis")})


def original(request, s: str, pk: int):
    f = get_object_or_404(Filing, pk=pk, company=company_by_key(s))
    try:
        data = f.original()
    except FileNotFoundError as exc:
        raise Http404("the file is not on the disk") from exc
    name = f.name if f.name.lower().endswith(".xml") else f"{f.name}.xml"
    response = HttpResponse(data, content_type="application/xml")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response


def _outcome(request, what: str, outcome: str, valued: str) -> None:
    messages.success(request, f"{what}; the figures were {OUTCOME.get(outcome, outcome)}, and the default value: {valued}.")


@require_POST
def add_correction(request, s: str, pk: int):
    company = company_by_key(s)
    f = get_object_or_404(Filing, pk=pk, company=company)
    form = CorrectionForm(request.POST)
    back = reverse("company_filing", args=[s, pk])
    if not form.is_valid():
        messages.error(request, "; ".join(f"{name}: {' '.join(e)}" for name, e in form.errors.items()))
        return redirect(back)
    d = form.cleaned_data
    try:
        _, outcome, valued = correct(company, f.basis, d["field"], d["fiscal_year"], d["value"], d["note"])
    except CorrectionError as exc:
        messages.error(request, str(exc))
        return redirect(back)
    _outcome(request, f"{FIELDS_BY_NAME[d['field']].label} of FY{d['fiscal_year']} ({f.basis}) corrected", outcome, valued)
    return redirect(back + "#corrections")


@require_POST
def drop_correction(request, s: str, pk: int):
    company = company_by_key(s)
    c = get_object_or_404(Correction, pk=pk, company=company)
    try:
        outcome, valued = remove_correction(c)
    except CorrectionError as exc:
        messages.error(request, str(exc))
    else:
        _outcome(request, f"The correction of {c.field} for FY{c.fiscal_year} ({c.basis}) removed", outcome, valued)
    back = request.POST.get("next", "")
    return redirect(back if back.startswith("/") and not back.startswith("//") else reverse("company", args=[s]))
