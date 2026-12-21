"""Turn a parsed XBRL filing into canonical statements in ₹ crore.

Everything that depends on a taxonomy is in the tables at the top, shared by all companies.
Where filers may tag the same thing in different ways, the code tries the possible readings and
keeps the one that adds up in that filing; otherwise the value stays as tagged, or missing, with
a warning. No rule looks at a company, a file name or a context id. Rule names (S1, D1 …) are
those of docs/xbrl_import.md §5.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from itertools import combinations, permutations

from finlib.sources.xbrl import Fact, Kind, XbrlDocument, XbrlError
from finlib.statements import StatementData
from finlib.taxonomy import FIELDS_BY_NAME, PER_SHARE_FIELDS, UNSCALED_FIELDS, Statement
from finlib.validate import associates_position

PL, BS, CF = Statement.PL, Statement.BS, Statement.CF
CRORE = Decimal(10_000_000)
NORMAL_YEAR = range(350, 381)               # days in a normal fiscal year


# --------------------------------------------------------------------------- tables

@dataclass(frozen=True)
class Source:
    """Where a field comes from: the first concept present, else the sum of ``parts``."""
    concepts: tuple[str, ...] = ()
    parts: tuple[str, ...] = ()
    outflow: bool = False                   # S1: positive in XBRL, stored negative


def _s(*concepts: str, parts: tuple[str, ...] = (), outflow: bool = False) -> Source:
    return Source(concepts, parts, outflow)


_PPE_PURCHASE = "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"

COMMON: dict[str, Source] = {
    # P&L
    "revenue": _s("RevenueFromOperations"),
    "other_income": _s("OtherIncome"),
    "total_income": _s("Income"),
    "cost_of_materials": _s("CostOfMaterialsConsumed"),
    "purchases_stock_in_trade": _s("PurchasesOfStockInTrade"),
    "change_in_inventories": _s("ChangesInInventoriesOfFinishedGoodsWorkInProgressAndStockInTrade"),
    "excise_duty": _s("ExciseDuty"),
    "power_and_fuel": _s("PowerAndFuel"),
    "employee_benefits": _s("EmployeeBenefitExpense"),
    "finance_costs": _s("FinanceCosts"),
    "lease_interest": _s("InterestLeaseFinancing"),
    "depreciation": _s("DepreciationDepletionAndAmortisationExpense"),
    "other_expenses": _s("OtherExpenses"),
    "total_expenses": _s("Expenses"),
    "profit_before_exceptional": _s("ProfitBeforeExceptionalItemsAndTax"),
    "share_of_associates": _s("ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod"),
    "exceptional_items": _s("ExceptionalItemsBeforeTax"),
    "profit_before_tax": _s("ProfitBeforeTax"),
    "current_tax": _s("CurrentTax"),
    "deferred_tax": _s("DeferredTax"),
    "total_tax": _s("TaxExpense"),
    "regulatory_movement": _s(
        "NetMovementInRegulatoryDeferralAccountBalancesRelatedToProfitOrLossAndNetMovementInRelatedDeferredTax",
        "NetMovementInRegulatoryDeferralAccountBalancesRelatedToProfitOrLossAndTheRelatedDeferredTaxMovement"),
    "pat_continuing": _s("ProfitLossForPeriodFromContinuingOperations"),
    "profit_discontinued": _s("ProfitLossFromDiscontinuedOperationsAfterTax"),
    "profit_after_tax": _s("ProfitLossForPeriod"),
    "pat_owners": _s("ProfitOrLossAttributableToOwnersOfParent"),
    "pat_nci": _s("ProfitOrLossAttributableToNonControllingInterests"),
    "other_comprehensive_income": _s("OtherComprehensiveIncome", "OtherComprehensiveIncomeNetOfTaxes"),
    "total_comprehensive_income": _s("ComprehensiveIncome", "ComprehensiveIncomeForThePeriod"),
    "eps_basic": _s("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                    "BasicEarningsLossPerShare"),
    "eps_diluted": _s("DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                      "DilutedEarningsLossPerShare"),
    "eps_basic_continuing": _s("BasicEarningsLossPerShareFromContinuingOperations"),
    "eps_diluted_continuing": _s("DilutedEarningsLossPerShareFromContinuingOperations"),
    "paid_up_capital": _s("PaidUpValueOfEquityShareCapital"),
    "face_value": _s("FaceValueOfEquityShareCapital", "ParValuePerShare"),
    # Balance sheet
    "ppe": _s("PropertyPlantAndEquipment"),
    "cwip": _s("CapitalWorkInProgress"),
    "investment_property": _s("InvestmentProperty"),
    "goodwill": _s("Goodwill"),
    "intangibles": _s("OtherIntangibleAssets"),
    "intangibles_under_dev": _s("IntangibleAssetsUnderDevelopment"),
    "equity_accounted_investments": _s("InvestmentsAccountedForUsingEquityMethod"),
    "investments_noncurrent": _s("NoncurrentInvestments"),
    "total_noncurrent_assets": _s("NoncurrentAssets"),
    "inventories": _s("Inventories"),
    "investments_current": _s("CurrentInvestments"),
    "trade_receivables": _s("TradeReceivablesCurrent"),
    "cash_and_equivalents": _s("CashAndCashEquivalents"),
    "other_bank_balances": _s("BankBalanceOtherThanCashAndCashEquivalents"),
    "total_current_assets": _s("CurrentAssets"),
    "held_for_sale_assets": _s("NoncurrentAssetsClassifiedAsHeldForSale"),
    "regulatory_debit_balances": _s("RegulatoryDeferralAccountDebitBalancesAndRelatedDeferredTaxAssets",
                                    "RegulatoryDeferralAccountDebitBalances"),
    "total_assets": _s("Assets"),
    "equity_share_capital": _s("EquityShareCapital"),
    "other_equity": _s("OtherEquity"),
    "equity_owners": _s("EquityAttributableToOwnersOfParent"),
    "non_controlling_interest": _s("NonControllingInterest"),
    "total_equity": _s("Equity"),
    "borrowings_noncurrent": _s("BorrowingsNoncurrent"),
    "total_noncurrent_liabilities": _s("NoncurrentLiabilities"),
    "borrowings_current": _s("BorrowingsCurrent"),
    "trade_payables": _s("TradePayablesCurrent"),
    "total_current_liabilities": _s("CurrentLiabilities"),
    "held_for_sale_liabilities": _s(
        "LiabilitiesDirectlyAssociatedWithAssetsInDisposalGroupClassifiedAsHeldForSale"),
    "regulatory_credit_balances": _s("RegulatoryDeferralAccountCreditBalancesAndRelatedDeferredTaxLiability",
                                     "RegulatoryDeferralAccountCreditBalances"),
    "total_liabilities": _s("Liabilities"),
    "total_equity_and_liabilities": _s("EquityAndLiabilities"),
    # Cash flow (D5: parts are added, because each is a separate payment)
    "income_tax_paid": _s("IncomeTaxesPaidRefundClassifiedAsOperatingActivities", outflow=True),
    "cfo": _s("CashFlowsFromUsedInOperatingActivities"),
    "capex": _s("PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwill"
                "InvestmentPropertyAndOtherNoncurrentAssets",
                parts=(_PPE_PURCHASE, "PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities",
                       "PurchaseOfIntangibleAssetsUnderDevelopment"), outflow=True),
    "ppe_sale_proceeds": _s("ProceedsFromSalesOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"),
    "cfi": _s("CashFlowsFromUsedInInvestingActivities"),
    "acquisitions": _s("CashFlowsUsedInObtainingControlOfSubsidiariesOrOtherBusinessesClassifiedAsInvestingActivities", outflow=True),
    "share_issue_proceeds": _s("ProceedsFromIssuingSharesClassifiedAsFinancingActivities"),
    "share_buyback": _s("PaymentsToAcquireOrRedeemEntitysShares", outflow=True),
    "interest_paid": _s(parts=("InterestPaidClassifiedAsFinancingActivities",
                               "InterestPaidClassifiedAsOperatingActivities"), outflow=True),
    "dividends_paid": _s(parts=("DividendsPaidClassifiedAsFinancingActivities",
                                "DividendsPaidClassifiedAsOperatingActivities"), outflow=True),
    # Filers use one tag or both; interest may be in the payments or in interest paid (rule V1).
    "lease_payments": _s(parts=("PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities",
                                "PaymentsOfFinanceLeaseLiabilitiesClassifiedAsFinancingActivities"), outflow=True),
    "interest_paid_operating": _s("InterestPaidClassifiedAsOperatingActivities", outflow=True),
    "interest_received_operating": _s("InterestReceivedClassifiedAsOperatingActivities"),
    "dividends_received_operating": _s("DividendsReceivedClassifiedAsOperatingActivities"),
    "cff": _s("CashFlowsFromUsedInFinancingActivities"),
    "cash_adjustments": _s("EffectOfExchangeRateChangesOnCashAndCashEquivalents"),
}

# Net change in cash is picked by arithmetic among these (before and after exchange effects).
NET_CHANGE = ("IncreaseDecreaseInCashAndCashEquivalentsBeforeEffectOfExchangeRateChanges",
              "IncreaseDecreaseInCashAndCashEquivalents")
CASH_IN_CF = "CashAndCashEquivalentsCashFlowStatement"
CF_DEPRECIATION = "AdjustmentsForDepreciationAndAmortisationExpense"
PL_DEPRECIATION = COMMON["depreciation"].concepts[0]

# A statement-year exists only if one of these is tagged and not zero.
ANCHORS = {
    PL: ("ProfitLossForPeriod", "RevenueFromOperations", "Income"),
    BS: ("Assets",),
    CF: ("CashFlowsFromUsedInOperatingActivities", "CashFlowsFromUsedInInvestingActivities",
         "CashFlowsFromUsedInFinancingActivities"),
}

# D1: lines that make up total expenses besides other expenses, excise and power.
EXPENSE_FIELDS = ("cost_of_materials", "purchases_stock_in_trade", "change_in_inventories",
                  "employee_benefits", "finance_costs", "depreciation")

# D8: the other lines of non-current assets, and what each kind of file does if they do not decide.
NONCURRENT_LINES = (
    "PropertyPlantAndEquipment", "CapitalWorkInProgress", "InvestmentProperty", "Goodwill",
    "OtherIntangibleAssets", "IntangibleAssetsUnderDevelopment", "BiologicalAssetsOtherThanBearerPlants",
    "NoncurrentInvestments", "TradeReceivablesNoncurrent", "LoansNoncurrent",
    "OtherNoncurrentFinancialAssets", "DeferredTaxAssetsNet", "OtherNoncurrentAssets",
)
# The other lines of each half of the liabilities, to see whether anything is left for borrowings (D12):
# field → its concept, the total, the other lines.
BORROWINGS = {
    "borrowings_noncurrent": ("BorrowingsNoncurrent", "NoncurrentLiabilities", (
        "TradePayablesNoncurrent", "OtherNoncurrentFinancialLiabilities", "ProvisionsNoncurrent", "DeferredTaxLiabilitiesNet",
        "DeferredGovernmentGrantsNoncurrent", "OtherNoncurrentLiabilities")),
    "borrowings_current": ("BorrowingsCurrent", "CurrentLiabilities", (
        "TradePayablesCurrent", "OtherCurrentFinancialLiabilities", "OtherCurrentLiabilities", "ProvisionsCurrent",
        "CurrentTaxLiabilities", "DeferredGovernmentGrantsCurrent")),
}
EQUITY_ACCOUNTED_INSIDE: dict[Kind, bool] = {"annual_report": True, "results": False}
# EPS and face value may be tagged per class of shares only; used if the company has a single class.
SHARE_CLASS_AXIS = "ClassesOfEquityShareCapitalAxis"

# Splits that some filers leave at zero: (owners, outside shareholders, total).
SPLIT_TOL, SPLIT_SHARE = Decimal("0.02"), Decimal("0.001")        # ₹ crore, and share of the profit
OWNER_SPLITS = (("pat_owners", "pat_nci", "profit_after_tax"),
                ("equity_owners", "non_controlling_interest", "total_equity"))
PPE_INCLUDES_ROU: dict[Kind, bool] = {"annual_report": True, "results": False}


@dataclass(frozen=True)
class Described:
    """A field found in a breakdown, by the filer's own description of the line."""
    amount: str                             # concept of the amount
    descriptions: tuple[str, ...]           # concepts that may hold the description
    pattern: re.Pattern[str]


