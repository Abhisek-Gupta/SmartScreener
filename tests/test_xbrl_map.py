"""Mapping rules on small synthetic filings, including cases the ITC files do not show."""

import pytest

from finlib.sources.xbrl import XbrlError, parse
from finlib.sources.xbrl_map import map_document
from finlib.taxonomy import Statement
from finlib.validate import summary, validate
from tests.xbrl_builder import RES, Instance

PL, BS, CF = Statement.PL, Statement.BS, Statement.CF

PNL = dict(RevenueFromOperations=1000, OtherIncome=50, Income=1050, CostOfMaterialsConsumed=400,
           EmployeeBenefitExpense=100, FinanceCosts=10, DepreciationDepletionAndAmortisationExpense=40,
           OtherExpenses=200, Expenses=750, ProfitBeforeExceptionalItemsAndTax=300, ProfitBeforeTax=300,
           TaxExpense=75, ProfitLossForPeriod=225)
SHEET = dict(Assets=900, EquityAndLiabilities=900, NoncurrentAssets=500, CurrentAssets=400, Equity=600,
             NoncurrentLiabilities=100, CurrentLiabilities=200, Liabilities=300)
CASH = dict(CashFlowsFromUsedInOperatingActivities=260, CashFlowsFromUsedInInvestingActivities=-150,
            CashFlowsFromUsedInFinancingActivities=-90, IncreaseDecreaseInCashAndCashEquivalents=20)


def annual(pnl=None, bs=None, cf=None, start="2025-04-01", end="2026-03-31", before="2025-03-31"):
    x = Instance().context("D", start, end).context("I", None, end).context("O", None, before)
    x.text("NatureOfReportStandaloneConsolidated", "D", "Consolidated")
    x.text("DateOfStartOfReportingPeriod", "D", start).text("DateOfEndOfReportingPeriod", "D", end)
    x.crore("D", **(PNL | (pnl or {}))).crore("I", **(SHEET | (bs or {})))
    x.crore("D", **(CASH | (cf or {})))
    x.crore("O", CashAndCashEquivalentsCashFlowStatement=30)
    return x.crore("I", CashAndCashEquivalentsCashFlowStatement=50)


def run(x):
    m = map_document(parse(x.xml()))
    return m, {k: next(iter(v.values())) for d in m.statements.values() for k, v in d.values.items() if v}


def checks(m):
    return summary(validate(*(m.statements.get(s) for s in (PL, BS, CF))))


def test_amounts_signs_years_and_unmapped():
    x = annual(cf=dict(PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities=80,
                       IncomeTaxesPaidRefundClassifiedAsOperatingActivities=-5,
                       InterestPaidClassifiedAsFinancingActivities=8),
               pnl=dict(SomethingElse=7))
    m, v = run(x.context("X", "2025-04-01", "2026-03-31", explicit={"SegAxis": "t:A"}).crore("X", RevenueFromOperations=1))
    assert m.statements[PL].years == [2026] and v["revenue"] == 1000.0       # breakdown ignored
    assert v["capex"] == -80 and v["interest_paid"] == -8 and v["income_tax_paid"] == 5   # a refund
    assert (v["opening_cash"], v["closing_cash"]) == (30, 50)
    assert [(u.concept, u.value) for u in m.unmapped] == [("SomethingElse", 7.0)]
    assert m.statements[PL].refs["revenue"][2026] == "xbrl:RevenueFromOperations@D"
    assert checks(m)["failed"] == 0
    assert m.statements[PL].step == 1.0                                      # whole crores


def test_year_end_other_than_march_and_unusual_length():
    m, _ = run(annual(start="2025-01-01", end="2025-12-31", before="2024-12-31"))
    assert m.statements[BS].years == m.statements[PL].years == [2025]
    m, _ = run(annual(start="2024-01-01", end="2025-03-31", before="2023-12-31"))
    assert any("456 days" in w for w in m.warnings)


@pytest.mark.parametrize("other,expected", [(200, 170), (170, 170)])
def test_d1_excise_inside_or_outside(other, expected):
    _, v = run(annual(pnl=dict(OtherExpenses=other, ExciseDuty=30)))
    assert v["other_expenses"] == expected and v["excise_duty"] == 30


