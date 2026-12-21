"""The stored figures and ratios with their labels and units: for the company pages, the exports and (step 7) the screen.

Units: ``cr`` ₹ crore, ``%`` a fraction shown as a percentage, ``x`` times, ``days``, ``₹`` per share, ``shares`` crore shares,
``n`` a count. The names are the stored column names (P8).
"""

from __future__ import annotations

import math

RATIO_GROUPS: list[tuple[str, list[tuple[str, str, str]]]] = [
    ("Totals", [("net_revenue", "Revenue (net of excise)", "cr"), ("ebitda", "EBITDA", "cr"), ("ebit", "EBIT", "cr"),
                ("pat", "Profit after tax, continuing", "cr"), ("equity", "Equity", "cr"), ("total_debt", "Debt", "cr"),
                ("cash_like", "Cash and liquid investments", "cr"), ("cfo", "Cash from operations", "cr"), ("capex", "Capital expenditure", "cr")]),
    ("Growth", [("revenue_growth", "Revenue growth", "%"), ("ebitda_growth", "EBITDA growth", "%"), ("pat_growth", "Profit growth", "%"),
                ("eps_growth", "EPS growth", "%")]),
    ("Margins", [("gross_margin", "Gross margin", "%"), ("ebitda_margin", "EBITDA margin", "%"), ("ebit_margin", "EBIT margin", "%"),
                 ("pat_margin", "Profit margin", "%")]),
    ("Returns", [("roe", "Return on equity", "%"), ("roce", "Return on capital employed", "%"),
                 ("operating_roce", "Operating ROCE (without cash and investments)", "%"), ("roa", "Return on assets", "%")]),
    ("Debt and liquidity", [("debt_to_equity", "Debt to equity", "x"), ("net_debt_to_ebitda", "Net debt to EBITDA", "x"),
                            ("interest_coverage", "Interest coverage", "x"), ("current_ratio", "Current ratio", "x"), ("quick_ratio", "Quick ratio", "x")]),
    ("Efficiency", [("asset_turnover", "Asset turnover", "x"), ("receivable_days", "Receivable days", "days"),
                    ("inventory_days", "Inventory days", "days"), ("payable_days", "Payable days", "days"),
                    ("cash_conversion_cycle", "Cash conversion cycle", "days")]),
    ("Cash", [("cfo_to_pat", "Cash from operations to profit", "x"), ("fcf", "Free cash flow", "cr"), ("fcf_margin", "Free cash flow margin", "%"),
              ("capex_to_sales", "Capex to revenue", "%"), ("capex_to_depreciation", "Capex to depreciation", "x")]),
    ("Per share", [("shares_cr", "Shares", "shares"), ("eps", "EPS, continuing", "₹"), ("bvps", "Book value per share", "₹"),
                   ("dps", "Dividend per share", "₹"), ("payout_ratio", "Payout ratio", "%")]),
    ("Bank and NBFC", [("net_interest_income", "Net interest income", "cr"), ("net_interest_margin", "Net interest income to average total assets", "%"),
                       ("cost_to_income", "Operating costs to income", "%"), ("credit_cost", "Provisions or impairment to average loans", "%"),
                       ("loans_to_assets", "Loans to total assets", "%"), ("loan_to_deposit", "Advances to deposits", "%"),
                       ("gross_npa_ratio", "Gross NPA to advances", "%"), ("net_npa_ratio", "Net NPA to advances", "%"),
                       ("cet1_ratio", "Common equity tier 1 ratio, as filed", "%")]),
    ("Insurers", [("net_retention", "Net premium to gross premium", "%"), ("claims_ratio", "Claims ratio (general)", "%"),
                  ("insurance_expense_ratio", "Net commission and operating expenses to net premium", "%"),
                  ("combined_ratio", "Combined ratio (general)", "%"), ("investment_yield", "Investment income to average investments (general)", "%"),
                  ("solvency_ratio", "Solvency ratio, as filed", "x")]),
    ("Leases", [("lease_liabilities", "Lease liabilities", "cr"), ("lease_to_equity", "Lease liabilities to equity", "x"),
                ("lease_cost", "Lease cost", "cr"), ("fcf_after_leases", "Free cash flow after leases", "cr"),
                ("fcf_after_leases_margin", "Free cash flow after leases, margin", "%")]),
    ("Reported figures", [("reported_profit_after_tax", "Profit for the year, as reported", "cr"),
                          ("reported_pat_owners", "Profit of the owners, as reported", "cr"),
                          ("profit_discontinued", "Profit from discontinued operations", "cr"),
                          ("reported_eps_basic", "EPS basic, as reported", "₹"), ("reported_eps_diluted", "EPS diluted, as reported", "₹")]),
]

