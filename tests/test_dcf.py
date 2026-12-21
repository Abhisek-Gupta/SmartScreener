import numpy as np
import pytest

from finlib.valuation.dcf import (
    DCFError, DCFInputs, base_fcf, free_cash_flow, growth_path, implied_growth, run_dcf,
    safe_cagr, sensitivity_table, wacc_capm,
)


def hand_inputs(**kw):
    base = dict(base_fcf=100.0, wacc=0.10, terminal_growth=0.02, high_growth=0.10,
                shares_cr=10.0, high_growth_years=2, projection_years=2,
                total_debt=200.0, cash=75.0)
    base.update(kw)
    return DCFInputs(**base)


def test_hand_calculated_case():
    # FCF 110, 121 → PV 100, 100; TV = 121*1.02/0.08 = 1542.75 → PV 1275
    r = run_dcf(hand_inputs())
    np.testing.assert_allclose(r.fcf, [110, 121])
    np.testing.assert_allclose(r.pv_fcf, [100, 100])
    assert r.terminal_value == pytest.approx(1542.75)
    assert r.pv_terminal == pytest.approx(1275.0)
    assert r.enterprise_value == pytest.approx(1475.0)
    assert r.equity_value == pytest.approx(1350.0)       # net debt 125
    assert r.value_per_share == pytest.approx(135.0)
    assert r.tv_pct_of_ev == pytest.approx(1275 / 1475)


def test_matches_old_notebook_formula_on_itc_inputs():
    # Inputs from Watchlist/ITC/dcf_ITC.ipynb; reimplements the notebook loop verbatim.
    cfo = np.array([17178.66, 17627.04, 18464.31])
    capex = np.array([3562.53, 2278.70, 2182.89])
    shares, cash, debt = 1252.95, 618.83, 10648.02
    disc_pct, term_pct, years, target = 9, 3, 10, 0.1

    p, dcf = (cfo - capex).mean(), []
    for i in range(years):
        g = target if i < years / 2 else target / 2
        p = p * (1 + g) / (1 + disc_pct / 100)
        dcf.append(p)
    tv = dcf[-1] * (100 + term_pct) / (disc_pct - term_pct)
    notebook_price = (tv + sum(dcf) + cash - debt) / shares

    r = run_dcf(DCFInputs(
        base_fcf=base_fcf(cfo, capex, "avg_all"), wacc=0.09, terminal_growth=0.03,
        high_growth=0.10, shares_cr=shares, high_growth_years=5, projection_years=10,
        growth_mode="step", total_debt=debt, cash=cash,
    ))
    assert r.value_per_share == pytest.approx(notebook_price, rel=1e-12)


def test_negative_base_fcf_refused_unless_forced():
    with pytest.raises(DCFError, match="Base FCF"):
        run_dcf(hand_inputs(base_fcf=-50))
    r = run_dcf(hand_inputs(base_fcf=-50, allow_negative_base=True))
    assert r.value_per_share < 0


def test_terminal_growth_must_be_below_wacc():
    with pytest.raises(DCFError, match="Terminal growth"):
        run_dcf(hand_inputs(terminal_growth=0.10))


def test_margin_of_safety_and_upside():
    r = run_dcf(hand_inputs(market_price=108.0))
    assert r.upside == pytest.approx(135 / 108 - 1)
    assert r.margin_of_safety == pytest.approx((135 - 108) / 135)


def test_growth_path_modes():
    lin = growth_path(0.10, 0.03, 5, 10, "linear")
    assert lin[:5].tolist() == [0.10] * 5
    assert lin[5] == pytest.approx(0.086)
    assert lin[-1] == pytest.approx(0.03)
    step = growth_path(0.10, 0.03, 5, 10, "step")
    assert step[5:].tolist() == [0.05] * 5


def test_safe_cagr():
    assert safe_cagr([100, 121]) == pytest.approx(0.21)
    assert safe_cagr([100, 110, 121]) == pytest.approx(0.10)
    assert safe_cagr([-100, 121]) is None
    assert safe_cagr([100, -5]) is None
    assert safe_cagr([100]) is None