def test_d1_power_inside_outside_and_undecided():
    assert "power_and_fuel" not in run(annual(pnl=dict(PowerAndFuel=60)))[1]
    assert run(annual(pnl=dict(OtherExpenses=140, PowerAndFuel=60)))[1]["power_and_fuel"] == 60
    m, v = run(annual(pnl=dict(OtherExpenses=125, PowerAndFuel=60, ExciseDuty=30)))     # nothing fits
    assert (v["other_expenses"], v["excise_duty"], v["power_and_fuel"]) == (125, 30, 60)
    assert any("do not add up" in w for w in m.warnings)
    m, v = run(annual(pnl=dict(OtherExpenses=170, PowerAndFuel=30, ExciseDuty=30)))     # two readings fit
    assert v["other_expenses"] == 170 and any("several readings" in w for w in m.warnings)


@pytest.mark.parametrize("text,found", [
    ("Lease liabilities", True), ("Non current Lease liabilities", True), ("Current lease liability", True),
    ("Non-current lease liability", True), ("Long-term lease obligations", True), ("Finance lease obligation", True),
    ("Deferred operating lease revenue", False), ("Interest on lease liabilities", False), ("Other payables", False)])
def test_d2_wordings(text, found):
    x = annual().context("d", "2025-04-01", "2026-03-31", typed={"A": "1"}).context("i", None, "2026-03-31", typed={"A": "1"})
    x.text("DescriptionOtherNoncurrentFinancialLiabilitiesOthers", "d", text)
    _, v = run(x.crore("i", OtherNoncurrentFinancialLiabilitiesOthers=12))
    assert ("lease_liabilities_noncurrent" in v) is found


def test_eps_given_per_class_of_shares():
    def filing(*classes):
        x = annual()
        for i, value in enumerate(classes):
            x.context(f"c{i}", "2025-04-01", "2026-03-31", explicit={"ClassesOfEquityShareCapitalAxis": f"t:S{i}"})
            x.fact("BasicEarningsLossPerShare", f"c{i}", value, unit="EPS", decimals="2")
        return run(x)
    assert filing("7.5")[1]["eps_basic"] == 7.5
    m, v = filing("7.5", "8.25")
    assert "eps_basic" not in v and any("several classes" in w for w in m.warnings)


def test_owner_split_left_at_zero_is_missing():
    blank = dict(ProfitOrLossAttributableToOwnersOfParent=0, ProfitOrLossAttributableToNonControllingInterests=0)
    assert not {"pat_owners", "pat_nci"} & set(run(annual(pnl=blank))[1])
    m, v = run(annual(pnl=blank | dict(ProfitOrLossAttributableToOwnersOfParent=200)))
    assert v["pat_owners"] == 200 and checks(m)["failed"] == 1               # 200 + 0 ≠ 225


def test_d2_leases_by_description():
    assert "lease_liabilities_current" not in run(annual())[1]               # missing, not 0
    x = annual()
    for i, (text, amount) in enumerate([("Unpaid dividend", 9), ("Lease Liabilities [Refer note 3]", 12)]):
        x.context(f"d{i}", "2025-04-01", "2026-03-31", typed={"OtherAxis": str(i)})
        x.context(f"i{i}", None, "2026-03-31", typed={"OtherAxis": str(i)})
        x.text("DescriptionOfOtherCurrentFinancialLiabilitiesOthers", f"d{i}", text)
        x.crore(f"i{i}", OtherCurrentFinancialLiabilitiesOthers=amount)
    _, v = run(x)
    assert v["lease_liabilities_current"] == 12 and "lease_liabilities_noncurrent" not in v


def test_d4_unexplained_cash_gap_fails():
    m, v = run(annual(cf=dict(CashFlowsFromUsedInFinancingActivities=-100,
                              IncreaseDecreaseInCashAndCashEquivalents=10)))
    assert "cash_adjustments" not in v and checks(m)["failed"] == 1


@pytest.mark.parametrize("net", [17, 20])          # net change after or before the exchange effect
def test_exchange_effect_is_counted_once(net):
    m, v = run(annual(cf=dict(CashFlowsFromUsedInFinancingActivities=-93, EffectOfExchangeRateChangesOnCashAndCashEquivalents=3,
                              IncreaseDecreaseInCashAndCashEquivalents=net)))
    assert v["net_change_in_cash"] == net and checks(m)["failed"] == 0


def test_d5_capex_parts_added():
    _, v = run(annual(cf=dict(PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities=80,
                              PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities=15,
                              PurchaseOfIntangibleAssetsUnderDevelopment=5)))
    assert v["capex"] == -100


@pytest.mark.parametrize("pat,position", [(225, "before_tax"), (245, "after_tax")])
def test_d7_share_of_associates(pat, position):
    name = "ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod"
    m, _ = run(annual(pnl={name: 20, "ProfitLossForPeriod": pat}))
    assert m.statements[PL].flags["share_of_associates"][2026] == (position,)
    assert checks(m)["failed"] == 0


