"""Methods and numbers of a valuation, and where each comes from (docs/valuation_design.md §4).

Every rule of the valuation is a default. A setting can be given for all companies (``*``), for one
company, or for one run; the closer one wins. Where a number and a method answer the same question
(``base_fcf`` and ``base_method``), the closer one wins too, and at the same distance the number.
Nothing is corrected silently: an unknown setting or a value that makes no sense is an error.
"""

from __future__ import annotations

import csv
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from enum import IntEnum
from pathlib import Path
from typing import Any

from finlib.valuation.dcf import DCFError


class SettingError(DCFError):
    """A setting that does not exist or whose value makes no sense."""


class Level(IntEnum):
    DEFAULT = 0
    ALL = 1             # row "*" of the file
    COMPANY = 2         # row of the company
    FETCHED = 3         # market data
    RUN = 4             # given for this run


ORIGIN = {Level.DEFAULT: "default", Level.ALL: "entered for all companies", Level.COMPANY: "entered for this company",
          Level.FETCHED: "market data", Level.RUN: "entered for this run"}


@dataclass(frozen=True)
class Spec:
    kind: str                               # choice, rate, rates, number, int, years, date
    default: Any = None
    choices: tuple[str, ...] = ()
    low: float = -math.inf
    high: float = math.inf
    help: str = ""
    method: str = "dcf"                     # the valuation method the setting belongs to (finlib.valuation.methods)


def settings_of(method: str) -> list[str]:
    """The names of the settings that belong to a valuation method, in the order of ``SPECS``."""
    return [n for n, s in SPECS.items() if s.method == method]


def _m(default: str, *others: str, help: str = "") -> Spec:
    return Spec("choice", default, (default, *others), help=help)


def _n(kind: str, default: Any = None, low: float = -math.inf, high: float = math.inf, help: str = "") -> Spec:
    return Spec(kind, default, (), low, high, help)


BASE_METHODS = ("margin5", "latest", "avg3", "avg5", "normalised", "nopat")
GROWTH_METHODS = ("revenue", "profit", "eps", "fcf", "sustainable")