def test_base_fcf_methods():
    cfo = [100, 120, 140, 160]
    capex = [-40, -50, -60, -100]          # sign as reported
    np.testing.assert_allclose(free_cash_flow(cfo, capex), [60, 70, 80, 60])
    assert base_fcf(cfo, capex, "latest") == 60
    assert base_fcf(cfo, capex, "avg3") == pytest.approx(70)
    assert base_fcf(cfo, capex, "avg_all") == pytest.approx(67.5)
    rev = [1000, 1000, 1000, 1000]          # capex intensity mean = 6.25 %
    assert base_fcf(cfo, capex, "normalised", revenue=rev) == pytest.approx(160 - 62.5)
    with pytest.raises(DCFError):
        base_fcf(cfo, capex, "normalised")


def test_wacc_capm():
    # Ke = 7% + 1.0*6% = 13%; Kd after tax = 9%*(1-25%) = 6.75%; weights 80/20
    assert wacc_capm(0.07, 1.0, 0.06, 0.09, 0.25, 80, 20) == pytest.approx(0.1175)


def test_sensitivity_table_nan_where_invalid():
    t = sensitivity_table(hand_inputs(), [0.08, 0.10], [0.02, 0.08])
    assert t.loc[0.10, 0.02] == pytest.approx(135.0)
    assert np.isnan(t.loc[0.08, 0.08])
    assert t.loc[0.08, 0.02] > t.loc[0.10, 0.02]


def test_mid_year_timing():
    end, mid = run_dcf(hand_inputs(total_debt=0, cash=0)), run_dcf(hand_inputs(total_debt=0, cash=0, timing="mid_year"))
    assert mid.enterprise_value == pytest.approx(end.enterprise_value * 1.1 ** 0.5)


def test_exit_multiple():
    # EBITDA 200 → 242 in year 2; 10× = 2420 → PV 2000. The terminal value is at the year end with either timing.
    for timing in ("year_end", "mid_year"):
        r = run_dcf(hand_inputs(exit_multiple=10, base_ebitda=200, timing=timing))
        assert r.terminal_value == pytest.approx(2420) and r.pv_terminal == pytest.approx(2000)
    with pytest.raises(DCFError, match="EBITDA"):
        run_dcf(hand_inputs(exit_multiple=10, base_ebitda=-5))


def test_growth_for_every_year_and_no_fade():
    r = run_dcf(hand_inputs(growth_path=(0.2, 0.1, 0.0)))
    np.testing.assert_allclose(r.fcf, [120, 132, 132])
    assert growth_path(0.10, 0.03, 2, 4, "none").tolist() == [0.10] * 4


def test_bridge_to_the_owners():
    # EV 1475 − net debt 125 + investments 150 = 1500
    r = run_dcf(hand_inputs(investments=150, minority=30, minority_share=0.10))
    assert r.minority_value == pytest.approx(150) and r.value_per_share == pytest.approx(135)
    assert run_dcf(hand_inputs(investments=150, minority=300, minority_share=0.10)).equity_value == pytest.approx(1200)
    later = run_dcf(hand_inputs(roll_factor=1.1, dividends_since=8.5))
    assert later.value_per_share == pytest.approx(135 * 1.1 - 8.5) and later.equity_value == pytest.approx(1350)


def test_reverse_dcf_returns_the_growth_that_went_in():
    for kw in ({}, {"timing": "mid_year", "minority_share": 0.1, "roll_factor": 1.07}, {"exit_multiple": 12, "base_ebitda": 150}):
        inp = hand_inputs(high_growth=0.083, projection_years=10, high_growth_years=5, **kw)
        assert implied_growth(inp, run_dcf(inp).value_per_share) == pytest.approx(0.083, abs=1e-9)
    assert implied_growth(hand_inputs(), 1e9) is None and implied_growth(hand_inputs()) is None


def test_missing_numbers_are_refused():
    with pytest.raises(DCFError, match="total_debt"):
        run_dcf(hand_inputs(total_debt=float("nan")))
