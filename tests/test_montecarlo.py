import numpy as np
import pytest

from finlib.valuation.dcf import DCFError, DCFInputs, run_dcf
from finlib.valuation.montecarlo import MonteCarloInputs, run_monte_carlo


def base(**kw):
    d = dict(base_fcf=1000.0, wacc=0.10, terminal_growth=0.03, high_growth=0.10,
             shares_cr=100.0, total_debt=500.0, cash=200.0, market_price=120.0)
    d.update(kw)
    return DCFInputs(**d)


@pytest.mark.parametrize("mode", ["linear", "step"])
def test_zero_uncertainty_equals_static_dcf(mode):
    b = base(growth_mode=mode)
    mc = run_monte_carlo(MonteCarloInputs(b, 0, 0, 0, 0, n_scenarios=50, seed=1))
    np.testing.assert_allclose(mc.value_per_share, run_dcf(b).value_per_share)


def test_seed_reproducible_and_spread_enforced():
    kw = dict(wacc_sd=0.02, terminal_growth_sd=0.02, annual_noise_sd=0.05,
              n_scenarios=20_000, min_spread=0.01, seed=42)
    a = run_monte_carlo(MonteCarloInputs(base(), **kw))
    b = run_monte_carlo(MonteCarloInputs(base(), **kw))
    np.testing.assert_array_equal(a.value_per_share, b.value_per_share)
    assert (a.wacc - a.terminal_growth >= 0.01).all()
    assert (a.wacc > 0).all()


def test_summary_and_probability():
    mc = run_monte_carlo(MonteCarloInputs(base(), n_scenarios=20_000, seed=7))
    p = mc.percentiles()
    assert p[5] < p[50] < p[95]
    static = run_dcf(base()).value_per_share
    assert p[25] < static < p[75]
    assert mc.prob_above(0) == 1.0
    assert 0 <= mc.prob_above() <= 1
    s = mc.summary()
    assert {"mean", "p50", "prob_above_price"} <= set(s.index)


def test_negative_base_refused():
    with pytest.raises(DCFError):
        run_monte_carlo(MonteCarloInputs(base(base_fcf=-10), n_scenarios=10))


@pytest.mark.parametrize("kw", [
    {"growth_mode": "none"}, {"growth_path": (0.1, 0.05, 0.02)}, {"exit_multiple": 9.0, "base_ebitda": 1500.0},
    {"timing": "mid_year", "investments": 300.0, "minority": 50.0, "minority_share": 0.02, "roll_factor": 1.05, "dividends_since": 3.0}])
def test_zero_uncertainty_equals_static_dcf_with_every_method(kw):
    b = base(**kw)
    mc = run_monte_carlo(MonteCarloInputs(b, 0, 0, 0, 0, n_scenarios=20, seed=1))
    np.testing.assert_allclose(mc.value_per_share, run_dcf(b).value_per_share)


def test_uncertain_base_widens_the_spread():
    sure = run_monte_carlo(MonteCarloInputs(base(), n_scenarios=20_000, seed=1))
    unsure = run_monte_carlo(MonteCarloInputs(base(), base_sd=300.0, n_scenarios=20_000, seed=1))
    assert unsure.value_per_share.std() > 1.3 * sure.value_per_share.std()
