"""Ratios of banks, NBFCs and insurers (Milestone 8, phase 3; docs/milestone8_design.md §4.2, §6).

The ordinary ratios (:mod:`finlib.ratios`) are made for companies that sell goods and services. For a financial company some do not mean
anything (EBITDA of a bank, a current ratio, free cash flow), and others need its own figures (net interest margin, NPAs, claims). So,
for a company of type ``bank``, ``nbfc`` or ``insurer``:

- the ratios that do not suit the type are **not applicable**: missing, never 0 (rule: missing is never zero);
- the type's own ratios are added (:data:`TYPE_RATIOS`), from the type fields of :mod:`finlib.taxonomy` read through the format maps;
- the net revenue is the total income, and an NBFC's debt is its borrowings, debt securities and subordinated liabilities.

All ratios are fractions (``0.012`` is 1.2 %) or times; amounts are ₹ crore. A ratio is missing unless its denominator is positive.
Banks' ratios filed by the bank itself (gross and net NPA, CET1) are used as filed; a filed 0 is taken as *not stated* (a bank's
consolidated filing often has zeros there). The insurers' solvency ratio is filed as a hundredth of its value in some filings
(1.90 times filed as 0.0190): a filed figure below the rule solvency_scale_limit (0.2) is multiplied by 100.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from finlib.ratios import _avg, _col, _div, _sum
from finlib.rules import rule

FINANCIAL = ("bank", "nbfc", "insurer")

# name, label, unit, types it is for
TYPE_RATIOS: list[tuple[str, str, str, tuple[str, ...]]] = [
    ("net_interest_income", "Net interest income (interest earned less interest expended or finance costs)", "cr", ("bank", "nbfc")),
    ("net_interest_margin", "Net interest income to average total assets", "%", ("bank", "nbfc")),
    ("cost_to_income", "Operating costs to income (net interest income and other income)", "%", ("bank", "nbfc")),
    ("credit_cost", "Provisions (bank) or impairment (NBFC) to average loans", "%", ("bank", "nbfc")),
    ("loans_to_assets", "Loans (advances) to total assets", "%", ("bank", "nbfc")),
    ("loan_to_deposit", "Advances to deposits", "%", ("bank",)),
    ("gross_npa_ratio", "Gross NPA to advances", "%", ("bank",)),
    ("net_npa_ratio", "Net NPA to advances", "%", ("bank",)),
    ("cet1_ratio", "Common equity tier 1 ratio, as filed", "%", ("bank",)),
    ("net_retention", "Net premium to gross premium", "%", ("insurer",)),
    ("claims_ratio", "Incurred claims to premium earned (general insurers)", "%", ("insurer",)),
    ("insurance_expense_ratio", "Net commission and operating expenses to net premium", "%", ("insurer",)),
    ("combined_ratio", "Claims ratio plus expense ratio (general insurers)", "%", ("insurer",)),
    ("investment_yield", "Investment income to average investments (general insurers)", "%", ("insurer",)),
    ("solvency_ratio", "Solvency ratio, as filed", "x", ("insurer",)),
]
TYPE_RATIO_NAMES = [n for n, *_ in TYPE_RATIOS]

# Ordinary ratios and totals that mean nothing for these types.
NOT_FOR_FINANCIAL = ("ebitda", "ebitda_growth", "ebit", "gross_margin", "ebitda_margin", "ebit_margin", "operating_roce", "roce", "net_debt_to_ebitda",
                     "interest_coverage", "current_ratio", "quick_ratio", "asset_turnover", "receivable_days", "inventory_days",
                     "payable_days", "cash_conversion_cycle", "cfo", "cfo_to_pat", "fcf", "fcf_margin", "capex", "capex_to_sales",
                     "capex_to_depreciation", "lease_liabilities", "lease_to_equity", "lease_cost", "fcf_after_leases",
                     "fcf_after_leases_margin")
NOT_FOR_BANK_OR_INSURER = ("debt_to_equity", "total_debt", "cash_like")
NOT_FOR_FINANCIAL_GROWTH = ("ebitda", "cfo", "fcf")


def _filed(fin: pd.DataFrame, name: str) -> pd.Series:
    """A figure the filer states; 0 is *not stated*."""
    s = _col(fin, name)
    return s.where(s != 0)


def type_ratios(fin: pd.DataFrame, company_type: str) -> pd.DataFrame:
    """The type's own ratios, one column each of :data:`TYPE_RATIO_NAMES`; NaN where they do not apply or cannot be worked out."""
    c = lambda n: _col(fin, n)  # noqa: E731
    out = pd.DataFrame(np.nan, index=fin.index, columns=TYPE_RATIO_NAMES, dtype=float)
    if company_type in ("bank", "nbfc"):
        costs = c("interest_expended") if company_type == "bank" else c("finance_costs")
        nii = (c("interest_earned") - costs).where(c("interest_earned").notna() & costs.notna())
        loans = c("advances") if company_type == "bank" else c("loans")
        other_income = c("total_income") - c("interest_earned")
        opex = c("bank_operating_expenses") if company_type == "bank" else _sum(c("employee_benefits"), c("other_expenses"), c("depreciation"))
        provisions = c("provisions_contingencies") if company_type == "bank" else c("impairment_financial_instruments")
        out["net_interest_income"] = nii
        out["net_interest_margin"] = _div(nii, _avg(c("total_assets")))
        out["cost_to_income"] = _div(opex, nii + other_income.fillna(0))
        out["credit_cost"] = _div(provisions, _avg(loans))
        out["loans_to_assets"] = _div(loans, c("total_assets"))
    if company_type == "bank":
        out["loan_to_deposit"] = _div(c("advances"), c("deposits"))
        gross = _filed(fin, "gross_npa_pct")
        net = _filed(fin, "net_npa_pct")
        out["gross_npa_ratio"] = gross.fillna(_div(_filed(fin, "gross_npa"), c("advances")))
        out["net_npa_ratio"] = net.fillna(_div(_filed(fin, "net_npa"), c("advances")))
        out["cet1_ratio"] = _filed(fin, "cet1_ratio")
    if company_type == "insurer":
        premium = c("net_premium")
        out["net_retention"] = _div(premium, c("gross_premium"))
        out["claims_ratio"] = _div(c("incurred_claims"), c("premium_earned"))
        out["insurance_expense_ratio"] = _div(_sum(c("net_commission"), c("insurance_operating_expenses")), premium)
        out["combined_ratio"] = (out["claims_ratio"] + out["insurance_expense_ratio"]).where(out["claims_ratio"].notna())
        # Only for general insurers (they state premium earned): a life insurer's investments include the policyholders' linked assets,
        # whose gains are not in this income line, so the yield would be far too low (SBI Life 2 % against about 7 %).
        general = c("premium_earned").notna()
        out["investment_yield"] = _div(c("insurance_investment_income"), _avg(c("investments_total"))).where(general)
        solvency = _filed(fin, "solvency_ratio")
        out["solvency_ratio"] = solvency.where(solvency >= rule("solvency_scale_limit"), solvency * 100)
    return out


