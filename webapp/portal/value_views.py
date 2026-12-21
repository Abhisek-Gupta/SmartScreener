"""The Valuation tab of a company (docs/portal_design.md §7). On top, the default value: the DCF with the copy's settings that screens,
watchlists and the overview use. Below, one tab for each method of valuation; only the DCF is built, the others are empty for now.

DCF: every setting with the value in force and where it comes from, and the valuation it gives, side by side. A change runs it again half a second later (HTMX); only the fields typed in are sent, and nothing
is stored until a run is saved with a name. A saved run (``/c/{s}/value/<id>/``) is shown from its record, as it was.

The stored price is used, not fetched: a price can be typed in like any setting. The work is in webapp/analysis/valuation.py.
"""

from __future__ import annotations

import math
from html import escape

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.safestring import SafeString, mark_safe
from django.views.decorators.http import require_POST
from django_htmx.http import push_url

from finlib.valuation.dcf import DCFError
from finlib.valuation.settings import RULE_SPECS, SPECS, Settings
from finlib.valuation.store import make_record
from webapp.analysis.columns import VALUATION, fmt, with_unit
from webapp.analysis.methods import method_for
from webapp.analysis.models import ValuationRun
from webapp.analysis.valuation import NotValued, copy_settings, value_on_request
from webapp.portal.company_views import _base, high_growth

# The methods of valuation, each a tab. Only the DCF is built; the others say what they will do.
METHODS = [
    ("dcf", "DCF", "Discounted cash flow: the free cash flow to the firm of the coming years and a terminal value, discounted at the WACC."),
    ("ddm", "Dividend discount", "The dividends expected per share, discounted at the cost of equity (Gordon growth or two stages). "
                                 "Suits steady payers, and banks and insurers, whose cash flow a DCF cannot read."),
    ("residual_income", "Residual income", "Book value plus the discounted profit above the cost of equity. Suits banks and NBFCs, "
                                           "whose book value is close to their worth."),
    ("multiples", "Relative (multiples)", "The company at the P/E, P/B or EV/EBITDA of comparable companies or of its own past."),
]
METHOD = {key: (title, about) for key, title, about in METHODS}

GROUPS = [
    ("Discount rate", ["wacc", "cost_of_equity", "risk_free", "equity_premium", "beta", "cost_of_debt", "tax_rate", "debt_weight"]),
    ("Growth", ["growth_method", "growth", "growth_path", "growth_min", "growth_max", "high_growth_years", "fade", "projection_years",
                "terminal_method", "terminal_growth", "terminal_growth_shrinking", "exit_multiple"]),
    ("Cash flow", ["base_method", "base_fcf", "base_margin", "base_years", "exclude_years", "lease_method"]),
    ("Balance sheet", ["debt", "cash", "investments", "investments_method", "minority", "minority_method", "shares", "shares_method"]),
    ("Market", ["price", "price_date", "dividends_since", "value_date", "timing"]),
    ("Monte Carlo", ["mc_runs", "mc_growth_sd", "mc_wacc_sd", "mc_terminal_sd", "mc_base_sd", "mc_yearly_sd"]),
    ("Limits", ["min_years", "base_spread", "tax_min", "tax_max", "stale_days", "tv_limit", "investments_limit", "shares_differ",
                "shares_agree", "cap_tolerance", "sensitivity_step", "growth_warning", "min_wacc_gap", "price_stale_days"]),
    ("Showing", ["unreliable"]),
]
OPEN = {"Discount rate", "Growth"}


def show(name: str, value) -> str:
    """A setting's value as it would be typed."""
    if value is None or value == ():
        return ""
    kind = (SPECS.get(name) or RULE_SPECS[name]).kind
    if kind == "rate":
        return f"{value * 100:.4g}%"
    if kind == "rates":
        return "; ".join(f"{v * 100:g}%" for v in value)
    if kind == "years":
        return "; ".join(str(y) for y in value)
    if kind in ("number", "int"):
        return f"{value:,g}" if isinstance(value, float) else str(value)
    return str(value)


