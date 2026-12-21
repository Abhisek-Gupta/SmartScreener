"""Ratios of banks, NBFCs and insurers (finlib/type_ratios.py): their own ratios, and the ordinary ones that do not apply."""

import numpy as np
import pandas as pd
import pytest

from finlib import type_ratios as tr


def frame(**cols):
    return pd.DataFrame(cols, index=pd.Index([2025, 2026], name="fiscal_year"), dtype=float)


def test_a_bank_gets_its_own_ratios():
    fin = frame(interest_earned=[1000, 1200], interest_expended=[500, 600], total_income=[1300, 1500], bank_operating_expenses=[200, 240],
                provisions_contingencies=[40, 50], advances=[8000, 10000], deposits=[9000, 11000], total_assets=[12000, 14000],
                gross_npa_pct=[0.02, 0.015], net_npa_pct=[0.0, 0.0], gross_npa=[160, 150], net_npa=[0, 40], cet1_ratio=[0.15, 0.0])
    r = tr.type_ratios(fin, "bank")
    assert r.loc[2026, "net_interest_income"] == 600
    assert r.loc[2026, "net_interest_margin"] == pytest.approx(600 / 13000)               # average of 12,000 and 14,000
    assert r.loc[2026, "cost_to_income"] == pytest.approx(240 / (600 + 300))             # other income = total income − interest earned
    assert r.loc[2026, "credit_cost"] == pytest.approx(50 / 9000)
    assert r.loc[2026, "loan_to_deposit"] == pytest.approx(10000 / 11000)
    assert r.loc[2025, "gross_npa_ratio"] == 0.02 and r.loc[2026, "gross_npa_ratio"] == 0.015       # as filed
    assert r.loc[2026, "net_npa_ratio"] == pytest.approx(40 / 10000)                      # a filed 0 is not stated: worked out from the amount
    assert np.isnan(r.loc[2025, "net_npa_ratio"]) and np.isnan(r.loc[2026, "cet1_ratio"])   # nothing stated, nothing to work it out from
    assert r.loc[2025, "cet1_ratio"] == 0.15
    assert r[["combined_ratio", "solvency_ratio"]].isna().all().all()                     # not a bank's


def test_an_nbfc_uses_finance_costs_loans_and_its_operating_costs():
    fin = frame(interest_earned=[100, 150], finance_costs=[40, 60], total_income=[120, 180], employee_benefits=[10, 12], other_expenses=[8, 10],
                depreciation=[2, 3], impairment_financial_instruments=[5, 9], loans=[800, 1000], total_assets=[1000, 1400])
    r = tr.type_ratios(fin, "nbfc")
    assert r.loc[2026, "net_interest_income"] == 90
    assert r.loc[2026, "cost_to_income"] == pytest.approx(25 / (90 + 30))
    assert r.loc[2026, "credit_cost"] == pytest.approx(9 / 900) and r.loc[2026, "loans_to_assets"] == pytest.approx(1000 / 1400)
    assert r["loan_to_deposit"].isna().all()


def test_a_general_insurer_gets_claims_expense_and_combined_ratio():
    fin = frame(net_premium=[200, 240], gross_premium=[250, 300], premium_earned=[180, 220], incurred_claims=[126, 154], net_commission=[20, 24],
                insurance_operating_expenses=[30, 36], insurance_investment_income=[30, 40], investments_total=[500, 700], solvency_ratio=[0.025, 2.6])
    r = tr.type_ratios(fin, "insurer")
    assert r.loc[2026, "claims_ratio"] == pytest.approx(0.7) and r.loc[2026, "insurance_expense_ratio"] == pytest.approx(60 / 240)
    assert r.loc[2026, "combined_ratio"] == pytest.approx(0.95) and r.loc[2026, "net_retention"] == pytest.approx(0.8)
    assert r.loc[2026, "investment_yield"] == pytest.approx(40 / 600)
    assert r.loc[2025, "solvency_ratio"] == pytest.approx(2.5) and r.loc[2026, "solvency_ratio"] == 2.6     # filed as a hundredth, or as it is


def test_a_life_insurer_has_no_claims_or_combined_ratio():
    fin = frame(net_premium=[1000, 1100], gross_premium=[1010, 1115], net_commission=[40, 44], insurance_operating_expenses=[60, 66])
    r = tr.type_ratios(fin, "insurer")
    assert r.loc[2026, "insurance_expense_ratio"] == pytest.approx(0.1) and np.isnan(r.loc[2026, "combined_ratio"])
    assert r["investment_yield"].isna().all()      # linked assets make a life insurer's yield too low to show


def test_apply_removes_what_does_not_suit_the_type_and_sets_revenue_and_debt():
    fin = frame(total_income=[500, 600], borrowings_total=[100, 120], debt_securities=[50, 60], subordinated_liabilities=[5, 5], total_equity=[200, 250])
    ratios = pd.DataFrame({"ebitda_margin": [0.1, 0.2], "current_ratio": [1.0, 1.0], "roe": [0.12, 0.13], "debt_to_equity": [9.0, 9.0]}, index=fin.index)
    totals = pd.DataFrame({"ebitda": [1.0, 2.0], "net_revenue": [3.0, 4.0], "total_debt": [0.0, 0.0], "equity": [200.0, 250.0]}, index=fin.index)
    r, t = tr.apply(ratios, totals, fin, "nbfc")
    assert r["ebitda_margin"].isna().all() and r["current_ratio"].isna().all() and (r["roe"] == [0.12, 0.13]).all()
    assert list(t["net_revenue"]) == [500, 600] and t["ebitda"].isna().all() and list(t["total_debt"]) == [155, 185]
    assert r.loc[2026, "debt_to_equity"] == pytest.approx(185 / 250)                      # an NBFC keeps its debt to equity
    bank_r, _ = tr.apply(ratios, totals, fin, "bank")
    assert bank_r["debt_to_equity"].isna().all()                                         # a bank's deposits are not debt in that sense
    other, t2 = tr.apply(ratios, totals, fin, "ordinary")
    assert (other["ebitda_margin"] == [0.1, 0.2]).all() and list(t2["net_revenue"]) == [3, 4] and other["net_interest_margin"].isna().all()
