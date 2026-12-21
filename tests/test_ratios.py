import numpy as np
import pandas as pd
import pytest

from finlib.ratios import compute_ratios, derive, growth_summary, valuation_multiples


@pytest.fixture
def fin():
    data = {
        "revenue": [1000, 1100, 1210],
        "other_income": [50, 50, 50],
        "cost_of_materials": [400, 440, 484],
        "change_in_inventories": [0, 0, 0],
        "finance_costs": [20, 20, 20],
        "depreciation": [50, 55, 60],
        "profit_before_exceptional": [300, 330, 363],
        "profit_after_tax": [225, 247.5, 272.25],
        "profit_discontinued": [0, 0, 0],
        "total_equity": [1000, 1100, 1200],
        "equity_share_capital": [10, 10, 10],
        "borrowings_noncurrent": [200, 180, 160],
        "borrowings_current": [50, 50, 50],
        "lease_liabilities_noncurrent": [30, 30, 30],
        "lease_liabilities_current": [5, 5, 5],
        "cash_and_equivalents": [100, 120, 140],
        "total_assets": [1600, 1700, 1800],
        "total_current_assets": [600, 650, 700],
        "total_current_liabilities": [300, 320, 340],
        "inventories": [100, 110, 120],
        "trade_receivables": [100, 110, 121],
        "trade_payables": [80, 88, 96.8],
        "cfo": [280, 300, 330],
        "capex": [-100, -110, -120],
        "dividends_paid": [-90, -99, -108],
    }
    return pd.DataFrame(data, index=[2024, 2025, 2026])


def test_derived_metrics(fin):
    d = derive(fin).loc[2026]
    assert d["ebitda"] == pytest.approx(363 + 20 + 60 - 50)
    assert d["ebit"] == pytest.approx(333)
    assert d["total_debt"] == 210
    assert d["net_debt"] == 70
    assert d["fcf"] == 210
    assert d["lease_liabilities"] == 35                        # shown, never part of debt


def test_ratios(fin):
    r = compute_ratios(fin, face_value=1).loc[2026]
    assert r["revenue_growth"] == pytest.approx(0.10)
    assert r["ebitda_margin"] == pytest.approx(393 / 1210)
    assert r["gross_margin"] == pytest.approx(1 - 484 / 1210)
    assert r["roe"] == pytest.approx(272.25 / 1150)          # average equity
    assert r["debt_to_equity"] == pytest.approx(210 / 1200)
    assert r["interest_coverage"] == pytest.approx(333 / 20)
    assert r["current_ratio"] == pytest.approx(700 / 340)
    assert r["quick_ratio"] == pytest.approx(580 / 340)
    assert r["receivable_days"] == pytest.approx(36.5)
    assert r["inventory_days"] == pytest.approx(120 / 484 * 365)
    assert r["cfo_to_pat"] == pytest.approx(330 / 272.25)
    assert r["capex_to_sales"] == pytest.approx(120 / 1210)
    assert r["eps"] == pytest.approx(27.225)                   # 272.25 / 10 cr shares
    assert r["dps"] == pytest.approx(10.8)
    assert r["payout_ratio"] == pytest.approx(108 / 272.25)
    first = compute_ratios(fin).loc[2024]
    assert np.isnan(first["revenue_growth"])
    assert first["roe"] == pytest.approx(0.225)                # no prior year → closing


def test_roce_pairs_profit_with_the_capital_that_earned_it(fin):
    """A1: all income over all capital, and operating profit over the capital used in operations."""
    fin = fin.assign(other_bank_balances=10.0, investments_current=20.0, investments_noncurrent=[200.0, 220.0, 240.0])
    r = compute_ratios(fin)
    assert r.loc[2026, "roce"] == pytest.approx((333 + 50) / ((1410 + 1330) / 2))
    closing, opening = 1410 + 35 - 170 - 240, 1330 + 35 - 150 - 220
    assert r.loc[2026, "operating_roce"] == pytest.approx(333 / ((closing + opening) / 2))
    # Associates are inside non-current investments or on their own line: never counted twice.
    inside = compute_ratios(fin.assign(equity_accounted_investments=100.0))
    assert inside.loc[2026, "operating_roce"] == r.loc[2026, "operating_roce"]
    apart = compute_ratios(fin.assign(equity_accounted_investments=fin["investments_noncurrent"], investments_noncurrent=np.nan))
    assert apart.loc[2026, "operating_roce"] == r.loc[2026, "operating_roce"]


