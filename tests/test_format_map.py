"""Filings read through a format's concept map (finlib/sources/format_map.py): the Indian GAAP "other than banks" format."""

import pytest

from finlib.sources.batch import checks_of
from finlib.sources.xbrl import UnsupportedTaxonomyError, parse
from finlib.sources.xbrl_map import map_document
from tests.xbrl_builder import RES, Instance

OLD = "other_than_banks_entry_point_2019-09-30.xsd"

PL = dict(RevenueFromOperations=800, Income=1000, ExceptionalItems=0, ProfitBeforeTax=130, CurrentTax=20, DeferredTax=10,
          TaxExpense=30, ProfitLossForPeriodBeforeMinorityInterest=100, ProfitLossOfMinorityInterest=-10, ProfitLossForThePeriod=90,
          DepreciationDepletionAndAmortisationExpense=40, FinanceCosts=30, EmployeeBenefitExpense=100, OtherExpenses=500,
          Expenses=870, ProfitBeforeExceptionalAndExtraordinaryItemsAndTax=130)
BS = dict(Assets=900, ShareCapital=100, ShareholdersFunds=500, MinorityInterest=50, TotalEquityAndLiabilities=900)


def filing(schema=OLD, outside=-10, **extra):
    x = Instance(RES, schema=schema)
    x.text("NatureOfReportStandaloneConsolidated", "Y", "Consolidated").text("DateOfStartOfFinancialYear", "Y", "2025-04-01")
    x.text("DateOfEndOfFinancialYear", "Y", "2026-03-31")
    x.text("DateOfStartOfReportingPeriod", "Y", "2025-04-01").text("DateOfEndOfReportingPeriod", "Y", "2026-03-31")
    x.crore("Y", **{**PL, "ProfitLossOfMinorityInterest": outside, **extra})
    return x.crore("B", **BS)


def run(x):
    return map_document(parse(x.xml()))


def values(m, st):
    return {k: v[max(v)] for k, v in m.statements[st].values.items()}


def test_a_filing_in_the_old_other_than_banks_format_is_read_through_its_map():
    m = run(filing())
    assert m.doc.format == "other_than_bank" and m.doc.company_type is None
    pl = next(s for s in m.statements if s.value == "pl")
    v = values(m, pl)
    assert (v["total_income"], v["profit_after_tax"], v["pat_owners"], v["depreciation"]) == (1000, 100, 90, 40)


@pytest.mark.parametrize("outside", [-10, 10])
def test_the_outside_owners_line_may_have_either_sign_and_is_stored_as_their_share(outside):
    m = run(filing(outside=outside))
    pl = next(s for s in m.statements if s.value == "pl")
    v = values(m, pl)
    assert v["pat_owners"] + v["pat_nci"] == v["profit_after_tax"] and abs(v["pat_nci"]) == 10
    flipped = m.statements[pl].flags.get("pat_nci", {})
    assert bool(flipped) == (outside == -10)


def test_profit_that_includes_the_share_of_associates_is_taken_so():
    m = run(filing(outside=-7, ShareOfProfitLossOfAssociates=15, ProfitLossForThePeriod=108))
    pl = next(s for s in m.statements if s.value == "pl")
    v = values(m, pl)
    assert (v["profit_after_tax"], v["pat_owners"], v["pat_nci"]) == (115, 108, 7)
    assert m.statements[pl].flags["profit_after_tax"][2026] == ("with_associates",)


def test_the_ordinary_ind_as_entry_point_is_never_read_through_a_map():
    m = run(filing(schema="Ind-AS_entry_point_2020-03-31.xsd"))
    assert m.doc.format is None


def bank_filing(**extra):
    x = Instance(RES, schema="banking_entry_point_2020-03-31.xsd")
    x.text("NatureOfReportStandaloneConsolidated", "Y", "Consolidated").text("DateOfStartOfFinancialYear", "Y", "2025-04-01")
    x.text("DateOfEndOfFinancialYear", "Y", "2026-03-31")
    x.text("DateOfStartOfReportingPeriod", "Y", "2025-04-01").text("DateOfEndOfReportingPeriod", "Y", "2026-03-31")
    x.crore("Y", InterestEarned=900, OtherIncome=100, Income=1000, InterestExpended=500, OperatingProfitBeforeProvisionAndContingencies=300,
            ProfitBeforeTax=200, TaxExpense=50, ProfitLossForPeriod=150, ProfitLossForThePeriod=148, ShareOfProfitLossOfAssociates=-2, **extra)
    return x.crore("B", Assets=9000, ShareCapital=100)


