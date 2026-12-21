"""Stored ratios: made by finlib from the filings in the database, and only when something that goes in has changed."""

from __future__ import annotations

import hashlib
import json
import logging
import math
from collections.abc import Iterable

from django.db import transaction
from django.utils import timezone

from finlib.ratios import derive, growth_summary, long_term
from finlib import type_ratios
from finlib.sources.batch import ratio_table
from finlib.taxonomy import FIELDS_BY_NAME
from webapp.analysis.jobs import check, job
from webapp.analysis.models import AnnualResult, BatchItem, BatchRun, Calculation, CompanySummary
from webapp.companies.models import Company
from webapp.filings.models import Filing, ValidationCheck
from webapp.filings.services import corrections_of, load_series
from webapp.analysis.rules import calculation_version

log = logging.getLogger(__name__)
TOTALS = ("net_revenue", "ebitda", "ebit", "pat", "equity", "total_debt", "cash_like", "cfo", "capex")
BASES = ("consolidated", "standalone")              # in this order for the main result


def _number(v) -> float | None:
    """Missing is NULL, never NaN or 0."""
    v = float(v)
    return v if math.isfinite(v) else None


def actions_of(company: Company) -> list[tuple]:
    """Stated splits and bonus issues that were not set aside for review."""
    return [(a.ex_date, a.factor) for a in company.actions.filter(factor__isnull=False, needs_review=False).order_by("ex_date", "factor")]


def input_hash(company: Company, basis: str) -> str | None:
    """Fingerprint of everything that goes into the result. None without filings."""
    filings = list(company.filings.filter(basis=basis, status="imported").order_by("pk").values_list("name", "sha256", "import_version"))
    if not filings:
        return None
    corrections = [(c.field, c.fiscal_year, c.value) for c in corrections_of(company, basis)]
    parts = [basis, filings, [(str(d), f) for d, f in actions_of(company)], company.face_value, *([corrections] if corrections else [])]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _store(calc: Calculation, company: Company) -> None:
    series, filings = load_series(company, calc.basis)
    if series.is_empty:
        raise ValueError("the filings contain no figures")
    actions = actions_of(company)
    ratios = ratio_table(series, company.face_value, actions)
    totals = derive(series.fin, ratios.attrs["revenue_basis"])
    ratios, totals = type_ratios.apply(ratios, totals, series.fin, company.company_type)
    growth = growth_summary(series.fin, originals=series.originals, breaks=series.breaks, actions=series.actions_by_year(actions),
                            face_value=company.face_value)
    last = int(ratios.index.max())
    marks = {f.name for f in AnnualResult._meta.concrete_fields if f.get_internal_type() == "BooleanField"}
    used = {src.file for src in series.sources.values()}

    calc.status, calc.message, calc.is_outdated = "ok", "", False
    calc.first_year, calc.last_year = int(ratios.index.min()), last
    calc.warnings = [*series.warnings, *ratios.attrs["share_notes"]]
    calc.failed_checks = ValidationCheck.objects.filter(filing__in=[filings[n] for n in used], passed=False, severity="error").count()
    calc.save()

    rows = []
    for year in ratios.index:
        figures = {}
        for name, value in series.fin.loc[year].items():
            if (number := _number(value)) is not None:
                source = series.sources.get((FIELDS_BY_NAME[name].statement, year))
                figures[name] = {"value": number, "filing": filings[source.file].pk if source else None, "flags": list(series.flags.get((name, year), ()))}
        values = {name: bool(v) if name in marks else _number(v) for name, v in ratios.loc[year].items()}
        rows.append(AnnualResult(calculation=calc, fiscal_year=int(year), year_end=series.year_ends.get(year), is_latest=year == last, figures=figures,
                                 **{n: _number(totals.loc[year, n]) for n in TOTALS}, **values))
    AnnualResult.objects.bulk_create(rows)
    summary = {f"{name}_cagr_{n}y": _number(growth.loc[name, f"{n}y_cagr"]) for name in growth.index for n in (3, 5)}
    summary |= {name: _number(v) for name, v in long_term(ratios, totals["pat"]).items()}
    if company.company_type in type_ratios.FINANCIAL:             # growth of figures that do not apply to the type
        summary |= {f"{n}_cagr_{y}y": None for n in type_ratios.NOT_FOR_FINANCIAL_GROWTH for y in (3, 5)}
        income = totals["net_revenue"]                              # revenue is the total income: its CAGR over the last 3 and 5 years
        for y in (3, 5):
            then, now = income.get(last - y), income.get(last)
            summary[f"revenue_cagr_{y}y"] = _number((now / then) ** (1 / y) - 1) if then and then > 0 and now and now > 0 else None
    CompanySummary.objects.create(
        calculation=calc, years_available=len(rows),
        cagr_notes={f"{name}_{n}y": note for name in growth.index for n in (3, 5) if (note := growth.loc[name, f"{n}y_note"])},
        **summary)