def test_operating_roce_is_missing_without_leases_or_capital(fin):
    for half in ("lease_liabilities_noncurrent", "lease_liabilities_current"):
        r = compute_ratios(fin.drop(columns=half))
        assert r["operating_roce"].isna().all() and r["roce"].notna().all()
    r = compute_ratios(fin.assign(investments_noncurrent=5000.0))       # more invested than employed
    assert r["operating_roce"].isna().all() and r["roce"].notna().all()


def test_missing_lines_give_nan(fin):
    services = fin.drop(columns=["cost_of_materials", "change_in_inventories"])
    r = compute_ratios(services).loc[2026]
    assert np.isnan(r["gross_margin"]) and np.isnan(r["inventory_days"])
    assert np.isnan(r["eps"])                                  # no share count given


def test_growth_summary(fin):
    g = growth_summary(fin, periods=(2, 3))
    assert g.loc["revenue", "2y_cagr"] == pytest.approx(0.10)
    assert np.isnan(g.loc["revenue", "3y_cagr"])               # only 3 data points


def test_valuation_multiples(fin):
    m = valuation_multiples(fin, market_cap_cr=5000, enterprise_value_cr=5070)
    assert m["enterprise_value"] == 5070
    assert m["pe"] == pytest.approx(5000 / 272.25)
    assert m["ev_ebitda"] == pytest.approx(5070 / 393)
    assert np.isnan(m["fcf_yield"])                             # leases, but their payments are not known
    m = valuation_multiples(fin.assign(lease_payments=-10.0), market_cap_cr=5000, enterprise_value_cr=5100)
    assert m["fcf_yield"] == pytest.approx(200 / 5100)          # A2: cash flow before interest belongs to lenders too
    assert m["ev_ebitda_after_leases"] == pytest.approx(5100 / 383)
    m = valuation_multiples(fin.assign(lease_payments=-10.0), market_cap_cr=5000, enterprise_value_cr=-100)
    assert np.isnan(m["ev_ebitda"]) and np.isnan(m["fcf_yield"]) and m["pe"] > 0


def test_debt_is_missing_if_either_half_is(fin):
    """A8: an untagged half is not a debt of 0."""
    for half in ("borrowings_noncurrent", "borrowings_current"):
        d = derive(fin.drop(columns=half)).loc[2026]
        assert d[["total_debt", "net_debt", "capital_employed"]].isna().all() and d["cash_like"] == 140
        assert compute_ratios(fin.drop(columns=half)).loc[2026, ["roce", "debt_to_equity", "net_debt_to_ebitda"]].isna().all()


def test_interest_on_borrowings_leaves_out_lease_interest(fin):
    interest = lambda **kw: derive(fin.assign(**kw)).loc[2026, "borrowing_interest"]  # noqa: E731
    assert interest(lease_interest=6.0, interest_paid=-5.0) == 14                # the tagged amount
    assert interest() == pytest.approx(20 - 0.10 * 35)                           # estimated from the liabilities
    assert interest(lease_interest=50.0) == 0
    unknown = fin.drop(columns=["lease_liabilities_noncurrent", "lease_liabilities_current"])
    assert derive(unknown.assign(interest_paid=-5.0)).loc[2026, "borrowing_interest"] == 5     # the rest may be leases
    assert derive(unknown.assign(interest_paid=-90.0)).loc[2026, "borrowing_interest"] == 20