SPECS: dict[str, Spec] = {
    # Methods
    "base_method": _m(*BASE_METHODS, help="starting free cash flow"),
    "lease_method": _m("deduct", "ignore", help="lease costs in free cash flow; leases are never debt"),
    "growth_method": _m(*GROWTH_METHODS, help="growth in the first years"),
    "fade": _m("linear", "step", "none", help="growth after the first years"),
    "terminal_method": _m("gordon", "multiple", help="value after the last projected year"),
    "timing": _m("year_end", "mid_year", help="when cash arrives within a year"),
    "investments_method": _m("book", "exclude", help="non-current investments and associates"),
    "minority_method": _m("larger", "book", "profit_share", help="outside shareholders"),
    "shares_method": _m("diluted", "basic", "average", help="share count"),
    "value_date": _m("price_date", "balance_sheet", help="date of the value"),
    "unreliable": _m("hide", "show", help="value of a result that is not meaningful"),
    # Cash flow
    "base_fcf": _n("number", help="starting free cash flow, ₹ crore"),
    "base_margin": _n("rate", low=-1, high=1, help="starting free cash flow ÷ latest net revenue"),
    "base_years": _n("int", 5, 3, 15, help="years in the average of margin5"),
    "exclude_years": _n("years", (), help="fiscal years left out of the averages"),
    # Growth
    "growth": _n("rate", low=-0.5, high=1, help="growth in each of the first years"),
    "growth_path": _n("rates", low=-0.9, high=2, help="growth of every projected year, separated by ;"),
    "growth_min": _n("rate", 0.0, -0.5, 1, help="lower limit of calculated growth"),
    "growth_max": _n("rate", 0.12, -0.5, 1, help="upper limit of calculated growth"),
    "high_growth_years": _n("int", 5, 0, 50),
    "projection_years": _n("int", 10, 1, 50),
    "terminal_growth": _n("rate", 0.05, -0.1, 0.2),
    "terminal_growth_shrinking": _n("rate", 0.0, -0.1, 0.2, help="terminal growth of a company whose measured growth is negative"),
    "exit_multiple": _n("number", low=0.1, high=200, help="EV/EBITDA in the last year, for terminal_method multiple"),
    # Discount rate
    "wacc": _n("rate", low=-1, high=1),
    "cost_of_equity": _n("rate", low=0, high=1),
    "risk_free": _n("rate", low=0, high=0.5, help="10-year government bond yield"),
    "equity_premium": _n("rate", low=0, high=0.5, help="return of shares above the risk-free rate"),
    "beta": _n("number", 1.0, 0, 5),
    "cost_of_debt": _n("rate", 0.08, 0, 0.5, help="before tax"),
    "tax_rate": _n("rate", low=0, high=0.6, help="default: average of the last 3 years, within tax_min and tax_max"),
    "debt_weight": _n("rate", low=0, high=1, help="borrowings ÷ (borrowings + equity)"),
    # Balance sheet
    "debt": _n("number", low=0, help="₹ crore, without leases"),
    "cash": _n("number", low=0, help="₹ crore, with bank balances and current investments"),
    "investments": _n("number", low=0, help="value of non-current investments, ₹ crore"),
    "minority": _n("number", low=0, help="value of outside shareholders, ₹ crore"),
    "shares": _n("number", low=1e-6, help="crore"),
    # Market
    "price": _n("number", low=0.01, help="₹ per share"),
    "price_date": _n("date"),
    "dividends_since": _n("number", 0.0, 0, help="₹ per share paid between the balance sheet and the price"),
    # Monte Carlo
    "mc_growth_sd": _n("rate", 0.03, 0, 0.5),
    "mc_wacc_sd": _n("rate", 0.01, 0, 0.2),
    "mc_terminal_sd": _n("rate", 0.005, 0, 0.1),
    "mc_base_sd": _n("rate", low=0, high=5, help="relative to the base; default: standard error of past margins"),
    "mc_yearly_sd": _n("rate", 0.0, 0, 1, help="extra growth noise in every year"),
    "mc_runs": _n("int", 100_000, 100, 2_000_000),
    # Limits: where the valuation stops, warns or looks further (docs/valuation_design.md §4)
    "min_years": _n("int", 3, 2, 15, help="years of cash flow an average should have; with fewer (at least 2) the value is weak"),
    "min_wacc_gap": _n("rate", 0.03, 0, 0.2, help="WACC less terminal growth below this: the value is not meaningful"),
    "price_stale_days": _n("int", 30, 1, 3650, help="a price older than this many days gives no upside, multiples or implied growth"),
    "base_spread": _n("number", 1.3, 1, 10, help="largest ÷ smallest of the bases margin5, avg3 and latest that still agree"),
    "tax_min": _n("rate", 0.15, 0, 0.6, help="lower limit of the calculated tax rate"),
    "tax_max": _n("rate", 0.35, 0, 0.6, help="upper limit of the calculated tax rate"),
    "stale_days": _n("int", 456, 30, 3650, help="days after the balance sheet when the accounts count as old (456: 15 months)"),
    "tv_limit": _n("rate", 0.75, 0, 1, help="warn when more than this share of the enterprise value lies after the projected years"),
    "investments_limit": _n("rate", 0.30, 0, 10, help="warn when non-current investments are more than this share of the equity value"),
    "shares_differ": _n("rate", 0.10, 0, 1, help="paid-up capital ÷ face value this far from the market's count: look for another count"),
    "shares_agree": _n("rate", 0.05, 0, 1, help="another count of the filings this close to the market's is taken"),
    "cap_tolerance": _n("rate", 0.05, 0, 1, help="note when the market's share count differs more than this from the filings'"),
    "sensitivity_step": _n("rate", 0.01, 0.001, 0.05, help="step of WACC in the sensitivity table and the low/high values"),
    "growth_warning": _n("rate", 0.12, 0, 1, help="warn when the price implies more growth a year than this"),
}