@pytest.mark.parametrize("listed", [200, 160])     # equity-accounted 40 is inside, or a line of its own
def test_d8_investments_include_equity_accounted(listed):
    _, v = run(annual(bs=dict(PropertyPlantAndEquipment=300, NoncurrentInvestments=listed,
                              InvestmentsAccountedForUsingEquityMethod=40)))
    assert v["investments_noncurrent"] == 200


@pytest.mark.parametrize("provisions, found", [(60, 0), (45, None)])       # 15 may be borrowings under another name
def test_d12_untagged_borrowings_are_zero_only_if_proved(provisions, found):
    x = annual(bs=dict(NoncurrentLiabilities=100, OtherNoncurrentFinancialLiabilities=40, ProvisionsNoncurrent=provisions))
    m, v = run(x)
    assert v.get("borrowings_noncurrent") == found
    assert any("BorrowingsNoncurrent is not tagged" in w for w in m.warnings) == (found is None)
    _, tagged = run(annual(bs=dict(NoncurrentLiabilities=100, BorrowingsNoncurrent=7)))
    assert tagged["borrowings_noncurrent"] == 7                              # a tagged amount is never touched


def test_held_for_sale_and_regulatory_balances_are_optional_terms():
    m, _ = run(annual(bs=dict(CurrentAssets=370, NoncurrentAssetsClassifiedAsHeldForSale=20,
                              RegulatoryDeferralAccountDebitBalances=10)))
    assert checks(m)["failed"] == 0


def test_conflicting_values():
    x = annual().fact("OtherIncome", "D", 500_123_456, decimals="0")
    m, v = run(x)
    assert v["other_income"] == 50.01 and any("more precise" in w for w in m.warnings)
    m, v = run(annual().crore("D", OtherIncome=51))
    assert "other_income" not in v and any("left missing" in w for w in m.warnings)


# ------------------------------------------------------------------ results files

YEAR_CF = CASH | dict(AdjustmentsForDepreciationAndAmortisationExpense=40)


OUT, OWN = "ProfitOrLossAttributableToNonControllingInterests", "ProfitOrLossAttributableToOwnersOfParent"


@pytest.mark.parametrize("owners", [0, 225])
@pytest.mark.parametrize("sheet", [dict(NonControllingInterest=0, EquityAttributableToOwnersOfParent=600),
                                   dict(EquityShareCapital=100, OtherEquity=500),
                                   dict(EquityAttributableToOwnersOfParent=600)])
def test_profit_given_to_outside_shareholders_without_equity_is_no_split(owners, sheet):
    m, v = run(annual(pnl={OWN: owners, OUT: 225}, bs=sheet))
    assert not {"pat_owners", "pat_nci"} & set(v) and checks(m)["failed"] == 0
    assert any("outside shareholders" in w for w in m.warnings)


@pytest.mark.parametrize("profit,sheet", [
    ((0, 225), dict(NonControllingInterest=50, EquityAttributableToOwnersOfParent=550)),     # they have equity
    ((0, 225), dict(EquityShareCapital=100, OtherEquity=450)),                               # untagged, but there is room for it
    ((0, 225), {}),                                                                          # nothing shows that they have none
    ((25, 200), dict(NonControllingInterest=0, EquityAttributableToOwnersOfParent=600)),                                             # not all of the profit
])
def test_other_splits_of_profit_are_kept(profit, sheet):
    _, v = run(annual(pnl={OWN: profit[0], OUT: profit[1]}, bs=sheet))
    assert (v["pat_owners"], v["pat_nci"]) == profit


@pytest.mark.parametrize("financing,operating,paid", [
    (15, -15, -15), (15, -10, -15), (15, 10, -25), (None, 10, -10), (15, None, -15), (0, 0, 0),
    (None, -15, None), (0, -15, None),                  # only a reversal: what was paid is not known, and it is not 0
])
def test_a_reversal_of_interest_in_operations_is_no_payment(financing, operating, paid):
    given = dict(InterestPaidClassifiedAsFinancingActivities=financing, InterestPaidClassifiedAsOperatingActivities=operating)
    _, v = run(annual(cf={k: x for k, x in given.items() if x is not None}))
    assert v.get("interest_paid") == paid
    assert v.get("interest_paid_operating") == (None if operating is None else -operating)    # kept as filed