def test_lease_cost_is_the_same_wherever_the_interest_is_filed(fin):
    """As Indus Towers FY2025: 3,547 + 276 in one filing, 2,151 + 1,672 in the next."""
    fin = fin.assign(lease_liabilities_noncurrent=300.0, lease_liabilities_current=50.0, lease_interest=30.0)
    debt_interest = 0.08 * (210 + 230) / 2
    inside = derive(fin.assign(lease_payments=-70.0, interest_paid=-(debt_interest + 30))).loc[2026]
    apart = derive(fin.assign(lease_payments=-100.0, interest_paid=-debt_interest)).loc[2026]
    assert inside["lease_cost"] == pytest.approx(100) and apart["lease_cost"] == pytest.approx(100)
    assert inside["fcf_after_leases"] == pytest.approx(330 - 120 - 100) and inside["fcf"] == 210
    untagged = derive(fin.assign(lease_payments=-70.0, interest_paid=-500.0).drop(columns="lease_interest")).loc[2026]
    assert untagged["lease_cost"] == pytest.approx(70 + 0.10 * 350)                  # limited


def test_interest_and_dividends_inside_operating_cash_flow_are_taken_out(fin):
    d = derive(fin.assign(lease_payments=-10.0, interest_paid_operating=-16.0, interest_received_operating=7.0,
                          dividends_received_operating=3.0)).loc[2026]
    assert d["cfo_operating"] == 330 + 16 - 7 - 3 and d["fcf"] == 210


@pytest.mark.parametrize("item,reversal", [
    ("interest_paid_operating", 16.0), ("interest_received_operating", -7.0), ("dividends_received_operating", -3.0)])
def test_what_the_filer_already_took_out_of_operations_is_not_moved_again(fin, item, reversal):
    d = derive(fin.assign(**{item: reversal})).loc[2026]
    assert d["cfo_operating"] == d["cfo"] == 330

def test_tiny_material_costs_and_negative_finance_costs_give_no_ratio(fin):
    r = compute_ratios(fin.assign(cost_of_materials=3.0, finance_costs=-2.0)).loc[2026]
    assert r[["gross_margin", "inventory_days", "payable_days", "cash_conversion_cycle", "interest_coverage"]].isna().all()


def test_one_half_of_the_lease_liabilities_still_means_there_are_leases(fin):
    """B2: without tagged payments the cost is missing, not 0, also if only one half is found."""
    for half in ("lease_liabilities_noncurrent", "lease_liabilities_current"):
        d = derive(fin.drop(columns=half)).loc[2026]
        assert np.isnan(d["lease_liabilities"])                    # half would be wrong
        assert np.isnan(d["lease_cost"]) and np.isnan(d["fcf_after_leases"])
        paid = derive(fin.drop(columns=half).assign(lease_payments=-10.0)).loc[2026]
        assert paid["lease_cost"] == pytest.approx(10)
    none = derive(fin.drop(columns=["lease_liabilities_noncurrent", "lease_liabilities_current"])).loc[2026]
    assert none["lease_cost"] == 0                                 # no sign of leases


def test_growth_summary_uses_the_given_face_value():
    """B3: a 1:5 split that only the capital and the company table can show (no face value in the filings)."""
    years = [2023, 2024, 2025, 2026]
    owners = np.array([100.0, 110.0, 120.0, 132.0])
    fin = pd.DataFrame({"revenue": 1000.0, "profit_after_tax": owners, "pat_owners": owners, "profit_discontinued": 0.0,
                        "paid_up_capital": 10.0, "eps_basic": owners / [10, 10, 50, 50]}, index=years)
    g = growth_summary(fin, (3,), actions={2025: 5.0}, face_value=0.2)
    assert g.loc["eps", "3y_cagr"] == pytest.approx(1.32 ** (1 / 3) - 1)


@pytest.mark.parametrize("value", [-100, 0])
@pytest.mark.parametrize("field,ratios", [
    ("total_equity", ["roe", "debt_to_equity", "lease_to_equity"]),
    ("profit_after_tax", ["cfo_to_pat", "payout_ratio"]),
    ("revenue", ["ebitda_margin", "pat_margin", "receivable_days", "fcf_margin", "capex_to_sales"]),
    ("cost_of_materials", ["inventory_days"]),
    ("total_current_liabilities", ["current_ratio", "quick_ratio"]),
])
def test_ratio_without_a_positive_denominator_is_missing(fin, value, field, ratios):
    fin[field] = value
    assert compute_ratios(fin, face_value=1).loc[2026, ratios].isna().all()


