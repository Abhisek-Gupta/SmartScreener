"""From the imported filings of a company and its settings to what every valuation method needs: the history, the shares, the bridge
from the value of the business to the value of the equity (debt, cash, investments, minorities).

The rules V5–V8 of docs/valuation_design.md. Every number gets a :class:`Line` that says where it is from. What cannot be
calculated blocks the valuation with a reason; nothing is replaced silently. A method builds on :class:`CaseBuilder` and adds its own
inputs (the DCF: :class:`finlib.valuation.methods.dcf.DCFBuilder`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from finlib.ratios import _col, derive
from finlib.shares import ShareBasis, share_basis
from finlib.timeseries import CompanySeries
from finlib.valuation.dcf import DCFError, DCFInputs
from finlib.valuation.settings import Settings

BASE_FLOOR = 2                              # fewer years of cash flow than this give no base at all (D4d)


@dataclass(frozen=True)
class Line:
    """One number of the valuation and where it is from."""
    name: str
    label: str
    value: float | None
    unit: str                               # "cr", "%", "₹", "x", "" …
    source: str


@dataclass(frozen=True)
class Dividends:
    """Dividends per share by ex-date, as the exchanges list them (D12), and the last day their files cover."""
    paid: tuple[tuple[date, float], ...] = ()
    known_until: date | None = None
    source: str = "the exchanges' corporate actions"


@dataclass
class Case:
    company: str
    year: int
    year_end: date | None
    inputs: DCFInputs | None = None
    lines: list[Line] = field(default_factory=list)
    history: pd.DataFrame = field(default_factory=pd.DataFrame)
    bases: dict[str, float | str] = field(default_factory=dict)         # method → ₹ crore, or why not
    growths: dict[str, float | str] = field(default_factory=dict)       # method → rate, or why not
    base_sd: float = 0.0
    shares_basic: float | None = None
    # Between enterprise value and equity value, ₹ crore; NaN if not known. Also kept if there is no valuation.
    debt: float = np.nan
    cash: float = np.nan
    other_bank_balances: float = 0.0        # the part of cash that may be earmarked; 0 if cash was entered
    investments: float = np.nan
    minority: float = 0.0                   # at least this much,
    minority_share: float = 0.0             # or this share of the equity value
    blocked: list[str] = field(default_factory=list)                    # no valuation possible
    unreliable: list[str] = field(default_factory=list)                 # not meaningful
    weak: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def enterprise_value_at(self, market_cap: float) -> float:
        """What the market pays for the operations: the DCF's bridge, read from the market cap upwards."""
        outside = max(self.minority, market_cap * self.minority_share / (1 - self.minority_share))
        return market_cap + outside + self.debt - self.cash - self.investments

    @property
    def status(self) -> str:
        return ("incomplete" if self.blocked else "not meaningful" if self.unreliable else "weak" if self.weak else "usable")

    @property
    def reasons(self) -> list[str]:
        return self.blocked or self.unreliable or self.weak


def _years(years: Iterable[int]) -> str:
    return ", ".join(f"FY{y}" for y in years)