# Calculation rules (finlib/rules.py): one value for all companies, used by the import and the calculation, not the valuation.
RULE_SPECS: dict[str, Spec] = {
    # Ratios (finlib/ratios.py)
    "ratio_cost_of_debt": _n("rate", 0.08, 0, 0.5, help="rate of borrowings; interest paid beyond it is taken as interest on leases (V1)"),
    "lease_rate": _n("rate", 0.10, 0, 0.5, help="upper limit of lease interest ÷ lease liabilities when the filing does not tag it"),
    "min_cogs_share": _n("rate", 0.05, 0, 1, help="cost of goods sold below this share of revenue: gross margin and inventory days missing"),
    # Share counts (finlib/shares.py)
    "shares_count_tol": _n("rate", 0.05, 0, 0.5, help="average share count against the year-end count, and filed figures against each other"),
    "shares_ratio_tol": _n("rate", 0.01, 0, 0.2, help="how close a change of capital must be to a bonus or split ratio"),
    "shares_buyback_tol": _n("rate", 0.03, 0, 0.5, help="capital cancelled by a buyback in the year of a bonus"),
    "shares_notable": _n("rate", 0.05, 0, 1, help="change of share capital worth a note"),
    "shares_equity_tol": _n("rate", 0.05, 0, 1, help="unexplained change of equity, as a share of equity, that means shares were issued"),
    # Series (finlib/timeseries.py)
    "reclassified": _n("rate", 0.01, 0, 1, help="share of total expenses that a moved line must exceed to count as a changed split"),
    "unit_jump": _n("number", 50, 2, 1e6, help="total assets and share capital both changing more than this many times: a unit error"),
    # Import (finlib/validate.py)
    "check_tolerance": _n("rate", 0.001, 0, 0.1, help="relative difference an accounting check allows (besides rounding)"),
    # Corporate actions (finlib/sources/actions.py)
    "same_event_days": _n("int", 45, 0, 365, help="days within which the same ratio twice is taken as one action with two dates"),
    # More of the ratios (finlib/ratios.py, finlib/type_ratios.py)
    "days_in_year": _n("int", 365, 360, 366, help="days a year has in receivable, inventory and payable days (360 for the banker's year)"),
    "average_balances": _m("average", "year_end", help="returns and margins over the average of the opening and closing balance, or the closing one"),
    "solvency_scale_limit": _n("number", 0.2, 0.01, 1, help="an insurer's filed solvency ratio below this is a hundredth of its value (0.019 for 1.9 times) and is multiplied by 100"),
    # More of the import (finlib/validate.py, finlib/sources/xbrl.py)
    "solvency_minimum": _n("number", 1.0, 0, 10, help="an insurer's solvency ratio below this times is a warning of the checks (the regulator asks 1.5)"),
    "year_end_window_days": _n("int", 31, 0, 366, help="days a results file's figures may end from its stated year end and still be read, with a warning (#61)"),
    # What the pages work out when they are opened (nothing stored: applies at once)
    "peers_shown": _n("int", 10, 1, 30, help="peers on a company's overview: the largest by market value"),
    "peers_least": _n("int", 4, 0, 30, help="fewer peers than this in the industry: the group above it is used"),
    "dividend_yield_days": _n("int", 365, 30, 1100, help="days of dividends counted in the dividend yield"),
    "negative_fcf_years": _n("int", 3, 1, 5, help="years of negative free cash flow, of the last 5, that bring a warning on the overview"),
}

# Facts of the market: nothing can stand in for them, so they are not a departure from the defaults.
MARKET_INPUTS = frozenset({"risk_free", "equity_premium", "price", "price_date", "dividends_since"})


@dataclass(frozen=True)
class Given:
    value: Any
    level: Level
    as_of: date | None = None
    source: str = ""
    note: str = ""

    @property
    def origin(self) -> str:
        extra = ", ".join(filter(None, (self.source, f"as of {self.as_of}" if self.as_of and self.level is not Level.RUN else "", self.note)))
        return ORIGIN[self.level] + (f" ({extra})" if extra else "")


def _rate(text: str) -> float:
    text = text.strip()
    if text.endswith("%"):
        return float(text[:-1]) / 100
    value = float(text)
    if abs(value) >= 1:
        raise ValueError(f"write {text}% or {value / 100:g}")
    return value