def test_negative_equity_does_not_make_a_loss_maker_look_good(fin):
    fin["total_equity"], fin["profit_after_tax"], fin["profit_before_exceptional"] = -1000, -300, -300
    r = compute_ratios(fin, face_value=1)
    assert r[["roe", "roce", "debt_to_equity", "net_debt_to_ebitda", "cfo_to_pat", "payout_ratio"]].isna().all().all()
    assert (r["pat_margin"] < 0).all() and (r["bvps"] < 0).all()            # a negative figure over a positive one stays


def test_loss_is_still_split_between_continuing_and_discontinued(fin):
    fin["profit_after_tax"], fin["pat_owners"], fin["profit_discontinued"], fin["eps_basic"] = -100, -100, -20, -10
    assert derive(fin).loc[2026, "eps"] == pytest.approx(-8)                # both sides are negative: no ratio to hide


def discontinued_year(profit, owners, discontinued, total, continuing):
    return pd.DataFrame(dict(profit_after_tax=profit, pat_owners=owners, profit_discontinued=discontinued,
                             eps_basic=total, eps_basic_continuing=continuing), index=[2026], dtype=float)


@pytest.mark.parametrize("profit,owners,discontinued,total,continuing", [
    (82645, 82390, 84022, -0.61, -4.43),        # total EPS has the other sign
    (-24.78, -23.57, -9.34, -0.05, -0.12),      # the same sign, but more than the whole discontinued loss would be the owners'
    (1.49, np.nan, 0.68, -4.8, 0.82),           # owners' profit not filed
    (100, 100, 20, 10, 12),                     # less than none of the discontinued profit
])
def test_eps_that_contradicts_the_profit_is_not_used_for_the_owners(profit, owners, discontinued, total, continuing):
    fin = discontinued_year(profit, owners, discontinued, total, continuing)
    d = derive(fin).loc[2026]
    assert d["pat_owners"] == pytest.approx((profit if np.isnan(owners) else owners) - discontinued)
    assert not d["owners_from_eps"] and d["eps"] == continuing             # the filed EPS itself stays
    notes = compute_ratios(fin).attrs["share_notes"]
    assert any("FY2026" in n and "contradicts" in n and "check the filing" in n for n in notes)


@pytest.mark.parametrize("total,continuing,expected", [
    (10, 5, 80),                # outside shareholders own a part of the discontinued business
    (10, 10, 160),              # all of it: the edge
    (2.5, 0.93, 60),            # none of it, rounded: the other edge
])
def test_possible_eps_proportion_is_still_used(total, continuing, expected):
    fin = discontinued_year(175, 160, 100, total, continuing)
    assert derive(fin).loc[2026, "pat_owners"] == pytest.approx(expected, rel=0.02)
    assert not any("contradicts" in n for n in compute_ratios(fin).attrs["share_notes"])


def test_corrected_eps_clears_the_contradiction():
    fin = discontinued_year(100, 100, 20, 10, 8)
    assert not any("contradicts" in n for n in compute_ratios(fin).attrs["share_notes"])


def test_continuing_eps_equal_to_the_total_gets_a_warning_only():
    fin = discontinued_year(175, 160, 100, 10, 10)
    d = derive(fin).loc[2026]
    assert d["pat_owners"] == 160 and d["owners_from_eps"] and d["eps"] == 10       # as filed, as before
    assert any("FY2026" in n and "equals the total" in n and "check the filing" in n for n in compute_ratios(fin).attrs["share_notes"])


@pytest.mark.parametrize("discontinued,continuing", [
    (0, 10),                    # nothing discontinued
    (0.01, 10),                 # too little to show in EPS
    (100, 5),                   # corrected
])
def test_no_warning_where_equal_eps_is_right(discontinued, continuing):
    fin = discontinued_year(175, 160, discontinued, 10, continuing)
    assert not any("equals the total" in n for n in compute_ratios(fin).attrs["share_notes"])