def apply(ratios: pd.DataFrame, totals: pd.DataFrame, fin: pd.DataFrame, company_type: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """``ratios`` and ``totals`` of the ordinary rules, changed for a financial company; other types are returned as they are but with
    the type columns present (empty)."""
    ratios, totals = ratios.copy(), totals.copy()
    own = type_ratios(fin, company_type)
    for name in TYPE_RATIO_NAMES:
        ratios[name] = own[name]
    if company_type not in FINANCIAL:
        return ratios, totals
    for name in NOT_FOR_FINANCIAL + (NOT_FOR_BANK_OR_INSURER if company_type != "nbfc" else ()):
        for frame in (ratios, totals):
            if name in frame.columns:
                frame[name] = np.nan
    income = _col(fin, "total_income")
    totals["net_revenue"] = income
    ratios["revenue_growth"] = (income / income.shift(1) - 1).where(income.shift(1) > 0)       # total income, year on year
    if company_type == "nbfc":
        debt = _sum(_col(fin, "borrowings_total"), _col(fin, "debt_securities"), _col(fin, "subordinated_liabilities"))
        totals["total_debt"] = debt
        ratios["debt_to_equity"] = _div(debt, totals["equity"] if "equity" in totals else _col(fin, "total_equity"))
    return ratios, totals