def _typed(data) -> dict[str, str]:
    return {name: data[name].strip() for name in SPECS if data.get(name, "").strip()}


def _form(copy: Settings, typed: dict[str, str], record: dict | None) -> list[dict]:
    """The fields; one not set shows the value the valuation calculated for it, if it says so in its inputs."""
    used = {line["name"]: line for line in (record or {}).get("inputs", [])}
    settings = (record or {}).get("settings", {})
    groups = []
    for title, names in GROUPS:
        fields = []
        for name in names:
            spec = SPECS[name]
            in_force, origin = show(name, copy.get(name)), copy.origin(name)
            if not in_force and name in used and used[name]["value"] is not None:
                in_force = show(name, used[name]["value"]) if spec.kind in ("rate", "number", "int") else ""
                source = used[name]["source"]
                origin = "calculated from cost_of_equity, cost_of_debt, tax_rate and debt_weight" if source.startswith("from the lines") else f"calculated: {source}"
            elif not in_force and settings.get(name, {}).get("value") is not None:          # market data: the price
                in_force, origin = show(name, settings[name]["value"]), settings[name]["source"] or "market data"
            elif not in_force:
                origin = "calculated from the filings" if name in CALCULATED else "not set"
            if spec.kind == "number" and in_force and name in used:
                in_force = f"{used[name]['value']:,.2f}" if abs(used[name]["value"]) < 100 else f"{used[name]['value']:,.0f}"
            fields.append({"name": name, "spec": spec, "typed": typed.get(name, ""), "in_force": in_force, "origin": origin,
                           "choice": spec.kind == "choice"})
        groups.append({"title": title, "fields": fields, "open": title in OPEN or any(f["typed"] for f in fields)})
    return groups


CALCULATED = {"wacc", "cost_of_equity", "tax_rate", "debt_weight", "growth", "base_fcf", "base_margin", "debt", "cash", "investments",
              "minority", "shares", "price", "price_date", "mc_base_sd"}


def _percentiles(mc: dict) -> dict[int, float]:
    return {int(float(k)): v for k, v in mc["percentiles"].items()}


def histogram(mc: dict, price: float | None, width: int = 460, height: int = 170) -> SafeString:
    """Values per share of the Monte Carlo runs, with the price and the 10, 50 and 90 % lines."""
    bins = mc["histogram"]
    if not bins:
        return mark_safe("")
    lo, hi = bins[0]["from"], bins[-1]["to"]
    top = max(b["share"] for b in bins) or 1
    left, plot_top, plot_h = 4, 18, height - 40

    def x(v: float) -> float:
        return left + (width - 2 * left) * (min(max(v, lo), hi) - lo) / ((hi - lo) or 1)
    parts = [f'<svg class="chart mc" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="Monte Carlo values">',
             f'<line x1="{left}" x2="{width - left}" y1="{plot_top + plot_h}" y2="{plot_top + plot_h}" class="axis"/>']
    for b in bins:
        h = plot_h * b["share"] / top
        parts.append(f'<rect x="{x(b["from"]):.1f}" y="{plot_top + plot_h - h:.1f}" width="{max(x(b["to"]) - x(b["from"]) - 0.5, 0.5):.1f}" '
                     f'height="{h:.1f}" class="pos"><title>₹{b["from"]:,.0f}–{b["to"]:,.0f}: {b["share"]:.1%}</title></rect>')
    p = _percentiles(mc)
    for v, label in ((p.get(10), "10%"), (p.get(50), "50%"), (p.get(90), "90%")):
        if v is not None and math.isfinite(v):
            parts.append(f'<line x1="{x(v):.1f}" x2="{x(v):.1f}" y1="{plot_top - 4}" y2="{plot_top + plot_h}" class="q"/>'
                         f'<text x="{x(v):.1f}" y="{plot_top - 6}" class="v">{label}</text>')
    if price and math.isfinite(price):                      # below the bars, so it never covers a percentile's label
        parts.append(f'<line x1="{x(price):.1f}" x2="{x(price):.1f}" y1="{plot_top - 4}" y2="{plot_top + plot_h + 4}" class="price"/>'
                     f'<text x="{x(price):.1f}" y="{plot_top + plot_h + 14}" class="v price">price</text>')
    parts.append(f'<text x="{left}" y="{height - 2}" class="y" style="text-anchor: start">₹{lo:,.0f}</text>'
                 f'<text x="{width - left}" y="{height - 2}" class="y" style="text-anchor: end">₹{hi:,.0f}</text></svg>')
    return mark_safe("".join(parts))


