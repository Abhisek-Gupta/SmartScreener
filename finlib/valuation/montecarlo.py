"""Vectorised Monte Carlo over the two-stage FCFF DCF.

Uncertain inputs sampled per scenario (normal distributions):
* the base cash flow, often the least certain input of all
* high-stage growth rate
* WACC
* terminal growth
plus optional independent year-to-year growth noise (the old notebook's only source).

Scenarios with WACC − terminal g below ``min_spread`` (or WACC ≤ 0) are re-drawn
(rejection sampling), so the Gordon terminal value never explodes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

import numpy as np
import pandas as pd

from finlib.valuation.dcf import DCFError, DCFInputs, growth_path, per_share, present_values


@dataclass
class MonteCarloInputs:
    base: DCFInputs
    high_growth_sd: float = 0.03
    wacc_sd: float = 0.01
    terminal_growth_sd: float = 0.005
    annual_noise_sd: float = 0.0
    base_sd: float = 0.0                    # ₹ crore
    n_scenarios: int = 100_000
    min_spread: float = 0.01
    seed: int | None = None


@dataclass
class MonteCarloResult:
    inputs: MonteCarloInputs
    value_per_share: np.ndarray
    wacc: np.ndarray
    terminal_growth: np.ndarray
    high_growth: np.ndarray
    base_fcf: np.ndarray
    percentile_levels: tuple[int, ...] = field(default=(5, 25, 50, 75, 95))

    def percentiles(self, levels: Sequence[float] | None = None) -> dict[float, float]:
        levels = tuple(levels or self.percentile_levels)
        vals = np.percentile(self.value_per_share, levels)
        return dict(zip(levels, map(float, vals)))

    @property
    def mean(self) -> float:
        return float(self.value_per_share.mean())

    def prob_above(self, price: float | None = None) -> float | None:
        """Share of scenarios where fair value exceeds ``price`` (default: market price)."""
        price = price if price is not None else self.inputs.base.market_price
        if price is None:
            return None
        return float((self.value_per_share > price).mean())

    def runs(self, first: int | None = None) -> pd.DataFrame:
        """The runs with what was drawn for them. They are independent, so the first ones are a fair sample."""
        n = slice(first)
        return pd.DataFrame({"value_per_share": self.value_per_share[n], "base_fcf": self.base_fcf[n],
                             "high_growth": self.high_growth[n], "wacc": self.wacc[n], "terminal_growth": self.terminal_growth[n]},
                            index=pd.RangeIndex(1, len(self.value_per_share[n]) + 1, name="run"))

    def histogram(self, bins: int = 100, tail: float = 0.5) -> tuple[pd.DataFrame, int, int]:
        """Number of runs per range of values, without ``tail`` % at each end, and the runs below and above that."""
        v = self.value_per_share
        low, high = np.percentile(v, [tail, 100 - tail])
        if high <= low:                     # nothing varies
            low, high = low - 0.5, high + 0.5
        counts, edges = np.histogram(v, bins=bins, range=(low, high))
        table = pd.DataFrame({"from": edges[:-1], "to": edges[1:], "runs": counts, "share": counts / len(v)})
        return table, int((v < low).sum()), int((v > high).sum())

    def summary(self) -> pd.Series:
        s = {"mean": self.mean, "std": float(self.value_per_share.std())}
        s.update({f"p{int(k)}": v for k, v in self.percentiles().items()})
        s["prob_above_price"] = self.prob_above()
        return pd.Series(s, name="value_per_share")


def _sample_rates(rng: np.random.Generator, mc: MonteCarloInputs) -> tuple[np.ndarray, np.ndarray]:
    n, b = mc.n_scenarios, mc.base
    wacc = rng.normal(b.wacc, mc.wacc_sd, n)
    tg = rng.normal(b.terminal_growth, mc.terminal_growth_sd, n)
    for _ in range(100):
        bad = (wacc <= 0) | (wacc - tg < mc.min_spread)
        k = int(bad.sum())
        if not k:
            return wacc, tg
        wacc[bad] = rng.normal(b.wacc, mc.wacc_sd, k)
        tg[bad] = rng.normal(b.terminal_growth, mc.terminal_growth_sd, k)
    raise DCFError("Could not sample valid WACC / terminal-growth pairs; widen the spread "
                   "between WACC and terminal growth or reduce their standard deviations.")


def run_monte_carlo(mc: MonteCarloInputs) -> MonteCarloResult:
    b = mc.base
    b.validate()
    if mc.n_scenarios < 1:
        raise DCFError("n_scenarios must be ≥ 1.")
    rng = np.random.default_rng(mc.seed)

    wacc, tg = _sample_rates(rng, mc)
    hg = rng.normal(b.high_growth, mc.high_growth_sd, mc.n_scenarios)

    if b.growth_path is not None:
        g = np.asarray(b.growth_path, dtype=float)[None, :] + (hg - b.high_growth)[:, None]
    else:
        # Every scenario's path is linear in its two rates, so the two unit paths are enough.
        unit = lambda h, t: growth_path(h, t, b.high_growth_years, b.projection_years, b.growth_mode)  # noqa: E731
        g = hg[:, None] * unit(1.0, 0.0) + tg[:, None] * unit(0.0, 1.0)
    if mc.annual_noise_sd:
        g = g + rng.normal(0.0, mc.annual_noise_sd, g.shape)
    g = np.maximum(g, -0.99)
    base = rng.normal(b.base_fcf, mc.base_sd, mc.n_scenarios) if mc.base_sd else np.full(mc.n_scenarios, b.base_fcf)

    fcf, disc, _, pv_tv = present_values(b, base, g, wacc, tg)
    value = per_share(b, (fcf * disc).sum(axis=1) + pv_tv)[2]

    return MonteCarloResult(inputs=mc, value_per_share=value,
                            wacc=wacc, terminal_growth=tg, high_growth=hg, base_fcf=base)
