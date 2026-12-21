"""The format maps (finlib/xbrl_maps/*.csv) and the concept matching (finlib/sources/concept_map.py). No database, no archive."""

from datetime import date
from decimal import Decimal

import pytest

from finlib.sources import concept_map as cm
from finlib.sources.xbrl import Context, Fact
from finlib.taxonomy import FIELDS_BY_NAME

END = date(2026, 3, 31)
DURATION = Context("d", "e", date(2025, 4, 1), END)
INSTANT = Context("i", "e", None, END)
PRIOR = Context("p", "e", date(2024, 4, 1), date(2025, 3, 31))


def fact(concept, value, ctx=DURATION, unit="INR"):
    return Fact(concept, "http://www.sebi.gov.in/xbrl/2026-01-31/in-capmkt", ctx, unit, Decimal(str(value)))


@pytest.mark.parametrize("fmt", cm.FORMATS)
def test_every_map_is_consistent_and_names_only_fields_of_the_standard_set(fmt):
    m = cm.load(fmt)
    assert m.entries and set(m.fields) <= set(FIELDS_BY_NAME), set(m.fields) - set(FIELDS_BY_NAME)
    assert {"total_assets", "profit_after_tax", "total_equity"} <= set(m.fields)


def test_a_map_row_without_a_field_is_not_core_and_a_core_row_needs_a_rule(tmp_path, monkeypatch):
    (tmp_path / "bank.csv").write_text("concept,statement,kind,standard_field,combine,rank,sign,role,depth,order,period,balance,type,label,note\n"
                                       "A,pl,core,,,,,,,,,,,,\n")
    monkeypatch.setattr(cm, "MAPS", tmp_path)
    cm.load.cache_clear()
    with pytest.raises(cm.MapError, match="kind core needs a field"):
        cm.load("bank")
    cm.load.cache_clear()


def test_first_of_takes_the_first_by_rank_and_sum_adds_the_parts_present():
    gaap = cm.load("other_than_bank")
    # consolidated: the whole profit is filed before minority, and the profit of the owners after it
    f = cm.match_column({"ProfitLossForPeriodBeforeMinorityInterest": Decimal(100), "ProfitLossForThePeriod": Decimal(90),
                         "ProfitLossOfMinorityInterest": Decimal(10)}, gaap)
    assert (f["profit_after_tax"], f["pat_owners"], f["pat_nci"]) == (100, 90, 10)
    f = cm.match_column({"ProfitLossForThePeriod": Decimal(80)}, gaap)                      # standalone: one profit
    assert (f["profit_after_tax"], f["pat_owners"]) == (80, 80) and "pat_nci" not in f
    f = cm.match_column({"ShareholdersFunds": Decimal(500), "MinorityInterest": Decimal(20)}, gaap)
    assert (f["equity_owners"], f["total_equity"], f["non_controlling_interest"]) == (500, 520, 20)
    assert cm.match_column({"ShareholdersFunds": Decimal(500)}, gaap)["total_equity"] == 500


def test_the_older_names_are_read_and_a_payment_is_stored_as_an_outflow():
    gaap = cm.load("other_than_bank")
    f = cm.match_column({"Revenue": Decimal(542), "PurchaseOfTangibleAssetsClassifiedAsInvestingActivities": Decimal(448),
                         "PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities": Decimal(2)}, gaap)
    assert f["total_income"] == 542                                  # older: Revenue includes other income
    assert f["capex"] == -450                                        # the parts are added, each negative
    assert cm.match_column({"Income": Decimal(1), "Revenue": Decimal(2)}, gaap)["total_income"] == 1     # the newer name first


def test_a_bank_and_an_insurer_have_their_own_equity_and_asset_lines():
    bank = cm.match_column({"Capital": Decimal(10), "ReservesAndSurplus": Decimal(90), "CapitalAndLiabilities": Decimal(1000)}, cm.load("bank"))
    assert (bank["total_equity"], bank["equity_share_capital"], bank["total_equity_and_liabilities"]) == (100, 10, 1000)
    life = cm.match_column({"ApplicationOfFunds": Decimal(700), "SourcesOfFunds": Decimal(700), "ShareholdersFunds": Decimal(50)}, cm.load("life_insurer"))
    assert (life["total_assets"], life["total_equity_and_liabilities"], life["total_equity"]) == (700, 700, 50)


def test_the_format_is_told_by_the_concepts_it_knows():
    bank = [fact("InterestExpended", 5), fact("OperatingProfitBeforeProvisionAndContingencies", 3), fact("Capital", 10, INSTANT),
            fact("Deposits", 90, INSTANT), fact("CapitalAndLiabilities", 100, INSTANT)]
    nbfc = [fact("FeesAndCommissionIncome", 5), fact("ImpairmentOnFinancialInstruments", 1), fact("Loans", 50, INSTANT),
            fact("OtherEquity", 20, INSTANT), fact("Borrowings", 30, INSTANT)]
    assert cm.detect(bank)[0] == "bank" and cm.detect(nbfc)[0] == "nbfc"
    assert cm.detect([fact("SomethingOfTheCompany", 1)])[0] is None and cm.detect([])[0] is None


def test_matching_reads_the_current_period_only_and_reports_what_it_does_not_know():
    facts = [fact("ProfitBeforeTax", 7), fact("ProfitBeforeTax", 99, PRIOR), fact("TaxExpense", 2), fact("ProfitLossForThePeriod", 5),
             fact("Assets", 100, INSTANT), fact("EquityAndLiabilities", 100, INSTANT), fact("InterestEarned", 40), fact("CompanyOwnExtension", 3)]
    m = cm.match(facts, "other_than_bank")
    assert m.fields["profit_before_tax"] == 7 and m.fields["profit_after_tax"] == 5 and m.fields["total_assets"] == 100
    assert dict(m.unknown) == {"InterestEarned": 1, "CompanyOwnExtension": 1}      # a bank's line is unknown to the other-than-bank map
    nbfc = cm.match(facts, "nbfc")
    assert nbfc.fields["interest_earned"] == 40 and not nbfc.unnamed               # known to an NBFC, and named since phase 3


def test_a_dimensional_fact_and_a_text_are_not_matched():
    seg = Context("s", "e", DURATION.start, END, (("BusinessSegmentsAxis", "A"),))
    facts = [fact("ProfitBeforeTax", 7, seg), fact("ProfitBeforeTax", 3)]
    assert cm.match(facts, "other_than_bank").fields["profit_before_tax"] == 3


@pytest.mark.parametrize("fmt", ["bank", "life_insurer", "general_insurer"])
def test_banks_and_insurers_have_no_revenue_or_cost_of_goods_field(fmt):
    seller = {"revenue", "finance_costs", "cost_of_materials", "purchases_stock_in_trade", "change_in_inventories", "excise_duty", "inventories"}
    assert not seller & set(cm.load(fmt).fields)


def test_a_type_row_may_name_a_type_field_and_then_is_not_unnamed():
    bank = cm.load("bank")
    assert "InterestEarned" in bank.named and bank.by_field["interest_earned"][0].concept == "InterestEarned"
    assert "InterestEarned" not in {c for c, k in bank.kinds.items() if k == "type" and c not in bank.named}
    f = cm.match_column({"InterestEarned": Decimal(500), "InterestExpended": Decimal(200)}, bank)
    assert (f["interest_earned"], f["interest_expended"]) == (500, 200)