# Marks on a year: read it with care.
MARKS = {"shares_adjusted": "share count adjusted for a split or bonus issue",
         "growth_break": "growth not comparable with the year before",
         "cash_includes_discontinued": "cash flow includes discontinued operations",
         "owners_from_eps": "owners' profit worked out from EPS",
         "owners_assumed": "owners' profit taken as the whole profit",
         "growth_unchecked": "growth against a year from another filing, not checked",
         "expense_split_changed": "expenses grouped differently than the year before"}

SUMMARY: list[tuple[str, str, str]] = [
    ("revenue_cagr_3y", "Revenue CAGR 3 years", "%"), ("revenue_cagr_5y", "Revenue CAGR 5 years", "%"),
    ("ebitda_cagr_3y", "EBITDA CAGR 3 years", "%"), ("ebitda_cagr_5y", "EBITDA CAGR 5 years", "%"),
    ("pat_cagr_3y", "Profit CAGR 3 years", "%"), ("pat_cagr_5y", "Profit CAGR 5 years", "%"),
    ("eps_cagr_3y", "EPS CAGR 3 years", "%"), ("eps_cagr_5y", "EPS CAGR 5 years", "%"),
    ("cfo_cagr_3y", "Cash from operations CAGR 3 years", "%"), ("cfo_cagr_5y", "Cash from operations CAGR 5 years", "%"),
    ("fcf_cagr_3y", "Free cash flow CAGR 3 years", "%"), ("fcf_cagr_5y", "Free cash flow CAGR 5 years", "%"),
    ("roe_avg_3y", "ROE, average of 3 years", "%"), ("roe_avg_5y", "ROE, average of 5 years", "%"),
    ("roce_avg_3y", "ROCE, average of 3 years", "%"), ("roce_avg_5y", "ROCE, average of 5 years", "%"),
    ("ebitda_margin_avg_3y", "EBITDA margin, average of 3 years", "%"), ("ebitda_margin_avg_5y", "EBITDA margin, average of 5 years", "%"),
    ("fcf_after_leases_margin_avg_3y", "FCF after leases margin, average of 3 years", "%"),
    ("fcf_after_leases_margin_avg_5y", "FCF after leases margin, average of 5 years", "%"),
    ("negative_fcf_years_5y", "Years of negative free cash flow, of 5", "n"), ("loss_years_5y", "Loss years, of 5", "n")]

VALUATION: list[tuple[str, str, str]] = [
    ("value_base", "Value per share", "₹"), ("value_low", "Low", "₹"), ("value_high", "High", "₹"), ("price", "Price", "₹"),
    ("upside", "Upside", "%"), ("implied_growth", "Growth the price implies", "%"), ("wacc", "Discount rate (WACC)", "%"),
    ("market_cap_cr", "Market value", "cr"), ("enterprise_value_cr", "Enterprise value", "cr"), ("pe", "P/E, continuing", "x"),
    ("pb", "P/B", "x"), ("ps", "P/S", "x"), ("ev_ebitda", "EV/EBITDA", "x"), ("ev_ebitda_after_leases", "EV/EBITDA after leases", "x"),
    ("fcf_yield", "Free cash flow yield on EV", "%")]

FLAGS = {"sign_flipped": "reported as an outflow; the sign is turned", "breakdown": "the sum of a breakdown in the filing",
         "derived": "worked out from other figures of the filing", "excise_excluded": "excise duty taken out",
         "includes_rou": "includes leased (right-of-use) assets", "share_class": "of one class of shares",
         "after_tax": "after tax", "user": "corrected by hand"}


def fmt(value, unit: str) -> str:
    """A value as the pages show it: ₹ crore with separators, fractions as percentages."""
    if value is None or isinstance(value, float) and not math.isfinite(value):
        return ""
    if isinstance(value, bool):
        return "yes" if value else ""
    if unit == "%":
        return f"{value * 100:,.1f}%"
    if unit == "x":
        return f"{value:,.2f}"
    if unit in ("days", "n"):
        return f"{value:,.0f}"
    if unit == "₹":
        return f"{value:,.2f}"
    return f"{value:,.0f}" if abs(value) >= 100 else f"{value:,.1f}" if abs(value) >= 10 else f"{value:,.2f}"


def with_unit(value, unit: str) -> str:
    """:func:`fmt` with its unit written: ₹289.81, ₹382,776 cr."""
    text = fmt(value, unit)
    if not text:
        return ""
    return f"₹{text} cr" if unit == "cr" else f"₹{text}" if unit == "₹" else f"{text} days" if unit == "days" else text
