"""The Settings page: the valuation settings of the copy, for all companies and for single ones (docs/portal_design.md §4).

The database is the master of the settings (F3): they are added, changed and removed here; a file can be downloaded, and one
uploaded only adds and updates. Market figures (risk-free rate, equity premium, price) need a source and a date. A change does not
value anything by itself: the page says when the default values were made with other settings, with a button for the job.
"""

from __future__ import annotations

import csv
import tempfile
from datetime import date
from pathlib import Path

from django.contrib import messages
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from finlib.valuation.dcf import DCFError
from finlib.rules import GROUPS, RULES, STAGE
from finlib.valuation.methods import methods as valuation_methods
from finlib.valuation.settings import COLUMNS, SPECS, SettingError, parse_value
from webapp.analysis.models import Assumption, Calculation, ValuationRun
from webapp.analysis.rules import STAGE_TEXT, calculation_version, reset_rules, set_rule
from webapp.analysis import methods as method_choices
from webapp.analysis.valuation import find_company, load_assumptions
from webapp.companies.models import Company
from webapp.portal.value_views import show

SOURCED = ("risk_free", "equity_premium", "price")          # facts of the market: where they are from, and when


def _symbol(company: Company | None) -> str:
    return "*" if company is None else company.nse_symbol or company.bse_code or company.bse_id


def _norm(name: str, value) -> str:
    """A value as stored in a record (JSON) or parsed from the table, written the same way, to compare them."""
    if value is None:
        return ""
    if isinstance(value, list):
        value = tuple(value)
    if isinstance(value, date):
        return value.isoformat()
    try:
        return show(name, value) if name in SPECS else str(value)
    except (TypeError, ValueError):
        return str(value)


def _entered(rows) -> dict[str, str]:
    out = {}
    for a in rows:
        try:
            out[a.setting] = _norm(a.setting, parse_value(a.setting, a.value))
        except SettingError:
            out[a.setting] = a.value
    return out


def _recorded(run: ValuationRun, level: str) -> dict[str, str]:
    return {n: _norm(n, d.get("value")) for n, d in run.record.get("settings", {}).items() if d.get("level") == level}


def stale() -> dict:
    """Whether the default values were made with other settings than those entered now: for all companies (judged by the latest
    default value), and the companies whose own settings differ from those their value was made with."""
    current = ValuationRun.objects.filter(kind="default", is_current=True)
    latest = current.order_by("-run_at").first()
    if latest is None:
        return {"all": False, "companies": [], "none": True}
    mine: dict[int, list[Assumption]] = {}
    for a in Assumption.objects.exclude(company=None).filter(setting__in=list(SPECS)).select_related("company"):
        mine.setdefault(a.company_id, []).append(a)
    # Values made with settings of their company (PostgreSQL JSON path), and the values of companies with settings now.
    made_with_own = current.extra(where=["record @? %s"], params=['$.settings.* ? (@.level == "company")'])
    changed = []
    ids = set(made_with_own.values_list("company", flat=True)) | set(mine)
    for run in current.filter(company__in=ids).select_related("company"):
        if _recorded(run, "company") != _entered(mine.get(run.company_id, [])):
            changed.append(run.company)
    own = set(_recorded(latest, "company"))                  # settings of its company hide those for all in its record
    for_all = {n: v for n, v in _entered(Assumption.objects.filter(company=None, setting__in=list(SPECS))).items() if n not in own}
    return {"all": _recorded(latest, "all") != for_all,
            "companies": sorted(changed, key=lambda c: c.name), "none": False}


def _row(a: Assumption) -> dict:
    spec = SPECS.get(a.setting)
    missing = a.setting in SOURCED and (not a.source or a.source.startswith("<") or not a.as_of)
    return {"a": a, "help": spec.help if spec else "unknown setting", "default": show(a.setting, spec.default) if spec else "",
            "missing_source": missing}


def settings_page(request):
    rows_all = [_row(a) for a in Assumption.objects.filter(company=None).exclude(setting__in=list(RULES)).order_by("setting")]
    rows_co = [_row(a) for a in Assumption.objects.exclude(company=None).select_related("company").order_by("company__name", "setting")]
    entered = {r["a"].setting for r in rows_all}
    out_of_date = stale()
    sections = []
    for key, method in valuation_methods().items():          # the settings of each method, under its name
        own = {n for n, spec in SPECS.items() if spec.method == key}
        sections.append({
            "key": key, "label": method.label, "types": method.company_types,
            "rows_all": [r for r in rows_all if r["a"].setting in own], "rows_co": [r for r in rows_co if r["a"].setting in own],
            "choices": [(n, f"{n}: {spec.help or spec.kind}" + (f" (default {show(n, spec.default)})" if spec.default not in (None, ()) else ""))
                        for n, spec in SPECS.items() if n in own],
            "specs": [(n, spec.help or spec.kind, show(n, spec.default) if spec.default not in (None, ()) else "")
                      for n, spec in SPECS.items() if n in own]})
    return render(request, "portal/settings.html", {
        "sections": sections, "stale": out_of_date, "sourced": SOURCED,
        "method_rows": method_choices.table(), "method_list": [(k, m.label) for k, m in valuation_methods().items()],
        "missing_market": [n for n in ("risk_free", "equity_premium") if n not in entered],
        "test_values": [r["a"].setting for r in rows_all if r["missing_source"]],
        "stale_symbols": " ".join(_symbol(c) for c in out_of_date["companies"]), **rules_context()})