def parse_value(name: str, raw: Any) -> Any:
    """Check one value. Text as in the file or on the command line; rates as ``12%`` or ``0.12``."""
    spec = SPECS.get(name) or RULE_SPECS.get(name)
    if spec is None:
        raise SettingError(f"unknown setting {name!r}; known: {', '.join(SPECS)}, and the calculation rules {', '.join(RULE_SPECS)}")
    text = raw.strip() if isinstance(raw, str) else raw
    try:
        if spec.kind == "choice":
            if text not in spec.choices:
                raise ValueError(f"choose one of {', '.join(spec.choices)}")
            return text
        if spec.kind == "date":
            return text if isinstance(text, date) else date.fromisoformat(text)
        if spec.kind == "years":
            parts = text.split(";") if isinstance(text, str) else text
            return tuple(sorted({int(str(p).strip().upper().removeprefix("FY")) for p in parts if str(p).strip()}))
        if spec.kind == "rates":
            values = tuple(_rate(str(p)) for p in (text.split(";") if isinstance(text, str) else text))
            if not 1 <= len(values) <= 50:
                raise ValueError("give 1 to 50 rates")
        elif spec.kind == "rate":
            values = (_rate(str(text)),)
        else:
            number = float(str(text).replace(",", ""))
            if spec.kind == "int" and number != int(number):
                raise ValueError("must be a whole number")
            values = (int(number) if spec.kind == "int" else number,)
        for v in values:
            if not math.isfinite(v) or not spec.low <= v <= spec.high:
                raise ValueError(f"must be between {spec.low:g} and {spec.high:g}")
        return values if spec.kind == "rates" else values[0]
    except (ValueError, TypeError, AttributeError) as exc:
        raise SettingError(f"{name} = {raw!r}: {exc}") from exc


@dataclass
class Settings:
    given: dict[str, Given] = field(default_factory=dict)

    def get(self, name: str) -> Any:
        return self.given[name].value if name in self.given else SPECS[name].default

    def level(self, name: str) -> Level:
        return self.given[name].level if name in self.given else Level.DEFAULT

    def is_given(self, name: str) -> bool:
        return self.level(name) > Level.DEFAULT

    def origin(self, name: str) -> str:
        return self.given[name].origin if name in self.given else ORIGIN[Level.DEFAULT]

    def closest(self, *names: str) -> str:
        """Of settings that answer the same question, the one given closest to this run.

        At the same distance the first one named wins, so numbers are named before their method.
        """
        return max(names, key=lambda n: (self.level(n), -names.index(n)) if self.get(n) is not None else (-1, 0))

    def with_values(self, level: Level = Level.RUN, as_of: date | None = None, source: str = "", **values: Any) -> Settings:
        """A copy with more settings. A value that is already given closer is kept."""
        given = dict(self.given)
        for name, raw in values.items():
            new = Given(parse_value(name, raw), level, as_of, source)
            if name not in given or given[name].level <= level:
                given[name] = new
        return Settings(given)

    def to_dict(self) -> dict[str, dict[str, Any]]:
        """Every setting with its origin, the defaults included: a default may change later."""
        out = {}
        for name in SPECS:
            g = self.given.get(name) or Given(SPECS[name].default, Level.DEFAULT)
            out[name] = {"value": g.value, "level": g.level.name.lower(), "as_of": g.as_of, "source": g.source, "note": g.note}
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Mapping[str, Any]]) -> Settings:
        """The settings of a saved run, with the defaults of that time."""
        given = {}
        for name, d in data.items():
            if d["value"] is None:
                continue
            given[name] = Given(parse_value(name, d["value"]), Level[d["level"].upper()], date.fromisoformat(d["as_of"]) if d["as_of"] else None, d["source"], d["note"])
        return cls(given)

    def price_day(self, today: date) -> date | None:
        """Day of the price. A ``price_date`` belongs to a price from the same place or further away."""
        if self.get("price") is None:
            return self.get("price_date")
        if self.is_given("price_date") and self.level("price_date") >= self.level("price"):
            return self.get("price_date")
        return self.given["price"].as_of or today

    def only_market(self) -> Settings:
        """The defaults with the same market figures. Without a risk-free rate the entered WACC stays, too."""
        keep = set(MARKET_INPUTS)
        if not (self.is_given("risk_free") and self.is_given("equity_premium")):
            keep |= {"wacc", "cost_of_equity"}
        return Settings({k: v for k, v in self.given.items() if k in keep})

    def changed(self) -> list[str]:
        """Settings that differ from the defaults, market figures aside."""
        base = self.only_market().given
        return [n for n in SPECS if n in self.given and n not in base and self.get(n) != SPECS[n].default]