class CaseBuilder:
    """What every method reads the same way: the filings' history, the share count, debt, cash, investments and minorities."""
    def __init__(self, series: CompanySeries, settings: Settings, actions: Iterable[tuple[date, float]],
                 face_value: float | None, today: date, compare: bool, market_shares: float | None = None, memo: dict | None = None,
                 dividends: Dividends | None = None):
        self.series, self.s, self.today, self.compare = series, settings, today, compare
        self.dividends = dividends
        self.memo = {} if memo is None else memo        # what no setting changes, shared by the cases of one report
        self.market_shares = market_shares if market_shares and market_shares > 0 else None
        self.actions = sorted(actions)
        self.by_year = series.actions_by_year(self.actions)
        self.face_value = face_value
        self.fin = series.fin.sort_index()
        self.d = derive(self.fin, cost_of_debt=settings.get("cost_of_debt"))
        self.shares: ShareBasis = share_basis(self.fin, self.by_year, face_value)
        self.year = int(self.fin.index[-1])
        self.case = Case(series.company, self.year, series.year_ends.get(self.year))
        self.fy = f"FY{self.year} filing"
        self.raw_growth: float | None = None    # measured growth of the method in use, before the limits
        self.no_growth = ""                     # why no growth could be measured (D2b)

    # ---- small helpers

    def once(self, key: str, make: Callable[[], Any]) -> Any:
        """A table that depends only on the filings, the corporate actions and the face value, made once for all the cases of a
        report. Read, never changed."""
        key = (key, id(self.series), tuple(self.actions), self.face_value)
        if key not in self.memo:
            self.memo[key] = make()
        return self.memo[key]

    def at(self, name: str, default: float = np.nan) -> float:
        v = _col(self.fin, name).get(self.year, np.nan)
        return float(default if np.isnan(v) else v)

    def line(self, name: str, label: str, value: float | None, unit: str, source: str) -> None:
        self.case.lines.append(Line(name, label, None if value is None else float(value), unit, source))

    def try_(self, part: Callable[[], float]) -> float:
        """The value of a part, or NaN with the reason noted, so that the report can show the other parts."""
        try:
            return part()
        except DCFError as exc:
            self.case.blocked.append(str(exc))
            return np.nan

    # ---- cash flow (V1–V4)

    def read_history(self) -> None:
        column = "fcf_after_leases" if self.s.get("lease_method") == "deduct" else "fcf_before_leases"
        d = self.d
        # V2: the WACC already counts the tax that interest saves, so the cash flow must not.
        saved = self.tax_rate() * d["borrowing_interest"].fillna(0)
        all_years = pd.DataFrame({
            "net_revenue": d["net_revenue"], "cfo": d["cfo_operating"], "capex": d["capex"], "lease_cost": d["lease_cost"],
            "interest_tax_saving": saved, "fcf": d[column] - saved, "discontinued": d["has_discontinued"]})
        all_years["margin"] = all_years["fcf"] / all_years["net_revenue"].where(lambda v: v > 0)
        self.case.history = all_years[d["cfo"].notna()]
        left_out = self.s.get("exclude_years")
        usable = all_years[all_years["margin"].notna() & ~all_years.index.isin(left_out)]
        self.flows = usable
        self.window = usable.iloc[-self.s.get("base_years"):]
        no_lease = [y for y in self.case.history.index if np.isnan(d.loc[y, column])]
        if no_lease:
            self.case.notes.append(f"{_years(no_lease)}: the company has leases, but its payments for them are not in the filing; "
                                   "left out of the averages (lease_method=ignore would include them)")
        if unknown := sorted(set(left_out) - set(all_years.index)):
            self.case.notes.append(f"exclude_years: no data for {_years(unknown)} anyway")

    def _last(self, n: int) -> pd.DataFrame:
        part = self.flows.iloc[-n:]
        if len(part) < min(BASE_FLOOR, self.s.get("min_years")):
            raise DCFError(f"only {len(part)} years of cash flow, at least {min(BASE_FLOOR, self.s.get('min_years'))} needed")
        return part

    def _latest(self) -> pd.Series:
        if self.year not in self.flows.index:
            raise DCFError(f"no free cash flow for FY{self.year}")
        return self.flows.loc[self.year]

    def amount(self, setting: str, label: str, calculated: float, source: str) -> float:
        """A balance-sheet amount, entered or from the filing."""
        if self.s.is_given(setting):
            value, source = self.s.get(setting), self.s.origin(setting)
        else:
            value = calculated
            if np.isnan(value):
                why = ("no balance sheet" if np.isnan(self.d["cash_like"][self.year]) else
                       "not tagged in the filing, and the balance sheet does not add up without it,")
                raise DCFError(f"{label.lower()}: {why} for FY{self.year}; enter {setting}")
        self.line(setting, label, value, "cr", source)
        return float(value)

    def investments(self) -> float:
        s = self.s
        if s.closest("investments", "investments_method") == "investments_method" and s.get("investments_method") == "exclude":
            self.line("investments", "Non-current investments", 0.0, "cr", s.origin("investments_method") + ": left out")
            return 0.0
        if s.closest("investments", "investments_method") == "investments":
            return self.amount("investments", "Non-current investments", np.nan, "")
        book = float(self.d["investments"][self.year])
        if np.isnan(book):
            raise DCFError(f"non-current investments: no balance sheet for FY{self.year}; enter investments")
        self.line("investments", "Non-current investments and associates", book, "cr", f"{self.fy}, book value")
        return book

    def minority(self) -> tuple[float, float]:
        """Value of outside shareholders: a least amount, and a share of the equity value."""
        s = self.s
        if s.closest("minority", "minority_method") == "minority":
            return self.amount("minority", "Outside shareholders", np.nan, ""), 0.0
        method = s.get("minority_method")
        book = max(self.at("non_controlling_interest", 0.0), 0.0)
        part = self.fin.iloc[-3:]
        own, total = _col(part, "pat_nci"), self.d["pat"].iloc[-3:]          # continuing, so a one-off gain does not count
        ok = own.notna() & (total > 0)
        share = float(np.clip(own[ok].sum() / total[ok].sum(), 0, 0.9)) if ok.any() else 0.0
        if book and not ok.any() and method != "book":
            self.case.notes.append("the profit of outside shareholders is not known; their book value is used")
        if method == "profit_share" and ok.any():
            book = 0.0
        if method == "book":
            share = 0.0
        if method != "profit_share" or not ok.any():
            self.line("minority_book", "Outside shareholders, book value", book, "cr", self.fy)
        if method != "book":
            self.line("minority_share", "Outside shareholders, share of profit", share, "%", "average of the last 3 years")
        return book, share

    def confirmed_count(self, year_end: float, since: float) -> tuple[float, str] | None:
        """Another count from the filings, when paid-up capital ÷ face value disagrees with the market's and that one agrees.

        Two sources agreeing beat a filed figure that seems wrong (a face value of ₹4,045, paid-up capital that contradicts the
        balance sheet, a unit off by 100,000). The market's count alone never sets the shares: a share issue since the filing
        must not be mixed with last year's profit. Candidates: paid-up capital ÷ the exchange's face value, the balance
        sheet's share capital ÷ face value, and the count behind the filed EPS.
        """
        market = self.market_shares
        if not market or np.isnan(year_end) or year_end <= 0 or abs(year_end * since / market - 1) <= self.s.get("shares_differ"):
            return None
        y, later = self.year, self.shares.later.get(self.year, 1.0)
        later = 1.0 if np.isnan(later) else later
        get = lambda name: float(self.fin[name].get(y, np.nan)) if name in self.fin.columns else np.nan  # noqa: E731
        paid, balance, face = get("paid_up_capital"), get("equity_share_capital"), get("face_value")
        face = face if face > 0 else self.face_value or np.nan
        eps, owners = get("eps_basic"), self.d["pat_owners"].get(y, np.nan) if "pat_owners" in self.d else np.nan
        candidates = [
            (paid / self.face_value if paid > 0 and self.face_value else np.nan,
             f"paid-up capital ÷ the exchange's face value of ₹{self.face_value:g}" if self.face_value else ""),
            (balance / face if balance > 0 else np.nan, "the balance sheet's share capital ÷ face value"),
            (owners / eps if eps and abs(eps) > 0.1 and owners / eps > 0 else np.nan, "the count behind the filed EPS"),
        ]
        hits = [(v * later, why) for v, why in candidates if v > 0 and abs(v * later * since / market - 1) <= self.s.get("shares_agree")]
        if not hits:
            return None
        value, why = min(hits, key=lambda h: abs(h[0] * since / market - 1))
        self.case.notes.append(
            f"FY{y}: shares from {why} ({value:,.2f} crore) instead of paid-up capital ÷ face value ({year_end:,.2f} crore), "
            f"because the market counts {market:,.2f} crore and agrees with it; correct the filed figure if that is wrong")
        return value, f"{why} at the year end (paid-up capital ÷ face value gives {year_end:,.2f}; the market's count agrees)"

    def share_count(self) -> float:
        s, case = self.s, self.case
        year_end = self.shares.adjusted_shares.get(self.year, np.nan)
        for doubts in (self.shares.doubts, self.shares.capital_doubts, self.shares.replaced):     # the share count rests on them
            if doubt := doubts.get(self.year):
                case.notes.append(doubt)
        # A split or bonus since the year end, unless the latest EPS already includes it.
        since = 1.0
        if case.year_end and self.shares.later.get(self.year, 1.0) == 1.0:
            until = s.price_day(self.today) or self.today
            since = float(np.prod([f for day, f in self.actions if case.year_end < day <= until]))
        counted = "paid-up capital ÷ face value at the year end"
        if s.closest("shares", "shares_method") != "shares" and (other := self.confirmed_count(year_end, since)) is not None:
            year_end, counted = other
        case.shares_basic = None if np.isnan(year_end) else float(year_end * since)
        after = f", × {since:g} for a split or bonus issue since" if since != 1 else ""
        if s.closest("shares", "shares_method") == "shares":
            value, source = s.get("shares"), s.origin("shares")
            case.shares_basic = value
        else:
            method = s.get("shares_method")
            if method == "average":
                value = self.d["pat_owners"][self.year] / self.d["eps"][self.year] if self.d["eps"][self.year] > 0 else np.nan
                source = "average count behind EPS"
            else:
                value, source = year_end, counted
                basic, diluted = self.at("eps_basic"), self.at("eps_diluted")
                if method == "diluted" and basic > 0 and diluted > 0:
                    value, source = value * max(basic / diluted, 1.0), source + ", diluted"
            value, source = value * since, f"{self.fy}, {source}{after}"
        if not value > 0:
            raise DCFError("the number of shares is not known; enter shares")
        self.line("shares", "Shares", value, "crore", source)
        return float(value)

    def listed_dividends(self, end: date, day: date) -> float:
        """D12: dividends with an ex-date after the balance sheet and up to the price date, per share of today (a split or bonus
        after the ex-date divides it). An entered dividends_since wins; this is used only without one."""
        assert self.dividends is not None
        paid = [(d, a / float(np.prod([f for x, f in self.actions if d < x <= day]))) for d, a in self.dividends.paid if end < d <= day]
        total = float(sum(a for _, a in paid))
        until = self.dividends.known_until
        what = (", ".join(f"₹{a:,.2f} ex {d}" for d, a in paid) if paid else "none") + f", from {self.dividends.source}"
        if until is not None and until < day:
            what += f" (known up to {until})"
            self.case.notes.append(f"dividends with an ex-date after {until}, the last day of the exchanges' corporate-action files, are not "
                                   "known; if any were paid, the value is too high by about their amount (load newer files, or enter "
                                   "dividends_since)")
        self.line("dividends_since", "Dividends paid since", total, "₹", what)
        return total

    # ---- all together

    # ---- tax

    def tax_rate(self) -> float:
        if self.s.is_given("tax_rate"):
            return self.s.get("tax_rate")
        part = self.fin.iloc[-3:]
        before, tax = _col(part, "profit_before_tax"), _col(part, "total_tax")
        ok = before.notna() & tax.notna()
        if not ok.any() or before[ok].sum() <= 0:
            return 0.25
        low, high = self.s.get("tax_min"), self.s.get("tax_max")
        if low > high:
            raise DCFError(f"tax_min ({low:.0%}) is above tax_max ({high:.0%})")
        return float(np.clip(tax[ok].sum() / before[ok].sum(), low, high))


def build_case(series: CompanySeries, settings: Settings | None = None, actions: Iterable[tuple[date, float]] = (),
               face_value: float | None = None, today: date | None = None, compare: bool = True,
               market_shares: float | None = None, memo: dict | None = None, dividends: Dividends | None = None) -> Case:
    """The DCF inputs of one company (the default method): see :meth:`finlib.valuation.methods.dcf.DCF.build_case`."""
    from finlib.valuation.methods.dcf import DCF
    return DCF.build_case(series, settings, actions, face_value, today, compare, market_shares, memo, dividends)