def results(define=False, cash_in="Y", sheet=True, stated=True, opening=(30, 50)):
    """Quarter Q and full year Y. Context dates are absent, or wrong (both the quarter)."""
    x = Instance(RES)
    if define:
        x.context("Q", "2026-01-01", "2026-03-31").context("Y", "2026-01-01", "2026-03-31")
        x.context("B", None, "2026-03-31")
    x.text("NatureOfReportStandaloneConsolidated", "Q", "Consolidated")
    x.text("DateOfStartOfFinancialYear", "Q", "2025-04-01").text("DateOfEndOfFinancialYear", "Q", "2026-03-31")
    if stated:
        for c, start in (("Q", "2026-01-01"), ("Y", "2025-04-01")):
            x.text("DateOfStartOfReportingPeriod", c, start).text("DateOfEndOfReportingPeriod", c, "2026-03-31")
    x.crore("Q", **{k: v / 4 for k, v in PNL.items()}).crore("Y", **PNL)
    x.crore(cash_in, **YEAR_CF)
    for v in opening:
        x.crore(cash_in, CashAndCashEquivalentsCashFlowStatement=v)
    return x.crore("B", **SHEET) if sheet else x


@pytest.mark.parametrize("define", [False, True])
@pytest.mark.parametrize("cash_in", ["Q", "Y"])
@pytest.mark.parametrize("opening", [(30, 50), (50, 30)])
def test_results_use_the_full_year(define, cash_in, opening):
    m, v = run(results(define, cash_in, opening=opening))
    assert (v["revenue"], v["cfo"], v["total_assets"]) == (1000, 260, 900)
    assert (v["opening_cash"], v["closing_cash"]) == (30, 50)
    assert checks(m)["failed"] == 0 and m.absent == []


def test_results_cash_flow_that_cannot_be_the_year_is_left_out():
    m, _ = run(results(cash_in="Q").crore("Q", Unrelated=1).crore("Y", Unrelated=2))
    assert CF in m.statements
    x = results(cash_in="Q")
    x.parts = [p.replace(str(40 * 10**7), str(11 * 10**7)) if "AdjustmentsForDep" in p else p for p in x.parts]
    m, _ = run(x)
    assert m.absent == [CF] and any("cannot be shown" in w for w in m.warnings)


def test_results_cash_order_that_does_not_fit_is_missing():
    _, v = run(results(opening=(30, 55)))
    assert "opening_cash" not in v and "closing_cash" not in v


def test_results_without_balance_sheet():
    m, _ = run(results(sheet=False))
    assert m.absent == [BS] and checks(m)["failed"] == 0


def test_results_without_stated_periods_use_context_dates():
    x = results(stated=False)
    x.context("Q", "2026-01-01", "2026-03-31").context("Y", "2025-04-01", "2026-03-31").context("B", None, "2026-03-31")
    m, v = run(x)
    assert v["revenue"] == 1000 and any("context dates" in w for w in m.warnings)


def test_results_excise_and_lease_members():
    x = results()
    rows = [("q1", "Excise Duty", 8), ("q2", "Rest", 42), ("y1", "Excise Duty", 30), ("y2", "Rest", 170)]
    for cid, text, amount in rows:                       # all four carry the quarter's dates
        x.context(cid, "2026-01-01", "2026-03-31", explicit={"DetailsOfOtherExpensesAxis": f"t:{cid}"})
        x.text("DescriptionOfOtherExpenses", cid, text).crore(cid, OtherExpenses=amount)
    x.context("l", "2026-01-01", "2026-03-31", explicit={"OtherCurrentFinancialLiabilitiesAxis": "t:m1"})
    x.context("li", None, "2026-03-31", explicit={"OtherCurrentFinancialLiabilitiesAxis": "t:m1"})
    x.text("DescriptionOfOtherCurrentFinancialLiabilities", "l", "Lease liabilities")
    _, v = run(x.crore("li", OtherCurrentFinancialLiabilities=12))
    assert (v["excise_duty"], v["other_expenses"], v["lease_liabilities_current"]) == (30, 170, 12)


def test_file_without_any_full_year_statement():
    x = Instance(RES).text("NatureOfReportStandaloneConsolidated", "Q", "Standalone")
    x.text("DateOfEndOfFinancialYear", "Q", "2026-03-31").text("DateOfStartOfReportingPeriod", "Q", "2026-01-01")
    x.text("DateOfEndOfReportingPeriod", "Q", "2026-03-31").crore("Q", **PNL)
    with pytest.raises(XbrlError, match="no full-year"):
        run(x)
