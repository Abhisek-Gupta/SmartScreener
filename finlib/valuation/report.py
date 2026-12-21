"""The valuation of one company as data (for the dashboard) and as text (for the terminal).

A range comes first, then where every number is from, then what other methods would give. If a result
is *not meaningful* its values are left out, unless the setting ``unreliable`` is ``show`` (rule V10).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any

import pandas as pd

from finlib.market import MarketSnapshot
from finlib.timeseries import CompanySeries
from finlib.valuation.inputs import Case, Dividends
from finlib.valuation.montecarlo import MonteCarloResult
from finlib.valuation.settings import Level, Settings, placeholders

if TYPE_CHECKING:
    from finlib.valuation.methods.base import MethodResult

SEED = 1                                    # the same inputs give the same report


# Numbers that can be entered instead of a method
NUMBERS = {"base_method": ("base_fcf", "base_margin"), "growth_method": ("growth_path", "growth")}


@dataclass
class Alternative:
    method: str
    input: float | None                     # ₹ crore or a rate
    value: float | None                     # ₹ per share
    reason: str = ""                        # why there is no value


@dataclass
class Report:
    case: Case
    settings: Settings
    today: date
    basis: str = ""
    snapshot: MarketSnapshot | None = None
    files: dict[str, str] = field(default_factory=dict)         # source file → sha256
    actions: list[tuple[date, float]] = field(default_factory=list)
    face_value: float | None = None
    result: MethodResult | None = None      # the method's own result: ``value_per_share``, ``upside``, ``summary()`` (the DCF's has more)
    low: float | None = None                # at WACC + 1 point
    high: float | None = None               # at WACC − 1 point
    implied: float | None = None
    sensitivity: pd.DataFrame | None = None
    monte_carlo: MonteCarloResult | None = None
    base_methods: list[Alternative] = field(default_factory=list)
    growth_methods: list[Alternative] = field(default_factory=list)
    multiples: dict[str, float] = field(default_factory=dict)
    defaults: Report | None = None          # the same company without the changed settings
    notes: list[str] = field(default_factory=list)
    method: str = "dcf"                     # the key of the method that made it (finlib/valuation/methods)

    @property
    def shown(self) -> bool:
        """Whether values per share may be shown."""
        return self.result is not None and (not self.case.unreliable or self.settings.get("unreliable") == "show")

    def used(self) -> dict[str, str]:
        """The method behind the starting cash flow and the growth, or ``entered``."""
        s = self.settings
        out = {}
        for method, numbers in NUMBERS.items():
            out[method] = s.get(method) if s.closest(*numbers, method) == method else "entered"
        return out

    def projection(self) -> pd.DataFrame:
        assert self.result is not None
        p = self.result.projection().reset_index()
        p.insert(1, "fiscal_year", self.case.year + p["year"])
        return p

    def to_dict(self) -> dict[str, Any]:
        """Plain data, without values that must not be shown. Missing numbers are None."""
        c, r = self.case, self.result if self.shown else None
        out: dict[str, Any] = {
            "company": c.company, "method": self.method, "basis": self.basis, "fiscal_year": c.year, "year_end": str(c.year_end), "date": str(self.today),
            "status": c.status, "reasons": c.reasons, "notes": c.notes + self.notes,
            "settings": self.settings.to_dict(), "changed": self.settings.changed(), "used": self.used(),
            "market": asdict(self.snapshot) if self.snapshot else None,
            "price": self.settings.get("price"), "price_date": self.settings.price_day(self.today),
            "source_files": self.files, "corporate_actions": self.actions, "face_value_fallback": self.face_value,
            "inputs": [asdict(line) for line in c.lines],
            "history": [{"fiscal_year": int(y), **row} for y, row in zip(c.history.index, c.history.to_dict("records"))],
            "value": None if r is None else {"low": self.low, "base": r.value_per_share, "high": self.high} | r.summary(),
            "projection": self.projection().to_dict("records") if r is not None and hasattr(r, "projection") else None,       # the DCF's years
            "implied_growth": self.implied,
            "base_methods": [asdict(a) for a in self.base_methods],
            "growth_methods": [asdict(a) for a in self.growth_methods],
            "multiples": self.multiples,
            "sensitivity": None, "monte_carlo": None,
            "defaults": self.defaults.to_dict() if self.defaults else None,
        }
        if self.sensitivity is not None:
            out["sensitivity"] = [{"wacc": w, "terminal_growth": g, "value": v}
                                  for w, row in self.sensitivity.iterrows() for g, v in row.items()]
        if self.monte_carlo is not None:
            mc = self.monte_carlo
            m = mc.inputs
            table, below, above = mc.histogram()
            out["monte_carlo"] = {
                "runs": m.n_scenarios, "seed": m.seed, "min_spread": m.min_spread,
                "spread": {"base_fcf": m.base_sd, "high_growth": m.high_growth_sd, "wacc": m.wacc_sd,
                           "terminal_growth": m.terminal_growth_sd, "yearly_growth": m.annual_noise_sd},
                "summary": mc.summary().to_dict(), "percentiles": mc.percentiles(range(1, 100)),
                "histogram": table.to_dict("records"), "below_histogram": below, "above_histogram": above}
        return _plain(out)


def _plain(v: Any) -> Any:
    """JSON has no NaN, dates or numpy numbers."""
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, date):
        return str(v)
    if hasattr(v, "item"):
        v = v.item()
    return None if isinstance(v, float) and not math.isfinite(v) else v


def with_market(settings: Settings, snapshot: MarketSnapshot) -> Settings:
    """Settings with the fetched price. A price given for this run is kept, with its date."""
    if settings.level("price") == Level.RUN:
        return settings
    return settings.with_values(Level.FETCHED, snapshot.as_of, snapshot.source, price=snapshot.price, price_date=snapshot.as_of)


def fresh_price(settings: Settings, snapshot: MarketSnapshot | None, today: date) -> tuple[MarketSnapshot | None, str]:
    """D5: a price older than price_stale_days is not compared with the value: no upside, multiples or implied growth."""
    limit = settings.get("price_stale_days")
    if snapshot is None or (today - snapshot.as_of).days <= limit:
        return snapshot, ""
    return None, (f"the latest price, ₹{snapshot.price:,.2f} of {snapshot.as_of}, is more than {limit} days old (price_stale_days): "
                  "it is not used, so there is no upside, multiple or implied growth")


def market_settings(settings: Settings, snapshot: MarketSnapshot | None, today: date) -> tuple[Settings, MarketSnapshot | None, str]:
    """The settings with the price, unless it is too old (D5); the snapshot used and why one was set aside."""
    snapshot, stale = fresh_price(settings, snapshot, today)
    return (with_market(settings, snapshot) if snapshot else settings), snapshot, stale


def value_report(series: CompanySeries, settings: Settings, actions: Iterable[tuple[date, float]] = (), face_value: float | None = None,
                 today: date | None = None, snapshot: MarketSnapshot | None = None, problems: Iterable[str] = (), failed_checks: int = 0,
                 compare: bool = True, dividends: Dividends | None = None, method: str = "dcf") -> Report:
    """The valuation of one company, the same for the portal and the command line: ``settings`` and ``snapshot`` as
    :func:`market_settings` gave them, ``problems`` what went wrong in getting the price. ``method``: a key of
    :mod:`finlib.valuation.methods` (the DCF is the default)."""
    report = build_report(series, settings, actions, face_value, today, snapshot, compare, failed_checks=failed_checks, dividends=dividends,
                          method=method)
    report.notes.extend(p for p in problems if p)
    if missing := placeholders(settings):
        report.notes.append(f"{' and '.join(missing)} entered without a source: treat the value as a test, not as a valuation")
    return report


def build_report(series: CompanySeries, settings: Settings | None = None, actions: Iterable[tuple[date, float]] = (),
                 face_value: float | None = None, today: date | None = None, snapshot: MarketSnapshot | None = None,
                 compare: bool = True, reverse: bool = True, memo: dict | None = None, dividends: Dividends | None = None,
                 failed_checks: int = 0, method: str = "dcf") -> Report:
    """The valuation of one company with a method (the DCF, the default, unless another is named): see
    :meth:`finlib.valuation.methods.base.ValuationMethod.report`."""
    from finlib.valuation.methods import get_method          # the methods build Reports, so they are imported when one is needed
    return get_method(method)().report(series, settings, actions, face_value, today, snapshot, compare, reverse, memo, dividends, failed_checks)


# --------------------------------------------------------------------------- text

def _num(v: float | None, unit: str = "") -> str:
    if v is None or not math.isfinite(v):
        return "–"
    if unit == "%":
        return f"{v:.1%}"
    if unit == "x":
        return f"{v:.1f}×"
    if unit in ("₹", "crore"):
        return f"{v:,.2f}"
    return f"{round(v) + 0:,}"


def _value(v: float | None) -> str:
    return "–" if v is None or not math.isfinite(v) else f"₹{v:,.0f}"


MULTIPLES = {"pe": "P/E (continuing)", "pb": "P/B", "ps": "P/S", "ev_ebitda": "EV/EBITDA",
             "ev_ebitda_after_leases": "EV/EBITDA after lease costs", "fcf_yield": "Free cash flow after leases ÷ enterprise value"}


def render(report: Report) -> str:
    c, r, s = report.case, report.result, report.settings
    price = s.get("price")
    out = [f"{c.company} · accounts of {c.year_end} · report of {report.today}", "=" * 78, ""]
    add = out.append

    if r is not None and report.shown:
        low, high = report.low, report.high
        add(f"Value per share: {_value(low)} to {_value(high)}   (WACC {r.inputs.wacc:.1%} ± 1 point; base case {_value(r.value_per_share)})")
    else:
        add("Value per share: none")
    if price is not None:
        day = s.price_day(report.today)
        add(f"Market price:    ₹{price:,.2f}" + (f"   ({day})" if day else ""))
    if report.implied is not None:
        assert r is not None
        add(f"The price equals the value at {report.implied:.1%} growth in the first years; used here: {r.inputs.high_growth:.1%}")
    elif report.shown and price is not None and report.monte_carlo is not None:
        add("No growth between −50 % and 100 % gives the market price as value")
    add(f"Status:          {c.status.upper()}")
    for reason in c.reasons:
        add(f"  - {reason}")
    if c.unreliable and not report.shown:
        add("  Enter a starting cash flow (base_fcf or base_margin) to value it on your own view,")
        add("  or set unreliable=show to see the calculated value anyway.")
    if c.unreliable and report.shown:
        add("  This value is shown because unreliable=show. It is NOT MEANINGFUL for the reasons above.")

    if report.defaults is not None:
        add("")
        d = report.defaults
        base = (f"{_value(d.low)} to {_value(d.high)}, base case {_value(d.result.value_per_share)}"
                if d.result is not None and d.shown else "none")
        add(f"Changed from the defaults: {', '.join(f'{n}={_setting(s.get(n))}' for n in s.changed())}")
        add(f"With the defaults: {base} ({d.case.status})" + (f": {'; '.join(d.case.reasons)}" if d.case.reasons else ""))

    add("\nCASH FLOW, ₹ crore")
    h = c.history
    if len(h):
        add(f"  {'':<26}" + "".join(f"{f'FY{y}':>11}" for y in h.index))
        for name, label in (("net_revenue", "Net revenue"), ("cfo", "Operating cash flow"), ("capex", "Capex"),
                            ("lease_cost", "Lease costs"), ("interest_tax_saving", "Tax saved on interest"), ("fcf", "Free cash flow")):
            add(f"  {label:<26}" + "".join(f"{_num(v):>11}" for v in h[name]))
        add(f"  {'  of net revenue':<26}" + "".join(f"{_num(v, '%'):>11}" for v in h["margin"]))

    add("\nINPUTS")
    for line in c.lines:
        unit = {"cr": " cr", "crore": " crore", "days": " days"}.get(line.unit, "")
        number = ("₹" if line.unit in ("cr", "₹") else "") + _num(line.value, line.unit) + unit
        add(f"  {line.label:<50}{number:>16}   {line.source}")

    if r is not None and report.shown:
        add("\nFROM CASH FLOW TO VALUE, ₹ crore")
        for label, v in (("Present value of the projected years", r.sum_pv_fcf), ("Present value after that", r.pv_terminal),
                         ("Enterprise value", r.enterprise_value), ("− Debt", -r.inputs.total_debt), ("+ Cash and current investments", r.inputs.cash - c.other_bank_balances),
                         ("+ Other bank balances", c.other_bank_balances),
                         ("+ Non-current investments", r.inputs.investments), ("− Outside shareholders", -r.minority_value),
                         ("Equity value of the owners", r.equity_value)):
            add(f"  {label:<50}{_num(v):>16}")

    for title, rows, unit in (("starting cash flow", report.base_methods, "cr"), ("growth", report.growth_methods, "%")):
        if rows:
            add(f"\nOTHER METHODS: {title}, everything else the same")
            for a in rows:
                amount = _num(a.input, unit) + (" cr" if unit == "cr" and a.input is not None else "")
                add(f"  {a.method:<14}{amount:>14}{_value(a.value):>14}   {a.reason}")

    if report.sensitivity is not None:
        add("\nVALUE BY WACC AND TERMINAL GROWTH, ₹ per share")
        t = report.sensitivity
        add(f"  {'WACC':<10}" + "".join(f"{g:>12.1%}" for g in t.columns))
        for w, row in t.iterrows():
            add(f"  {w:<10.1%}" + "".join(f"{_num(v):>12}" for v in row))
    if report.monte_carlo is not None:
        mc, m = report.monte_carlo, report.monte_carlo.inputs
        add(f"\nMONTE CARLO, {m.n_scenarios:,} runs: the spread of these assumptions, not a probability of making money")
        add("  " + "   ".join(f"{k:g} %: {_value(v)}" for k, v in mc.percentiles().items()))
        add(f"  varied: starting cash flow ± ₹{m.base_sd:,.0f} cr, growth ± {m.high_growth_sd:.1%}, WACC ± {m.wacc_sd:.1%}, "
            f"terminal growth ± {m.terminal_growth_sd:.1%}")
        if (above := mc.prob_above()) is not None:
            add(f"  value above the market price in {above:.0%} of the runs")
    if report.multiples:
        add("\nMULTIPLES at the market price, on the latest accounts")
        for name, label in MULTIPLES.items():
            add(f"  {label:<50}{_num(report.multiples[name], '%' if name == 'fcf_yield' else 'x'):>16}")
    notes = c.notes + report.notes
    if notes:
        add("\nNOTES")
        out.extend(f"  - {n}" for n in notes)
    add("\nA DCF shows what follows from its assumptions. It is not a recommendation to buy or sell.")
    return "\n".join(out)


def _setting(v: Any) -> str:
    return ";".join(map(str, v)) if isinstance(v, tuple) else str(v)