@require_POST
def save_method(request):
    """The method of the default value for a company type or an industry; empty (or the default) removes the choice."""
    scope = request.POST.get("scope", "")
    if scope == "industry":
        scope = "industry:" + request.POST.get("industry", "").strip()
    try:
        messages.success(request, method_choices.choose(scope, request.POST.get("method", ""), request.POST.get("note", "")))
    except SettingError as exc:
        messages.error(request, f"Not saved: {exc}")
    return redirect("settings")




def rules_context() -> dict:
    """The calculation rules, each with its value in force, and whether the stored ratios were made with other ones."""
    entered = {a.setting: a for a in Assumption.objects.filter(company=None, setting__in=list(RULES))}
    group_of = {n: g for g, names in GROUPS.items() for n in names}
    order = {n: i for i, n in enumerate(n for names in GROUPS.values() for n in names)}
    rows = [{"name": n, "spec": spec, "a": entered.get(n), "default": show(n, spec.default), "stage": STAGE[n], "group": group_of.get(n, "Other"),
             "value": entered[n].value if n in entered else show(n, spec.default)}
            for n, spec in sorted(RULES.items(), key=lambda kv: order.get(kv[0], 99))]
    version = calculation_version()
    return {"rules": rows, "rules_stale": Calculation.objects.exclude(rules_version=version).values("company").distinct().count(),
            "rules_entered": {STAGE[n] for n in entered}, "rules_count": len(entered),
            "rules_named": {stage: ", ".join(n for n in entered if STAGE[n] == stage) for stage in set(STAGE.values())}}


def _back(company: Company | None) -> str:
    return reverse("settings")                               # the message is at the top of the page


@require_POST
def save(request):
    """Add a setting, or change one (``pk``)."""
    data = request.POST
    old = get_object_or_404(Assumption, pk=data["pk"]) if data.get("pk") else None
    company = old.company if old else None
    if old is None and data.get("company", "").strip():
        company = find_company(data["company"].strip().upper())
        if company is None:
            messages.error(request, f"No listed company has the symbol, BSE code or short name {data['company'].strip()}.")
            return redirect(_back(True))
    setting = old.setting if old else data.get("setting", "")
    if setting in RULES and company is not None:
        messages.error(request, f"Not saved: {setting} is a calculation rule, the same for all companies.")
        return redirect(_back(company))
    value, source, note = data.get("value", "").strip(), data.get("source", "").strip(), data.get("note", "").strip()
    who = "all companies" if company is None else str(company)
    try:
        parse_value(setting, value)
        as_of = date.fromisoformat(data["as_of"]) if data.get("as_of") else None
    except (SettingError, ValueError) as exc:
        messages.error(request, f"Not saved: {exc}")
        return redirect(_back(company))
    if setting in SOURCED and (not source or source.startswith("<") or as_of is None):
        messages.error(request, f"Not saved: {setting} is a figure of the market; give its source (e.g. “RBI, 10-year G-sec”) and the date it is of.")
        return redirect(_back(company))
    if old is None and Assumption.objects.filter(company=company, setting=setting).exists():
        messages.error(request, f"{setting} is set for {who} already: change it in the table.")
        return redirect(_back(company))
    a = old or Assumption(company=company, setting=setting)
    a.value, a.as_of, a.source, a.note = value, as_of, source, note
    a.save()
    messages.success(request, f"{setting} = {value} for {who} {'changed' if old else 'added'}.")
    return redirect(_back(company))


@require_POST
def delete(request, pk: int):
    a = get_object_or_404(Assumption, pk=pk)
    a.delete()
    messages.success(request, f"{a.setting} for {'all companies' if a.company is None else a.company} removed; the program's default applies again.")
    return redirect(_back(a.company))


def export(request):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="valuation_assumptions.csv"'
    w = csv.writer(response)
    w.writerow(COLUMNS)
    for a in Assumption.objects.select_related("company").order_by("company__name", "setting"):
        w.writerow([_symbol(a.company), a.setting, a.value, a.as_of.isoformat() if a.as_of else "", a.source, a.note])
    return response


@require_POST
def upload(request):
    """A settings file: its lines are added or update those stored; nothing is removed (F3). All or nothing."""
    f = request.FILES.get("file")
    if f is None:
        messages.error(request, "Choose a file.")
        return redirect("settings")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "valuation_assumptions.csv"
        path.write_bytes(f.read())
        try:
            with transaction.atomic():
                count = load_assumptions(path)
        except (DCFError, SettingError, OSError, UnicodeDecodeError) as exc:
            messages.error(request, f"Nothing loaded: {str(exc).replace(str(path), f.name)}")
            return redirect("settings")
    messages.success(request, f"{f.name}: " + ", ".join(f"{n} {what}" for what, n in count.items()) + "; nothing removed.")
    return redirect("settings")


@require_POST
def save_rule(request, name: str):
    """A calculation rule: entered for all companies, or back to its default when the value is left empty."""
    try:
        messages.success(request, set_rule(name, request.POST.get("value", ""), request.POST.get("note", "")))
    except KeyError as exc:
        messages.error(request, str(exc.args[0]))
    except SettingError as exc:
        messages.error(request, f"Not saved: {exc}")
    return redirect("settings")


@require_POST
def rules_default(request):
    """Every calculation rule back to its default, e.g. after one was changed by mistake."""
    gone = reset_rules()
    messages.success(request, f"Back to the defaults: {', '.join(gone)}." if gone else "Every calculation rule had its default already.")
    return redirect("settings")