def test_a_bank_is_read_through_its_map_without_a_sellers_revenue_and_stays_a_bank():
    m = run(bank_filing())
    pl = next(s for s in m.statements if s.value == "pl")
    v = values(m, pl)
    assert (m.doc.format, m.doc.company_type) == ("bank", "bank")
    assert v["total_income"] == 1000 and "revenue" not in v and "finance_costs" not in v


def test_profit_of_a_bank_with_losses_of_associates_is_the_owners_with_the_share_added():
    m = run(bank_filing())
    pl = next(s for s in m.statements if s.value == "pl")
    v = values(m, pl)
    assert v["pat_owners"] == 148 and v["profit_after_tax"] == 148


NBFC_SCHEMA = "in-bse-fin-2020-03-31.xsd"
NBFC_PL = dict(RevenueFromOperations=900, FeesAndCommissionIncome=50, ImpairmentOnFinancialInstruments=5, Income=1000, FinanceCosts=400,
               DepreciationDepletionAndAmortisationExpense=20, Expenses=850, ProfitBeforeTax=150, TaxExpense=40, ProfitLossForPeriod=110,
               ProfitOrLossAttributableToOwnersOfParent=0, ProfitOrLossAttributableToNonControllingInterests=0)


def nbfc(schema=NBFC_SCHEMA, **extra):
    x = Instance(RES, schema=schema)
    x.text("NatureOfReportStandaloneConsolidated", "Y", "Consolidated").text("DateOfStartOfFinancialYear", "Y", "2025-04-01")
    x.text("DateOfEndOfFinancialYear", "Y", "2026-03-31")
    x.text("DateOfStartOfReportingPeriod", "Y", "2025-04-01").text("DateOfEndOfReportingPeriod", "Y", "2026-03-31")
    x.crore("Y", **{**NBFC_PL, **extra})
    return x.crore("B", Assets=5000, EquityShareCapital=100, Equity=900, EquityAndLiabilities=5000)


def test_an_nbfc_is_read_through_its_map_and_stays_an_nbfc():
    m = run(nbfc())
    pl = next(s for s in m.statements if s.value == "pl")
    v = values(m, pl)
    assert (m.doc.format, m.doc.company_type) == ("nbfc", "nbfc")
    assert (v["total_income"], v["finance_costs"], v["profit_after_tax"]) == (1000, 400, 110)


def test_an_owners_split_of_zeros_is_not_stated_rather_than_zero():
    m = run(nbfc())
    pl = next(s for s in m.statements if s.value == "pl")
    assert "pat_owners" not in m.statements[pl].values and "pat_nci" not in m.statements[pl].values
    v = values(m, pl)
    m2 = run(nbfc(ProfitOrLossAttributableToOwnersOfParent=100, ProfitOrLossAttributableToNonControllingInterests=10))
    assert values(m2, pl)["pat_owners"] == 100 and v["profit_after_tax"] == 110


def test_extraordinary_items_the_grants_and_the_share_application_money_are_counted_so_that_the_statements_add_up():
    m = run(filing(ProfitBeforeExceptionalAndExtraordinaryItemsAndTax=131, ExceptionalItems=0, ExtraordinaryItems=-1, NoncurrentLiabilities=300,
                   outside=-10))
    pl = next(s for s in m.statements if s.value == "pl")
    assert values(m, pl)["exceptional_items"] == -1
    x = filing()
    x.crore("B", NoncurrentLiabilities=100, DeferredGovernmentGrants=20, ShareApplicationMoneyPendingAllotment=5)
    m2 = run(x)
    v = values(m2, next(s for s in m2.statements if s.value == "bs"))
    assert v["total_noncurrent_liabilities"] == 120 and v["total_equity"] == 555 and v["equity_owners"] == 505


