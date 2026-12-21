"""Canonical financial-statement fields and their common label synonyms.

All values are stored in ₹ crore, with the sign *as reported* in the statement
(e.g. capex is a negative outflow in the cash flow statement). Consumers that
need magnitudes (capex, dividends, interest paid) take ``abs()``.

Synonyms are lower-case phrases as they typically appear in Indian (Ind AS)
annual reports. The extraction normaliser matches against these first, then
falls back to fuzzy matching / LLM classification.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Statement(StrEnum):
    PL = "pl"  # Statement of Profit and Loss
    BS = "bs"  # Balance Sheet
    CF = "cf"  # Cash Flow Statement


class Basis(StrEnum):
    STANDALONE = "standalone"
    CONSOLIDATED = "consolidated"


@dataclass(frozen=True)
class Field:
    name: str
    statement: Statement
    label: str
    synonyms: tuple[str, ...] = field(default_factory=tuple)
    is_total: bool = False


def _f(name: str, st: Statement, label: str, *synonyms: str, total: bool = False) -> Field:
    return Field(name, st, label, tuple(s.lower() for s in synonyms), total)


PL, BS, CF = Statement.PL, Statement.BS, Statement.CF

FIELDS: tuple[Field, ...] = (
    # ---------------- Profit & Loss ----------------
    _f("revenue", PL, "Revenue from operations",
       "revenue from operations", "income from operations", "revenue from operations (gross)",
       "sales / income from operations", "net sales"),
    _f("other_income", PL, "Other income", "other income"),
    _f("total_income", PL, "Total income", "total income", "total revenue", total=True),
    _f("cost_of_materials", PL, "Cost of materials consumed",
       "cost of materials consumed", "cost of raw materials consumed", "raw materials consumed",
       "cost of fuel", "cost of power purchased"),
    _f("purchases_stock_in_trade", PL, "Purchases of stock-in-trade",
       "purchases of stock-in-trade", "purchase of stock-in-trade", "purchases of traded goods"),
    _f("change_in_inventories", PL, "Changes in inventories",
       "changes in inventories of finished goods, work-in-progress and stock-in-trade",
       "changes in inventories", "change in inventories",
       "(increase)/decrease in inventories"),
    _f("excise_duty", PL, "Excise duty", "excise duty"),
    _f("power_and_fuel", PL, "Power and fuel", "power and fuel", "power and fuel expenses"),
    _f("employee_benefits", PL, "Employee benefits expense",
       "employee benefits expense", "employee benefit expense", "employee benefits expenses",
       "employee cost"),
    _f("finance_costs", PL, "Finance costs", "finance costs", "finance cost", "interest expense"),
    _f("lease_interest", PL, "Interest on lease liabilities (part of finance costs)"),
    _f("depreciation", PL, "Depreciation and amortisation",
       "depreciation and amortisation expense", "depreciation and amortization expense",
       "depreciation and amortisation expenses", "depreciation, amortisation and impairment",
       "depreciation and amortisation"),
    _f("other_expenses", PL, "Other expenses", "other expenses"),
    _f("total_expenses", PL, "Total expenses", "total expenses", total=True),
    _f("profit_before_exceptional", PL, "Profit before exceptional items and tax",
       "profit before exceptional items and tax", "profit before exceptional items, share of",
       "profit before exceptional items and tax and share of profit of associates"),
    _f("share_of_associates", PL, "Share of profit of associates / JVs",
       "share of profit of associates and joint ventures", "share of net profit of associates",
       "share of profit/(loss) of associates and joint ventures"),
    _f("exceptional_items", PL, "Exceptional items", "exceptional items", "exceptional item"),
    _f("profit_before_tax", PL, "Profit before tax",
       "profit before tax", "profit/(loss) before tax", "profit before taxation", total=True),
    _f("current_tax", PL, "Current tax", "current tax"),
    _f("deferred_tax", PL, "Deferred tax", "deferred tax", "deferred tax charge/(credit)"),
    _f("total_tax", PL, "Total tax expense",
       "total tax expense", "tax expense", "total income tax expense", total=True),
    _f("pat_continuing", PL, "Profit from continuing operations",
       "profit for the year from continuing operations", "profit from continuing operations"),
    _f("profit_discontinued", PL, "Profit from discontinued operations",
       "profit for the year from discontinued operations", "profit from discontinued operations",
       "profit/(loss) from discontinued operations"),
    _f("profit_after_tax", PL, "Profit for the year",
       "profit for the year", "profit after tax", "profit for the period",
       "net profit for the year", "profit/(loss) for the year", total=True),
    _f("pat_owners", PL, "Profit attributable to owners",
       "owners of the company", "owners of the parent", "equity holders of the parent",
       "shareholders of the company", "equity holders of the company"),
    _f("pat_nci", PL, "Profit attributable to non-controlling interests",
       "non-controlling interests", "non-controlling interest", "minority interest"),
    _f("other_comprehensive_income", PL, "Other comprehensive income",
       "other comprehensive income", "total other comprehensive income"),
    _f("total_comprehensive_income", PL, "Total comprehensive income",
       "total comprehensive income for the year", "total comprehensive income", total=True),
    _f("eps_basic", PL, "EPS (basic, ₹)", "basic", "basic (₹)", "basic earnings per share"),
    _f("eps_diluted", PL, "EPS (diluted, ₹)", "diluted", "diluted (₹)", "diluted earnings per share"),
    # XBRL-only fields below: no synonyms, so the PDF label matcher never picks them.
    _f("eps_basic_continuing", PL, "EPS from continuing operations (basic, ₹)"),
    _f("eps_diluted_continuing", PL, "EPS from continuing operations (diluted, ₹)"),
    _f("paid_up_capital", PL, "Paid-up equity share capital"),
    _f("face_value", PL, "Face value per share (₹)"),
    _f("regulatory_movement", PL, "Net movement in regulatory deferral balances"),

    # ---------------- Balance Sheet: assets ----------------
    _f("ppe", BS, "Property, plant and equipment",
       "property, plant and equipment", "property plant and equipment"),
    _f("cwip", BS, "Capital work-in-progress", "capital work-in-progress", "capital work in progress"),
    _f("right_of_use", BS, "Right-of-use assets", "right-of-use assets", "right of use assets"),
    _f("investment_property", BS, "Investment property", "investment property"),
    _f("goodwill", BS, "Goodwill", "goodwill", "goodwill on consolidation"),
    _f("intangibles", BS, "Other intangible assets", "other intangible assets", "intangible assets"),
    _f("intangibles_under_dev", BS, "Intangible assets under development",
       "intangible assets under development"),
    _f("equity_accounted_investments", BS, "Equity-accounted investments",
       "investment accounted for using the equity method",
       "investments accounted for using the equity method",
       "equity accounted investments in associates", "equity accounted investments"),
    _f("investments_noncurrent", BS, "Non-current investments", "non-current investments"),
    _f("total_noncurrent_assets", BS, "Total non-current assets",
       "total non-current assets", total=True),
    _f("inventories", BS, "Inventories", "inventories"),
    _f("investments_current", BS, "Current investments", "current investments"),
    _f("trade_receivables", BS, "Trade receivables", "trade receivables", "sundry debtors"),
    _f("cash_and_equivalents", BS, "Cash and cash equivalents", "cash and cash equivalents"),
    _f("other_bank_balances", BS, "Other bank balances",
       "other bank balances", "bank balances other than cash and cash equivalents",
       "bank balances other than"),
    _f("total_current_assets", BS, "Total current assets", "total current assets", total=True),
    _f("held_for_sale_assets", BS, "Assets classified as held for sale"),
    _f("regulatory_debit_balances", BS, "Regulatory deferral account debit balances"),
    _f("total_assets", BS, "Total assets", "total assets", total=True),

    # ---------------- Balance Sheet: equity & liabilities ----------------
    _f("equity_share_capital", BS, "Equity share capital", "equity share capital", "share capital"),
    _f("other_equity", BS, "Other equity", "other equity", "reserves and surplus"),
    _f("equity_owners", BS, "Equity attributable to owners",
       "equity attributable to owners of the company", "equity attributable to owners of the parent",
       "equity attributable to equity holders of the parent", "attributable to owners of the parent",
       "attributable to owners of the company", "attributable to equity holders of the parent", total=True),
    _f("non_controlling_interest", BS, "Non-controlling interests",
       "non-controlling interests", "non-controlling interest", "minority interest"),
    _f("total_equity", BS, "Total equity", "total equity", total=True),
    _f("borrowings_noncurrent", BS, "Non-current borrowings",
       "non-current borrowings", "long-term borrowings", "long term borrowings"),
    _f("lease_liabilities_noncurrent", BS, "Non-current lease liabilities", "non-current lease liabilities"),
    _f("total_noncurrent_liabilities", BS, "Total non-current liabilities",
       "total non-current liabilities", total=True),
    _f("borrowings_current", BS, "Current borrowings",
       "current borrowings", "short-term borrowings", "short term borrowings"),
    _f("lease_liabilities_current", BS, "Current lease liabilities", "current lease liabilities"),
    _f("trade_payables", BS, "Trade payables", "trade payables", "total trade payables"),
    _f("total_current_liabilities", BS, "Total current liabilities",
       "total current liabilities", total=True),
    _f("held_for_sale_liabilities", BS, "Liabilities of assets held for sale"),
    _f("regulatory_credit_balances", BS, "Regulatory deferral account credit balances"),
    _f("total_liabilities", BS, "Total liabilities", "total liabilities", total=True),
    _f("total_equity_and_liabilities", BS, "Total equity and liabilities",
       "total equity and liabilities", total=True),
    # ---- Type fields (Milestone 8, phase 3): banks, NBFCs, insurers. Read only through the format maps (finlib/xbrl_maps).
    # Profit and loss
    _f("interest_earned", PL, "Interest earned"),
    _f("interest_expended", PL, "Interest expended"),
    _f("bank_operating_expenses", PL, "Operating expenses (bank)"),
    _f("provisions_contingencies", PL, "Provisions and contingencies (other than tax)"),
    _f("operating_profit_pre_provision", PL, "Operating profit before provisions and contingencies"),
    _f("fees_commission_income", PL, "Fees and commission income"),
    _f("fees_commission_expense", PL, "Fees and commission expense"),
    _f("impairment_financial_instruments", PL, "Impairment on financial instruments"),
    _f("gross_premium", PL, "Gross premium"),
    _f("net_premium", PL, "Net premium"),
    _f("premium_earned", PL, "Premium earned (net)"),
    _f("incurred_claims", PL, "Incurred claims"),
    _f("benefits_paid", PL, "Benefits paid (net)"),
    _f("net_commission", PL, "Net commission"),
    _f("insurance_operating_expenses", PL, "Operating expenses related to insurance business"),
    _f("underwriting_result", PL, "Underwriting profit or loss"),
    _f("insurance_investment_income", PL, "Income from investments (net)"),
    # Balance sheet and the figures stated at the year end
    _f("advances", BS, "Advances"),
    _f("deposits", BS, "Deposits"),
    _f("loans", BS, "Loans"),
    _f("borrowings_total", BS, "Borrowings"),
    _f("debt_securities", BS, "Debt securities"),
    _f("subordinated_liabilities", BS, "Subordinated liabilities"),
    _f("investments_total", BS, "Investments"),
    _f("gross_npa", BS, "Gross non-performing assets"),
    _f("net_npa", BS, "Net non-performing assets"),
    _f("gross_npa_pct", BS, "Gross NPA, share of advances (as filed)"),
    _f("net_npa_pct", BS, "Net NPA, share of advances (as filed)"),
    _f("cet1_ratio", BS, "Common equity tier 1 ratio (as filed)"),
    _f("additional_tier1_ratio", BS, "Additional tier 1 ratio (as filed)"),
    _f("solvency_ratio", BS, "Solvency ratio (as filed)"),

    # ---------------- Cash Flow ----------------
    _f("cf_profit_before_tax", CF, "Profit before tax (cash flow)", "profit before tax"),
    _f("income_tax_paid", CF, "Income taxes paid",
       "income taxes paid", "income tax paid", "direct taxes paid", "income taxes paid (net of refund)"),
    _f("cfo", CF, "Net cash from operating activities",
       "net cash generated from operating activities", "net cash from operating activities",
       "net cash flow from operating activities", "net cash inflow from operating activities",
       "net cash generated by operating activities", total=True),
    _f("capex", CF, "Purchase of PP&E (capex)",
       "purchase of property, plant and equipment", "purchase of property, plant and equipment and intangible assets",
       "acquisition of property, plant and equipment", "capital expenditure",
       "expenditure on property, plant and equipment"),
    _f("ppe_sale_proceeds", CF, "Proceeds from sale of PP&E",
       "proceeds from sale of property, plant and equipment",
       "sale of property, plant and equipment", "proceeds from disposal of property, plant and equipment"),
    _f("cfi", CF, "Net cash used in investing activities",
       "net cash used in investing activities", "net cash from investing activities",
       "net cash (used in)/generated from investing activities",
       "net cash flow from investing activities", total=True),
    _f("acquisitions", CF, "Purchase of subsidiaries and other businesses"),
    _f("share_issue_proceeds", CF, "Proceeds from issuing shares"),
    _f("share_buyback", CF, "Buyback of shares"),
    _f("interest_paid", CF, "Interest paid", "interest paid", "finance costs paid", "interest and other finance costs paid"),
    _f("lease_payments", CF, "Payments of lease liabilities"),
    _f("interest_paid_operating", CF, "Interest paid, part inside operating cash flow"),
    _f("interest_received_operating", CF, "Interest received, part inside operating cash flow"),
    _f("dividends_received_operating", CF, "Dividends received, part inside operating cash flow"),
    _f("dividends_paid", CF, "Dividends paid",
       "dividends paid", "dividend paid", "dividends paid to equity shareholders", "dividend paid to shareholders"),
    _f("cff", CF, "Net cash used in financing activities",
       "net cash used in financing activities", "net cash from financing activities",
       "net cash (used in)/generated from financing activities",
       "net cash flow from financing activities", total=True),
    _f("net_change_in_cash", CF, "Net increase/(decrease) in cash",
       "net increase/(decrease) in cash and cash equivalents",
       "net increase in cash and cash equivalents", "net (decrease)/increase in cash and cash equivalents",
       "net change in cash and cash equivalents", total=True),
    _f("cash_adjustments", CF, "Other changes in cash (FX, demergers, acquisitions)",
       "effect of exchange rate changes on cash and cash equivalents",
       "effect of exchange differences on cash and cash equivalents"),
    _f("opening_cash", CF, "Opening cash and cash equivalents",
       "cash and cash equivalents at the beginning of the year",
       "opening cash and cash equivalents", "cash and cash equivalents at beginning of the year"),
    _f("closing_cash", CF, "Closing cash and cash equivalents",
       "cash and cash equivalents at the end of the year",
       "closing cash and cash equivalents", "cash and cash equivalents at end of the year"),
)

# Amounts in ₹ per share, never scaled to crore.
PER_SHARE_FIELDS = frozenset({"eps_basic", "eps_diluted", "eps_basic_continuing", "eps_diluted_continuing", "face_value"})

# Ratios stated by the filer (unit "pure", fractions): never scaled to crore.
RATIO_FIELDS = frozenset({"gross_npa_pct", "net_npa_pct", "cet1_ratio", "additional_tier1_ratio", "solvency_ratio"})
# Figures that a filing states against the reporting quarter that ends the year, not against the year: read from the year end.
YEAR_END_FIELDS = frozenset({"gross_npa", "net_npa", *RATIO_FIELDS})
UNSCALED_FIELDS = PER_SHARE_FIELDS | RATIO_FIELDS

FIELDS_BY_NAME: dict[str, Field] = {f.name: f for f in FIELDS}


def fields_for(statement: Statement) -> list[Field]:
    """All canonical fields belonging to one statement."""
    return [f for f in FIELDS if f.statement == statement]


# Fields whose cash-flow sign is an outflow; ratio/DCF code uses their magnitude.
OUTFLOW_MAGNITUDE_FIELDS = frozenset({
    "capex", "dividends_paid", "interest_paid", "interest_paid_operating", "lease_payments", "income_tax_paid"})