_LEASE = re.compile(r"^\W*((non\W*)?current\W+|(long|short)\W*term\W+)?((finance|operating)\W+)?"
                    r"lease\s+(liabilit|obligation)", re.I)
_LEASE_SOURCES = {
    "lease_liabilities_noncurrent": (
        Described("OtherNoncurrentFinancialLiabilitiesOthers",
                  ("DescriptionOtherNoncurrentFinancialLiabilitiesOthers",
                   "DescriptionOfOtherNoncurrentFinancialLiabilitiesOthers"), _LEASE),
        Described("OtherNoncurrentFinancialLiabilities",
                  ("DescriptionOfOtherNoncurrentFinancialLiabilities",), _LEASE)),
    "lease_liabilities_current": (
        Described("OtherCurrentFinancialLiabilitiesOthers",
                  ("DescriptionOfOtherCurrentFinancialLiabilitiesOthers",
                   "DescriptionOtherCurrentFinancialLiabilitiesOthers"), _LEASE),
        Described("OtherCurrentFinancialLiabilities",
                  ("DescriptionOfOtherCurrentFinancialLiabilities",), _LEASE)),
}
_EXCISE = Described("OtherExpenses", ("DescriptionOfOtherExpenses",), re.compile(r"^\W*excise\s+dut", re.I))


