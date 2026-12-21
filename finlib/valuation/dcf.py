"""Static two-stage FCFF discounted-cash-flow model.

Conventions
-----------
* Money values in ₹ crore; ``shares_cr`` in crore shares → per-share value in ₹.
* Rates are decimals (0.09 == 9 %).
* Free cash flow is discounted at WACC. Equity value = EV − debt + cash + investments − outside shareholders.
* Year 1 is the first projected year; the base FCF is "year 0".
* This module only calculates. Which cash flow, growth and rates go in is decided in
  :mod:`finlib.valuation.inputs`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal, Sequence

import numpy as np
import pandas as pd

GrowthMode = Literal["linear", "step", "none"]
Timing = Literal["year_end", "mid_year"]
BaseMethod = Literal["latest", "avg3", "avg_all", "normalised"]


class DCFError(ValueError):
    """Raised when inputs make a DCF meaningless (e.g. FCF ≤ 0, g ≥ WACC)."""


# --------------------------------------------------------------------------- helpers

def safe_cagr(values: Sequence[float]) -> float | None:
    """CAGR between first and last value; ``None`` unless both endpoints are positive."""
    arr = np.asarray(values, dtype=float)
    if arr.size < 2 or not np.isfinite(arr[[0, -1]]).all():
        return None
    first, last = arr[0], arr[-1]
    if first <= 0 or last <= 0:
        return None
    return float((last / first) ** (1 / (arr.size - 1)) - 1)


def free_cash_flow(cfo: Sequence[float], capex: Sequence[float]) -> np.ndarray:
    """FCFF = CFO − |capex| (capex may be given with either sign)."""
    return np.asarray(cfo, dtype=float) - np.abs(np.asarray(capex, dtype=float))


def base_fcf(
    cfo: Sequence[float],
    capex: Sequence[float],
    method: BaseMethod = "avg3",
    revenue: Sequence[float] | None = None,
) -> float:
    """Pick the starting (year-0) FCF from chronological history (oldest first).

    * ``latest``     – most recent year
    * ``avg3``       – mean of the last 3 years (default)
    * ``avg_all``    – mean of the full history (old notebook behaviour)
    * ``normalised`` – latest CFO − (mean capex/revenue × latest revenue); smooths lumpy capex
    """
    fcf = free_cash_flow(cfo, capex)
    if fcf.size == 0:
        raise DCFError("No cash-flow history supplied.")
    if method == "latest":
        return float(fcf[-1])
    if method == "avg3":
        return float(fcf[-3:].mean())
    if method == "avg_all":
        return float(fcf.mean())
    if method == "normalised":
        if revenue is None:
            raise DCFError("Normalised base FCF needs revenue history.")
        rev = np.asarray(revenue, dtype=float)
        capex_abs = np.abs(np.asarray(capex, dtype=float))
        if rev.shape != capex_abs.shape or (rev <= 0).any():
            raise DCFError("Revenue must be positive and aligned with capex.")
        capex_intensity = float((capex_abs / rev).mean())
        return float(np.asarray(cfo, dtype=float)[-1] - capex_intensity * rev[-1])
    raise DCFError(f"Unknown base FCF method: {method!r}")


def growth_path(
    high_growth: float,
    terminal_growth: float,
    high_years: int,
    total_years: int,
    mode: GrowthMode = "linear",
) -> np.ndarray:
    """Year-by-year growth rates for the explicit forecast.

    * ``linear`` – ``high_growth`` for ``high_years``, then a straight-line fade
      reaching ``terminal_growth`` in the final explicit year.
    * ``step``   – ``high_growth`` then ``high_growth / 2`` (old notebook behaviour).
    * ``none``   – ``high_growth`` in every year.
    """
    if not 0 <= high_years <= total_years or total_years < 1:
        raise DCFError(f"High-growth years ({high_years}) must be between 0 and the projection years ({total_years}).")
    g = np.full(total_years, float(high_growth))
    fade = total_years - high_years
    if fade:
        if mode == "linear":
            k = np.arange(1, fade + 1)
            g[high_years:] = high_growth + (terminal_growth - high_growth) * k / fade
        elif mode == "step":
            g[high_years:] = high_growth / 2
        elif mode != "none":
            raise DCFError(f"Unknown growth mode: {mode!r}")
    return g


def _need_finite(**values: float) -> None:
    bad = [k for k, v in values.items() if not np.isfinite(v)]
    if bad:
        raise DCFError(f"Missing or not a number: {', '.join(bad)}.")


def cost_of_equity_capm(risk_free: float, beta: float, equity_risk_premium: float) -> float:
    return risk_free + beta * equity_risk_premium


def wacc_capm(
    risk_free: float,
    beta: float,
    equity_risk_premium: float,
    cost_of_debt: float,
    tax_rate: float,
    equity_value: float,
    debt_value: float,
) -> float:
    """WACC with CAPM cost of equity; weights from (market) equity and debt values."""
    total = equity_value + debt_value
    if total <= 0 or equity_value < 0 or debt_value < 0:
        raise DCFError("Equity and debt values must be non-negative with a positive sum.")
    ke = cost_of_equity_capm(risk_free, beta, equity_risk_premium)
    kd = cost_of_debt * (1 - tax_rate)
    return (equity_value * ke + debt_value * kd) / total


# --------------------------------------------------------------------------- model

@dataclass
class DCFInputs:
    base_fcf: float
    wacc: float
    terminal_growth: float
    high_growth: float
    shares_cr: float
    high_growth_years: int = 5
    projection_years: int = 10
    growth_mode: GrowthMode = "linear"
    total_debt: float = 0.0          # borrowings (current + non-current); never leases (decision #3)
    cash: float = 0.0                # cash + bank balances + liquid current investments
    market_price: float | None = None
    allow_negative_base: bool = False
    growth_path: tuple[float, ...] | None = None    # growth of every year; replaces the stages above
    timing: Timing = "year_end"
    exit_multiple: float | None = None      # EV/EBITDA in the last year; replaces terminal growth
    base_ebitda: float | None = None        # year 0; grows like the cash flow
    investments: float = 0.0                # non-current, outside the free cash flow
    minority: float = 0.0                   # outside shareholders: at least this amount …
    minority_share: float = 0.0             # … or this share of the equity value, if larger
    roll_factor: float = 1.0                # from the balance sheet date to the date of the value
    dividends_since: float = 0.0            # ₹ per share paid in between

    @property
    def net_debt(self) -> float:
        return self.total_debt - self.cash

    def growth(self) -> np.ndarray:
        if self.growth_path is not None:
            return np.asarray(self.growth_path, dtype=float)
        return growth_path(self.high_growth, self.terminal_growth, self.high_growth_years,
                           self.projection_years, self.growth_mode)

    def validate(self) -> None:
        _need_finite(base_fcf=self.base_fcf, wacc=self.wacc, terminal_growth=self.terminal_growth,
                     high_growth=self.high_growth, shares_cr=self.shares_cr, total_debt=self.total_debt, cash=self.cash,
                     investments=self.investments, minority=self.minority, minority_share=self.minority_share)
        if self.exit_multiple is not None and not (self.base_ebitda is not None and self.base_ebitda > 0):
            raise DCFError("An exit multiple needs a positive EBITDA.")
        if self.timing not in ("year_end", "mid_year"):
            raise DCFError(f"Unknown timing: {self.timing!r}")
        if self.shares_cr <= 0:
            raise DCFError("Share count must be positive.")
        if self.wacc <= 0:
            raise DCFError("WACC must be positive.")
        if self.terminal_growth >= self.wacc:
            raise DCFError(
                f"Terminal growth ({self.terminal_growth:.2%}) must be below WACC ({self.wacc:.2%})."
            )
        if self.base_fcf <= 0 and not self.allow_negative_base:
            raise DCFError(
                f"Base FCF is {self.base_fcf:,.2f} Cr (≤ 0). A DCF on negative cash flow is not "
                "meaningful — try a 'normalised' base, a different period, or another method. "
                "Set allow_negative_base=True to force it."
            )


@dataclass
class DCFResult:
    inputs: DCFInputs
    growth: np.ndarray
    fcf: np.ndarray
    discount_factor: np.ndarray
    pv_fcf: np.ndarray
    terminal_value: float
    pv_terminal: float
    enterprise_value: float
    minority_value: float                   # at the balance sheet date, like the two below
    equity_value: float                     # of the owners
    value_per_share: float                  # at the date of the value

    @property
    def sum_pv_fcf(self) -> float:
        return float(self.pv_fcf.sum())

    @property
    def tv_pct_of_ev(self) -> float:
        return self.pv_terminal / self.enterprise_value if self.enterprise_value else float("nan")

    @property
    def upside(self) -> float | None:
        """Value / price − 1."""
        p = self.inputs.market_price
        return None if not p else self.value_per_share / p - 1

    @property
    def margin_of_safety(self) -> float | None:
        """(Value − price) / value."""
        p = self.inputs.market_price
        if not p or self.value_per_share <= 0:
            return None
        return (self.value_per_share - p) / self.value_per_share

    def projection(self) -> pd.DataFrame:
        years = np.arange(1, self.fcf.size + 1)
        return pd.DataFrame(
            {"growth": self.growth, "fcf": self.fcf,
             "discount_factor": self.discount_factor, "pv_fcf": self.pv_fcf},
            index=pd.Index(years, name="year"),
        )

    def summary(self) -> dict[str, float | None]:
        return {
            "sum_pv_fcf": self.sum_pv_fcf,
            "terminal_value": self.terminal_value,
            "pv_terminal": self.pv_terminal,
            "tv_pct_of_ev": self.tv_pct_of_ev,
            "enterprise_value": self.enterprise_value,
            "net_debt": self.inputs.net_debt,
            "investments": self.inputs.investments,
            "minority_value": self.minority_value,
            "equity_value": self.equity_value,
            "value_per_share": self.value_per_share,
            "market_price": self.inputs.market_price,
            "upside": self.upside,
            "margin_of_safety": self.margin_of_safety,
        }


def present_values(inp: DCFInputs, base: np.ndarray, growth: np.ndarray, wacc: np.ndarray,
                   terminal_growth: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Cash flows, discount factors, terminal values and their present values.

    One row per scenario: ``growth`` is scenarios × years, the others one value per scenario.
    """
    years = np.arange(1, growth.shape[1] + 1, dtype=float)
    index = np.cumprod(1 + growth, axis=1)
    fcf = base[:, None] * index
    early = 0.5 if inp.timing == "mid_year" else 0.0
    disc = (1 + wacc)[:, None] ** -(years - early)
    if inp.exit_multiple is not None:       # a sale at the end of the last year
        assert inp.base_ebitda is not None
        tv = inp.exit_multiple * inp.base_ebitda * index[:, -1]
        pv_tv = tv * (1 + wacc) ** -years[-1]
    else:                                   # the cash flows after it arrive when the others do
        tv = fcf[:, -1] * (1 + terminal_growth) / (wacc - terminal_growth)
        pv_tv = tv * disc[:, -1]
    return fcf, disc, tv, pv_tv


