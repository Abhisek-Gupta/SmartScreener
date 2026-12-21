"""The default valuation: a discounted cash flow (the rules V1–V10 of docs/valuation_design.md).

Three layers, all here: :class:`DCFBuilder` makes the inputs from a company's filings and settings (the starting cash flow, the growth,
the discount rate, the terminal value; the shares and the bridge to the equity come from :class:`~finlib.valuation.inputs.CaseBuilder`),
the numbers are worked out by :mod:`finlib.valuation.dcf` (pure functions, no company, no settings), and :class:`DCF` puts them together
as a :class:`~finlib.valuation.methods.base.ValuationMethod`: the value, the range, what the price implies, the sensitivity table, the
Monte Carlo run and the value with each other setting of the starting cash flow and growth.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import date
from typing import Any

import numpy as np
from finlib.market import MarketSnapshot
from finlib.ratios import _col, compute_ratios, growth_summary, valuation_multiples
from finlib.timeseries import CompanySeries
from finlib.valuation.dcf import (DCFError, DCFInputs, DCFResult, cost_of_equity_capm, implied_growth, run_dcf, sensitivity_table,
                                  wacc_capm)
from finlib.valuation.inputs import BASE_FLOOR, Case, CaseBuilder, Dividends, _years  # noqa: F401
from finlib.valuation.methods.base import ValuationMethod, register
from finlib.valuation.montecarlo import MonteCarloInputs, run_monte_carlo
from finlib.valuation.report import NUMBERS, SEED, Alternative, Report
from finlib.valuation.settings import BASE_METHODS, GROWTH_METHODS, Level, Settings

GROWTH_SPANS = (5, 4, 3)
ACQUISITION_NOTE = 0.2                      # note acquisitions above this share of capex (D4e)
SPREAD_OF = ("margin5", "avg3", "latest")   # the bases that must agree
STALE_RATES = 90


class DCFBuilder(CaseBuilder):
    """The inputs of the DCF of one company, with where each is from and how far the result can be trusted."""

    def base(self, method: str) -> float:
        revenue = self.d["net_revenue"][self.year]
        if not revenue > 0:
            raise DCFError(f"no revenue for FY{self.year}")
        if method == "margin5":
            return float(self._last(self.s.get("base_years"))["margin"].mean() * revenue)
        if method == "latest":
            return float(self._latest()["fcf"])
        if method in ("avg3", "avg5"):
            return float(self._last(int(method[3:]))["fcf"].mean())
        row = self._latest()
        leases = row["lease_cost"] if self.s.get("lease_method") == "deduct" else 0.0
        if method == "normalised":
            part = self._last(self.s.get("base_years"))
            return float(row["cfo"] - (part["capex"] / part["net_revenue"]).mean() * revenue - leases - row["interest_tax_saving"])
        if method == "nopat":
            working = _col(self.fin, "inventories").fillna(0) + _col(self.fin, "trade_receivables") - _col(self.fin, "trade_payables")
            change = working.get(self.year, np.nan) - working.get(self.year - 1, np.nan)
            if np.isnan(change):
                raise DCFError(f"the change in working capital needs the balance sheets of FY{self.year - 1} and FY{self.year}")
            return float(self.d["ebit"][self.year] * (1 - self.tax_rate()) + self.at("depreciation", 0.0)
                         - row["capex"] - change - leases)
        raise DCFError(f"unknown base method {method!r}")

    def base_fcf(self) -> float:
        s, case = self.s, self.case
        chosen = s.closest("base_fcf", "base_margin", "base_method")
        used_here = {s.get("base_method"), *SPREAD_OF} if chosen == "base_method" else set()
        for method in BASE_METHODS:
            if self.compare or method in used_here:
                try:
                    case.bases[method] = self.base(method)
                except DCFError as exc:
                    case.bases[method] = str(exc)
        margins = self.window["margin"]
        if len(margins) >= 2 and self.d["net_revenue"][self.year] > 0:
            case.base_sd = float(margins.std(ddof=1) / np.sqrt(len(margins)) * self.d["net_revenue"][self.year])
        if chosen != "base_method":
            value = s.get(chosen)
            if chosen == "base_margin":
                value *= self.d["net_revenue"][self.year]
            case.base_sd = 0.0
            case.weak.append("the starting cash flow was entered, not calculated from the filings")
            source = s.origin(chosen) + (f": {s.get(chosen):.1%} of net revenue" if chosen == "base_margin" else "")
        else:
            method = s.get("base_method")
            value = case.bases[method]
            if isinstance(value, str):
                raise DCFError(f"base_method {method}: {value}")
            used = self.window.index if method in ("margin5", "normalised") else self.flows.index[-int(method[3:]):] \
                if method.startswith("avg") else [self.year]
            source = f"{s.origin('base_method')}: {method}, {_years(used)}"
            if method != "nopat" and self.year in self.flows.index:
                self.line("interest_tax_saving", f"Tax saved on interest in FY{self.year}, not in the cash flow",
                          self.flows.loc[self.year, "interest_tax_saving"], "cr",
                          f"{self.tax_rate():.1%} of ₹{self.d['borrowing_interest'].fillna(0)[self.year]:,.0f} crore interest on borrowings; "
                          "the WACC counts it, so it is taken out of every year")
            self.judge_history()
        if s.is_given("mc_base_sd"):
            case.base_sd = s.get("mc_base_sd") * abs(value)
        self.line("base_fcf", "Starting free cash flow" + (" after leases" if s.get("lease_method") == "deduct" else " before leases"),
                  value, "cr", source)
        if value <= 0:
            case.unreliable.append(f"the starting free cash flow is not positive (₹{value:,.0f} crore)")
        return float(value)

    def judge_history(self) -> None:
        """What the past says about a base that was calculated from it (V4, V10)."""
        case, window = self.case, self.window
        negative = list(window.index[window["fcf"] <= 0])
        if len(window) < self.s.get("min_years"):         # D4d: from 2 years on, weak rather than nothing
            case.weak.append(f"the starting cash flow rests on only {len(window)} usable years of cash flow ({self.s.get('min_years')} wanted)")
        if len(negative) >= 2:
            case.unreliable.append(f"free cash flow was negative in {_years(negative)}")
        elif negative:
            case.weak.append(f"free cash flow was negative in {_years(negative)}")
        values = [v for m in SPREAD_OF if not isinstance(v := case.bases[m], str)]
        if len(values) > 1 and (min(values) <= 0 or max(values) / min(values) > self.s.get("base_spread")):
            case.weak.append(f"the starting cash flow depends on the method: ₹{min(values):,.0f} to ₹{max(values):,.0f} crore")
        if mixed := list(window.index[window["discontinued"].astype(bool)]):
            case.weak.append(f"the cash flow of {_years(mixed)} may include a discontinued business")
        self.note_acquisitions()

    def note_acquisitions(self) -> None:
        """D4e: businesses bought are not in capex, so growth bought that way looks free. A note, nothing deducted."""
        years = list(self.window.index)
        bought = _col(self.fin, "acquisitions").reindex(years).abs()
        capex = self.d["capex"].reindex(years).abs()
        if not bought.gt(0).any():
            return
        spent, built = float(bought.sum()), float(capex.sum())
        if built > 0 and spent <= ACQUISITION_NOTE * built:
            return
        share = f" ({spent / built:.0%} of capex)" if built > 0 else ""
        self.case.notes.append(f"₹{spent:,.0f} crore spent on buying subsidiaries or other businesses in {_years(bought.index[bought > 0])}{share} "
                               "is not deducted from free cash flow, so the growth they bring is counted as free")

    # ---- growth (V9)

    def cutting_issues(self, per_share: bool) -> list[int]:
        """Years whose share issues start growth afresh (D2). For EPS every merger or fresh issue does. For revenue and profit only
        a merger: shares issued while the cash flow shows no money raised by issuing shares. Without a cash flow it cannot be told
        apart, so the year does not cut."""
        if per_share:
            return list(self.shares.issues)
        cfo, raised = _col(self.fin, "cfo"), _col(self.fin, "share_issue_proceeds")
        return [y for y in self.shares.issues if np.isfinite(cfo.get(y, np.nan)) and not raised.get(y, np.nan) > 0]

    def growth(self, method: str) -> tuple[float, str]:
        """Growth per year before the limits, and the period it is from."""
        if method == "sustainable":
            r = self.once("ratios", lambda: compute_ratios(self.fin, face_value=self.face_value, originals=self.series.originals,
                                                           breaks=self.series.breaks, actions=self.by_year)).iloc[-3:]
            # Not r["payout_ratio"], which is missing for a loss: the mean would leave out just those years.
            paid, earned = (self.d[n].reindex(r.index) for n in ("dividends_paid", "pat_owners"))
            kept = (r["roe"] * (1 - paid / earned.where(earned != 0))).dropna()
            if kept.empty:
                raise DCFError("no year with equity and dividends")
            return float(kept.mean()), f"ROE × (1 − payout), {_years(kept.index)}"
        # A merger year is not a whole year of the new company; a fresh issue only dilutes per-share figures (D2).
        first_free = max(self.cutting_issues(per_share=method == "eps"), default=-1) + 1
        name = {"revenue": "revenue", "profit": "pat", "eps": "eps"}.get(method)
        table = self.once("growth", lambda: growth_summary(self.fin, GROWTH_SPANS, self.series.originals, self.series.breaks,
                                                           self.by_year, self.face_value)) if name else None
        found = []
        for n in GROWTH_SPANS:
            start = self.year - n
            if start < first_free:
                continue
            if name is None:
                a, b = (self.flows["fcf"].get(y, np.nan) for y in (start, self.year))
                rate = (b / a) ** (1 / n) - 1 if a > 0 and b > 0 else np.nan
            else:
                assert table is not None
                rate = table.loc[name, f"{n}y_cagr"] if "break" not in table.loc[name, f"{n}y_note"] else np.nan
            if np.isfinite(rate):
                found.append((float(rate), start))
        if found:                                   # D4c: the lowest of the spans, so that no trough year sets the growth
            rate, start = min(found)
            unchecked = sorted(y for y in self.series.unchecked_growth if start < y <= self.year) if name else []
            lowest = f", the lowest of the spans from {_years(sorted(s for _, s in found))}" if len(found) > 1 else ""
            return rate, f"per year, FY{start} to FY{self.year}{lowest}" + (
                f" ({_years(unchecked)} from results files, not checked for restatements)" if unchecked else "")
        after = (f" after the {'merger or share issue' if method == 'eps' else 'merger'} of FY{first_free - 1}"
                 if first_free > self.fin.index[0] else "")
        raise DCFError(f"no comparable span of {GROWTH_SPANS[-1]} to {GROWTH_SPANS[0]} years with positive ends{after}")

    def limited(self, rate: float) -> float:
        return float(np.clip(rate, self.s.get("growth_min"), self.s.get("growth_max")))

    def high_growth(self) -> tuple[float, tuple[float, ...] | None]:
        s, case = self.s, self.case
        if s.get("growth_min") > s.get("growth_max"):
            raise DCFError("growth_min is above growth_max")
        sources: dict[str, str] = {}
        raws: dict[str, float] = {}
        chosen = s.closest("growth_path", "growth", "growth_method")
        methods = GROWTH_METHODS if self.compare else [s.get("growth_method")] if chosen == "growth_method" else []
        for method in methods:
            try:
                raw, period = self.growth(method)
                raws[method] = raw
                case.growths[method] = self.limited(raw)
                cut = f", {raw:.1%} limited to {self.limited(raw):.1%}" if self.limited(raw) != raw else ""
                sources[method] = f"{method} {period}{cut}"
            except DCFError as exc:
                case.growths[method] = str(exc)
        years = s.get("high_growth_years")
        if chosen == "growth_path":
            path = s.get("growth_path")
            self.line("growth", f"Growth in years 1 to {len(path)}, average", float(np.mean(path)), "%",
                      s.origin("growth_path") + ": " + ", ".join(f"{g:.1%}" for g in path))
            rate, checked = float(np.mean(path)), max(path)
        else:
            path = None
            if chosen == "growth":
                rate, source = s.get("growth"), s.origin("growth")
                if s.is_given("growth_method"):
                    source += "; growth_method is not used"
            else:
                method = s.get("growth_method")
                value = case.growths[method]
                if isinstance(value, str):          # D2b: no high-growth stage; run() uses the terminal growth
                    self.no_growth = f"growth_method {method}: {value}"
                    return np.nan, None
                rate, source = value, f"{s.origin('growth_method')}: {sources[method]}"
                self.raw_growth = raws[method]
            self.line("growth", f"Growth in years 1 to {years}", rate, "%", source)
            checked = rate
        if chosen != "growth_method" and checked > s.get("growth_max"):
            case.notes.append(f"the entered growth of {checked:.1%} is above the limit for calculated growth ({s.get('growth_max'):.0%})")
        return rate, path

    # ---- discount rate (V9)

    def cost_of_equity(self) -> tuple[float | None, str]:
        s = self.s
        capm = max(s.level(n) for n in ("risk_free", "equity_premium", "beta"))
        if s.is_given("cost_of_equity") and s.level("cost_of_equity") >= capm:
            return s.get("cost_of_equity"), s.origin("cost_of_equity")
        if s.get("risk_free") is None or s.get("equity_premium") is None:
            return None, ""
        return (cost_of_equity_capm(s.get("risk_free"), s.get("beta"), s.get("equity_premium")),
                f"risk-free {s.get('risk_free'):.2%} + beta {s.get('beta'):g} × premium {s.get('equity_premium'):.2%}")

    def discount_rate(self, debt: float, shares: float) -> tuple[float, float]:
        """WACC and cost of equity."""
        s = self.s
        ke, ke_source = self.cost_of_equity()
        parts = max(s.level(n) for n in ("cost_of_equity", "risk_free", "equity_premium", "beta", "debt_weight"))
        if s.is_given("wacc") and s.level("wacc") >= parts:
            self.line("wacc", "Discount rate (WACC)", s.get("wacc"), "%", s.origin("wacc"))
            return s.get("wacc"), ke if ke is not None else s.get("wacc")
        if ke is None:
            raise DCFError("no discount rate: enter risk_free and equity_premium, or cost_of_equity, or wacc")
        for name in ("risk_free", "equity_premium"):
            if s.is_given(name):
                as_of = s.given[name].as_of
                if as_of is None:
                    self.case.notes.append(f"{name} has no date (as_of)")
                elif (self.today - as_of).days > STALE_RATES:
                    self.case.notes.append(f"{name} is from {as_of}, more than {STALE_RATES} days ago")
        tax = self.tax_rate()
        if s.is_given("debt_weight"):
            weight, how = s.get("debt_weight"), s.origin("debt_weight")
        else:
            if s.get("price") is not None:
                equity, how = s.get("price") * shares, "market value of equity"
            else:
                equity, how = self.d["equity_owners"][self.year], "book value of equity, because there is no price"
            if np.isnan(debt) or not np.isfinite(equity) or equity <= 0:
                raise DCFError("the weights of debt and equity are not known; enter debt_weight or wacc")
            weight = debt / (debt + equity)
        wacc = wacc_capm(0.0, 1.0, ke, s.get("cost_of_debt"), tax, 1 - weight, weight)
        self.line("cost_of_equity", "Cost of equity", ke, "%", ke_source)
        self.line("cost_of_debt", "Cost of debt before tax", s.get("cost_of_debt"), "%", s.origin("cost_of_debt"))
        self.line("tax_rate", "Tax rate", tax, "%", s.origin("tax_rate") if s.is_given("tax_rate") else "average of the last 3 years, within 15–35 %")
        self.line("debt_weight", "Share of debt, without leases", weight, "%", how)
        self.line("wacc", "Discount rate (WACC)", wacc, "%", "from the lines above")
        return wacc, ke

    def terminal_growth(self) -> float:
        s, g = self.s, self.s.get("terminal_growth")
        rf, source = s.get("risk_free"), s.origin("terminal_growth")
        entered = s.is_given("terminal_growth") and s.level("terminal_growth") >= s.level("terminal_growth_shrinking")
        if self.raw_growth is not None and self.raw_growth < 0 and not entered:        # D4a: a shrinking company does not recover
            g = s.get("terminal_growth_shrinking")
            source = (f"{s.origin('terminal_growth_shrinking')}: terminal_growth_shrinking, because the measured growth is "
                      f"negative ({self.raw_growth:.1%})")
        elif rf is not None and g > rf:
            if s.is_given("terminal_growth"):
                self.case.notes.append(f"the entered terminal growth of {g:.1%} is above the risk-free rate of {rf:.1%}")
            else:
                g, source = rf, f"default, limited to the risk-free rate of {rf:.2%}"
        self.line("terminal_growth", "Terminal growth", g, "%", source)
        return g

    # ---- balance sheet and shares (V5–V8)

    def roll(self, ke: float) -> tuple[float, float]:
        """Factor from the balance sheet date to the date of the value, and dividends paid in between."""
        s, end = self.s, self.case.year_end
        day = s.price_day(self.today)
        if s.get("value_date") == "balance_sheet" or day is None or end is None:
            self.line("value_date", "Days carried forward from the balance sheet date", 0, "days", f"value at {end}")
            return 1.0, 0.0
        days = (day - end).days
        if days < 0:
            raise DCFError(f"the price date {day} is before the latest balance sheet date {end}")
        self.line("value_date", "Days carried forward from the balance sheet date", days, "days",
                  f"{end} to {day} at the cost of equity of {ke:.1%}")
        if days > 0 and not s.is_given("dividends_since") and self.dividends is not None:
            return float((1 + ke) ** (days / 365)), self.listed_dividends(end, day)
        if days > 0 and not s.is_given("dividends_since"):
            paid, count = self.d["dividends_paid"].get(self.year, np.nan), self.case.shares_basic
            usual = (f" For scale only: in the whole of FY{self.year} it paid ₹{paid / count:,.2f} per share; the amount since may be "
                     "very different.") if paid > 0 and count else ""
            self.case.notes.append(f"dividends paid since {end} are not in the filings and not subtracted, although the value is carried "
                                   f"forward {days} days; if any were paid, it is too high by about their amount. Look them up (for example "
                                   f"on Yahoo Finance) and enter dividends_since, ₹ per share, 0 if none.{usual}")
        if s.get("dividends_since"):
            self.line("dividends_since", "Dividends paid since", s.get("dividends_since"), "₹", s.origin("dividends_since"))
        return float((1 + ke) ** (days / 365)), s.get("dividends_since")

    def run(self) -> Case:
        s, case = self.s, self.case
        self.read_history()
        base = self.try_(self.base_fcf)
        rate, path = np.nan, None
        try:
            rate, path = self.high_growth()
        except DCFError as exc:
            case.blocked.append(str(exc))
        tg = self.terminal_growth()
        if self.no_growth:
            rate = tg
            self.line("growth", f"Growth in years 1 to {s.get('high_growth_years')}", rate, "%",
                      f"no high-growth stage: terminal growth in every year, because {self.no_growth}")
            case.weak.append(f"growth could not be measured ({self.no_growth}); the terminal growth is used for every year")

        # An exit multiple is used if it, or the method, was given closer than terminal growth.
        levels = {n: s.level(n) for n in ("terminal_method", "exit_multiple", "terminal_growth")}
        top = max(levels.values())
        multiple = (s.get("terminal_method") == "multiple" if levels["terminal_method"] == top and top > Level.DEFAULT
                    else levels["exit_multiple"] == top and top > Level.DEFAULT)
        exit_multiple, ebitda = None, None
        if multiple:
            exit_multiple = s.get("exit_multiple")
            ebitda = self.d["ebitda_after_leases" if s.get("lease_method") == "deduct" else "ebitda"][self.year]
            if exit_multiple is None:
                case.blocked.append("terminal_method multiple needs exit_multiple")
            elif not ebitda > 0:
                case.blocked.append(f"an exit multiple needs a positive EBITDA in FY{self.year}")
            else:
                self.line("exit_multiple", "EV/EBITDA after the last year (instead of terminal growth)", exit_multiple, "x", s.origin("exit_multiple"))
                self.line("base_ebitda", "EBITDA it applies to, before growth", ebitda, "cr", self.fy)

        debt = self.try_(lambda: self.amount("debt", "Debt, without leases", self.d["total_debt"][self.year], self.fy))
        cash = self.try_(lambda: self.amount("cash", "Cash, bank balances and current investments", self.d["cash_like"][self.year], self.fy))
        if not s.is_given("cash") and np.isfinite(cash):
            case.other_bank_balances = self.at("other_bank_balances", 0.0)
            self.line("other_bank_balances", "  of which other bank balances", case.other_bank_balances, "cr",
                      f"{self.fy}; part may be earmarked (see the notes to the accounts), then enter cash without it")
        investments = self.try_(self.investments)
        minority, minority_share = self.minority()
        case.debt, case.cash, case.investments, case.minority, case.minority_share = debt, cash, investments, minority, minority_share
        shares = self.try_(self.share_count)
        wacc, ke, roll, since = np.nan, np.nan, 1.0, 0.0
        try:
            wacc, ke = self.discount_rate(debt, case.shares_basic or shares)
            roll, since = self.roll(ke)
        except DCFError as exc:
            case.blocked.append(str(exc))

        if not multiple and np.isfinite(wacc) and wacc - tg < s.get("min_wacc_gap"):     # D4b
            case.unreliable.append(f"the WACC of {wacc:.1%} is only {(wacc - tg) * 100:.1f} points above the terminal growth of {tg:.1%} "
                                   f"(min_wacc_gap {s.get('min_wacc_gap'):.0%}): the value after the projected years is out of proportion")

        day = s.price_day(self.today) or self.today
        if case.year_end and (day - case.year_end).days > s.get("stale_days"):
            case.weak.append(f"the latest accounts are of {case.year_end}, more than {s.get('stale_days')} days ({s.get('stale_days') / 30.44:.0f} months) old")
        if case.blocked:
            return case

        years = s.get("projection_years")
        stage = s.get("high_growth_years") if s.is_given("high_growth_years") else min(s.get("high_growth_years"), years)
        inputs = DCFInputs(
            base_fcf=base, wacc=wacc, terminal_growth=tg, high_growth=rate, shares_cr=shares,
            high_growth_years=stage, projection_years=years, growth_mode=s.get("fade"), growth_path=path,
            total_debt=debt, cash=cash, investments=investments, minority=minority, minority_share=minority_share,
            market_price=s.get("price"), timing=s.get("timing"), exit_multiple=exit_multiple,
            base_ebitda=None if ebitda is None else float(ebitda), roll_factor=roll, dividends_since=since,
            allow_negative_base=True)               # judged above, with a reason
        try:
            result = run_dcf(inputs)
        except DCFError as exc:
            case.blocked.append(str(exc))
            return case
        case.inputs = inputs
        if result.tv_pct_of_ev > s.get("tv_limit"):
            case.weak.append(f"{result.tv_pct_of_ev:.0%} of the enterprise value lies after the projected years")
        if result.equity_value > 0 and investments > s.get("investments_limit") * result.equity_value:
            case.weak.append(f"non-current investments at book value are {investments / result.equity_value:.0%} of the equity value")
        if result.value_per_share <= 0:
            case.unreliable.append("debt and other claims are larger than the value of the business")
        return case


@register
class DCF(ValuationMethod):
    """The default valuation: a discounted cash flow, with the range, the sensitivity and the Monte Carlo run."""

    key = "dcf"
    label = "Discounted cash flow"
    company_types = None                    # any; for a bank, NBFC or insurer it is not meaningful yet (a warning says so)
    needs_cash_flows = True

    @staticmethod
    def build_case(series: CompanySeries, settings: Settings | None = None, actions: Iterable[tuple[date, float]] = (),
                   face_value: float | None = None, today: date | None = None, compare: bool = True,
                   market_shares: float | None = None, memo: dict | None = None, dividends: Dividends | None = None) -> Case:
        """The DCF inputs of one company, with sources and how far the result can be trusted.

        ``compare``: also what every other method gives. Without it only the methods in use are calculated.
        ``market_shares``: the market's share count (crore), to choose between the filings' counts when they disagree.
        ``dividends``: the exchanges' dividends, used for those paid since the balance sheet unless dividends_since is entered."""
        if series.is_empty:
            raise DCFError(f"{series.company}: no data")
        return DCFBuilder(series, settings or Settings(), actions, face_value, today or date.today(), compare, market_shares, memo,
                          dividends).run()

    @staticmethod
    def alternatives(series: CompanySeries, settings: Settings, setting: str, methods: Iterable[str],
                     inputs: dict[str, float | str], show: bool, **kw: Any) -> list[Alternative]:
        """The value with each method of one setting, everything else the same."""
        numbers = NUMBERS[setting]
        plain = Settings({k: v for k, v in settings.given.items() if k not in numbers})
        out = []
        for method in methods:
            amount = inputs.get(method)
            if amount is None or isinstance(amount, str):
                out.append(Alternative(method, None, None, amount or "not calculated"))
                continue
            case = DCF.build_case(series, plain.with_values(**{setting: method}), compare=False, **kw)
            if case.inputs is None:
                out.append(Alternative(method, amount, None, "; ".join(case.blocked)))
            elif case.unreliable and not show:
                out.append(Alternative(method, amount, None, "not meaningful"))
            else:
                out.append(Alternative(method, amount, run_dcf(case.inputs).value_per_share))
        return out

    @staticmethod
    def at_wacc(result: DCFResult, change: float) -> float | None:
        try:
            return run_dcf(replace(result.inputs, wacc=result.inputs.wacc + change)).value_per_share
        except DCFError:                        # terminal growth at or above this WACC
            return None

    def report(self, series: CompanySeries, settings: Settings | None = None, actions: Iterable[tuple[date, float]] = (),
               face_value: float | None = None, today: date | None = None, snapshot: MarketSnapshot | None = None,
               compare: bool = True, reverse: bool = True, memo: dict | None = None, dividends: Dividends | None = None,
               failed_checks: int = 0) -> Report:
        """``compare``: also the other methods, the defaults, sensitivity and Monte Carlo, which cost several times the value
        itself. ``reverse``: also the growth that the price implies. ``failed_checks``: accounting checks failed in the filings
        used, which make the value weak at best (D1)."""
        settings, today, actions = settings or Settings(), today or date.today(), list(actions)
        shares = (snapshot.shares_cr or (snapshot.market_cap_cr / snapshot.price if snapshot.market_cap_cr and snapshot.price else None)) if snapshot else None
        kw: dict[str, Any] = {"actions": actions, "face_value": face_value, "today": today, "market_shares": shares,
                              "memo": {} if memo is None else memo, "dividends": dividends}
        case = self.build_case(series, settings, compare=compare, **kw)
        if failed_checks:
            case.weak.append(f"{failed_checks} accounting checks failed in the filings used; look at them on the filing pages")
        out = Report(case, settings, today, series.basis.value, snapshot, series.files, actions, face_value, method=self.key)

        price = settings.get("price")
        if price is None:
            out.notes.append("no price: nothing is compared with the market")
        elif case.shares_basic:
            cap = price * case.shares_basic
            out.multiples = valuation_multiples(series.fin, cap, case.enterprise_value_at(cap), settings.get("cost_of_debt"))
            # Shares, because the price may have been entered for a what-if.
            fetched = snapshot.market_cap_cr / snapshot.price if snapshot and snapshot.market_cap_cr else None
            if snapshot and fetched and abs(fetched / case.shares_basic - 1) > settings.get("cap_tolerance"):
                out.notes.append(f"{snapshot.source} counts {fetched:,.2f} crore shares, but the filings give {case.shares_basic:,.2f}: "
                                 "look for a split, bonus issue, buyback or share issue since the filing")
        if case.inputs is not None:
            out.result = run_dcf(case.inputs)
        if compare:
            show = settings.get("unreliable") == "show"
            out.base_methods = self.alternatives(series, settings, "base_method", BASE_METHODS, case.bases, show, **kw)
            out.growth_methods = self.alternatives(series, settings, "growth_method", GROWTH_METHODS, case.growths, show, **kw)
            if settings.changed():
                out.defaults = self.report(series, settings.only_market(), actions, face_value, today, snapshot, compare=False, reverse=False,
                                           memo=kw["memo"], dividends=dividends, failed_checks=failed_checks)
        if out.result is None or not out.shown:
            return out

        inp = out.result.inputs
        step = settings.get("sensitivity_step")
        out.low, out.high = self.at_wacc(out.result, step), self.at_wacc(out.result, -step)
        if reverse:
            out.implied = implied_growth(inp)
        if not compare:
            return out
        if inp.exit_multiple is None:
            out.sensitivity = sensitivity_table(inp, [inp.wacc + k * step for k in (-2, -1, 0, 1, 2)],
                                                [round(inp.terminal_growth + k * 0.01, 10) for k in (-2, -1, 0, 1)])
        try:
            out.monte_carlo = run_monte_carlo(MonteCarloInputs(
                base=inp, high_growth_sd=settings.get("mc_growth_sd"), wacc_sd=settings.get("mc_wacc_sd"),
                terminal_growth_sd=settings.get("mc_terminal_sd"), annual_noise_sd=settings.get("mc_yearly_sd"),
                base_sd=case.base_sd, n_scenarios=settings.get("mc_runs"), seed=SEED))
        except DCFError as exc:
            out.notes.append(f"no Monte Carlo: {exc}")
        return out