def insurer():
    """An insurer's file as filed in 2018–2023: the namespace of the exchange's own in-capmkt, the reporting period on the instants."""
    x = Instance("http://www.bseindia.com/xbrl/2020-03-31/in-capmkt", schema="in-capmkt-ent-2020-03-31.xsd")
    x.context("D", "2025-04-01", "2026-03-31").context("I", None, "2026-03-31")
    x.text("NatureOfReportStandaloneConsolidated", "I", "Consolidated").text("DateOfEndOfFinancialYear", "I", "2026-03-31")
    x.text("DateOfStartOfFinancialYear", "I", "2025-04-01")
    x.text("DateOfStartOfReportingPeriod", "I", "2025-01-04").text("DateOfEndOfReportingPeriod", "I", "2026-03-31")   # day and month swapped
    x.crore("D", GrossPremiumsWritten=400, NetPremiumWritten=390, PremiumEarned=290, IncurredClaims=180, OperatingExpenses=297,
            ProfitOrLossBeforeTax=13, TaxExpense=2, ProfitLossAfterTax=11, IncomeFromInvestmentsNet=14)
    return x.crore("I", ShareCapital=50, ReservesAndSurplus=500, ShareholderFund=550, MinorityInterest=10, Assets=3000, EquityAndLiabilities=3000)


def test_an_insurer_is_read_through_its_map_from_the_contexts_dates_and_with_outside_equity_added():
    m = run(insurer())
    names = {s.value: s for s in m.statements}
    assert (m.doc.format, m.doc.company_type) == ("general_insurer", "insurer")
    assert values(m, names["pl"])["profit_after_tax"] == 11
    bs = values(m, names["bs"])
    assert (bs["equity_owners"], bs["total_equity"], bs["non_controlling_interest"]) == (550, 560, 10)


def test_an_insurers_balance_sheet_split_over_two_instants_of_one_date_is_one_column_and_general_equity_is_capital_and_reserves():
    x = Instance("http://www.bseindia.com/xbrl/2020-03-31/in-capmkt", schema="in-capmkt-ent-2020-03-31.xsd")
    x.context("D", "2025-04-01", "2026-03-31").context("I", None, "2026-03-31").context("J", None, "2026-03-31")
    x.text("NatureOfReportStandaloneConsolidated", "I", "Standalone").text("DateOfEndOfFinancialYear", "I", "2026-03-31")
    x.crore("D", GrossPremiumsWritten=400, NetPremiumWritten=390, PremiumEarned=290, ProfitOrLossBeforeTax=13, ProfitLossAfterTax=11)
    x.crore("I", Assets=3000, PaidUpEquityCapital=50, InvestmentsShareholderFund=100)
    x.crore("J", ShareCapital=50, ReservesAndSurplus=500, FairValueChangeAccountAndRevaluationReserve=200, ShareholdersFunds=-14,
            SourcesOfFunds=3000, ApplicationOfFunds=3000, EquityAndLiabilities=3000)
    m = run(x)
    v = values(m, next(s for s in m.statements if s.value == "bs"))
    assert v["total_assets"] == 3000 and v["total_equity"] == 550 and v["equity_share_capital"] == 50


def test_a_bank_reads_its_type_fields_and_the_figures_stated_against_the_last_quarter():
    x = bank_filing(InterestOrDiscountOnAdvancesOrBills=700, OperatingExpenses=180, ProvisionsOtherThanTaxAndContingencies=40)
    x.context("Y", "2025-04-01", "2026-03-31").context("B", None, "2026-03-31")
    x.context("Q", "2026-01-01", "2026-03-31")                                   # the quarter that ends the year: NPAs and CET1 are stated here
    x.crore("Q", GrossNonPerformingAssets=120)
    x.fact("PercentageOfGrossNpa", "Q", "0.0115", unit="pure", decimals="4")
    x.fact("CET1Ratio", "Q", "0.1971", unit="pure", decimals="4")
    x.crore("B", Advances=6000, Deposits=7000)
    m = run(x)
    pl = next(s for s in m.statements if s.value == "pl")
    bs = next(s for s in m.statements if s.value == "bs")
    p, b = values(m, pl), values(m, bs)
    assert (p["interest_earned"], p["interest_expended"], p["bank_operating_expenses"], p["provisions_contingencies"]) == (900, 500, 180, 40)
    assert (b["advances"], b["deposits"], b["gross_npa"]) == (6000, 7000, 120)
    assert b["gross_npa_pct"] == 0.0115 and b["cet1_ratio"] == 0.1971                  # fractions as filed, not scaled to crore