COLUMNS = ("symbol", "setting", "value", "as_of", "source", "note")


@dataclass(frozen=True)
class Row:
    """One line of the file. ``symbol`` is ``*`` for all companies, ``text`` the value as entered."""
    symbol: str
    setting: str
    text: str
    given: Given


def read_rows(path: str | Path) -> list[Row]:
    """All lines of a CSV file with the columns symbol, setting, value, as_of, source, note. Every line is checked."""
    out: dict[tuple[str, str], Row] = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = {"symbol", "setting", "value"} - {(h or "").strip() for h in reader.fieldnames or ()}
        if missing:
            raise SettingError(f"{path}: column missing: {', '.join(sorted(missing))}; need {', '.join(COLUMNS)}")
        for n, raw in enumerate(reader, start=2):
            row = {(k or "").strip(): (v or "").strip() for k, v in raw.items() if not isinstance(v, list)}
            if not any(row.values()):
                continue
            try:
                value = parse_value(row["setting"], row["value"])
                as_of = date.fromisoformat(row["as_of"]) if row.get("as_of") else None
                if not row["symbol"]:
                    raise SettingError("symbol is missing; * stands for all companies")
            except (SettingError, ValueError) as exc:
                raise SettingError(f"{path}, line {n}: {exc}") from exc
            who = row["symbol"].upper()
            if (who, row["setting"]) in out:
                raise SettingError(f"{path}, line {n}: {row['setting']} is given twice for {who}")
            if row["setting"] in RULE_SPECS and who != "*":
                raise SettingError(f"{path}, line {n}: {row['setting']} is a calculation rule, the same for all companies: give it for *")
            level = Level.ALL if who == "*" else Level.COMPANY
            out[who, row["setting"]] = Row(who, row["setting"], row["value"], Given(value, level, as_of, row.get("source", ""), row.get("note", "")))
    return list(out.values())


def read_settings(path: str | Path, symbol: str) -> Settings:
    """Settings for one company: its own lines win over those for all."""
    rows = read_rows(path)
    return Settings({r.setting: r.given for who in ("*", symbol.upper()) for r in rows if r.symbol == who and r.setting in SPECS})


def placeholders(settings: Settings) -> list[str]:
    """Rates of the market that were entered without saying where they are from."""
    return [n for n in ("risk_free", "equity_premium") if settings.is_given(n) and settings.level(n) < Level.RUN
            and (not (source := settings.given[n].source) or source.startswith("<"))]


def parse_pairs(pairs: Iterable[str]) -> Mapping[str, str]:
    """``name=value`` pairs of the command line."""
    out: dict[str, str] = {}
    for pair in pairs:
        name, eq, value = pair.partition("=")
        if not eq or not value.strip():
            raise SettingError(f"{pair!r}: write name=value")
        out[name.strip()] = value
    return out


def describe_settings() -> str:
    """Every setting and rule with its kind, default and help: ``--settings`` of both command lines."""
    out = ["Settings, for --set name=value, the Settings page or the assumptions file. Rates as 12% or 0.12.", ""]
    for name, spec in (SPECS | RULE_SPECS).items():
        if name == next(iter(RULE_SPECS)):
            out += ["", "Calculation rules (for all companies, or --set for one run): shares and ratios are derived with them.", ""]
        if spec.kind == "choice":
            what = " | ".join(f"[{c}]" if c == spec.default else c for c in spec.choices)
        else:
            default = "" if spec.default in (None, ()) else f", default {spec.default:g}" if spec.kind != "rate" else f", default {spec.default:.4g}"
            what = f"{spec.kind}{default}"
        out.append(f"  {name:<20}{what}" + (f"\n  {'':<20}  {spec.help}" if spec.help else ""))
    return "\n".join(out)