def heat_map(record: dict) -> dict | None:
    """The sensitivity table (WACC × terminal growth) with a colour for each value against the price; the run's own cell marked."""
    cells = record.get("sensitivity")
    if not cells:
        return None
    price = record.get("price")
    waccs = sorted({c["wacc"] for c in cells})
    growths = sorted({c["terminal_growth"] for c in cells})
    at = {(c["wacc"], c["terminal_growth"]): c["value"] for c in cells}
    used = {line["name"]: line["value"] for line in record["inputs"]}
    rows = []
    for w in waccs:
        row = []
        for g in growths:
            v = at.get((w, g))
            ratio = v / price - 1 if v is not None and price else None
            if ratio is None:
                style = ""
            else:                                   # green above the price, red below; full colour at ±50 %
                strength = min(abs(ratio) / 0.5, 1)
                hue = 130 if ratio >= 0 else 0
                style = f"background: hsl({hue} 60% {95 - 30 * strength:.0f}%)"
            row.append({"text": f"₹{v:,.0f}" if v is not None else "", "style": style,
                        "here": abs(w - (used.get("wacc") or -1)) < 1e-9 and abs(g - (used.get("terminal_growth") or -1)) < 1e-9})
        rows.append({"wacc": f"{w:.1%}", "cells": row})
    return {"growths": [f"{g:.1%}" for g in growths], "rows": rows}


def _line_text(line: dict) -> str:
    v, unit = line["value"], line["unit"]
    text = fmt(v, unit)
    return f"₹{text} cr" if text and unit == "cr" else f"₹{text}" if text and unit == "₹" else text


def result_context(record: dict) -> dict:
    """What the result part shows of a record, live or saved."""
    value = record.get("value") or {}
    price = record.get("price")
    mc = record.get("monte_carlo")
    defaults = (record.get("defaults") or {}).get("value") or {}
    settings = record["settings"]
    implied = record.get("implied_growth")
    limit = high_growth(record)
    expects = (f"The price expects {implied:.1%} growth a year in the first years, more than {limit:.0%}: much has to go right"
               if implied is not None and implied > limit else "")
    return {"record": record, "value": value, "price": price, "heat": heat_map(record), "expects": expects,
            "mc": mc, "mc_chart": histogram(mc, price) if mc else "", "mc_p": _percentiles(mc) if mc else {},
            "lines": [{"label": line["label"], "text": _line_text(line), "source": line["source"]} for line in record["inputs"]],
            "changed": [(n, show(n, settings[n]["value"])) for n in record.get("changed", [])],
            "rules": [(n, show(n, v)) for n, v in (record.get("rules") or {}).items()],
            "default_value": defaults.get("value_per_share"),
            "projection": record.get("projection") or [],
            "multiples": [(k.replace("_", " "), fmt(v, "cr" if k in ("market_cap", "enterprise_value") else "%" if k == "fcf_yield" else "x"))
                          for k, v in (record.get("multiples") or {}).items()],
            "base_methods": record.get("base_methods") or [], "growth_methods": record.get("growth_methods") or [],
            "used": record.get("used") or {}}