def per_share(inp: DCFInputs, enterprise_value: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Outside shareholders, owners' equity value, and value per share at the date of the value."""
    equity = enterprise_value - inp.net_debt + inp.investments
    outside = np.maximum(inp.minority, inp.minority_share * equity)
    owners = equity - outside
    return outside, owners, owners / inp.shares_cr * inp.roll_factor - inp.dividends_since


def run_dcf(inp: DCFInputs) -> DCFResult:
    inp.validate()
    g = inp.growth()
    one = lambda v: np.array([v], dtype=float)  # noqa: E731
    fcf, disc, tv, pv_tv = present_values(inp, one(inp.base_fcf), g[None, :], one(inp.wacc), one(inp.terminal_growth))
    pv = fcf * disc
    ev = pv.sum(axis=1) + pv_tv
    outside, owners, value = per_share(inp, ev)
    return DCFResult(
        inputs=inp, growth=g, fcf=fcf[0], discount_factor=disc[0], pv_fcf=pv[0],
        terminal_value=float(tv[0]), pv_terminal=float(pv_tv[0]),
        enterprise_value=float(ev[0]), minority_value=float(outside[0]), equity_value=float(owners[0]),
        value_per_share=float(value[0]),
    )


def implied_growth(inp: DCFInputs, price: float | None = None, low: float = -0.5, high: float = 1.0) -> float | None:
    """Reverse DCF: growth in the first years at which the value equals the price.

    ``None`` if no growth between ``low`` and ``high`` does. An entered growth for every year is
    replaced by the usual stages.
    """
    price = inp.market_price if price is None else price
    if price is None or inp.base_fcf <= 0:
        return None
    years = len(inp.growth_path) if inp.growth_path is not None else inp.projection_years
    staged = replace(inp, growth_path=None, projection_years=years, high_growth_years=min(inp.high_growth_years, years))
    gap = lambda g: run_dcf(replace(staged, high_growth=g)).value_per_share - price  # noqa: E731
    if gap(low) > 0 or gap(high) < 0:
        return None
    for _ in range(60):
        mid = (low + high) / 2
        low, high = (low, mid) if gap(mid) > 0 else (mid, high)
    return (low + high) / 2


def sensitivity_table(
    inp: DCFInputs,
    waccs: Sequence[float],
    terminal_growths: Sequence[float],
) -> pd.DataFrame:
    """Per-share value for each (WACC, terminal g) pair; NaN where g ≥ WACC."""
    out = pd.DataFrame(index=pd.Index(list(waccs), name="wacc"),
                       columns=pd.Index(list(terminal_growths), name="terminal_growth"),
                       dtype=float)
    for w in waccs:
        for tg in terminal_growths:
            try:
                out.loc[w, tg] = run_dcf(replace(inp, wacc=w, terminal_growth=tg)).value_per_share
            except DCFError:
                out.loc[w, tg] = np.nan
    return out