def calculate(company: Company, run: BatchRun | None = None, force: bool = False) -> str:
    """Bring the results of one company up to date. Returns ``done``, ``skipped`` or ``failed``; a failure is kept with its reason."""
    version, outcome = calculation_version(), "skipped"         # also makes the stored rules those in force
    with transaction.atomic():
        for basis in BASES:
            key = input_hash(company, basis)
            old = Calculation.objects.filter(company=company, basis=basis).first()
            if key is None:
                if old:
                    old.delete()
                    outcome = "done" if outcome == "skipped" else outcome
                continue
            if old and (old.input_hash, old.rules_version) == (key, version) and not old.is_outdated and not force:
                continue
            calc = old or Calculation(company=company, basis=basis)
            calc.input_hash, calc.rules_version, calc.batch_run, calc.calculated_at = key, version, run, timezone.now()
            if old:
                calc.years.all().delete()
                CompanySummary.objects.filter(calculation=calc).delete()
            try:
                with transaction.atomic():
                    _store(calc, company)
                outcome = "done" if outcome == "skipped" else outcome
            except Exception as exc:  # noqa: BLE001 — one company must not stop the others; no old result is left to be taken for a new one
                log.exception("%s %s could not be calculated", company, basis)
                calc.status, calc.message, calc.is_outdated = "failed", f"{type(exc).__name__}: {exc}", False
                calc.first_year = calc.last_year = None
                calc.failed_checks, calc.warnings = 0, []
                calc.save(force_insert=not old)
                outcome = "failed"
        results = {c.basis: c for c in Calculation.objects.filter(company=company)}
        main = next((results[b] for b in BASES if b in results), None)
        if main and main.status != "ok":                    # standalone must not stand in for consolidated figures that failed
            main = None
        if main and not main.is_main:
            Calculation.objects.filter(company=company).update(is_main=False)
            Calculation.objects.filter(pk=main.pk).update(is_main=True)
        elif main is None:
            Calculation.objects.filter(company=company).update(is_main=False)
    return outcome


def calculate_all(companies: Iterable[Company] | None = None, force: bool = False, started_from: str = "command",
                  parent: BatchRun | None = None) -> BatchRun:
    """Every company with filings, or those given. Unchanged ones are only counted."""
    todo = list(companies) if companies is not None else list(
        Company.objects.filter(pk__in=Filing.objects.filter(company__isnull=False).values("company")).order_by("pk"))
    with job("calculate", scope={"companies": "all" if companies is None else [c.pk for c in todo]}, force=force, total=len(todo),
             started_from=started_from, parent=parent) as run:
        for company in todo:
            check(run)
            outcome = calculate(company, run, force)
            setattr(run, outcome, getattr(run, outcome) + 1)
            if outcome != "skipped":
                message = "; ".join(Calculation.objects.filter(company=company, status="failed").values_list("message", flat=True))
                BatchItem.objects.create(batch_run=run, company=company, status=outcome, message=message, finished_at=timezone.now())
            run.save()
    return run