def default_value(company) -> dict:
    """The default value of the company, for the top of the Valuation tab."""
    value = ValuationRun.objects.filter(company=company, kind="default", is_current=True).select_related("calculation").first()
    if value is None:
        return {"dv": None}
    settings = [(name, show(name, d["value"]) if name in SPECS and d.get("value") is not None else d.get("value"), d.get("level"),
                 d.get("source"), d.get("as_of"))
                for name, d in sorted(value.record.get("settings", {}).items()) if d.get("level") not in ("default", None)]
    return {"dv": value, "dv_rows": [(label, with_unit(getattr(value, name), unit)) for name, label, unit in VALUATION],
            "dv_outdated": bool(value.calculation and value.input_hash != value.calculation.input_hash), "dv_settings": settings}


def _tab(request, s: str, method: str) -> dict:
    c = _base(request, s, "value")
    default, why = method_for(c["company"])
    return {**c, **default_value(c["company"]), "methods": METHODS, "method": method, "default_method": default,
            "default_method_label": METHOD.get(default, (default,))[0], "default_method_why": why}


def other_method(request, s: str, method: str):
    """A method not built yet: its tab, empty."""
    if method not in METHOD or method == "dcf":
        raise Http404(f"no method {method}")
    title, about = METHOD[method]
    return render(request, "portal/company_value_method.html", {**_tab(request, s, method), "title": title, "about": about})


def valuation(request, s: str):
    c = _tab(request, s, "dcf")
    company = c["company"]
    typed = _typed(request.GET)
    context = {**c, "typed": typed, "saved_runs": ValuationRun.objects.filter(company=company, kind="saved").order_by("-run_at"),
               "here": request.get_full_path()}
    try:
        report, _ = value_on_request(company, typed, fetch=False)
    except (NotValued, DCFError) as exc:                 # DCFError: also a SettingError, a typed value that makes no sense
        context["error"] = str(exc)
    else:
        context |= result_context(make_record(report, timezone.localtime()))
    if request.htmx:                            # the address keeps only what was typed, so it can be shared or kept
        return push_url(render(request, "portal/_value_result.html", context),
                        reverse("company_value", args=[c["key"]]) + ("?" + urlencode(typed) if typed else ""))
    context["groups"] = _form(copy_settings(company), typed, context.get("record"))
    return render(request, "portal/company_value.html", context)


@require_POST
def save(request, s: str):
    c = _base(request, s, "value")
    typed, name = _typed(request.POST), request.POST.get("run_name", "").strip()
    back = reverse("company_value", args=[c["key"]]) + ("?" + urlencode(typed) if typed else "")
    if not name:
        messages.error(request, "Give the run a name to save it.")
        return redirect(back)
    try:
        _, run = value_on_request(c["company"], typed, save=True, name=name, fetch=False)
    except (NotValued, DCFError) as exc:
        messages.error(request, f"Not saved: {exc}")
        return redirect(back)
    messages.success(request, f"Saved as “{name}”.")
    return redirect("company_value_saved", s=c["key"], pk=run.pk)


def saved(request, s: str, pk: int):
    c = _base(request, s, "value")
    run = ValuationRun.objects.filter(pk=pk, company=c["company"], kind="saved").first()
    if run is None:
        raise Http404("no such saved run")
    record = run.record
    typed = {n: show(n, d["value"]) for n, d in record["settings"].items() if d["level"] == "run" and d["value"] is not None}
    context = {**c, **result_context(record), "run": run, "saved_runs": ValuationRun.objects.filter(company=c["company"], kind="saved").order_by("-run_at"),
               "again": reverse("company_value", args=[c["key"]]) + ("?" + urlencode(typed) if typed else ""),
               "outdated": run.calculation_id is None or run.input_hash != getattr(run.calculation, "input_hash", None)}
    return render(request, "portal/company_value_saved.html", context)