# --------------------------------------------------------------------------- results

@dataclass(frozen=True)
class MappedFact:
    field: str | None
    concept: str
    context: str
    value: float                            # ₹ crore


@dataclass
class MappedFiling:
    doc: XbrlDocument
    statements: dict[Statement, StatementData]
    unmapped: list[MappedFact] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def absent(self) -> list[Statement]:
        return [s for s in Statement if s not in self.statements]


Column = dict[str, list[Fact]]              # concept → facts of one statement and year


def to_crore(value: Decimal) -> float:
    return float(round(value / CRORE, 2))


def _is_amount(f: Fact) -> bool:
    return f.is_numeric and f.unit == "INR"


def _column(facts: Iterable[Fact]) -> Column:
    out: Column = {}
    for f in facts:
        if f.is_numeric and not f.context.is_dimensional:
            out.setdefault(f.concept, []).append(f)
    return out


def _has_anchor(col: Column, statement: Statement) -> bool:
    return any(f.value for c in ANCHORS[statement] for f in col.get(c, []))


# --------------------------------------------------------------------------- mapping

class _Mapper:
    def __init__(self, doc: XbrlDocument):
        self.doc = doc
        self.warnings = list(doc.warnings)
        self.used: set[int] = set()
        self.used_values: dict[Statement, list[Decimal]] = {s: [] for s in Statement}
        self.out: dict[Statement, dict[str, dict[int, float]]] = {s: {} for s in Statement}
        self.refs: dict[Statement, dict[str, dict[int, str]]] = {s: {} for s in Statement}
        self.flags: dict[Statement, dict[str, dict[int, tuple[str, ...]]]] = {s: {} for s in Statement}
        self.years: dict[Statement, list[int]] = {s: [] for s in Statement}
        self.cash: dict[int, tuple[Fact | None, Fact | None]] = {}      # AR: opening, closing

    def has_anchor(self, col: Column, statement: Statement) -> bool:
        """Whether the column is one of that statement (a format's mapper says by its own concepts)."""
        return _has_anchor(col, statement)

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    # ---- choosing and storing facts

    def pick(self, facts: list[Fact], unit: str = "INR") -> Fact | None:
        facts = [f for f in facts if f.unit == unit]
        if not facts:
            return None
        values = {f.value for f in facts}
        if len(values) == 1:
            return facts[0]
        name = facts[0].concept
        precise = max(99 if f.decimals is None else f.decimals for f in facts)
        best = [f for f in facts if (99 if f.decimals is None else f.decimals) == precise]
        if len({f.value for f in best}) == 1:
            self.warn(f"{name} has different values for one period; used the more precise one")
            return best[0]
        self.warn(f"{name} has different values for one period; left missing")
        return None

    def put(self, name: str, fy: int, value: Decimal, facts: list[Fact], *flags: str) -> None:
        st = FIELDS_BY_NAME[name].statement
        per_share = name in UNSCALED_FIELDS
        self.out[st].setdefault(name, {})[fy] = float(value) if per_share else to_crore(value)
        self.refs[st].setdefault(name, {})[fy] = "xbrl:" + "+".join(f"{f.concept}@{f.context.id}" for f in facts)
        if flags:
            self.flags[st].setdefault(name, {})[fy] = flags
        for f in facts:
            self.used.add(id(f))
            if not per_share:
                self.used_values[st].append(f.value)        # type: ignore[arg-type]

    def drop(self, name: str, fy: int) -> None:
        st = FIELDS_BY_NAME[name].statement
        for table in (self.out, self.refs, self.flags):
            by_year = table[st].get(name, {})
            by_year.pop(fy, None)
            if not by_year:
                table[st].pop(name, None)

    def amount(self, name: str, fy: int) -> Decimal | None:
        """A stored value, in ₹ crore."""
        v = self.out[FIELDS_BY_NAME[name].statement].get(name, {}).get(fy)
        return None if v is None else Decimal(str(v))

    def fill(self, statement: Statement, fy: int, col: Column) -> None:
        self.years[statement].append(fy)
        for name, src in COMMON.items():
            if FIELDS_BY_NAME[name].statement is not statement:
                continue
            unit = "INR/shares" if name in PER_SHARE_FIELDS else "INR"
            found = next((f for c in src.concepts if (f := self.pick(col.get(c, []), unit))), None)
            facts = [found] if found else [f for c in src.parts if (f := self.pick(col.get(c, []), unit))]
            if not facts:
                continue
            value = sum((f.value for f in facts), Decimal(0))       # type: ignore[misc]
            flags = ("sign_flipped",) if src.outflow else ()
            self.put(name, fy, -value if src.outflow else value, facts, *flags)

    # ---- breakdown lines found by their description

    def described(self, spec: Described, fy: int) -> list[Fact]:
        """Amounts of the breakdown members whose description matches, for one fiscal year."""
        trust_dates = self.doc.kind == "annual_report"

        def in_year(f: Fact) -> bool:
            return not trust_dates or (f.context.end is not None and f.context.end.year == fy)

        members = {f.context.dims for f in self.doc.facts
                   if f.concept in spec.descriptions and isinstance(f.value, str)
                   and f.context.is_dimensional and in_year(f) and spec.pattern.match(f.value)}
        out: dict[tuple, list[Fact]] = {}
        for f in self.doc.facts:
            if f.concept == spec.amount and _is_amount(f) and f.context.dims in members and in_year(f):
                if trust_dates and f.context.is_instant and f.context.end not in self.year_ends(fy):
                    continue
                out.setdefault(f.context.dims, []).append(f)
        return [f for facts in out.values() if (f := self.pick(facts))]

    def year_ends(self, fy: int) -> set:
        return {f.context.end for f in self.doc.facts
                if f.concept in ANCHORS[BS] and f.context.is_instant and not f.context.is_dimensional
                and f.context.end and f.context.end.year == fy}

    # ---- rules

    def step(self, statement: Statement) -> float:
        """Reported precision in crore, from the values themselves (``decimals`` is often wrong)."""
        step = CRORE
        for v in self.used_values[statement]:
            while step > CRORE / 100 and v % step:
                step /= 10
        return float(step / CRORE)

    def rule_d1(self, fy: int, col: Column) -> None:
        """Excise and power and fuel: inside other expenses, or lines of their own?"""
        if self.amount("excise_duty", fy) is None and (hit := self.excise_member(col)):
            self.put("excise_duty", fy, hit.value, [hit], "breakdown")      # type: ignore[arg-type]
            stated_inside = True
        else:
            stated_inside = False
        other, total = self.amount("other_expenses", fy), self.amount("total_expenses", fy)
        if other is None:
            return
        lines = [v for f in EXPENSE_FIELDS if (v := self.amount(f, fy)) is not None]
        optional = {f: v for f in ("excise_duty", "power_and_fuel") if (v := self.amount(f, fy))}
        inside: set[str] | None = None
        if total is not None:
            tol = Decimal(str(self.step(PL))) * (len(lines) + 4) / 2      # each figure is rounded by up to half a step
            readings = []
            for n in range(len(optional) + 1):
                for outside in combinations(optional, n):
                    if stated_inside and "excise_duty" in outside:
                        continue
                    gap = sum(lines, other) + sum(optional[f] for f in outside) - total
                    if abs(gap) <= tol:
                        readings.append(set(optional) - set(outside))
            if len(readings) == 1:
                inside = readings[0]
            elif not readings:
                self.warn(f"FY{fy}: the expense lines do not add up to total expenses")
            else:
                self.warn(f"FY{fy}: several readings of other expenses add up; kept as tagged")
        if inside is None:
            inside = {"excise_duty"} if stated_inside else set()
        if "excise_duty" in inside:
            facts = self.pick(col.get("OtherExpenses", []))
            value = (other - optional["excise_duty"]) * CRORE
            self.put("other_expenses", fy, value, [facts] if facts else [], "derived", "excise_excluded")
        if "power_and_fuel" in inside:
            self.drop("power_and_fuel", fy)

    def excise_member(self, col: Column) -> Fact | None:
        """The excise line of the other-expenses breakdown that belongs to this column (results files).

        The breakdowns of the quarter and of the year may carry the same dates, so the right one is
        the run of consecutive members that adds up to this column's other expenses.
        """
        total = self.pick(col.get(_EXCISE.amount, []))
        if total is None or self.doc.kind != "results":
            return None
        amounts = [f for f in self.doc.facts if f.concept == _EXCISE.amount and _is_amount(f)
                   and len(f.context.dims) == 1 and f.value]
        described = {f.context.id for f in self.doc.facts if f.concept in _EXCISE.descriptions
                     and isinstance(f.value, str) and _EXCISE.pattern.match(f.value)}
        runs = []
        for i in range(len(amounts)):
            running = Decimal(0)
            for j in range(i, len(amounts)):
                running += amounts[j].value                         # type: ignore[operator]
                if abs(running - total.value) <= (CRORE / 100) * (j - i + 1):   # type: ignore[operator]
                    runs.append(amounts[i:j + 1])
        hits = [[f for f in run if f.context.id in described] for run in runs]
        if len(runs) == 1 and len(hits[0]) == 1:
            return hits[0][0]
        if any(f.context.id in described for f in amounts):
            self.warn("an excise line exists, but it could not be assigned to the full year; left missing")
        return None

    def rule_d2(self, fy: int) -> None:
        """Lease liabilities, from the described lines of other financial liabilities."""
        for name, specs in _LEASE_SOURCES.items():
            for spec in specs:
                facts = self.described(spec, fy)
                if facts:
                    self.put(name, fy, sum((f.value for f in facts), Decimal(0)), facts, "breakdown")  # type: ignore[misc]
                    break

    def rule_d8(self, fy: int, col: Column) -> None:
        """Non-current investments always include equity-accounted ones; flag PPE with leased assets."""
        if PPE_INCLUDES_ROU[self.doc.kind] and self.amount("ppe", fy) is not None:
            self.flags[BS].setdefault("ppe", {})[fy] = ("includes_rou",)
        equity = self.pick(col.get("InvestmentsAccountedForUsingEquityMethod", []))
        if equity is None or not equity.value:
            return
        listed = self.pick(col.get("NoncurrentInvestments", []))
        inside = EQUITY_ACCOUNTED_INSIDE[self.doc.kind]
        total = self.pick(col.get("NoncurrentAssets", []))
        if total is not None:
            lines = [f.value for c in NONCURRENT_LINES if (f := self.pick(col.get(c, [])))]
            gap, tol = total.value - sum(lines), (CRORE / 50) * len(lines)        # type: ignore[operator]
            if abs(gap) <= tol < equity.value:                                    # type: ignore[operator]
                inside = True
            elif abs(gap - equity.value) <= tol < equity.value:                   # type: ignore[operator]
                inside = False
        if not inside:
            facts = [f for f in (listed, equity) if f]
            self.put("investments_noncurrent", fy, sum(f.value for f in facts), facts, "derived")  # type: ignore[misc,arg-type]

    def rule_d12(self, fy: int, col: Column) -> None:
        """Borrowings that are not tagged are 0 only if the other liabilities add up to the total without them."""
        for name, (concept, total_concept, others) in BORROWINGS.items():
            if col.get(concept):
                continue
            total = self.pick(col.get(total_concept, []))
            lines = [f for c in others if (f := self.pick(col.get(c, [])))]
            if total is not None and abs(total.value - sum(f.value for f in lines)) <= (CRORE / 50) * len(lines):   # type: ignore[operator,misc]
                self.put(name, fy, Decimal(0), [total, *lines], "derived")
            else:
                self.warn(f"FY{fy}: {concept} is not tagged and the other liabilities do not add up without it; left missing")

    def rule_share_class(self, fy: int, col: Column) -> None:
        """EPS and face value given only for the one class of shares the company has."""
        own = next((f.context for c in ANCHORS[PL] for f in col.get(c, [])), None)
        if own is None or own.start is None:
            return
        rows = [f for f in self.doc.facts if f.unit == "INR/shares" and f.is_numeric and len(f.context.dims) == 1
                and f.context.dims[0][0] == SHARE_CLASS_AXIS
                and (f.context.start, f.context.end) == (own.start, own.end)]
        for name, src in COMMON.items():
            if name not in PER_SHARE_FIELDS or self.out[PL].get(name, {}).get(fy) is not None:
                continue
            for concept in src.concepts:
                facts = [f for f in rows if f.concept == concept]
                if len({f.context.dims for f in facts}) > 1:
                    self.warn(f"FY{fy}: {name} is given for several classes of shares; left missing")
                elif fact := self.pick(facts, "INR/shares"):
                    self.put(name, fy, fact.value, [fact], "share_class")           # type: ignore[arg-type]
                    break

    def rule_untagged_split(self, fy: int) -> None:
        """A split whose parts are all zero under a total that is not was left blank, not zero."""
        for owners, outside, total in OWNER_SPLITS:
            if self.amount(total, fy) and not self.amount(owners, fy) and not self.amount(outside, fy):
                self.drop(owners, fy)
                self.drop(outside, fy)

    def rule_no_outside_equity(self, fy: int) -> None:
        """All of the profit given to outside shareholders who have no equity is a wrong tag, not a split."""
        owners, outside, profit = (self.amount(n, fy) for n in ("pat_owners", "pat_nci", "profit_after_tax"))
        if not profit or owners is None or outside is None:
            return
        tol = max(SPLIT_TOL, abs(profit) * SPLIT_SHARE)
        if abs(outside - profit) > tol or (owners and abs(owners - profit) > tol):
            return
        if not self.no_outside_equity(fy):
            return
        self.drop("pat_owners", fy)
        self.drop("pat_nci", fy)
        self.warn(f"FY{fy}: all of the profit is tagged as that of outside shareholders, who have no equity; the split is left out")

    def no_outside_equity(self, fy: int) -> bool:
        """The balance sheet shows 0 for them, or adds up to the total equity without them."""
        stated = self.amount("non_controlling_interest", fy)
        if stated is not None:
            return not stated
        total, owners, capital, other = (
            self.amount(n, fy) for n in ("total_equity", "equity_owners", "equity_share_capital", "other_equity"))
        if owners is None and capital is not None and other is not None:
            owners = capital + other
        return total is not None and owners is not None and abs(total - owners) <= SPLIT_TOL

    def rule_interest_reversed(self, fy: int, col: Column) -> None:
        """A negative "interest paid" inside operations reverses the expense. It is no payment, and takes none away."""
        reversal = self.pick(col.get("InterestPaidClassifiedAsOperatingActivities", []))
        if reversal is None or not reversal.value < 0:                          # type: ignore[operator]
            return
        paid = self.pick(col.get("InterestPaidClassifiedAsFinancingActivities", []))
        self.drop("interest_paid", fy)          # only a reversal: what was paid is not known
        if paid is not None and paid.value:
            self.put("interest_paid", fy, -paid.value, [paid], "sign_flipped")   # type: ignore[operator]

    def rule_cash(self, fy: int, col: Column) -> None:
        """Net change, then opening and closing cash (D4: never a balancing figure)."""
        flows = [self.amount(f, fy) for f in ("cfo", "cfi", "cff")]
        total = None if None in flows else sum(flows)               # type: ignore[arg-type]
        fx = self.amount("cash_adjustments", fy) or Decimal(0)
        tol = 2 * Decimal(str(self.step(CF)))
        candidates = [f for c in NET_CHANGE if (f := self.pick(col.get(c, [])))]
        net = None
        if candidates:
            fits = [f for f in candidates if total is not None
                    and abs(Decimal(str(to_crore(f.value))) - total) <= tol]      # type: ignore[arg-type]
            chosen = (fits or candidates)[0]
            self.put("net_change_in_cash", fy, chosen.value, [chosen])            # type: ignore[arg-type]
            net = self.amount("net_change_in_cash", fy)

        if self.doc.kind == "annual_report":
            opening, closing = self.cash.get(fy, (None, None))
        else:
            opening, closing = self.order_cash(fy, net, fx, tol)
        if opening:
            self.put("opening_cash", fy, opening.value, [opening])                # type: ignore[arg-type]
        if closing:
            self.put("closing_cash", fy, closing.value, [closing])                # type: ignore[arg-type]

    def order_cash(self, fy: int, net: Decimal | None, fx: Decimal, tol: Decimal) -> tuple[Fact | None, Fact | None]:
        facts: dict[Decimal, Fact] = {}
        for f in self.doc.facts:
            if f.concept == CASH_IN_CF and _is_amount(f) and not f.context.is_dimensional:
                facts.setdefault(f.value, f)                        # type: ignore[arg-type]
        if not facts:
            return None, None
        if net is not None:
            if len(facts) == 1 and abs(net + fx) <= tol:
                only = next(iter(facts.values()))
                return only, only
            fits = [(a, b) for a, b in permutations(facts.values(), 2)
                    if min(abs(Decimal(str(to_crore(b.value - a.value))) - n)     # type: ignore[operator]
                           for n in (net, net + fx)) <= tol]
            if len(fits) == 1:
                return fits[0]
        self.warn(f"FY{fy}: opening and closing cash do not fit the net change in cash; left missing")
        return None, None

    # ---- periods

    def columns_annual_report(self) -> dict[Statement, dict[int, Column]]:
        """Columns by context dates, which annual-report files state reliably."""
        durations: dict[tuple, list[Fact]] = {}
        instants: dict[object, list[Fact]] = {}
        for f in self.doc.facts:
            c = f.context
            if c.is_dimensional or not f.is_numeric:
                continue
            (instants.setdefault(c.end, []) if c.is_instant
             else durations.setdefault((c.start, c.end), [])).append(f)

        chosen: dict[int, tuple] = {}
        for period, facts in durations.items():
            start, end = period
            if not self.has_anchor(_column(facts), PL):
                continue
            best = chosen.get(end.year)
            if best and best[1] != end:
                self.warn(f"two fiscal years end in {end.year}; kept the later one")
                if best[1] > end:
                    continue
            elif best and abs((best[1] - best[0]).days - 365) <= abs((end - start).days - 365):
                continue
            chosen[end.year] = period

        out: dict[Statement, dict[int, Column]] = {s: {} for s in Statement}
        for fy, (start, end) in chosen.items():
            self.check_length(fy, start, end)
            col = _column(durations[start, end])
            out[PL][fy] = col
            if self.has_anchor(col, CF):
                out[CF][fy] = col
            cash = {d: self.pick(_column(instants.get(d, [])).get(CASH_IN_CF, []))
                    for d in (start - timedelta(days=1), start, end)}
            self.cash[fy] = (cash[start - timedelta(days=1)] or cash[start], cash[end])
        year_end = {end for _, end in chosen.values()}
        for end, facts in instants.items():
            col = _column(facts)
            if self.has_anchor(col, BS) and (end in year_end or (end.month, end.day) ==          # type: ignore[attr-defined]
                                         (self.doc.period_end.month, self.doc.period_end.day)):  # type: ignore[union-attr]
                out[BS][end.year] = col                                                       # type: ignore[attr-defined]
        return out

    def columns_results(self) -> dict[Statement, dict[int, Column]]:
        """Columns by the dates the file states as data; its context dates are unreliable."""
        doc, end = self.doc, self.doc.period_end
        assert end is not None
        fy = end.year
        by_context: dict[str, list[Fact]] = {}
        for f in doc.facts:
            if not f.context.is_dimensional and f.is_numeric:
                by_context.setdefault(f.context.id, []).append(f)
        columns = {cid: _column(facts) for cid, facts in by_context.items()}

        periods = {cid: p for cid, p in doc.stated_periods.items() if cid in columns}
        if not periods:
            periods = {f.context.id: (f.context.start, f.context.end) for f in doc.facts
                       if f.context.start and f.context.end and not f.context.is_dimensional}
            self.warn("the file does not state its reporting periods; used its context dates")
        full = [cid for cid, (s, e) in periods.items() if e == end and self.has_anchor(columns[cid], PL)
                and (s == doc.period_start or (e - s).days + 1 in NORMAL_YEAR)]
        out: dict[Statement, dict[int, Column]] = {s: {} for s in Statement}
        pl: Column = {}
        if len(full) == 1:
            pl = out[PL][fy] = columns[full[0]]
            self.check_length(fy, *periods[full[0]])
        elif full:
            self.warn("several full-year columns; the P&L is left out")
        else:
            self.warn("no full-year P&L column")

        with_cf = [cid for cid, col in columns.items() if self.has_anchor(col, CF)]
        if full and len(full) == 1 and full[0] in with_cf:
            out[CF][fy] = pl
        elif with_cf:
            year_dep = self.pick(pl.get(PL_DEPRECIATION, []))
            accepted = []
            for cid in with_cf:
                cf_dep = self.pick(columns[cid].get(CF_DEPRECIATION, []))
                own = self.pick(columns[cid].get(PL_DEPRECIATION, []))
                if (year_dep and cf_dep and year_dep.value and cf_dep.value == year_dep.value
                        and (own is None or own.value != cf_dep.value)):
                    accepted.append(cid)
            if len(accepted) == 1:
                out[CF][fy] = columns[accepted[0]]
                self.warn("the cash flow is tagged outside the full-year column; accepted, because its "
                          "depreciation is that of the full year")
            else:
                self.warn("the cash flow cannot be shown to cover the full year; left out")

        with_bs = [cid for cid, col in columns.items() if self.has_anchor(col, BS)]
        if len(with_bs) > 1:
            with_bs = [cid for cid in with_bs if (c := by_context[cid][0].context).is_instant and c.end == end]
            if len(with_bs) != 1:
                self.warn("several balance-sheet columns without clear dates; the balance sheet is left out")
        if len(with_bs) == 1:
            out[BS][fy] = columns[with_bs[0]]
        return out

    def check_length(self, fy: int, start, end) -> None:
        days = (end - start).days + 1
        if days not in NORMAL_YEAR:
            self.warn(f"FY{fy} covers {days} days ({start} to {end}), not a normal year")

    # ---- all together

    def rules(self, columns: dict[Statement, dict[int, Column]]) -> None:
        """Rules D1–D12 for the ordinary names; a format map's mapper has none (its map says what each concept is)."""
        for fy, col in columns[PL].items():
            self.rule_d1(fy, col)
            self.rule_share_class(fy, col)
            self.rule_untagged_split(fy)
        for fy, col in columns[BS].items():
            self.rule_d2(fy)
            self.rule_d8(fy, col)
            self.rule_d12(fy, col)
            self.rule_untagged_split(fy)
        for fy in columns[PL]:
            self.rule_no_outside_equity(fy)     # needs the balance sheet
        for fy, col in columns[CF].items():
            self.rule_interest_reversed(fy, col)
            self.rule_cash(fy, col)


    def run(self) -> MappedFiling:
        annual = self.doc.kind == "annual_report"
        columns = self.columns_annual_report() if annual else self.columns_results()
        for statement, by_year in columns.items():
            for fy in sorted(by_year, reverse=True):
                self.fill(statement, fy, by_year[fy])
        self.rules(columns)

        statements: dict[Statement, StatementData] = {}
        for st in Statement:
            if not self.years[st]:
                continue
            statements[st] = StatementData(st, self.years[st], None, self.step(st), self.out[st],
                                           refs=self.refs[st], flags=self.flags[st])
        if not statements:
            raise XbrlError("no full-year statement found in the file")
        if PL in statements:
            data = statements[PL]
            for fy in data.years:
                position = associates_position(data, fy)            # D7
                if position:
                    data.flags.setdefault("share_of_associates", {})[fy] = (position,)
        if annual and len(self.years[PL]) < 2:
            self.warn("the annual report has figures for one year only")
        unmapped = [MappedFact(None, f.concept, f.context.id, to_crore(f.value))        # type: ignore[arg-type]
                    for f in self.doc.facts if _is_amount(f) and not f.context.is_dimensional
                    and f.value and id(f) not in self.used]
        for data in statements.values():
            data.warnings = self.warnings
        return MappedFiling(self.doc, statements, unmapped, self.warnings)


def map_document(doc: XbrlDocument) -> MappedFiling:
    """Canonical statements of one filing. A statement the file does not contain is absent."""
    if doc.format:                          # a format the ordinary names do not fit: read by its map
        from finlib.sources.format_map import FormatMapper
        try:
            return FormatMapper(doc).run()
        except XbrlError as exc:
            if doc.company_type and exc.document is None:       # a bank's or NBFC's file that cannot be read is still linked to its company
                doc.facts = []
                exc.document = doc
            raise
    return _Mapper(doc).run()
